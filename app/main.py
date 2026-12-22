import asyncio
import platform
import secrets
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from . import __version__, auth, dashboard, search, settings_store
from .config import COOKIE_SECURE, DATA_DIR, SECRET_KEY
from .db import get_db
from .games import GAMES, get_game
from .catalog import sync
from .models import Entry, Library
from .routes_catalog import router as catalog_router, settings_context
from .routes_backup import router as backup_router
from .routes_library import router as library_router
from .web import (BASE, MIN_PASSWORD, Account, Redirect, current_user, has_account, log_in, render,
                  require_user)


async def gate(request: Request, db: Session = Depends(get_db)):
    """Runs on every route: forces first-run setup, and CSRF-checks every state-changing request."""
    path = request.url.path
    if path == "/healthz":
        return
    if not has_account(db) and path != "/setup":
        raise Redirect("/setup")
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        form = await request.form()
        sent = str(form.get("csrf_token", "")).encode()
        expected = request.session.get("csrf", "").encode()
        if not expected or not secrets.compare_digest(sent, expected):
            raise HTTPException(403, "Invalid or missing CSRF token")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    async def _check_indexes():  # after a restore/upgrade the search index may be missing or stale
        for key in GAMES:
            try:
                await asyncio.to_thread(search.reindex_if_needed, key)
            except Exception as e:  # noqa: BLE001 - never block startup on Typesense
                print(f"[spark] search index check skipped for {key}: {type(e).__name__}: {e}")
        try:
            await sync.resume_background()              # finish any unfinished background download
        except Exception as e:  # noqa: BLE001
            print(f"[spark] could not resume background catalog download: {type(e).__name__}: {e}")
    task = asyncio.create_task(_check_indexes())
    yield
    task.cancel()


app = FastAPI(title="Spark", version=__version__, dependencies=[Depends(gate)], lifespan=lifespan)
app.add_middleware(
    SessionMiddleware, secret_key=SECRET_KEY, session_cookie="spark_session",
    same_site="lax", https_only=COOKIE_SECURE, max_age=60 * 60 * 24 * 30,
)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
app.include_router(catalog_router)
app.include_router(library_router)
app.include_router(dashboard.router)
app.include_router(backup_router)


@app.exception_handler(Redirect)
async def _redirect(request: Request, exc: Redirect):
    if request.headers.get("hx-request"):
        # An htmx request (dialog/overlay) must never swap a whole page into itself: navigate the browser instead.
        return Response(status_code=200, headers={"HX-Redirect": exc.url})
    return RedirectResponse(exc.url, status_code=303)


@app.get("/healthz")
def healthz():
    return {"status": "ok", "version": __version__}


# ---------- first-run setup ----------
@app.get("/setup", response_class=HTMLResponse)
def setup_page(request: Request, db: Session = Depends(get_db)):
    if has_account(db):
        raise Redirect("/")
    return render(request, "setup.html", db, None)


@app.post("/setup")
def setup(request: Request, username: str = Form(...), password: str = Form(...),
          confirm: str = Form(...), db: Session = Depends(get_db)):
    if has_account(db):
        raise HTTPException(404)
    username = username.strip()
    error = None
    if not username:
        error = "Choose a username."
    elif len(password) < MIN_PASSWORD:
        error = f"Password must be at least {MIN_PASSWORD} characters."
    elif password != confirm:
        error = "Passwords don't match."
    if error:
        return render(request, "setup.html", db, None, status_code=400, error=error, username=username)
    pw_hash = auth.hash_password(password)
    settings_store.set_many(db, account_username=username, account_password_hash=pw_hash)
    log_in(request, pw_hash)
    return RedirectResponse("/", status_code=303)


# ---------- login / logout ----------
@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, db: Session = Depends(get_db)):
    if current_user(request, db):
        raise Redirect("/")
    return render(request, "login.html", db, None)


@app.post("/login")
def login(request: Request, username: str = Form(...), password: str = Form(...),
          db: Session = Depends(get_db)):
    ip = request.client.host if request.client else "unknown"
    if auth.too_many_attempts(ip):
        return render(request, "login.html", db, None, status_code=429,
                      error="Too many failed attempts. Try again in a few minutes.")
    stored_user = settings_store.get(db, "account_username", "")
    stored_hash = settings_store.get(db, "account_password_hash", "")
    name_ok = secrets.compare_digest(username.strip().encode(), stored_user.encode())
    if name_ok and auth.verify_password(stored_hash, password):
        auth.clear_failures(ip)
        log_in(request, stored_hash)
        return RedirectResponse("/", status_code=303)
    if not name_ok:
        auth.burn_time(password)
    auth.record_failure(ip)
    return render(request, "login.html", db, None, status_code=401, error="Incorrect username or password.")


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/", status_code=303)


# ---------- Global dashboard (home) ----------
@app.get("/", response_class=HTMLResponse)
def global_dashboard(request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    from .web import visible_libraries
    libs = visible_libraries(db, user)
    if not user and not libs:
        raise Redirect("/login")
    ids = [l.id for l in libs]

    per_game = db.execute(
        select(Library.game, func.coalesce(func.sum(Entry.quantity), 0))
        .outerjoin(Entry, Entry.library_id == Library.id)
        .where(Library.id.in_(ids))
        .group_by(Library.game)
    ).all()
    per_library = db.execute(
        select(Library, func.coalesce(func.sum(Entry.quantity), 0))
        .outerjoin(Entry, Entry.library_id == Library.id)
        .where(Library.id.in_(ids))
        .group_by(Library.id)
        .order_by(Library.name)
    ).all()
    widgets, pending = dashboard.build(db, ids, dashboard.global_layout(db), {
        "libraries": len(libs),
        "per_game": [(GAMES[g].label, n) for g, n in per_game],
        "per_library": [(lib.name, n) for lib, n in per_library],
    })
    return render(request, "global_dashboard.html", db, user, library_count=len(libs),
                  widgets=widgets, pending=pending, save_url="/dashboard/layout")


# ---------- Library dashboard ----------
@app.get("/library/{library_id}", response_class=HTMLResponse)
def library_dashboard(library_id: int, request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    lib = db.get(Library, library_id)
    if not lib or (not user and not lib.guest_visible):
        raise HTTPException(404, "Library not found")  # 404, not 403: don't reveal private libraries
    game = get_game(lib.game)
    widgets, pending = dashboard.build(db, [lib.id], dashboard.place(game.default_widgets, lib.dashboard_layout))
    return render(request, "library_dashboard.html", db, user, lib=lib, game=game, widgets=widgets,
                  pending=pending, total=next((w["data"] for w in widgets if w["id"] == "total_cards"), 0), save_url=f"/library/{lib.id}/layout", current_library=lib, tab="dashboard")


# ---------- Settings (sign-in required) ----------
@app.get("/settings", response_class=HTMLResponse)
def settings(request: Request, user: Account = Depends(require_user), db: Session = Depends(get_db)):
    if not request.headers.get("hx-request"):
        raise Redirect("/#settings")          # Settings is an overlay: opening the URL directly opens it over the dashboard
    rows = db.execute(
        select(Library, func.coalesce(func.sum(Entry.quantity), 0))
        .outerjoin(Entry, Entry.library_id == Library.id)
        .group_by(Library.id)
        .order_by(Library.name)
    ).all()
    about = {
        "version": __version__, "python": platform.python_version(),
        "schema": db.execute(text("SELECT version_num FROM alembic_version")).scalar(),
        "libraries": len(rows), "cards": db.scalar(select(func.coalesce(func.sum(Entry.quantity), 0))),
        "data_dir": str(DATA_DIR),
    }
    return render(request, "_settings_body.html", db, user, library_rows=rows, min_password=MIN_PASSWORD, about=about,
                  **settings_context(db))


@app.post("/settings/libraries")
async def create_library(request: Request, name: str = Form(...), game: str = Form(...),
                         user: Account = Depends(require_user), db: Session = Depends(get_db)):
    name = name.strip()
    if not name or game not in GAMES:
        raise HTTPException(400, "A name and a supported game are required")
    first_of_game = (db.scalar(select(func.count(Library.id)).where(Library.game == game)) or 0) == 0
    layout = list(get_game(game).default_widgets)
    db.add(Library(name=name, game=game, dashboard_layout={"widgets": layout}))  # guest_visible defaults to off
    db.commit()
    # The first library of a game kicks off that game's catalog setup (once): fast index, then a slow
    # background download of full card details. Other games are untouched until they get a library.
    key = f"catalog.{game}.bootstrapped"
    if first_of_game and get_game(game).catalog_provider and settings_store.get(db, key) is None:
        settings_store.set_many(db, **{key: "1", sync.BACKGROUND_KEY.format(game=game): "1"})
        if sync.start_sync(game, "auto"):
            request.session["flash"] = (f"Setting up the {get_game(game).label} catalog in the background. "
                                        "You can keep using Spark while it downloads.")
    return RedirectResponse("/settings", status_code=303)


@app.post("/settings/libraries/{library_id}/rename")
def rename_library(library_id: int, name: str = Form(...),
                   user: Account = Depends(require_user), db: Session = Depends(get_db)):
    lib = db.get(Library, library_id)
    if not lib or not name.strip():
        raise HTTPException(400, "Library and a non-empty name are required")
    lib.name = name.strip()
    db.commit()
    return RedirectResponse("/settings", status_code=303)


@app.post("/settings/libraries/{library_id}/guest")
def toggle_guest(library_id: int, user: Account = Depends(require_user), db: Session = Depends(get_db)):
    lib = db.get(Library, library_id)
    if not lib:
        raise HTTPException(404)
    lib.guest_visible = not lib.guest_visible
    db.commit()
    return RedirectResponse("/settings", status_code=303)


@app.post("/settings/libraries/{library_id}/delete")
def delete_library(library_id: int, user: Account = Depends(require_user), db: Session = Depends(get_db)):
    lib = db.get(Library, library_id)
    if lib:
        db.delete(lib)
        db.commit()
    return RedirectResponse("/settings", status_code=303)


@app.post("/settings/password")
def change_password(request: Request, current: str = Form(...), new: str = Form(...), confirm: str = Form(...),
                    user: Account = Depends(require_user), db: Session = Depends(get_db)):
    stored_hash = settings_store.get(db, "account_password_hash", "")
    if not auth.verify_password(stored_hash, current):
        request.session["flash"] = "Current password is incorrect."
    elif len(new) < MIN_PASSWORD:
        request.session["flash"] = f"New password must be at least {MIN_PASSWORD} characters."
    elif new != confirm:
        request.session["flash"] = "New passwords don't match."
    else:
        new_hash = auth.hash_password(new)
        settings_store.set_many(db, account_password_hash=new_hash)
        log_in(request, new_hash)
        request.session["flash"] = "Password updated."
    return RedirectResponse("/settings", status_code=303)
