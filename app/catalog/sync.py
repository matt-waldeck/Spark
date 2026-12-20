"""Background catalog sync.

Modes
  auto     what runs when the first library of a game is created: a fast index, then the details download at a low,
           steady rate in the background (resumed automatically after restarts until it is finished or stopped).
  index    (default for the button) one request per set -> every card's id, number, name, set and image. Fast (~minutes), searchable.
  details  download full details (types, HP, rarity, attacks...) for cards that don't have them yet. Resumable.
  refresh  re-download full details for every card.
Full details are also fetched on demand for single cards via fetch_details() (used when adding to a library).
"""
import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import select

from .. import search, settings_store
from ..db import SessionLocal
from ..games import GAMES
from ..models import CatalogCard
from . import ProviderError, build_provider, provider_config

MODES = ("auto", "index", "details", "refresh")
THROTTLED_CHUNK = 20
FAST_CHUNK = 100
BACKGROUND_KEY = "catalog.{game}.background"   # "1" = keep downloading details in the background


@dataclass
class SyncState:
    game: str
    mode: str = "index"          # auto | index | details | refresh | reindex
    running: bool = False
    phase: str = ""
    message: str = ""
    total: int = 0
    done: int = 0
    unit: str = ""
    cards_added: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)
    warning: str = ""
    error: str = ""
    started_at: datetime | None = None
    finished_at: datetime | None = None
    cancel: bool = False
    rate: float | None = None     # requests/second while throttled
    index_added: int = 0

    @property
    def percent(self) -> int:
        return int(100 * self.done / self.total) if self.total else 0

    @property
    def eta_text(self) -> str:
        if not self.rate or self.total <= self.done:
            return ""
        secs = (self.total - self.done) / self.rate
        return f"~{secs / 3600:.1f} h" if secs >= 3600 else f"~{max(1, int(secs / 60))} min"


class _Limiter:
    """Spaces request starts 1/rate seconds apart, and adapts: halves the rate whenever the server pushes back
    (down to a floor), then creeps back up toward the configured rate once requests go through cleanly."""
    def __init__(self, rate: float):
        self.max_rate = self.rate = rate
        self.floor = max(0.5, rate / 10)
        self._ok, self._next, self._lock = 0, 0.0, asyncio.Lock()

    @property
    def interval(self) -> float:
        return 1.0 / self.rate

    async def wait(self) -> None:
        async with self._lock:
            now = time.monotonic()
            delay = max(0.0, self._next - now)
            self._next = max(now, self._next) + self.interval
        if delay:
            await asyncio.sleep(delay)

    def report(self, throttled: bool) -> None:
        if throttled:
            self.rate, self._ok = max(self.floor, self.rate / 2), 0
        else:
            self._ok += 1
            if self._ok >= 25 and self.rate < self.max_rate:
                self.rate, self._ok = min(self.max_rate, self.rate * 1.25), 0


_states: dict[str, SyncState] = {}
_tasks: set[asyncio.Task] = set()


def get_state(game: str) -> SyncState:
    return _states.setdefault(game, SyncState(game=game))


def _begin(game: str, mode: str) -> SyncState | None:
    if get_state(game).running:
        return None
    state = SyncState(game=game, mode=mode, running=True, started_at=datetime.now(timezone.utc))
    _states[game] = state
    return state


def _spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def start_sync(game: str, mode: str = "index") -> bool:
    if mode not in MODES:
        raise ValueError(mode)
    state = _begin(game, mode)
    if not state:
        return False
    _spawn(_run(game, mode, state))
    return True


def request_stop(game: str) -> bool:
    state = get_state(game)
    if state.running:
        state.cancel = True
    return state.running


async def resume_background() -> None:
    """Called at startup: pick up any unfinished background download."""
    with SessionLocal() as db:
        wanted = [g for g in GAMES if settings_store.get(db, BACKGROUND_KEY.format(game=g)) == "1"]
    for game in wanted:
        start_sync(game, "auto")


def start_reindex(game: str) -> bool:
    state = _begin(game, "reindex")
    if not state:
        return False
    _spawn(_run_reindex(game, state))
    return True


# ---------- storage ----------
def _existing_ids(game: str) -> set[str]:
    with SessionLocal() as db:
        return set(db.scalars(select(CatalogCard.source_id).where(CatalogCard.game == game)).all())


def _ids_needing_details(game: str, everything: bool) -> list[str]:
    with SessionLocal() as db:
        q = select(CatalogCard.source_id).where(CatalogCard.game == game)
        if not everything:
            q = q.where(CatalogCard.details_loaded.is_(False))
        return list(db.scalars(q.order_by(CatalogCard.set_id, CatalogCard.id)).all())


def _store(game: str, rows: list[dict], state: SyncState) -> None:
    """Insert new rows / upgrade existing ones. Never downgrades a full row to an index row."""
    cards = []
    with SessionLocal() as db:
        for i in range(0, len(rows), 500):
            chunk = rows[i:i + 500]
            existing = {c.source_id: c for c in db.scalars(
                select(CatalogCard).where(CatalogCard.game == game,
                                          CatalogCard.source_id.in_([r["source_id"] for r in chunk])))}
            for r in chunk:
                c = existing.get(r["source_id"])
                if c is None:
                    c = CatalogCard(game=game, source_id=r["source_id"], data={})
                    db.add(c)
                elif c.details_loaded and not r["details_loaded"]:
                    continue
                for k in ("name", "set_id", "set_name", "number", "rarity"):
                    setattr(c, k, r[k])
                c.data = {**(c.data or {}), **r["data"]}   # keep index-only fields (series, release date)
                c.details_loaded = r["details_loaded"]
                cards.append(c)
        db.commit()
    try:
        search.index_cards(game, cards)
    except Exception as e:  # noqa: BLE001 - the catalog is safe in the DB; the index can be rebuilt
        state.warning = f"Search index unavailable ({type(e).__name__}); use “Rebuild search index” once it's back."


def _note_error(state: SyncState, text: str) -> None:
    state.failed += 1
    if len(state.errors) < 20:
        state.errors.append(text)


async def _fetch_card(provider, card_id: str, state: SyncState, limiter: "_Limiter | None" = None):
    before = getattr(provider, "throttled_count", 0)
    try:
        if limiter:
            await limiter.wait()
        row = await provider.get_card(card_id)
        if limiter:
            limiter.report(getattr(provider, "throttled_count", 0) > before)
        return row
    except (ProviderError, KeyError) as e:
        if limiter:
            limiter.report(True)       # a card that failed after retries usually means we're being throttled
        _note_error(state, f"{card_id}: {e}")
        return None


async def _load_details(provider, ids: list[str], game: str, state: SyncState, rate: float | None = None) -> int:
    loaded = 0
    limiter = _Limiter(rate) if rate else None
    size = max(THROTTLED_CHUNK, int(rate * 2)) if rate else FAST_CHUNK
    for i in range(0, len(ids), size):
        if state.cancel:
            break
        chunk = ids[i:i + size]
        rows = [r for r in await asyncio.gather(*(_fetch_card(provider, cid, state, limiter) for cid in chunk)) if r]
        if limiter:
            state.rate = limiter.rate     # the ETA follows the current (possibly slowed-down) speed
        if rows:
            await asyncio.to_thread(_store, game, rows, state)
            loaded += len(rows)
        state.done += len(chunk)
        state.cards_added = loaded
    return loaded


# ---------- modes ----------
async def _index(provider, game: str, state: SyncState) -> None:
    state.phase, state.unit = "Fetching set list", "sets"
    sets = await provider.list_sets()
    state.total = len(sets)
    existing = await asyncio.to_thread(_existing_ids, game)

    async def one(s):
        try:
            return s, await provider.get_set_cards(s.id), None
        except (ProviderError, KeyError) as e:
            return s, None, e

    tasks = [asyncio.ensure_future(one(s)) for s in sets]
    try:
        for fut in asyncio.as_completed(tasks):
            if state.cancel:
                break
            s, rows, err = await fut
            state.phase = s.name
            state.done += 1
            if err:
                _note_error(state, f"set {s.id}: {err}")
                continue
            new = [r for r in rows if r["source_id"] not in existing]
            if new:
                await asyncio.to_thread(_store, game, new, state)
                existing.update(r["source_id"] for r in new)
                state.cards_added += len(new)
    finally:
        for t in tasks:
            t.cancel()
    state.index_added = state.cards_added
    state.message = f"Index updated: {state.cards_added} new cards" + (f", {state.failed} problems" if state.failed else "")


async def _details(provider, game: str, everything: bool, state: SyncState, rate: float | None = None) -> None:
    state.phase, state.unit = "Finding cards to download", "cards"
    ids = await asyncio.to_thread(_ids_needing_details, game, everything)
    state.total, state.done, state.cards_added, state.rate = len(ids), 0, 0, rate
    if rate and hasattr(provider, "set_concurrency"):
        provider.set_concurrency(max(4, int(rate * 2)))   # enough parallelism to actually reach the target rate
    state.phase = "Downloading card details" + (" (background, throttled)" if rate else "")
    loaded = await _load_details(provider, ids, game, state, rate)
    state.message = (f"Stopped after {loaded} cards" if state.cancel else f"Downloaded details for {loaded} cards") \
        + (f", {state.failed} failed" if state.failed else "")


async def _run(game: str, mode: str, state: SyncState) -> None:
    provider = None
    try:
        with SessionLocal() as db:
            provider = build_provider(db, game)
            rate = provider_config(db, game)["background_rate"]
        if mode == "index":
            await _index(provider, game, state)
        elif mode == "auto":
            await _index(provider, game, state)           # phase 1: as fast as the source allows
            if not state.cancel:
                await _details(provider, game, False, state, rate)   # phase 2: slow and steady
                if not state.cancel and state.failed == 0:
                    with SessionLocal() as db:
                        settings_store.set_many(db, **{BACKGROUND_KEY.format(game=game): "0"})   # finished
        else:
            await _details(provider, game, mode == "refresh", state)
        with SessionLocal() as db:
            settings_store.set_many(db, **{f"catalog.{game}.last_sync": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")})
    except ProviderError as e:
        state.error = str(e)
    except Exception as e:  # noqa: BLE001
        state.error = f"Unexpected error: {type(e).__name__}: {e}"
    finally:
        if provider:
            await provider.aclose()
        state.running = False
        state.finished_at = datetime.now(timezone.utc)


async def fetch_details(game: str, source_ids: list[str]) -> int:
    """On-demand: make sure these cards have full details. Returns how many were downloaded.
    (Called when a card is added to a library, so the dashboard has types/rarity for everything you own.)"""
    with SessionLocal() as db:
        need = list(db.scalars(select(CatalogCard.source_id).where(
            CatalogCard.game == game, CatalogCard.source_id.in_(source_ids), CatalogCard.details_loaded.is_(False))))
        provider = build_provider(db, game)
    state = SyncState(game=game)
    if hasattr(provider, "max_attempts"):
        provider.max_attempts = 2          # interactive: fail fast; the background download retries properly later
    try:
        if not need:
            return 0
        rows = [r for r in await asyncio.gather(*(_fetch_card(provider, cid, state) for cid in need)) if r]
        if rows:
            await asyncio.to_thread(_store, game, rows, state)
        return len(rows)
    finally:
        await provider.aclose()


async def _run_reindex(game: str, state: SyncState) -> None:
    def progress(done, total):
        state.phase = f"Indexing {done}/{total}"
    try:
        state.phase = "Rebuilding search index"
        n = await asyncio.to_thread(search.reindex_all, game, progress)
        state.message = f"Search index rebuilt ({n} cards)"
    except Exception as e:  # noqa: BLE001
        state.error = f"Could not rebuild the index: {type(e).__name__}: {e}"
    finally:
        state.running = False
        state.finished_at = datetime.now(timezone.utc)
