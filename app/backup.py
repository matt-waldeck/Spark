"""Backup & restore.

A backup is one .zip file:
    manifest.json   format, app version, schema revision, counts, checksum of the database
    spark.db        a consistent snapshot of the database (SQLite online-backup API, safe while Spark runs)
    images/...      the card image cache (only if asked: it can always be re-downloaded)
Not included: the Typesense index (rebuilt from the database) and the session signing key.

Restore never edits anything until the backup has been fully validated. It then saves a safety copy of the current
database, copies the backup into the live database, migrates it to the current schema if it is older, and if any
step after the copy fails it puts the safety copy back.
"""
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import zipfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

from . import __version__
from .config import BACKUP_DIR, DB_PATH
from .db import engine
from .images import IMG_DIR

ROOT = Path(__file__).resolve().parent.parent
FORMAT = 1
NAME_RE = re.compile(r"^spark-backup-\d{8}-\d{6}(-\d+)?\.zip$")
MAX_UNCOMPRESSED = 20 * 1024 ** 3
_lock = threading.Lock()


class BackupError(Exception):
    """A problem worth showing to the user as-is."""


@contextmanager
def _exclusive():
    if not _lock.acquire(blocking=False):
        raise BackupError("Another backup or restore is already running. Try again in a moment.")
    try:
        yield
    finally:
        _lock.release()


# ---------- small helpers ----------
def _cfg() -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    return cfg


def _head() -> str:
    return ScriptDirectory.from_config(_cfg()).get_current_head()


def _known_revisions() -> set[str]:
    return {r.revision for r in ScriptDirectory.from_config(_cfg()).walk_revisions()}


def _migrate() -> None:
    command.upgrade(_cfg(), "head")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _copy_db(src: Path, dst: Path) -> None:
    """Consistent copy of a SQLite database into a new file."""
    dst.unlink(missing_ok=True)
    s, d = sqlite3.connect(src), sqlite3.connect(dst)
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()


def _copy_into_live(src: Path) -> None:
    """Replace the CONTENTS of the live database with src, atomically, without swapping files
    (so open connections and WAL files stay valid)."""
    s, d = sqlite3.connect(src), sqlite3.connect(DB_PATH, timeout=30)
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()
    engine.dispose()


def _integrity_ok(path: Path) -> bool:
    try:
        con = sqlite3.connect(path)
        try:
            return con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        finally:
            con.close()
    except sqlite3.DatabaseError:
        return False


def _db_revision(path: Path) -> str | None:
    try:
        con = sqlite3.connect(path)
        try:
            row = con.execute("SELECT version_num FROM alembic_version").fetchone()
            return row[0] if row else None
        finally:
            con.close()
    except sqlite3.DatabaseError:
        return None


def _counts(path: Path) -> dict:
    out = {}
    con = sqlite3.connect(path)
    try:
        for key, sql in (("libraries", "SELECT COUNT(*) FROM libraries"),
                         ("entries", "SELECT COUNT(*) FROM entries"),
                         ("cards_owned", "SELECT COALESCE(SUM(quantity), 0) FROM entries"),
                         ("catalog_cards", "SELECT COUNT(*) FROM catalog_cards")):
            try:
                out[key] = con.execute(sql).fetchone()[0]
            except sqlite3.DatabaseError:
                out[key] = None
    finally:
        con.close()
    return out


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


# ---------- create ----------
def create_backup(include_images: bool = False, directory: Path | None = None) -> Path:
    directory = Path(directory or BACKUP_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    with _exclusive():
        n = 1
        base = f"spark-backup-{_stamp()}"
        final = directory / f"{base}.zip"
        while final.exists():
            n += 1
            final = directory / f"{base}-{n}.zip"
        with tempfile.TemporaryDirectory(dir=directory, prefix=".tmp-") as tmp:
            snap = Path(tmp) / "spark.db"
            _copy_db(DB_PATH, snap)
            if not _integrity_ok(snap):
                raise BackupError("The database failed its integrity check, so no backup was made. "
                                  "Your data was not changed.")
            manifest = {
                "format": FORMAT, "app": "spark", "app_version": __version__,
                "schema_revision": _db_revision(snap),
                "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "includes_images": bool(include_images),
                "db_sha256": _sha256(snap),
                "counts": _counts(snap),
            }
            part = Path(str(final) + ".part")
            with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr("manifest.json", json.dumps(manifest, indent=2))
                z.write(snap, "spark.db")
                if include_images and IMG_DIR.exists():
                    for f in sorted(IMG_DIR.rglob("*")):
                        if f.is_file() and not f.name.endswith(".part"):
                            z.write(f, "images/" + f.relative_to(IMG_DIR).as_posix(), compress_type=zipfile.ZIP_STORED)
            os.replace(part, final)
        return final


# ---------- saved backups ----------
def list_backups(directory: Path | None = None) -> list[dict]:
    directory = Path(directory or BACKUP_DIR)
    out = []
    if directory.exists():
        for p in directory.iterdir():
            if p.is_file() and NAME_RE.match(p.name):
                st = p.stat()
                out.append({"name": p.name, "size": st.st_size,
                            "created": datetime.fromtimestamp(st.st_mtime, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")})
    return sorted(out, key=lambda b: b["name"], reverse=True)


def saved_path(name: str) -> Path | None:
    """Path of a saved backup by name, or None. The strict name pattern makes path tricks impossible."""
    if not NAME_RE.match(name or ""):
        return None
    p = BACKUP_DIR / name
    return p if p.is_file() else None


# ---------- restore ----------
def inspect_backup(zip_path: Path) -> dict:
    """Validate everything that can be checked without touching the live data."""
    if not zipfile.is_zipfile(zip_path):
        raise BackupError("That file isn't a Spark backup (it isn't a zip file).")
    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
        if "manifest.json" not in names or "spark.db" not in names:
            raise BackupError("That zip file isn't a Spark backup (manifest.json or spark.db is missing).")
        if sum(i.file_size for i in z.infolist()) > MAX_UNCOMPRESSED:
            raise BackupError("That backup is unreasonably large.")
        for n in names:
            if n.startswith("images/"):
                p = PurePosixPath(n[len("images/"):])
                if p.is_absolute() or ".." in p.parts or "\\" in n:
                    raise BackupError("That backup contains unsafe file paths and was not restored.")
        try:
            manifest = json.loads(z.read("manifest.json"))
        except ValueError:
            raise BackupError("That backup's manifest is unreadable.") from None
    if manifest.get("app") != "spark" or manifest.get("format") != FORMAT:
        raise BackupError("That backup was made by an unsupported version of Spark.")
    if manifest.get("schema_revision") not in _known_revisions():
        raise BackupError("That backup was made by a newer version of Spark than this one. Update Spark first, then restore it.")
    return {"manifest": manifest, "has_images": any(n.startswith("images/") for n in names)}


def _extract_images(zip_path: Path) -> int:
    base, n = IMG_DIR.resolve(), 0
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            if info.is_dir() or not info.filename.startswith("images/"):
                continue
            target = (base / PurePosixPath(info.filename[len("images/"):])).resolve()
            if base not in target.parents:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            part = target.with_name(target.name + ".part")
            with z.open(info) as src, open(part, "wb") as out:
                shutil.copyfileobj(src, out)
            os.replace(part, target)
            n += 1
    return n


def restore_backup(zip_path: Path, restore_images: bool = True) -> dict:
    zip_path = Path(zip_path)
    with _exclusive():
        info = inspect_backup(zip_path)
        manifest = info["manifest"]
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BACKUP_DIR, prefix=".tmp-") as tmp:
            incoming = Path(tmp) / "incoming.db"
            with zipfile.ZipFile(zip_path) as z, z.open("spark.db") as src, open(incoming, "wb") as out:
                shutil.copyfileobj(src, out)
            if _sha256(incoming) != manifest.get("db_sha256"):
                raise BackupError("The backup's database doesn't match its checksum; the file is damaged or was modified.")
            if not _integrity_ok(incoming):
                raise BackupError("The backup's database is corrupt, so it was not restored.")
            from_rev = _db_revision(incoming)
            if from_rev not in _known_revisions():
                raise BackupError("The backup's database was made by a newer version of Spark.")

            # Everything checks out. Save a safety copy of what's there now, then replace it.
            snapshot = BACKUP_DIR / f"pre-restore-{_stamp()}.db"
            _copy_db(DB_PATH, snapshot)
            try:
                _copy_into_live(incoming)
                _migrate()
            except Exception as e:  # noqa: BLE001
                _copy_into_live(snapshot)
                raise BackupError(f"The restore failed ({type(e).__name__}: {e}). Your previous data was put back untouched.") from e
            images = _extract_images(zip_path) if (restore_images and info["has_images"]) else 0
        return {"counts": _counts(DB_PATH), "from_revision": from_rev, "to_revision": _head(),
                "backup_created": manifest.get("created_at"), "backup_version": manifest.get("app_version"),
                "images_restored": images, "safety_copy": snapshot.name}
