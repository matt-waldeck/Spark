from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import __version__
from .config import CACHE_DIR
from .db import get_db
from .games import GAMES, get_game
from .models import Entry, Library

BASE = Path(__file__).parent
app = FastAPI(title="Spark", version=__version__)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
app.mount("/cache", StaticFiles(directory=CACHE_DIR), name="cache")  # cached card images
templates = Jinja2Templates(directory=BASE / "templates")


@app.get("/healthz")
def healthz():
    return {"status": "ok", "version": __version__}


@app.get("/", response_class=HTMLResponse)
def libraries(request: Request, db: Session = Depends(get_db)):
    rows = db.execute(
        select(Library, func.coalesce(func.sum(Entry.quantity), 0))
        .outerjoin(Entry)
        .group_by(Library.id)
        .order_by(Library.name)
    ).all()
    return templates.TemplateResponse(
        request, "libraries.html",
        {"libraries": rows, "games": GAMES.values(), "games_by_key": GAMES, "version": __version__},
    )


@app.post("/libraries")
def create_library(name: str = Form(...), game: str = Form(...), db: Session = Depends(get_db)):
    name = name.strip()
    if not name or game not in GAMES:
        raise HTTPException(400, "A name and a supported game are required")
    layout = list(get_game(game).default_widgets)
    db.add(Library(name=name, game=game, dashboard_layout={"widgets": layout}))
    db.commit()
    return RedirectResponse("/", status_code=303)


@app.post("/libraries/{library_id}/delete")
def delete_library(library_id: int, db: Session = Depends(get_db)):
    lib = db.get(Library, library_id)
    if lib:
        db.delete(lib)
        db.commit()
    return RedirectResponse("/", status_code=303)
