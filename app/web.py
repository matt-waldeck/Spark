from dataclasses import dataclass
from pathlib import Path

from fastapi import Depends, Request
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import __version__, auth, settings_store
from .db import get_db
from .games import GAMES
from .models import Library

BASE = Path(__file__).parent
MIN_PASSWORD = 8
templates = Jinja2Templates(directory=BASE / "templates")


def _filesize(n: int) -> str:
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


templates.env.filters["filesize"] = _filesize
# Changes whenever a static file does, so browsers never pair new pages with old styles.
templates.env.globals["asset_version"] = int(max(f.stat().st_mtime for f in (BASE / "static").glob("*.*")))
templates.env.globals["asset_version"] = int(max(p.stat().st_mtime for p in (BASE / "static").glob("*.*")))


@dataclass(frozen=True)
class Account:
    username: str


class Redirect(Exception):
    def __init__(self, url: str):
        self.url = url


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


def log_in(request: Request, password_hash: str):
    request.session.clear()  # fresh session (and a fresh CSRF token) on every login
    request.session["pw"] = auth.fingerprint(password_hash)
