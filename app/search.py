"""Typesense integration. Typesense is a disposable index: the SQLite catalog is the source of truth,
and the index is rebuilt from it whenever it is missing or out of date (e.g. after a restore)."""
import hashlib
import json
import time
from functools import lru_cache

import typesense
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from . import settings_store
from .config import TYPESENSE
from .db import SessionLocal
from .games import GAMES
from .models import CatalogCard, Entry

PER_PAGE = 48
_COLUMNS = {"name", "set_id", "set_name", "number", "rarity"}
_facet_cache: dict[str, tuple[float, dict]] = {}


@lru_cache(maxsize=None)   # reuse connections: a new client per keystroke adds latency
def client(timeout: int = 5):
    return typesense.Client({
        "nodes": [{"host": TYPESENSE["host"], "port": str(TYPESENSE["port"]), "protocol": TYPESENSE["protocol"]}],
        "api_key": TYPESENSE["api_key"],
        "connection_timeout_seconds": timeout,
        "num_retries": 1,
        "retry_interval_seconds": 0.1,
    })


def collection_name(game: str) -> str:
    return f"cards_{game}"


def schema_for(game: str) -> dict:
    return {
        "name": collection_name(game),
        "fields": [{"name": f.name, "type": f.type, "facet": f.facet, "optional": f.optional}
                   for f in GAMES[game].search_fields]
                  # which libraries own the card; [0] = none, so "not owned" is a plain match
                  + [{"name": "library_ids", "type": "int32[]"}],
    }


def schema_fingerprint(game: str) -> str:
    return hashlib.sha256(json.dumps(schema_for(game), sort_keys=True).encode()).hexdigest()[:16]


def _owners(card_ids: list[int]) -> dict[int, list[int]]:
    out: dict[int, set] = {}
    with SessionLocal() as db:
        for card_id, lib_id in db.execute(select(Entry.catalog_card_id, Entry.library_id)
                                          .where(Entry.catalog_card_id.in_(card_ids))):
            out.setdefault(card_id, set()).add(lib_id)
    return {k: sorted(v) for k, v in out.items()}


def docs_for(game: str, cards) -> list[dict]:
    owners = _owners([c.id for c in cards])
    return [{**doc_for(game, c), "library_ids": owners.get(c.id, [0])} for c in cards]


def doc_for(game: str, card: CatalogCard) -> dict:
    doc = {"id": card.source_id}
    for f in GAMES[game].search_fields:
        v = getattr(card, f.name, None) if f.name in _COLUMNS else None
        if v is None:
            v = (card.data or {}).get(f.name)
        if v is None or v == "" or v == []:
            continue
        if f.type == "int32":
            try:
                v = int(v)
            except (TypeError, ValueError):
                continue
        elif f.type == "string[]":
            v = [str(x) for x in v]
        else:
            v = str(v)
        doc[f.name] = v
    return doc


def ensure_collection(game: str) -> bool:
    """Creates the collection if missing. Returns True if it was created."""
    c = client()
    try:
        c.collections[collection_name(game)].retrieve()
        return False
    except typesense.exceptions.ObjectNotFound:
        c.collections.create(schema_for(game))
        return True


def _import(game: str, docs: list[dict]) -> None:
    for i in range(0, len(docs), 500):
        res = client(30).collections[collection_name(game)].documents.import_(docs[i:i + 500], {"action": "upsert"})
        if isinstance(res, str):
            res = [json.loads(line) for line in res.splitlines() if line]
        bad = [r for r in res if not r.get("success")]
        if bad:
            raise RuntimeError(f"Typesense rejected {len(bad)} documents: {bad[0].get('error')}")


def index_cards(game: str, cards) -> None:
    ensure_collection(game)
    _import(game, docs_for(game, list(cards)))
    _facet_cache.pop(game, None)


def reindex_all(game: str, progress=None) -> int:
    """Drop and rebuild the collection from the database."""
    c = client()
    try:
        c.collections[collection_name(game)].delete()
    except typesense.exceptions.ObjectNotFound:
        pass
    c.collections.create(schema_for(game))
    with SessionLocal() as db:
        total = db.scalar(select(func.count(CatalogCard.id)).where(CatalogCard.game == game)) or 0
        done, last_id = 0, 0
        while True:
            batch = db.scalars(
                select(CatalogCard).where(CatalogCard.game == game, CatalogCard.id > last_id)
                .order_by(CatalogCard.id).limit(1000)
            ).all()
            if not batch:
                break
            _import(game, docs_for(game, batch))
            last_id = batch[-1].id
            done += len(batch)
            if progress:
                progress(done, total)
        settings_store.set_many(db, **{f"search.{game}.schema": schema_fingerprint(game)})
    _facet_cache.pop(game, None)
    return done


def num_documents(game: str) -> int | None:
    try:
        return client().collections[collection_name(game)].retrieve()["num_documents"]
    except typesense.exceptions.ObjectNotFound:
        return None


def reindex_if_needed(game: str) -> None:
    """Startup/restore safety net: rebuild when the index is missing, out of date, or built from an old schema."""
    with SessionLocal() as db:
        count = db.scalar(select(func.count(CatalogCard.id)).where(CatalogCard.game == game)) or 0
        stored_schema = settings_store.get(db, f"search.{game}.schema")
    if count and (num_documents(game) != count or stored_schema != schema_fingerprint(game)):
        print(f"[spark] rebuilding {game} search index ({count} cards)")
        reindex_all(game)


def health() -> tuple[bool, str]:
    try:
        client(2).collections.retrieve()
        return True, "Connected"
    except typesense.exceptions.RequestUnauthorized:
        return False, ("Typesense rejected the API key. TYPESENSE_API_KEY must be identical for the spark and "
                       "typesense services (avoid $ characters; try `openssl rand -hex 32`)")
    except Exception as e:  # noqa: BLE001 - surfaced to the settings page
        return False, f"{type(e).__name__}: {e}"[:200]


# ---------- keeping ownership current ----------
# Every ORM change to entries (add, edit, quantity, delete, library delete) passes through here.
@event.listens_for(Session, "after_flush")
def _note_changes(session, _ctx):
    ids = {e.catalog_card_id for e in [*session.new, *session.dirty, *session.deleted] if isinstance(e, Entry)}
    if ids:
        session.info.setdefault("owned_changed", set()).update(ids)


@event.listens_for(Session, "after_rollback")
def _forget_changes(session):
    session.info.pop("owned_changed", None)


@event.listens_for(Session, "after_commit")
def _sync_ownership(session):
    ids = session.info.pop("owned_changed", None)
    if not ids:
        return
    with SessionLocal() as db:
        cards = db.scalars(select(CatalogCard).where(CatalogCard.id.in_(ids))).all()
        for game in {c.game for c in cards}:
            try:
                index_cards(game, [c for c in cards if c.game == game])
            except Exception as e:  # noqa: BLE001 - never fail a save because search is down
                print(f"[spark] search ownership update failed, will rebuild on restart: {e}")
                settings_store.set_many(db, **{f"search.{game}.schema": ""})


# ---------- querying ----------
def _bt(value: str) -> str:
    return "`" + value.replace("`", "") + "`"


def _filter_by(game: str, filters: dict[str, str]) -> str:
    allowed = {f.name for f in GAMES[game].search_fields if f.facet}
    return " && ".join(f"{k}:=[{_bt(v)}]" for k, v in filters.items() if v and k in allowed)


def search_catalog(db, game: str, q: str, filters: dict[str, str], page: int = 1,
                   section: str | None = None, libs: list[int] = ()) -> dict:
    """section: None = whole catalog, "mine" = owned by `libs`, "other" = everything else."""
    g = GAMES[game]
    q = (q or "").strip()
    try:
        params = {"q": q or "*", "query_by": g.query_by, "per_page": PER_PAGE, "page": max(page, 1)}
        if g.query_by_weights:
            params["query_by_weights"] = g.query_by_weights
        owned = {"mine": f"library_ids:=[{','.join(map(str, libs)) or -1}]", "other": f"library_ids:!=[{','.join(map(str, libs)) or -1}]"}.get(section)
        fb = " && ".join(x for x in (_filter_by(game, filters), owned) if x)
        if fb:
            params["filter_by"] = fb
        res = client(2).collections[collection_name(game)].documents.search(params)  # fail over fast
        hits = [h["document"] for h in res.get("hits", [])]
        found = res.get("found", 0)
        mode = "typesense"
    except Exception as e:  # noqa: BLE001 - fall back to plain SQL so the page still works
        print(f"[spark] search index unavailable, using database search: {type(e).__name__}: {e}")
        hits, found = _db_search(db, game, q, filters, page, section, libs)
        mode = "database"
    return {"hits": hits, "found": found, "page": page, "mode": mode,
            "has_more": page * PER_PAGE < found}


def _db_search(db, game, q, filters, page, section=None, libs=()):
    stmt = select(CatalogCard).where(CatalogCard.game == game)
    if section == "mine":
        stmt = stmt.where(CatalogCard.id.in_(select(Entry.catalog_card_id).where(Entry.library_id.in_(libs))))
    elif section == "other":
        stmt = stmt.where(CatalogCard.id.not_in(select(Entry.catalog_card_id).where(Entry.library_id.in_(libs))))
    for word in q.split():   # every word must match somewhere
        like = f"%{word}%"
        stmt = stmt.where(CatalogCard.name.ilike(like) | CatalogCard.set_name.ilike(like) | (CatalogCard.number == word))
    if filters.get("rarity"):
        stmt = stmt.where(CatalogCard.rarity == filters["rarity"])
    if filters.get("set_name"):
        stmt = stmt.where(CatalogCard.set_name == filters["set_name"])
    found = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.scalars(stmt.order_by(CatalogCard.name).limit(PER_PAGE).offset((max(page, 1) - 1) * PER_PAGE)).all()
    hits = [{"id": c.source_id, "name": c.name, "set_name": c.set_name, "number": c.number, "rarity": c.rarity,
             "types": c.data.get("types", []), "hp": c.data.get("hp")} for c in rows]
    return hits, found


def facet_values(db, game: str) -> dict[str, list[str]]:
    """Values for the filter dropdowns (whole catalog), cached briefly."""
    cached = _facet_cache.get(game)
    if cached and time.time() - cached[0] < 60:
        return cached[1]
    fields = [f.name for f in GAMES[game].search_fields if f.facet and f.name in ("series", "supertype", "types", "rarity", "set_name")]
    out: dict[str, list[str]] = {}
    try:
        res = client().collections[collection_name(game)].documents.search({
            "q": "*", "query_by": GAMES[game].query_by.split(",")[0], "per_page": 1,
            "facet_by": ",".join(fields), "max_facet_values": 300})
        for fc in res.get("facet_counts", []):
            out[fc["field_name"]] = sorted(c["value"] for c in fc["counts"])
    except Exception:  # noqa: BLE001
        out = {
            "rarity": sorted(r for r in db.scalars(select(CatalogCard.rarity).where(CatalogCard.game == game).distinct()) if r),
            "set_name": sorted(r for r in db.scalars(select(CatalogCard.set_name).where(CatalogCard.game == game).distinct()) if r),
        }
    _facet_cache[game] = (time.time(), out)
    return out
