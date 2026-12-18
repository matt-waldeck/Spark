from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import images, search, settings_store
from .catalog import PROVIDERS, ProviderError, build_provider, provider_config, sync
from .catalog.tcgdex import is_valid_url, normalize_base_url
from .db import get_db
from .games import GAMES
from .models import CatalogCard
from .web import Account, render, require_user, templates

router = APIRouter()
FILTER_FIELDS = ("supertype", "types", "rarity", "set_name")


def _game(key: str):
    if key not in GAMES:
        raise HTTPException(404, "Unknown game")
    return GAMES[key]


# ---------- catalog browser ----------
@router.get("/catalog", response_class=HTMLResponse)
def catalog_page(request: Request, game: str = "pokemon", user: Account = Depends(require_user),
                 db: Session = Depends(get_db)):
    g = _game(game)
    count = db.scalar(select(func.count(CatalogCard.id)).where(CatalogCard.game == game)) or 0
    return render(request, "catalog.html", db, user, game=g, facets=search.facet_values(db, game), catalog_count=count)


@router.get("/catalog/results", response_class=HTMLResponse)
def catalog_results(request: Request, game: str = "pokemon", q: str = "", page: int = 1,
                    supertype: str = "", types: str = "", rarity: str = "", set_name: str = "",
                    user: Account = Depends(require_user), db: Session = Depends(get_db)):
    _game(game)
    filters = {"supertype": supertype, "types": types, "rarity": rarity, "set_name": set_name}
    res = search.search_catalog(db, game, q, filters, page)
    params = {"game": game, "q": q, "page": page + 1, **{k: v for k, v in filters.items() if v}}
    next_url = "/catalog/results?" + urlencode(params) if res["has_more"] else None
    return templates.TemplateResponse(
        request, "_catalog_results.html" if page == 1 else "_catalog_page.html",
        {"res": res, "game_key": game, "next_url": next_url, "page": page})


# ---------- images (public: catalog art only; only known catalog cards are fetched) ----------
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
            "cfg": provider_config(db, key),
            "provider": PROVIDERS[game.catalog_provider].label,
            "last_sync": settings_store.get(db, f"catalog.{key}.last_sync"),
            "state": sync.get_state(key),
        })
    files, size = images.cache_stats()
    return {"catalogs": items, "search_ok": ok, "search_msg": msg, "cache_files": files, "cache_bytes": size}


@router.get("/settings/catalog/{game}/progress", response_class=HTMLResponse)
def sync_progress(request: Request, game: str, user: Account = Depends(require_user)):
    _game(game)
    return templates.TemplateResponse(request, "_sync_progress.html", {"state": sync.get_state(game), "game_key": game})


@router.post("/settings/catalog/{game}/config")
def save_config(request: Request, game: str, base_url: str = Form(""), language: str = Form(""),
                concurrency: str = Form(""), user: Account = Depends(require_user), db: Session = Depends(get_db)):
    _game(game)
    base_url, language, concurrency = base_url.strip(), language.strip(), concurrency.strip()
    if base_url and not is_valid_url(normalize_base_url(base_url)):
        request.session["flash"] = "The catalog source URL must start with http:// or https://"
    elif concurrency and not (concurrency.isdigit() and 1 <= int(concurrency) <= 64):
        request.session["flash"] = "Concurrency must be a number from 1 to 64."
    else:
        settings_store.set_many(
            db, **{f"catalog.{game}.base_url": normalize_base_url(base_url) if base_url else "",
                   f"catalog.{game}.language": language, f"catalog.{game}.concurrency": concurrency})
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
async def start_sync(request: Request, game: str, full: str = Form(""), user: Account = Depends(require_user)):
    _game(game)
    if not sync.start_sync(game, full=bool(full)):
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
