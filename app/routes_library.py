import asyncio
import re
from datetime import date
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .catalog import provider_config, sync
from .db import get_db
from .games import GAMES, GameModule
from .models import CatalogCard, Entry, Library
from .web import Account, current_user, render, require_user, templates

router = APIRouter()
PAGE = 50
LANG_NAMES = {"en": "English", "fr": "French", "de": "German", "es": "Spanish", "it": "Italian",
              "pt": "Portuguese", "ja": "Japanese", "ko": "Korean", "zh": "Chinese"}
LIMITS = {"finish": 40, "language": 30, "location": 120, "notes": 2000}


# ---------- helpers ----------
def _card(db: Session, game: str, source_id: str) -> CatalogCard:
    card = db.scalar(select(CatalogCard).where(CatalogCard.game == game, CatalogCard.source_id == source_id))
    if not card:
        raise HTTPException(404, "Card not found")
    return card


def _lib_for_view(db: Session, request: Request, library_id: int):
    user = current_user(request, db)
    lib = db.get(Library, library_id)
    if not lib or (not user and not lib.guest_visible):
        raise HTTPException(404, "Library not found")
    return user, lib


def parse_entry(form, game: GameModule):
    """Validate the entry form. Returns (clean values for the DB, raw values for re-display, error list)."""
    errors: list[str] = []
    v = {k: (form.get(k) or "").strip() for k in ("finish", "condition", "language", "location", "acquired_on", "notes")}
    v["quantity"] = (form.get("quantity") or "1").strip()
    qty = 1
    try:
        qty = int(v["quantity"])
        if not 1 <= qty <= 9999:
            raise ValueError
    except ValueError:
        errors.append("Quantity must be a whole number from 1 to 9999.")
    if v["condition"] and v["condition"] not in game.conditions:
        errors.append("Pick a condition from the list.")
    for k, n in LIMITS.items():
        if len(v[k]) > n:
            errors.append(f"{k.capitalize()} is too long (max {n} characters).")
    acquired = None
    if v["acquired_on"]:
        try:
            acquired = date.fromisoformat(v["acquired_on"])
        except ValueError:
            errors.append("Date First Acquired must look like 2026-12-18.")
    extra: dict = {}
    for f in game.entry_fields:
        raw = (form.get(f.name) or "").strip()
        if f.kind == "checkbox":
            v[f.name] = bool(raw)
            val = True if raw else None
        elif f.kind == "select":
            v[f.name] = raw
            val = raw or None
            if raw and raw not in f.options:
                errors.append(f"Pick a valid {f.label.lower()}.")
                val = None
        else:
            v[f.name] = raw[:40]
            val = raw[:40] or None
        if val:
            extra[f.name] = val
    for f in game.entry_fields:                      # drop dependents (grade, company) unless their switch is on
        if f.depends_on and not extra.get(f.depends_on):
            extra.pop(f.name, None)
    clean = {"quantity": qty, "finish": v["finish"] or None, "condition": v["condition"] or None,
             "language": v["language"] or None, "location": v["location"] or None,
             "acquired_on": acquired, "notes": v["notes"] or None, "extra": extra or None}
    return clean, v, errors


def _find_stack(db: Session, library_id: int, card_id: int, c: dict) -> Entry | None:
    """Identical cards stack into one entry. Entries with extras (e.g. graded slabs) never merge."""
    q = select(Entry).where(Entry.library_id == library_id, Entry.catalog_card_id == card_id)
    for col in ("finish", "condition", "language", "location"):
        attr = getattr(Entry, col)
        q = q.where(attr.is_(None) if c[col] is None else attr == c[col])
    if c["extra"]:
        return None
    return next((e for e in db.scalars(q) if not e.extra), None)


def _form_ctx(request, db, game: GameModule, card: CatalogCard, mode: str, values: dict, errors=(), libraries=(),
              entry: Entry | None = None):
    finishes = game.finish_options(card.data)
    if values.get("finish") and values["finish"] not in finishes:
        finishes.insert(0, values["finish"])
    locations = [l for l in db.scalars(select(Entry.location).where(Entry.location.is_not(None)).distinct()) if l]
    from . import auth
    return {"game": game, "card": card, "mode": mode, "v": values, "errors": list(errors), "libraries": libraries,
            "entry": entry, "finishes": finishes, "locations": sorted(locations),
            "csrf_token": auth.csrf_token(request),
            "action": "/entries" if mode == "add" else f"/entries/{entry.id}"}


def _defaults(db, game: GameModule, card: CatalogCard) -> dict:
    finishes = game.finish_options(card.data)
    lang = LANG_NAMES.get(provider_config(db, game.key)["language"], "")
    return {"quantity": "1", "finish": finishes[0] if finishes else "", "condition": game.conditions[0],
            "language": lang, "location": "", "acquired_on": "", "notes": ""}


def _entry_values(e: Entry) -> dict:
    return {"quantity": str(e.quantity), "finish": e.finish or "", "condition": e.condition or "",
            "language": e.language or "", "location": e.location or "",
            "acquired_on": e.acquired_on.isoformat() if e.acquired_on else "", "notes": e.notes or "",
            **(e.extra or {})}


def _safe_next(value: str | None, fallback: str) -> str:
    return value if value and value.startswith("/library/") and not value.startswith("//") else fallback


# ---------- add a catalog card to a library ----------
@router.get("/catalog/{game}/add/{source_id:path}", response_class=HTMLResponse)
def add_form(request: Request, game: str, source_id: str, library: int | None = None, user: Account = Depends(require_user),
             db: Session = Depends(get_db)):
    if game not in GAMES:
        raise HTTPException(404)
    g, card = GAMES[game], _card(db, game, source_id)
    libs = list(db.scalars(select(Library).where(Library.game == game).order_by(Library.name)))
    values = _defaults(db, g, card)
    ctx = _form_ctx(request, db, g, card, "add", values, libraries=libs)
    ctx["selected_library"] = library or request.session.get(f"last_lib_{game}") or (libs[0].id if libs else None)
    return templates.TemplateResponse(request, "_entry_form.html", ctx)


@router.post("/entries", response_class=HTMLResponse)
async def add_entry(request: Request, user: Account = Depends(require_user), db: Session = Depends(get_db)):
    form = await request.form()
    try:
        lib = db.get(Library, int(form.get("library_id", "")))
    except ValueError:
        lib = None
    if not lib:
        raise HTTPException(400, "Choose a library")
    game = GAMES[lib.game]
    card = _card(db, lib.game, str(form.get("source_id", "")))
    clean, values, errors = parse_entry(form, game)
    if errors:
        ctx = _form_ctx(request, db, game, card, "add", values, errors,
                        list(db.scalars(select(Library).where(Library.game == lib.game).order_by(Library.name))))
        ctx["selected_library"] = lib.id
        return templates.TemplateResponse(request, "_entry_form.html", ctx)

    # Make sure the card has full details (types, rarity...) so dashboards work. Never blocks the add.
    if not card.details_loaded:
        try:
            await asyncio.wait_for(sync.fetch_details(lib.game, [card.source_id]), timeout=8)
        except Exception:  # noqa: BLE001 - source unreachable/slow: the background download fills it in later
            pass
        db.refresh(card)

    entry = _find_stack(db, lib.id, card.id, clean)
    if entry:
        entry.quantity = min(9999, entry.quantity + clean["quantity"])
        if clean["acquired_on"] and (not entry.acquired_on or clean["acquired_on"] < entry.acquired_on):
            entry.acquired_on = clean["acquired_on"]         # keep the earliest date for the stack
        if clean["notes"] and not entry.notes:
            entry.notes = clean["notes"]
    else:
        entry = Entry(library_id=lib.id, catalog_card_id=card.id, **clean)
        db.add(entry)
    db.commit()
    request.session[f"last_lib_{lib.game}"] = lib.id
    return templates.TemplateResponse(request, "_entry_added.html", {
        "card": card, "lib": lib, "added": clean["quantity"], "total": entry.quantity,
        "pending_details": not card.details_loaded})


# ---------- card popup ----------
def _facts(game: GameModule, card: CatalogCard) -> list[tuple[str, str]]:
    out = []
    for key, label in game.detail_fields:
        value = card.rarity if key == "rarity" else (card.data or {}).get(key)
        if value is None or value == "" or value == []:
            continue
        if isinstance(value, bool):
            value = "Legal" if value else "Not legal"
        elif key == "variants":
            value = ", ".join(game.variant_labels.get(v, v) for v in value)
        elif key in ("weaknesses", "resistances"):
            value = ", ".join(f"{w.get('type', '')} {w.get('value', '')}".strip() for w in value)
        elif isinstance(value, list):
            value = ", ".join(str(v) for v in value)
        out.append((label, str(value)))
    return out


@router.get("/cards/{game}/{source_id:path}", response_class=HTMLResponse)
async def card_detail(request: Request, game: str, source_id: str, library: int | None = None,
                      db: Session = Depends(get_db)):
    if game not in GAMES:
        raise HTTPException(404)
    user = current_user(request, db)
    card = _card(db, game, source_id)
    stmt = select(Entry, Library.name).join(Library, Library.id == Entry.library_id) \
        .where(Entry.catalog_card_id == card.id).order_by(Library.name, Entry.id)
    if library:
        stmt = stmt.where(Library.id == library)
    if not user:
        stmt = stmt.where(Library.guest_visible.is_(True))
    copies = db.execute(stmt).all()
    if not user and not copies:
        raise HTTPException(404, "Card not found")   # guests only see cards in visible libraries
    if user and not card.details_loaded:
        try:
            await asyncio.wait_for(sync.fetch_details(game, [card.source_id]), timeout=8)
        except Exception:  # noqa: BLE001 - show what we have if the source is unreachable
            pass
        db.refresh(card)
    return templates.TemplateResponse(request, "_card_detail.html", {
        "game": GAMES[game], "card": card, "facts": _facts(GAMES[game], card), "copies": copies,
        "user": user, "library_id": library})


# ---------- a library's cards ----------
@router.get("/library/{library_id}/cards", response_class=HTMLResponse)
def library_cards(library_id: int, request: Request, q: str = "", page: int = 1, db: Session = Depends(get_db)):
    user, lib = _lib_for_view(db, request, library_id)
    stmt = select(Entry, CatalogCard).join(CatalogCard, Entry.catalog_card_id == CatalogCard.id) \
        .where(Entry.library_id == lib.id)
    q = q.strip()
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(CatalogCard.name.ilike(like), CatalogCard.set_name.ilike(like),
                              Entry.location.ilike(like), Entry.notes.ilike(like), CatalogCard.number == q))
    found = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    page = max(1, page)
    rows = db.execute(stmt.order_by(CatalogCard.name, CatalogCard.set_id, CatalogCard.id, Entry.id)
                      .limit(PAGE).offset((page - 1) * PAGE)).all()
    total = db.scalar(select(func.coalesce(func.sum(Entry.quantity), 0)).where(Entry.library_id == lib.id)) or 0
    here = f"/library/{lib.id}/cards?" + urlencode({k: v for k, v in {"q": q, "page": page}.items() if v})
    return render(request, "library_cards.html", db, user, lib=lib, game=GAMES[lib.game], rows=rows, q=q,
                  page=page, found=found, total=total, has_next=page * PAGE < found, next_url=here,
                  current_library=lib, tab="cards")


# ---------- sets ----------
def _natural(number: str | None) -> list:
    return [(0, int(p), "") if p.isdigit() else (1, 0, p.lower()) for p in re.split(r"(\d+)", number or "") if p]


def _set_rows(db: Session, game: str, library_id: int, set_id: str | None = None) -> list[dict]:
    """One row per set in the catalog, with how many different cards of it this library has (any finish)."""
    def meta(key):
        return func.max(CatalogCard.data[key].as_string())

    stmt = select(CatalogCard.set_id, func.max(CatalogCard.set_name), meta("series"), meta("set_release_date"),
                  meta("set_logo"), func.count(CatalogCard.id)) \
        .where(CatalogCard.game == game, CatalogCard.set_id.is_not(None)).group_by(CatalogCard.set_id)
    owned_stmt = select(CatalogCard.set_id, func.count(func.distinct(CatalogCard.id))) \
        .join(Entry, Entry.catalog_card_id == CatalogCard.id) \
        .where(Entry.library_id == library_id).group_by(CatalogCard.set_id)
    if set_id:
        stmt = stmt.where(CatalogCard.set_id == set_id)
    owned = dict(db.execute(owned_stmt).all())
    return [{"id": sid, "name": name or sid, "series": series or "Other", "released": released, "logo": logo,
             "total": total, "owned": owned.get(sid, 0)}
            for sid, name, series, released, logo, total in db.execute(stmt).all()]


def _copies(db: Session, library_id: int) -> int:
    return db.scalar(select(func.coalesce(func.sum(Entry.quantity), 0)).where(Entry.library_id == library_id)) or 0


@router.get("/library/{library_id}/sets", response_class=HTMLResponse)
def library_sets(library_id: int, request: Request, user: Account = Depends(require_user),
                 db: Session = Depends(get_db)):
    _, lib = _lib_for_view(db, request, library_id)
    sets = sorted(_set_rows(db, lib.game, lib.id), key=lambda s: (s["released"] or "", s["name"]), reverse=True)
    series: dict[str, list[dict]] = {}
    for s in sets:   # newest first, so a series is placed by its latest set
        series.setdefault(s["series"], []).append(s)
    return render(request, "library_sets.html", db, user, lib=lib, game=GAMES[lib.game], series=series,
                  total=_copies(db, lib.id), current_library=lib, tab="sets")


@router.get("/library/{library_id}/sets/{set_id}", response_class=HTMLResponse)
def library_set(library_id: int, set_id: str, request: Request, show: str = "all",
                user: Account = Depends(require_user), db: Session = Depends(get_db)):
    _, lib = _lib_for_view(db, request, library_id)
    rows = _set_rows(db, lib.game, lib.id, set_id)
    if not rows:
        raise HTTPException(404, "Set not found")
    qty = dict(db.execute(select(Entry.catalog_card_id, func.sum(Entry.quantity))
                          .where(Entry.library_id == lib.id).group_by(Entry.catalog_card_id)).all())
    cards = sorted(db.scalars(select(CatalogCard).where(CatalogCard.game == lib.game, CatalogCard.set_id == set_id)),
                   key=lambda c: _natural(c.number))
    if show == "owned":
        cards = [c for c in cards if c.id in qty]
    elif show == "missing":
        cards = [c for c in cards if c.id not in qty]
    else:
        show = "all"
    return render(request, "library_set.html", db, user, lib=lib, game=GAMES[lib.game], set=rows[0], cards=cards,
                  qty=qty, show=show, total=_copies(db, lib.id), current_library=lib, tab="sets")


# ---------- edit / delete ----------
def _entry(db: Session, entry_id: int) -> Entry:
    e = db.get(Entry, entry_id)
    if not e:
        raise HTTPException(404)
    return e


@router.get("/entries/{entry_id}/edit", response_class=HTMLResponse)
def edit_form(request: Request, entry_id: int, user: Account = Depends(require_user), db: Session = Depends(get_db)):
    e = _entry(db, entry_id)
    g = GAMES[e.library.game]
    return templates.TemplateResponse(request, "_entry_form.html",
                                      _form_ctx(request, db, g, e.card, "edit", _entry_values(e), entry=e))


@router.post("/entries/{entry_id}", response_class=HTMLResponse)
async def update_entry(request: Request, entry_id: int, user: Account = Depends(require_user),
                       db: Session = Depends(get_db)):
    e = _entry(db, entry_id)
    g = GAMES[e.library.game]
    form = await request.form()
    clean, values, errors = parse_entry(form, g)
    if errors:
        return templates.TemplateResponse(request, "_entry_form.html",
                                          _form_ctx(request, db, g, e.card, "edit", values, errors, entry=e))
    for k, v in clean.items():
        setattr(e, k, v)
    db.commit()
    return Response(status_code=200, headers={"HX-Refresh": "true"})   # reload the list behind the dialog


@router.post("/entries/{entry_id}/qty")
async def change_quantity(request: Request, entry_id: int, user: Account = Depends(require_user),
                          db: Session = Depends(get_db)):
    e = _entry(db, entry_id)
    form = await request.form()
    try:
        delta = max(-1, min(1, int(form.get("delta", "0"))))
    except ValueError:
        delta = 0
    e.quantity = max(1, min(9999, e.quantity + delta))
    db.commit()
    return RedirectResponse(_safe_next(form.get("next"), f"/library/{e.library_id}/cards"), status_code=303)


@router.post("/entries/{entry_id}/delete")
async def delete_entry(request: Request, entry_id: int, user: Account = Depends(require_user),
                       db: Session = Depends(get_db)):
    e = _entry(db, entry_id)
    form = await request.form()
    back = _safe_next(form.get("next"), f"/library/{e.library_id}/cards")
    db.delete(e)
    db.commit()
    return RedirectResponse(back, status_code=303)
