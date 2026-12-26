from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import auth, backup, images, search, settings_store
from .catalog import PROVIDERS, ProviderError, build_provider, provider_config, sync
from .catalog.tcgdex import is_valid_url, normalize_base_url
from .db import get_db
from .games import GAMES
from .models import CatalogCard, Entry, Library
from .web import Account, render, require_user, templates

router = APIRouter()


def _game(key: str):
    if key not in GAMES:
        raise HTTPException(404, "Unknown game")
    return GAMES[key]


def _library(db: Session, library_id: int | None) -> Library | None:
    if library_id is None:
        return None
    lib = db.get(Library, library_id)
    if not lib:
        raise HTTPException(404, "Library not found")
    return lib


# ---------- search ----------
def _lib_ids(db: Session, game: str, lib: Library | None) -> list[int]:
    """Inside a library: only that one. On the All libraries page: every library of the game."""
    return [lib.id] if lib else list(db.scalars(select(Library.id).where(Library.game == game)))


def _owned(db: Session, game: str, libs: list[int], lib: Library | None, hits: list[dict]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for sid, name, qty in db.execute(
            select(CatalogCard.source_id, Library.name, func.sum(Entry.quantity))
            .join(Entry, Entry.catalog_card_id == CatalogCard.id).join(Library, Library.id == Entry.library_id)
            .where(CatalogCard.game == game, Library.id.in_(libs), CatalogCard.source_id.in_([h["id"] for h in hits]))
            .group_by(CatalogCard.source_id, Library.id)):
        out.setdefault(sid, []).append(f"×{qty} in this library" if lib else f"{name} ×{qty}")
    return out


@router.get("/search/preview", response_class=HTMLResponse)
def search_preview(request: Request, q: str = "", library: int | None = None,
                   user: Account = Depends(require_user), db: Session = Depends(get_db)):
    q = q.strip()
    if not q:
        return HTMLResponse("")
    lib = _library(db, library)
    game = lib.game if lib else "pokemon"   # the only game so far
    libs = _lib_ids(db, game, lib)
    mine = search.search_catalog(db, game, q, {}, 1, "mine", libs)["hits"][:4] if libs else []
    other = search.search_catalog(db, game, q, {}, 1, "other", libs)["hits"][:6 - len(mine)]
    return templates.TemplateResponse(request, "_preview.html", {
        "hits": mine + other, "owned": _owned(db, game, libs, lib, mine), "q": q,
        "game_key": game, "library_id": lib.id if lib else None})
@router.get("/catalog", response_class=HTMLResponse)
def catalog_page(request: Request, game: str = "pokemon", library: int | None = None, q: str = "", user: Account = Depends(require_user),
                 db: Session = Depends(get_db)):
    lib = _library(db, library)
    game = lib.game if lib else game
    g = _game(game)
    count = db.scalar(select(func.count(CatalogCard.id)).where(CatalogCard.game == game)) or 0
    detailed = db.scalar(select(func.count(CatalogCard.id)).where(
        CatalogCard.game == game, CatalogCard.details_loaded.is_(True))) or 0
    return render(request, "catalog.html", db, user, game=g, facets=search.facet_values(db, game),
                  lib=lib, current_library=lib, q=q, in_search=True, catalog_count=count, details_count=detailed, sync_state=sync.get_state(game))


@router.get("/catalog/results", response_class=HTMLResponse)
def catalog_results(request: Request, game: str = "pokemon", q: str = "", page: int = 1,
                    series: str = "", supertype: str = "", types: str = "", rarity: str = "", set_name: str = "",
                    scope: str = "all", section: str = "", library: int | None = None,
                    user: Account = Depends(require_user), db: Session = Depends(get_db)):
    lib = _library(db, library)
    game = lib.game if lib else game
    _game(game)
    filters = {"series": series, "supertype": supertype, "types": types, "rarity": rarity, "set_name": set_name}
    libs = _lib_ids(db, game, lib)
    owns_any = db.scalar(select(Entry.id).where(Entry.library_id.in_(libs)).limit(1))
    if scope not in ("all", "mine", "catalog") or (scope == "all" and not owns_any):
        scope = "catalog"
    # "all" streams this library's cards first, then the rest of the game's catalog.
    section = "" if scope == "catalog" else "mine" if scope == "mine" else (section if section == "other" else "mine")
    res = search.search_catalog(db, game, q, filters, page, section or None, libs)
    owned = _owned(db, game, libs, lib, res["hits"])
    params = {"game": game, "q": q, "scope": scope, **({"library": lib.id} if lib else {}), **{k: v for k, v in filters.items() if v}}
    next_url = None
    if res["has_more"]:
        next_url = "/catalog/results?" + urlencode({**params, "section": section, "page": page + 1})
    elif scope == "all" and section == "mine":
        next_url = "/catalog/results?" + urlencode({**params, "section": "other", "page": 1})
    first = page == 1 and section != "other"
    heading = {"mine": "In this library" if lib else "In your libraries", "other": "More from the catalog"}.get(section, "Catalog")
    return templates.TemplateResponse(
        request, "_catalog_results.html" if first else "_catalog_page.html",
        {"res": res, "game_key": game, "library_id": lib.id if lib else None, "next_url": next_url, "page": page, "owned": owned,
         "heading": heading if page == 1 else None})


# ---------- images (public: catalog art only; only known catalog cards are fetched) ----------
@router.get("/setimg/{game}/{set_id}")
async def set_logo(game: str, set_id: str, db: Session = Depends(get_db)):
    if game not in GAMES:
        raise HTTPException(404)
    logo = db.scalar(select(func.max(CatalogCard.data["set_logo"].as_string()))
                     .where(CatalogCard.game == game, CatalogCard.set_id == set_id))
    url = PROVIDERS[GAMES[game].catalog_provider].logo_url(logo)
    if not url:
        raise HTTPException(404, "No logo available")
    path = images.cached_path(game, set_id, "set", "logo", url)
    if not path.exists():
        await images.fetch(url, path)
    return FileResponse(path, media_type=images.media_type(path),
                        headers={"Cache-Control": "public, max-age=604800"})


@router.get("/img/{game}/{size}/{source_id:path}")
async def card_image(game: str, size: str, source_id: str, db: Session = Depends(get_db)):
    if game not in GAMES or size not in ("low", "high"):
        raise HTTPException(404)
    card = db.scalar(select(CatalogCard).where(CatalogCard.game == game, CatalogCard.source_id == source_id))
    if not card:
        raise HTTPException(404)
    url = PROVIDERS[GAMES[game].catalog_provider].image_url(card.data, size)
    if not url:
        raise HTTPException(404, "No image available")
    path = images.cached_path(game, card.set_id, source_id, size, url)
    if not path.exists():
        await images.fetch(url, path)
    return FileResponse(path, media_type=images.media_type(path),
                        headers={"Cache-Control": "public, max-age=31536000, immutable"})


# ---------- settings: catalog sources ----------
def settings_context(db: Session) -> dict:
    ok, msg = search.health()
    items = []
    for key, game in GAMES.items():
        items.append({
            "game": game,
            "count": db.scalar(select(func.count(CatalogCard.id)).where(CatalogCard.game == key)) or 0,
            "detailed": db.scalar(select(func.count(CatalogCard.id)).where(
                CatalogCard.game == key, CatalogCard.details_loaded.is_(True))) or 0,
            "cfg": provider_config(db, key),
            "provider": PROVIDERS[game.catalog_provider].label,
            "last_sync": settings_store.get(db, f"catalog.{key}.last_sync"),
            "state": sync.get_state(key),
        })
    files, size = images.cache_stats()
    return {"catalogs": items, "search_ok": ok, "search_msg": msg, "cache_files": files, "cache_bytes": size,
            "backups": backup.list_backups()}


@router.get("/settings/catalog/{game}/progress", response_class=HTMLResponse)
def sync_progress(request: Request, game: str, user: Account = Depends(require_user)):
    _game(game)
    return templates.TemplateResponse(request, "_sync_progress.html", {
        "state": sync.get_state(game), "game_key": game, "csrf_token": auth.csrf_token(request)})


@router.post("/settings/catalog/{game}/config")
def save_config(request: Request, game: str, base_url: str = Form(""), language: str = Form(""),
                concurrency: str = Form(""), background_rate: str = Form(""),
                user: Account = Depends(require_user), db: Session = Depends(get_db)):
    _game(game)
    base_url, language, concurrency = base_url.strip(), language.strip(), concurrency.strip()
    background_rate = background_rate.strip()
    try:
        rate_ok = not background_rate or 0.1 <= float(background_rate) <= 100
    except ValueError:
        rate_ok = False
    if base_url and not is_valid_url(normalize_base_url(base_url)):
        request.session["flash"] = "The catalog source URL must start with http:// or https://"
    elif concurrency and not (concurrency.isdigit() and 1 <= int(concurrency) <= 64):
        request.session["flash"] = "Concurrency must be a number from 1 to 64."
    elif not rate_ok:
        request.session["flash"] = "Background speed must be a number from 0.1 to 100 requests per second."
    else:
        settings_store.set_many(
            db, **{f"catalog.{game}.base_url": normalize_base_url(base_url) if base_url else "",
                   f"catalog.{game}.language": language, f"catalog.{game}.concurrency": concurrency,
                   f"catalog.{game}.background_rate": background_rate})
        request.session["flash"] = "Catalog source saved."
    return RedirectResponse("/settings", status_code=303)


@router.post("/settings/catalog/{game}/test")
async def test_connection(request: Request, game: str, user: Account = Depends(require_user),
                          db: Session = Depends(get_db)):
    _game(game)
    provider = build_provider(db, game)
    try:
        request.session["flash"] = await provider.ping()
    except ProviderError as e:
        request.session["flash"] = f"Connection failed: {e}"
    finally:
        await provider.aclose()
    return RedirectResponse("/settings", status_code=303)


@router.post("/settings/catalog/{game}/sync")
async def start_sync(request: Request, game: str, mode: str = Form("index"), user: Account = Depends(require_user)):
    _game(game)
    if mode not in sync.MODES:
        raise HTTPException(400, "Unknown sync mode")
    if not sync.start_sync(game, mode):
        request.session["flash"] = "A sync is already running."
    return RedirectResponse("/settings", status_code=303)


@router.post("/settings/catalog/{game}/stop")
def stop_download(request: Request, game: str, user: Account = Depends(require_user), db: Session = Depends(get_db)):
    _game(game)
    settings_store.set_many(db, **{sync.BACKGROUND_KEY.format(game=game): "0"})   # don't auto-resume after a restart
    sync.request_stop(game)
    if request.headers.get("hx-request"):          # the Stop button lives in the progress box: just refresh that box
        return templates.TemplateResponse(request, "_sync_progress.html", {
            "state": sync.get_state(game), "game_key": game, "csrf_token": auth.csrf_token(request)})
    request.session["flash"] = "Stopping the download. Progress is kept; you can resume any time."
    return RedirectResponse("/settings", status_code=303)


@router.post("/settings/catalog/{game}/resume")
async def resume_download(request: Request, game: str, user: Account = Depends(require_user),
                          db: Session = Depends(get_db)):
    _game(game)
    settings_store.set_many(db, **{sync.BACKGROUND_KEY.format(game=game): "1"})
    if not sync.start_sync(game, "auto"):
        request.session["flash"] = "A sync is already running."
    return RedirectResponse("/settings", status_code=303)


@router.post("/settings/catalog/{game}/reindex")
async def start_reindex(request: Request, game: str, user: Account = Depends(require_user)):
    _game(game)
    if not sync.start_reindex(game):
        request.session["flash"] = "A sync is already running."
    return RedirectResponse("/settings", status_code=303)


@router.post("/settings/cache/clear")
def clear_cache(request: Request, user: Account = Depends(require_user)):
    images.clear_cache()
    request.session["flash"] = "Image cache cleared. Images will be re-downloaded as needed."
    return RedirectResponse("/settings", status_code=303)
