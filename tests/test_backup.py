import hashlib
import json
import re
import shutil
import sqlite3
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import backup, images
from app.catalog import sync
from app.config import BACKUP_DIR, DB_PATH
from app.db import SessionLocal
from app.models import CatalogCard, Entry, Library


def seed(libraries=("Main",), qty=3):
    with SessionLocal() as db:
        db.query(Entry).delete(); db.query(Library).delete(); db.query(CatalogCard).delete()
        card = CatalogCard(game="pokemon", source_id="swsh3-136", name="Furret", set_id="swsh3", set_name="Darkness Ablaze",
                           number="136", rarity="Uncommon", data={"types": ["Colorless"]}, details_loaded=True)
        db.add(card)
        libs = [Library(name=n, game="pokemon") for n in libraries]
        db.add_all(libs)
        db.flush()
        db.add(Entry(library_id=libs[0].id, catalog_card_id=card.id, quantity=qty, finish="Normal"))
        db.commit()


def state():
    with SessionLocal() as db:
        return (sorted(l.name for l in db.query(Library)), sum(e.quantity for e in db.query(Entry)), db.query(CatalogCard).count())


def safety_copies():
    return sorted(p.name for p in BACKUP_DIR.glob("pre-restore-*.db"))


def make_zip(path, db_file, revision=None, **over):
    """Hand-build a backup zip (to simulate old / damaged / hostile ones)."""
    manifest = {"format": 1, "app": "spark", "app_version": "test", "schema_revision": revision or backup._db_revision(Path(db_file)),
                "created_at": "2026-01-01T00:00:00+00:00", "includes_images": False,
                "db_sha256": hashlib.sha256(Path(db_file).read_bytes()).hexdigest(), "counts": {}}
    manifest.update(over)
    extra = manifest.pop("_extra", {})
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("manifest.json", json.dumps(manifest))
        z.write(db_file, "spark.db")
        for name, data in extra.items():
            z.writestr(name, data)
    return path


@pytest.fixture
def workdir(tmp_path):
    return tmp_path


def test_backup_contents_and_manifest(workdir):
    seed()
    path = backup.create_backup()
    assert backup.NAME_RE.match(path.name) and path.parent == BACKUP_DIR
    with zipfile.ZipFile(path) as z:
        assert sorted(z.namelist()) == ["manifest.json", "spark.db"]
        m = json.loads(z.read("manifest.json"))
        z.extract("spark.db", workdir)
    assert m["format"] == 1 and m["schema_revision"] == backup._head() and m["includes_images"] is False
    assert m["counts"] == {"libraries": 1, "entries": 1, "cards_owned": 3, "catalog_cards": 1}
    assert backup._integrity_ok(workdir / "spark.db") and backup._sha256(workdir / "spark.db") == m["db_sha256"]
    assert not list(BACKUP_DIR.glob(".tmp-*"))                                  # no temp litter


def test_images_only_included_when_asked(workdir):
    seed()
    images.clear_cache()
    f = images.IMG_DIR / "pokemon" / "swsh3" / "swsh3-136_low.webp"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"IMG")
    (f.parent / "half.webp.part").write_bytes(b"partial")
    with zipfile.ZipFile(backup.create_backup()) as z:
        assert not any(n.startswith("images/") for n in z.namelist())
    with zipfile.ZipFile(backup.create_backup(include_images=True)) as z:
        assert [n for n in z.namelist() if n.startswith("images/")] == ["images/pokemon/swsh3/swsh3-136_low.webp"]  # no .part files
        assert json.loads(z.read("manifest.json"))["includes_images"] is True


def test_restore_round_trip_brings_back_the_data_and_keeps_a_safety_copy():
    seed(("Main",), qty=3)
    path = backup.create_backup()
    seed(("Something else", "Another"), qty=9)                                  # the data changes after the backup
    before = len(safety_copies())
    result = backup.restore_backup(path)
    assert state() == (["Main"], 3, 1)
    assert result["counts"]["cards_owned"] == 3 and result["from_revision"] == result["to_revision"]
    assert len(safety_copies()) == before + 1
    snap = sqlite3.connect(BACKUP_DIR / result["safety_copy"])
    assert sorted(r[0] for r in snap.execute("select name from libraries")) == ["Another", "Something else"]   # what was replaced
    snap.close()


def test_restore_upgrades_a_backup_from_an_older_version(workdir):
    seed()
    old = workdir / "old.db"
    backup._copy_db(DB_PATH, old)
    con = sqlite3.connect(old)                                                  # rewind the copy to schema 0003
    con.execute("DROP INDEX ix_catalog_cards_details_loaded")
    con.execute("ALTER TABLE catalog_cards DROP COLUMN details_loaded")
    con.execute("UPDATE alembic_version SET version_num = '0003'")
    con.commit(); con.close()
    zpath = make_zip(workdir / "old.zip", old)
    seed(("Replaced",), qty=1)
    result = backup.restore_backup(zpath)
    assert result["from_revision"] == "0003" and result["to_revision"] == backup._head()
    con = sqlite3.connect(DB_PATH)
    assert "details_loaded" in [r[1] for r in con.execute("pragma table_info(catalog_cards)")]
    assert con.execute("select details_loaded from catalog_cards").fetchone()[0] == 1       # migration marks old rows as detailed
    con.close()
    assert state() == (["Main"], 3, 1)


@pytest.mark.parametrize("kind", ["not_zip", "no_db", "newer_version", "bad_checksum", "corrupt_db", "bad_format", "traversal"])
def test_bad_backups_are_refused_and_change_nothing(workdir, kind):
    seed(("Keep me",), qty=5)
    good = workdir / "good.db"
    backup._copy_db(DB_PATH, good)
    z = workdir / "bad.zip"
    if kind == "not_zip":
        z.write_text("hello")
    elif kind == "no_db":
        with zipfile.ZipFile(z, "w") as f:
            f.writestr("manifest.json", "{}")
    elif kind == "newer_version":
        make_zip(z, good, revision="9999")
    elif kind == "bad_checksum":
        make_zip(z, good, db_sha256="0" * 64)
    elif kind == "corrupt_db":
        junk = workdir / "junk.db"
        junk.write_bytes(b"this is definitely not sqlite" * 100)
        make_zip(z, junk, revision=backup._head())
    elif kind == "bad_format":
        make_zip(z, good, format=2)
    elif kind == "traversal":
        make_zip(z, good, _extra={"images/../../evil.txt": b"x"})
    copies = safety_copies()
    with pytest.raises(backup.BackupError):
        backup.restore_backup(z)
    assert state() == (["Keep me"], 5, 1)                                       # live data untouched
    assert safety_copies() == copies                                            # validated BEFORE any safety copy / change
    assert not (BACKUP_DIR / "evil.txt").exists() and not (images.IMG_DIR.parent.parent / "evil.txt").exists()


def test_failure_after_the_swap_puts_the_old_data_back(monkeypatch):
    seed(("Main",), qty=3)
    path = backup.create_backup()
    seed(("Current",), qty=7)

    def boom():
        raise RuntimeError("migration exploded")
    monkeypatch.setattr(backup, "_migrate", boom)
    with pytest.raises(backup.BackupError, match="previous data was put back"):
        backup.restore_backup(path)
    assert state() == (["Current"], 7, 1)


def test_image_restore_is_optional_and_stays_inside_the_cache(workdir):
    seed()
    images.clear_cache()
    f = images.IMG_DIR / "pokemon" / "swsh3" / "a_low.webp"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"IMG")
    path = backup.create_backup(include_images=True)
    images.clear_cache()
    backup.restore_backup(path, restore_images=False)
    assert images.cache_stats()[0] == 0
    result = backup.restore_backup(path, restore_images=True)
    assert result["images_restored"] == 1 and f.read_bytes() == b"IMG"


def test_only_one_backup_operation_at_a_time():
    assert backup._lock.acquire(blocking=False)
    try:
        with pytest.raises(backup.BackupError, match="already running"):
            backup.create_backup()
    finally:
        backup._lock.release()


# ---------------- through the web app ----------------
def test_download_is_a_valid_zip_and_leaves_no_temp_files(owner):
    seed()
    r = owner.post("/settings/backup/download", data={"csrf_token": owner.csrf()})
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert re.search(r'filename="spark-backup-\d{8}-\d{6}\.zip"', r.headers["content-disposition"])
    out = Path(BACKUP_DIR.parent / "dl.zip")
    out.write_bytes(r.content)
    with zipfile.ZipFile(out) as z:
        assert z.testzip() is None and "spark.db" in z.namelist()
    assert not list(BACKUP_DIR.glob("dl-*"))


def test_saved_backups_list_download_and_delete(owner):
    seed()
    owner.post("/settings/backup/save", data={"csrf_token": owner.csrf()}, follow_redirects=False)
    html = owner.settings()
    name = sorted(set(re.findall(r"spark-backup-\d{8}-\d{6}(?:-\d+)?\.zip", html)))[-1]
    assert "Backup saved on the server" in html
    assert owner.get(f"/backups/{name}").content[:2] == b"PK"
    assert owner.get("/backups/not-a-backup.zip").status_code == 404
    assert owner.get("/backups/..%2F..%2Fspark.db").status_code == 404
    assert owner.post("/settings/backup/../delete", data={"csrf_token": owner.csrf()}).status_code in (404, 405)
    owner.post(f"/settings/backup/{name}/delete", data={"csrf_token": owner.csrf()}, follow_redirects=False)
    assert owner.get(f"/backups/{name}").status_code == 404


def test_restore_upload_replaces_data_and_rebuilds_the_index(owner, monkeypatch):
    seed(("Main",), qty=3)
    path = backup.create_backup()
    data = path.read_bytes()
    seed(("Changed",), qty=1)
    started = []
    monkeypatch.setattr(sync, "start_reindex", lambda game: started.append(game) or True)
    r = owner.post("/settings/restore", headers={"HX-Request": "true"}, data={"csrf_token": owner.csrf(), "restore_images": "1"},
                   files={"file": ("my-backup.zip", data, "application/zip")})
    assert r.status_code == 200 and r.headers["hx-redirect"] == "/"
    assert state() == (["Main"], 3, 1) and started == ["pokemon"]
    assert not list(BACKUP_DIR.glob(".upload-*"))
    assert "Restored the backup" in owner.get("/").text                          # summary shown after the reload


def test_restore_upload_rejects_garbage_with_a_clear_message(owner):
    seed(("Keep",), qty=2)
    r = owner.post("/settings/restore", data={"csrf_token": owner.csrf()}, follow_redirects=False,
                   files={"file": ("x.zip", b"not a zip at all", "application/zip")})
    assert r.status_code == 303
    assert "a Spark backup" in owner.settings()                                # (apostrophes are HTML-escaped in the page)
    assert state() == (["Keep"], 2, 1) and not list(BACKUP_DIR.glob(".upload-*"))


def test_restore_is_refused_while_a_download_runs(owner):
    seed(("Keep",), qty=2)
    path = backup.create_backup()
    sync._states["pokemon"] = sync.SyncState(game="pokemon", mode="auto", running=True)
    try:
        owner.post("/settings/restore", data={"csrf_token": owner.csrf()}, follow_redirects=False,
                   files={"file": ("b.zip", path.read_bytes(), "application/zip")})
        assert "Stop it in Settings" in owner.settings()
    finally:
        sync._states.pop("pokemon")


def test_restore_a_saved_backup(owner, monkeypatch):
    seed(("Main",), qty=4)
    path = backup.create_backup()
    seed(("Other",), qty=1)
    monkeypatch.setattr(sync, "start_reindex", lambda game: True)
    r = owner.post(f"/settings/backup/{path.name}/restore", headers={"HX-Request": "true"}, data={"csrf_token": owner.csrf()})
    assert r.headers["hx-redirect"] == "/" and state() == (["Main"], 4, 1)
    assert owner.post("/settings/backup/nope.zip/restore", data={"csrf_token": owner.csrf()}).status_code == 404


def test_backup_routes_require_sign_in(fake_ts):
    from app.main import app
    g = TestClient(app)
    token = re.search(r'name="csrf_token" value="([^"]+)"', g.get("/login").text).group(1)
    for path in ("/settings/backup/download", "/settings/backup/save", "/settings/restore"):
        r = g.post(path, data={"csrf_token": token}, files={"file": ("x.zip", b"x")}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login", path
    assert g.get("/backups/spark-backup-20260101-000000.zip", follow_redirects=False).headers["location"] == "/login"


def test_backup_section_is_in_the_overlay(owner):
    seed()
    html = owner.settings()
    assert "Download backup" in html and "Restore from a backup" in html and 'hx-encoding="multipart/form-data"' in html
