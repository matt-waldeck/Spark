import asyncio
import secrets
import shutil
import tempfile
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from . import backup
from .backup import BackupError
from .catalog import sync
from .config import BACKUP_DIR
from .db import SessionLocal, get_db
from .games import GAMES
from .models import CatalogCard
from .web import Account, require_user

router = APIRouter()


def _size(n: int) -> str:
    return f"{n / 1024 / 1024:.1f} MB" if n >= 1024 * 1024 else f"{max(1, n // 1024)} KB"


def _flash(request: Request, text: str):
    request.session["flash"] = text
    return RedirectResponse("/settings", status_code=303)


@router.post("/settings/backup/download")
def download_backup(request: Request, include_images: str = Form(""), user: Account = Depends(require_user)):
    """Build a backup, send it, and throw the temporary copy away."""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(dir=BACKUP_DIR, prefix="dl-"))
    try:
        path = backup.create_backup(bool(include_images), directory=tmp)
    except BackupError as e:
        shutil.rmtree(tmp, ignore_errors=True)
        return _flash(request, str(e))
    return FileResponse(path, media_type="application/zip", filename=path.name,
                        background=BackgroundTask(shutil.rmtree, tmp, True))


@router.post("/settings/backup/save")
def save_backup(request: Request, include_images: str = Form(""), user: Account = Depends(require_user)):
    try:
        path = backup.create_backup(bool(include_images))
    except BackupError as e:
        return _flash(request, str(e))
    return _flash(request, f"Backup saved on the server: {path.name} ({_size(path.stat().st_size)}).")


@router.get("/backups/{name}")
def download_saved(name: str, user: Account = Depends(require_user)):
    path = backup.saved_path(name)
    if not path:
        raise HTTPException(404)
    return FileResponse(path, media_type="application/zip", filename=name)


@router.post("/settings/backup/{name}/delete")
def delete_saved(request: Request, name: str, user: Account = Depends(require_user)):
    path = backup.saved_path(name)
    if not path:
        raise HTTPException(404)
    path.unlink()
    return _flash(request, f"Deleted {name}.")


async def _finish_restore(request: Request, path: Path, restore_images: bool):
    if any(sync.get_state(g).running for g in GAMES):
        return _flash(request, "A catalog download or index rebuild is running. Stop it in Settings → Catalog, then restore.")
    try:
        result = await asyncio.to_thread(backup.restore_backup, path, restore_images)
    except BackupError as e:
        return _flash(request, str(e))
    # The search index no longer matches: rebuild it for every game that has catalog data.
    with SessionLocal() as db:
        for key in GAMES:
            if db.scalar(select(func.count(CatalogCard.id)).where(CatalogCard.game == key)):
                sync.start_reindex(key)
    c = result["counts"]
    note = (f"Restored the backup from {(result['backup_created'] or 'unknown date')[:10]}: "
            f"{c['libraries']} libraries, {c['cards_owned']} cards owned, {c['catalog_cards']} catalog cards.")
    if result["from_revision"] != result["to_revision"]:
        note += " The backup was upgraded to the current version."
    note += f" A safety copy of the previous data is in backups/{result['safety_copy']}. The search index is rebuilding."
    request.session["flash"] = note
    if request.headers.get("hx-request"):
        return Response(status_code=200, headers={"HX-Redirect": "/"})       # reload everything with the restored data
    return RedirectResponse("/", status_code=303)


def _save_upload(fileobj, dest: Path) -> None:
    with open(dest, "wb") as out:
        shutil.copyfileobj(fileobj, out)


@router.post("/settings/restore")
async def restore_upload(request: Request, file: UploadFile = File(...), restore_images: str = Form(""),
                         user: Account = Depends(require_user), db: Session = Depends(get_db)):
    db.close()                                                       # don't hold a transaction open during the swap
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    tmp = BACKUP_DIR / f".upload-{secrets.token_hex(4)}.zip"
    try:
        await asyncio.to_thread(_save_upload, file.file, tmp)
        return await _finish_restore(request, tmp, bool(restore_images))
    finally:
        tmp.unlink(missing_ok=True)


@router.post("/settings/backup/{name}/restore")
async def restore_saved(request: Request, name: str, restore_images: str = Form("1"),
                        user: Account = Depends(require_user), db: Session = Depends(get_db)):
    path = backup.saved_path(name)
    if not path:
        raise HTTPException(404)
    db.close()
    return await _finish_restore(request, path, bool(restore_images))
