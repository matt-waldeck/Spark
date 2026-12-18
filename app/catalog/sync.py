"""Background catalog sync: crawl set by set, store new cards, index them. Safe to stop and re-run."""
import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import select

from .. import search, settings_store
from ..db import SessionLocal
from ..models import CatalogCard
from . import ProviderError, build_provider


@dataclass
class SyncState:
    game: str
    mode: str = "sync"          # sync | refresh | reindex
    running: bool = False
    phase: str = ""
    message: str = ""
    sets_total: int = 0
    sets_done: int = 0
    cards_added: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)
    warning: str = ""
    error: str = ""
    started_at: datetime | None = None
    finished_at: datetime | None = None

    @property
    def percent(self) -> int:
        return int(100 * self.sets_done / self.sets_total) if self.sets_total else 0


_states: dict[str, SyncState] = {}
_tasks: set[asyncio.Task] = set()


def get_state(game: str) -> SyncState:
    return _states.setdefault(game, SyncState(game=game))


def _begin(game: str, mode: str) -> SyncState | None:
    old = get_state(game)
    if old.running:
        return None
    state = SyncState(game=game, mode=mode, running=True, started_at=datetime.now(timezone.utc))
    _states[game] = state
    return state


def _spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def start_sync(game: str, full: bool = False) -> bool:
    state = _begin(game, "refresh" if full else "sync")
    if not state:
        return False
    _spawn(_run(game, full, state))
    return True


def start_reindex(game: str) -> bool:
    state = _begin(game, "reindex")
    if not state:
        return False
    _spawn(_run_reindex(game, state))
    return True


def _existing_ids(game: str) -> set[str]:
    with SessionLocal() as db:
        return set(db.scalars(select(CatalogCard.source_id).where(CatalogCard.game == game)).all())


def _store(game: str, rows: list[dict], state: SyncState) -> None:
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
                    c = CatalogCard(game=game, source_id=r["source_id"])
                    db.add(c)
                for k in ("name", "set_id", "set_name", "number", "rarity", "data"):
                    setattr(c, k, r[k])
                cards.append(c)
        db.commit()
    try:
        search.index_cards(game, cards)
    except Exception as e:  # noqa: BLE001 - the catalog is safe in the DB; the index can be rebuilt
        state.warning = f"Search index unavailable ({type(e).__name__}); use “Rebuild search index” once it's back."


async def _fetch(provider, card_id: str, state: SyncState):
    try:
        return await provider.get_card(card_id)
    except (ProviderError, KeyError) as e:
        state.failed += 1
        if len(state.errors) < 20:
            state.errors.append(f"{card_id}: {e}")
        return None


async def _run(game: str, full: bool, state: SyncState) -> None:
    provider = None
    try:
        with SessionLocal() as db:
            provider = build_provider(db, game)
        state.phase = "Fetching set list"
        sets = await provider.list_sets()
        state.sets_total = len(sets)
        existing = set() if full else await asyncio.to_thread(_existing_ids, game)
        for s in sets:
            state.phase = s.name
            try:
                ids = await provider.list_set_card_ids(s.id)
            except ProviderError as e:
                state.failed += 1
                state.errors.append(f"set {s.id}: {e}")
                state.sets_done += 1
                continue
            todo = [i for i in ids if i not in existing]
            if todo:
                results = await asyncio.gather(*(_fetch(provider, i, state) for i in todo))
                rows = [r for r in results if r]
                if rows:
                    await asyncio.to_thread(_store, game, rows, state)
                    state.cards_added += len(rows)
            state.sets_done += 1
        with SessionLocal() as db:
            settings_store.set_many(db, **{f"catalog.{game}.last_sync": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")})
        state.message = f"Done: {state.cards_added} cards added" + (f", {state.failed} failed" if state.failed else "")
    except ProviderError as e:
        state.error = str(e)
    except Exception as e:  # noqa: BLE001
        state.error = f"Unexpected error: {type(e).__name__}: {e}"
    finally:
        if provider:
            await provider.aclose()
        state.running = False
        state.finished_at = datetime.now(timezone.utc)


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
