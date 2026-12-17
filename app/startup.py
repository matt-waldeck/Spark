"""Runs before the web server: snapshot the DB (if migrations are pending), then migrate."""
import shutil
import sqlite3
from datetime import datetime, timezone

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine

from . import __version__
from .config import BACKUP_DIR, DATABASE_URL, DB_PATH


def _state(cfg: Config) -> tuple[bool, bool]:
    """Returns (migration_pending, database_has_existing_schema)."""
    script = ScriptDirectory.from_config(cfg)
    eng = create_engine(DATABASE_URL)
    with eng.connect() as conn:
        current = MigrationContext.configure(conn).get_current_revision()
    return current != script.get_current_head(), current is not None


def _snapshot():
    if not DB_PATH.exists():
        return
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    dest = BACKUP_DIR / f"pre-migration-v{__version__}-{stamp}.db"
    src = sqlite3.connect(DB_PATH)
    dst = sqlite3.connect(dest)
    with dst:
        src.backup(dst)  # safe online backup
    src.close()
    dst.close()
    print(f"[spark] pre-migration snapshot: {dest.name}")


def main():
    cfg = Config("alembic.ini")
    pending, existing = _state(cfg)
    if pending:
        if existing:  # nothing worth snapshotting on a brand-new install
            _snapshot()
        command.upgrade(cfg, "head")
        print("[spark] database migrated")


if __name__ == "__main__":
    main()
