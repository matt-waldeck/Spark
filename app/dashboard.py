"""Dashboard widgets: aggregation over owned cards, plus saving the drag-and-drop layout."""
import json
from collections import Counter

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import settings_store
from .db import get_db
from .models import CatalogCard, Entry, Library
from .web import Account, require_user

router = APIRouter()
GLOBAL_KEY = "dashboard.global"


def _w(id, type, title, x, y, w, h):
    return {"id": id, "type": type, "title": title, "x": x, "y": y, "w": w, "h": h}


GLOBAL_WIDGETS = (
    _w("total_cards", "stat", "Total cards", 0, 0, 4, 2),
    _w("unique_cards", "stat", "Unique cards", 4, 0, 4, 2),
    _w("libraries", "stat", "Libraries", 8, 0, 4, 2),
    _w("per_game", "chart", "Cards per game", 0, 2, 6, 3),
    _w("per_library", "chart", "Libraries", 6, 2, 6, 3),
    _w("by_type", "chart", "Cards by type", 0, 5, 6, 5),
    _w("by_rarity", "chart", "Cards by rarity", 6, 5, 6, 5),
    _w("recent", "recent", "Recently added", 0, 10, 12, 4),
)


def place(defaults, saved) -> list[dict]:
    """Default widgets, moved to their saved positions. Unknown ids are ignored."""
    pos = {p["id"]: p for p in saved or [] if isinstance(p, dict) and "id" in p}
    return [{**d, **{k: pos[d["id"]][k] for k in "xywh" if k in pos.get(d["id"], {})}} for d in defaults]


def global_layout(db):
    return place(GLOBAL_WIDGETS, json.loads(settings_store.get(db, GLOBAL_KEY) or "[]"))


def build(db: Session, ids: list[int], widgets: list[dict], extra: dict | None = None):
    """Attach data to each widget. Returns (widgets, number of cards still lacking details)."""
    rows = db.execute(
        select(CatalogCard.rarity, CatalogCard.data, CatalogCard.details_loaded, Entry.quantity, Entry.catalog_card_id)
        .join(CatalogCard).where(Entry.library_id.in_(ids))).all()
    types, rarity, pending = Counter(), Counter(), 0
    for r, data, loaded, qty, _ in rows:
        if not loaded:
            pending += qty
            continue
        for t in (data or {}).get("types") or [(data or {}).get("supertype") or "Other"]:
            types[t] += qty
        rarity[r or "Unknown"] += qty
    recent = db.scalars(select(Entry).where(Entry.library_id.in_(ids)).order_by(Entry.id.desc()).limit(8)).all()
    values = {"total_cards": sum(r[3] for r in rows), "unique_cards": len({r[4] for r in rows}),
              "by_type": types.most_common(), "by_rarity": rarity.most_common(), "recent": recent, **(extra or {})}
    return [{**w, "data": values.get(w["id"])} for w in widgets], pending


def _positions(layout: str) -> list[dict]:
    try:
        out = []
        for p in json.loads(layout)[:50]:
            x, y, w, h = (int(p[k]) for k in "xywh")
            if not (0 <= x < 12 and 0 <= y < 500 and 1 <= w <= 12 - x and 1 <= h <= 50):
                raise ValueError
            out.append({"id": str(p["id"])[:40], "x": x, "y": y, "w": w, "h": h})
        return out
    except (ValueError, TypeError, KeyError):
        raise HTTPException(400, "Invalid layout")


@router.post("/dashboard/layout")
def save_global(layout: str = Form(...), user: Account = Depends(require_user), db: Session = Depends(get_db)):
    settings_store.set_many(db, **{GLOBAL_KEY: json.dumps(_positions(layout))})
    return Response(status_code=204)


@router.post("/library/{library_id}/layout")
def save_library(library_id: int, layout: str = Form(...), user: Account = Depends(require_user),
                 db: Session = Depends(get_db)):
    lib = db.get(Library, library_id)
    if not lib:
        raise HTTPException(404, "Library not found")
    lib.dashboard_layout = _positions(layout)
    db.commit()
    return Response(status_code=204)
