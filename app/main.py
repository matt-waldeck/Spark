import secrets
from dataclasses import dataclass
from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.middleware.sessions import SessionMiddleware

from . import __version__, auth, settings_store
from .config import CACHE_DIR, COOKIE_SECURE, SECRET_KEY
from .db import get_db
from .games import GAMES, get_game
from .models import Entry, Library

BASE = Path(__file__).parent
MIN_PASSWORD = 8


@dataclass(frozen=True)
class Account:
    username: str


class Redirect(Exception):
    def __init__(self, url: str):
        self.url = url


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


app = FastAPI(title="Spark", version=__version__, dependencies=[Depends(gate)])
app.add_middleware(
    SessionMiddleware, secret_key=SECRET_KEY, session_cookie="spark_session",
    same_site="lax", https_only=COOKIE_SECURE, max_age=60 * 60 * 24 * 30,
)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
app.mount("/cache", StaticFiles(directory=CACHE_DIR), name="cache")  # cached card images (public catalog art)
templates = Jinja2Templates(directory=BASE / "templates")


@app.exception_handler(Redirect)
async def _redirect(_: Request, exc: Redirect):
    return RedirectResponse(exc.url, status_code=303)


# ---------- helpers ----------
def has_account(db: Session) -> bool:
    return settings_store.get(db, "account_password_hash") is not None


def current_user(request: Request, db: Session) -> Account | None:
    """The signed-in account, or None. Sessions carry a fingerprint of the password hash,
    so changing the password invalidates every other session."""
    stored = settings_store.get(db, "account_password_hash")
    if stored and request.session.get("pw") == auth.fingerprint(stored):
        return Account(username=settings_store.get(db, "account_username", "admin"))
    return None


def require_user(request: Request, db: Session = Depends(get_db)) -> Account:
    user = current_user(request, db)
    if not user:
        raise Redirect("/login")
    return user


def visible_libraries(db: Session, user: Account | None) -> list[Library]:
    q = select(Library).order_by(Library.name)
    if not user:
        q = q.where(Library.guest_visible.is_(True))
    return list(db.scalars(q).all())


def render(request: Request, name: str, db: Session, user: Account | None, status_code: int = 200, **ctx):
    base = {
        "user": user,
        "nav_libraries": visible_libraries(db, user),
        "games": GAMES,
        "version": __version__,
        "csrf_token": auth.csrf_token(request),
        "flash": request.session.pop("flash", None),
        "current_library": None,
    }
    base.update(ctx)
    return templates.TemplateResponse(request, name, base, status_code=status_code)


def _log_in(request: Request, password_hash: str):
    request.session.clear()  # fresh session (and a fresh CSRF token) on every login
    request.session["pw"] = auth.fingerprint(password_hash)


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
    _log_in(request, pw_hash)
    return RedirectResponse("/", status_code=303)


# ---------- login / logout ----------
@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    if user:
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
        _log_in(request, stored_hash)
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
    libs = visible_libraries(db, user)
    if not user and not libs:
        raise Redirect("/login")
    ids = [l.id for l in libs]

    total_cards = db.scalar(select(func.coalesce(func.sum(Entry.quantity), 0)).where(Entry.library_id.in_(ids))) or 0
    unique_cards = db.scalar(select(func.count(func.distinct(Entry.catalog_card_id))).where(Entry.library_id.in_(ids))) or 0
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
    return render(
        request, "global_dashboard.html", db, user,
        total_cards=total_cards, unique_cards=unique_cards, library_count=len(libs),
        per_game=per_game, per_library=per_library,
    )


# ---------- Library dashboard ----------
@app.get("/library/{library_id}", response_class=HTMLResponse)
def library_dashboard(library_id: int, request: Request, db: Session = Depends(get_db)):
    user = current_user(request, db)
    lib = db.get(Library, library_id)
    if not lib or (not user and not lib.guest_visible):
        raise HTTPException(404, "Library not found")  # 404, not 403: don't reveal private libraries
    total = db.scalar(select(func.coalesce(func.sum(Entry.quantity), 0)).where(Entry.library_id == lib.id)) or 0
    unique = db.scalar(select(func.count(func.distinct(Entry.catalog_card_id))).where(Entry.library_id == lib.id)) or 0
    return render(
        request, "library_dashboard.html", db, user,
        lib=lib, game=get_game(lib.game), total=total, unique=unique, current_library=lib,
    )


# ---------- Settings (sign-in required) ----------
@app.get("/settings", response_class=HTMLResponse)
def settings(request: Request, user: Account = Depends(require_user), db: Session = Depends(get_db)):
    rows = db.execute(
        select(Library, func.coalesce(func.sum(Entry.quantity), 0))
        .outerjoin(Entry, Entry.library_id == Library.id)
        .group_by(Library.id)
        .order_by(Library.name)
    ).all()
    return render(request, "settings.html", db, user, library_rows=rows, min_password=MIN_PASSWORD)


@app.post("/settings/libraries")
def create_library(name: str = Form(...), game: str = Form(...),
                   user: Account = Depends(require_user), db: Session = Depends(get_db)):
    name = name.strip()
    if not name or game not in GAMES:
        raise HTTPException(400, "A name and a supported game are required")
    layout = list(get_game(game).default_widgets)
    db.add(Library(name=name, game=game, dashboard_layout={"widgets": layout}))  # guest_visible defaults to off
    db.commit()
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
        _log_in(request, new_hash)
        request.session["flash"] = "Password updated."
    return RedirectResponse("/settings", status_code=303)
