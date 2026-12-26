import asyncio
import json
from pathlib import Path

import httpx
import pytest
import typesense
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import images, search, settings_store
from app.catalog import sync
from app.catalog.tcgdex import TCGdexProvider, normalize
from app.db import SessionLocal
from app.main import app
from app.models import CatalogCard

FIX = Path(__file__).parent / "fixtures"
RAW = json.loads((FIX / "swsh3-136.json").read_text())
SET = json.loads((FIX / "swsh3-set.json").read_text())


def mock_provider(counts):
    def handler(request):
        p = request.url.path
        if p == "/v2/en/sets":
            counts["sets"] += 1
            return httpx.Response(200, json=[{"id": "swsh3", "name": "Darkness Ablaze"}])
        if p == "/v2/en/sets/swsh3":
            counts["set_detail"] += 1
            return httpx.Response(200, json=SET)
        if p.startswith("/v2/en/cards/"):
            counts["card"] += 1
            cid = p.rsplit("/", 1)[1]
            return httpx.Response(200, json={**RAW, "id": cid, "localId": cid.split("-")[1]})
        return httpx.Response(404)
    return TCGdexProvider("http://x", "en", concurrency=2, retry_delay=0,
                          client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def rows():
    with SessionLocal() as db:
        return {c.source_id: c for c in db.scalars(select(CatalogCard))}


def wipe_catalog():
    from app.models import Entry
    with SessionLocal() as db:
        db.query(Entry).delete()                    # entries reference catalog cards
        db.query(CatalogCard).delete()
        db.commit()


@pytest.fixture
def clean_catalog():
    wipe_catalog()
    yield


@pytest.fixture
def seeded(fake_ts):
    """One fully-detailed Furret in the catalog and the (fake) search index."""
    wipe_catalog()
    with SessionLocal() as db:
        r = normalize(RAW)
        db.add(CatalogCard(game="pokemon", **r))
        db.commit()
    search.reindex_all("pokemon")


def run(mode, counts, monkeypatch):
    monkeypatch.setattr(sync, "build_provider", lambda db, game: mock_provider(counts))
    state = sync.SyncState(game="pokemon", mode=mode, running=True)
    asyncio.run(sync._run("pokemon", mode, state))
    return state


def test_default_sync_is_lightweight_then_details_on_demand(fake_ts, clean_catalog, monkeypatch):
    counts = {"sets": 0, "set_detail": 0, "card": 0}

    # 1. index: one request per set, ZERO per-card requests
    st = run("index", counts, monkeypatch)
    assert st.error == "" and st.cards_added == 4 and st.total == 1 and st.unit == "sets"
    assert counts == {"sets": 1, "set_detail": 1, "card": 0}
    r = rows()
    assert len(r) == 4 and not any(c.details_loaded for c in r.values()) and r["swsh3-136"].rarity is None
    doc = fake_ts.data["cards_pokemon"]["docs"]["swsh3-136"]
    assert doc["name"] == "Furret" and doc["series"] == "Sword & Shield" and "types" not in doc

    # 2. running it again adds nothing
    assert run("index", counts, monkeypatch).cards_added == 0 and counts["card"] == 0

    # 3. on-demand: only the requested card is downloaded; index-only fields survive the merge
    monkeypatch.setattr(sync, "build_provider", lambda db, game: mock_provider(counts))
    assert asyncio.run(sync.fetch_details("pokemon", ["swsh3-136"])) == 1
    assert counts["card"] == 1
    r = rows()
    assert r["swsh3-136"].details_loaded and r["swsh3-136"].rarity == "Uncommon" and r["swsh3-136"].data["types"] == ["Colorless"]
    assert r["swsh3-136"].data["series"] == "Sword & Shield"
    assert sum(c.details_loaded for c in r.values()) == 1
    assert fake_ts.data["cards_pokemon"]["docs"]["swsh3-136"]["types"] == ["Colorless"]
    assert asyncio.run(sync.fetch_details("pokemon", ["swsh3-136"])) == 0 and counts["card"] == 1  # already loaded

    # 4. index never downgrades a full row
    run("index", counts, monkeypatch)
    assert rows()["swsh3-136"].details_loaded

    # 5. opt-in "download everything": only the 3 missing cards
    st = run("details", counts, monkeypatch)
    assert st.total == 3 and st.cards_added == 3 and counts["card"] == 4
    assert all(c.details_loaded for c in rows().values())

    # 6. refresh re-downloads all 4
    st = run("refresh", counts, monkeypatch)
    assert st.total == 4 and counts["card"] == 8 and len(rows()) == 4
    with SessionLocal() as db:
        assert settings_store.get(db, "catalog.pokemon.last_sync")


def test_sync_survives_typesense_outage(clean_catalog, monkeypatch):
    def boom(timeout=5):
        raise ConnectionError("typesense down")
    monkeypatch.setattr(search, "client", boom)
    st = run("index", {"sets": 0, "set_detail": 0, "card": 0}, monkeypatch)
    assert len(rows()) == 4 and "Search index unavailable" in st.warning and st.error == ""


def test_reindex_rebuilds_from_database(seeded, fake_ts):
    assert search.reindex_all("pokemon") == 1
    fake_ts.data.clear()
    search.reindex_if_needed("pokemon")                    # restore scenario: index missing
    assert search.num_documents("pokemon") == 1


def test_schema_change_triggers_reindex(seeded, monkeypatch):
    calls = []
    real = search.reindex_all
    monkeypatch.setattr(search, "reindex_all", lambda g, progress=None: calls.append(g) or real(g, progress))
    search.reindex_if_needed("pokemon")
    assert calls == []                                      # fingerprint + count match: nothing to do
    with SessionLocal() as db:
        settings_store.set_many(db, **{"search.pokemon.schema": "stale"})
    search.reindex_if_needed("pokemon")
    assert calls == ["pokemon"]


def test_unauthorized_key_gives_actionable_message(monkeypatch):
    def deny(timeout=5):
        raise typesense.exceptions.RequestUnauthorized("Forbidden")
    monkeypatch.setattr(search, "client", deny)
    ok, msg = search.health()
    assert not ok and "API key" in msg and "Restart the container" in msg


def test_filter_building():
    fb = search._filter_by("pokemon", {"types": "Fire", "rarity": "", "set_name": "Base `Set`", "series": "Sword & Shield", "evil": "x"})
    assert fb == "types:=[`Fire`] && set_name:=[`Base Set`] && series:=[`Sword & Shield`]"


def test_catalog_search_page_and_fallback(owner, seeded, fake_ts):
    html = owner.get("/catalog/results?game=pokemon&q=furr&types=Colorless").text
    assert "Furret" in html and "/img/pokemon/low/swsh3-136" in html
    sent = fake_ts.searches[-1]
    assert sent["query_by"] == "name,number,set_name" and sent["filter_by"] == "types:=[`Colorless`]"
    page = owner.get("/catalog").text
    assert "Colorless" in page and "Series" in page

    fake_ts.data.clear()                                   # index disappears -> DB fallback keeps working
    html = owner.get("/catalog/results?game=pokemon&q=furr").text
    assert "Furret" in html and "basic search" in html


def test_catalog_page_explains_partial_details(owner, clean_catalog, monkeypatch):
    run("index", {"sets": 0, "set_detail": 0, "card": 0}, monkeypatch)
    page = owner.get("/catalog").text
    assert "0 of 4" in page and "Type, rarity and HP filters" in page


def test_catalog_requires_login(fake_ts):
    from fastapi.testclient import TestClient
    from app.main import app
    r = TestClient(app).get("/catalog", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_image_cached_after_first_view(owner, seeded, monkeypatch):
    hits = {"n": 0}

    def handler(request):
        hits["n"] += 1
        assert str(request.url) == "https://assets.tcgdex.net/en/swsh/swsh3/136/low.webp"
        return httpx.Response(200, content=b"RIFFfakewebp", headers={"content-type": "image/webp"})

    monkeypatch.setattr(images, "http_client_factory", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    images.clear_cache()
    for _ in range(2):
        r = owner.get("/img/pokemon/low/swsh3-136")
        assert r.status_code == 200 and r.headers["content-type"] == "image/webp" and r.content == b"RIFFfakewebp"
    assert hits["n"] == 1 and images.cache_stats()[0] == 1
    assert owner.get("/img/pokemon/low/does-not-exist").status_code == 404
    assert owner.get("/img/pokemon/huge/swsh3-136").status_code == 404


def test_index_rows_have_images_too(owner, clean_catalog, monkeypatch):
    run("index", {"sets": 0, "set_detail": 0, "card": 0}, monkeypatch)       # lightweight rows only
    monkeypatch.setattr(images, "http_client_factory", lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"x", headers={"content-type": "image/webp"}))))
    assert owner.get("/img/pokemon/low/swsh3-137").status_code == 200


def test_settings_page_and_source_config(owner):
    html = owner.settings()
    assert "Catalog source URL" in html and "TCGdex" in html and "Image cache" in html
    assert "Download all card details" in html and "with full details" in html

    owner.post("/settings/catalog/pokemon/config", follow_redirects=False,
               data={"csrf_token": owner.csrf(), "base_url": "http://tcgdex.local:3000", "language": "fr", "concurrency": "12"})
    from app.catalog import build_provider, provider_config
    with SessionLocal() as db:
        cfg = provider_config(db, "pokemon")
        assert cfg["base_url"] == "http://tcgdex.local:3000/v2" and cfg["language"] == "fr" and cfg["concurrency"] == 12
        prov = build_provider(db, "pokemon")
        assert prov.base == "http://tcgdex.local:3000/v2" and prov.lang == "fr"

    owner.post("/settings/catalog/pokemon/config", follow_redirects=False,
               data={"csrf_token": owner.csrf(), "base_url": "ftp://nope", "language": "", "concurrency": ""})
    with SessionLocal() as db:
        assert provider_config(db, "pokemon")["base_url"] == "http://tcgdex.local:3000/v2"  # invalid input rejected

    owner.post("/settings/catalog/pokemon/config", follow_redirects=False,
               data={"csrf_token": owner.csrf(), "base_url": "", "language": "", "concurrency": ""})
    with SessionLocal() as db:
        assert provider_config(db, "pokemon")["base_url"] == "https://api.tcgdex.net/v2"    # blank = public default


def test_test_connection_reports_failure(owner, monkeypatch):
    class Dead:
        async def ping(self):
            from app.catalog.base import ProviderError
            raise ProviderError("connection refused")
        async def aclose(self): pass
    import app.routes_catalog as rc
    monkeypatch.setattr(rc, "build_provider", lambda db, game: Dead())
    owner.post("/settings/catalog/pokemon/test", data={"csrf_token": owner.csrf()}, follow_redirects=False)
    assert "Connection failed: connection refused" in owner.settings()


def test_sync_endpoint_validates_mode_and_runs(owner, clean_catalog, monkeypatch):
    monkeypatch.setattr(sync, "build_provider", lambda db, game: mock_provider({"sets": 0, "set_detail": 0, "card": 0}))
    bad = owner.post("/settings/catalog/pokemon/sync", data={"csrf_token": owner.csrf(), "mode": "nuke"}, follow_redirects=False)
    assert bad.status_code == 400
    ok = owner.post("/settings/catalog/pokemon/sync", data={"csrf_token": owner.csrf(), "mode": "index"}, follow_redirects=False)
    assert ok.status_code == 303
    assert "sync-pokemon" in owner.get("/settings/catalog/pokemon/progress").text


# ---------------- first-library bootstrap & throttled background download ----------------
def test_limiter_spaces_requests():
    import time
    async def go():
        lim = sync._Limiter(100)             # 10 ms apart
        t = time.monotonic()
        await asyncio.gather(*(lim.wait() for _ in range(11)))
        return time.monotonic() - t
    assert asyncio.run(go()) >= 0.09


def test_auto_mode_fast_index_then_throttled_details(fake_ts, clean_catalog, monkeypatch):
    counts = {"sets": 0, "set_detail": 0, "card": 0}
    monkeypatch.setattr(sync, "provider_config", lambda db, game: {"background_rate": 500.0})
    with SessionLocal() as db:
        settings_store.set_many(db, **{"catalog.pokemon.background": "1"})
    st = run("auto", counts, monkeypatch)
    assert st.error == "" and st.index_added == 4 and st.rate == 500.0
    assert st.total == 4 and st.done == 4 and counts["card"] == 4          # phase 2 covered every card
    assert all(c.details_loaded for c in rows().values())
    with SessionLocal() as db:
        assert settings_store.get(db, "catalog.pokemon.background") == "0"  # finished: no more auto-resume


def test_stop_keeps_progress_and_flag(fake_ts, clean_catalog, monkeypatch):
    counts = {"sets": 0, "set_detail": 0, "card": 0}
    monkeypatch.setattr(sync, "provider_config", lambda db, game: {"background_rate": 0.4})  # chunk size 1
    monkeypatch.setattr(sync, "THROTTLED_CHUNK", 1)
    with SessionLocal() as db:
        settings_store.set_many(db, **{"catalog.pokemon.background": "1"})
    state = sync.SyncState(game="pokemon", mode="auto", running=True)
    real_fetch = sync._fetch_card
    async def stop_after_first(provider, cid, st, limiter=None):
        out = await real_fetch(provider, cid, st, limiter)
        st.cancel = True
        return out
    monkeypatch.setattr(sync, "_fetch_card", stop_after_first)
    monkeypatch.setattr(sync, "build_provider", lambda db, game: mock_provider(counts))
    asyncio.run(sync._run("pokemon", "auto", state))
    assert sum(c.details_loaded for c in rows().values()) == 1 and "Stopped" in state.message
    with SessionLocal() as db:
        assert settings_store.get(db, "catalog.pokemon.background") == "1"  # a crash/stop mid-way resumes next start


def test_stop_and_resume_routes(owner, monkeypatch):
    sync._states["pokemon"] = sync.SyncState(game="pokemon", mode="auto", running=True)
    owner.post("/settings/catalog/pokemon/stop", data={"csrf_token": owner.csrf()}, follow_redirects=False)
    assert sync.get_state("pokemon").cancel is True
    with SessionLocal() as db:
        assert settings_store.get(db, "catalog.pokemon.background") == "0"
    sync._states.pop("pokemon")
    calls = []
    monkeypatch.setattr(sync, "start_sync", lambda game, mode="index": calls.append((game, mode)) or True)
    owner.post("/settings/catalog/pokemon/resume", data={"csrf_token": owner.csrf()}, follow_redirects=False)
    assert calls == [("pokemon", "auto")]
    with SessionLocal() as db:
        assert settings_store.get(db, "catalog.pokemon.background") == "1"


def test_first_library_of_a_game_starts_catalog_setup_once(owner, monkeypatch):
    from app.models import Library
    with SessionLocal() as db:
        db.query(Library).delete()
        db.execute(__import__("sqlalchemy").text("DELETE FROM settings WHERE key LIKE 'catalog.pokemon.b%'"))
        db.commit()
    calls = []
    monkeypatch.setattr(sync, "start_sync", lambda game, mode="index": calls.append((game, mode)) or True)

    owner.post("/settings/libraries", data={"csrf_token": owner.csrf(), "name": "Main", "game": "pokemon"}, follow_redirects=False)
    assert calls == [("pokemon", "auto")]
    assert "Setting up the Pokémon TCG catalog in the background" in owner.settings()
    with SessionLocal() as db:
        assert settings_store.get(db, "catalog.pokemon.background") == "1"

    owner.post("/settings/libraries", data={"csrf_token": owner.csrf(), "name": "Second", "game": "pokemon"}, follow_redirects=False)
    assert calls == [("pokemon", "auto")]                                   # not again for the 2nd library

    with SessionLocal() as db:
        db.query(Library).delete()
        db.commit()
    owner.post("/settings/libraries", data={"csrf_token": owner.csrf(), "name": "Again", "game": "pokemon"}, follow_redirects=False)
    assert calls == [("pokemon", "auto")]                                   # deleting + recreating doesn't restart it


def test_resume_background_at_startup(monkeypatch):
    with SessionLocal() as db:
        settings_store.set_many(db, **{"catalog.pokemon.background": "1"})
    calls = []
    monkeypatch.setattr(sync, "start_sync", lambda game, mode="index": calls.append((game, mode)) or True)
    asyncio.run(sync.resume_background())
    assert calls == [("pokemon", "auto")]
    with SessionLocal() as db:
        settings_store.set_many(db, **{"catalog.pokemon.background": "0"})
    calls.clear()
    asyncio.run(sync.resume_background())
    assert calls == []


def test_background_rate_config(owner):
    from app.catalog import provider_config
    with SessionLocal() as db:
        rate = provider_config(db, "pokemon")["background_rate"]
        assert rate == 10.0
        assert 25000 / rate < 3600                                           # a ~25k-card catalog finishes in under an hour
    owner.post("/settings/catalog/pokemon/config", follow_redirects=False,
               data={"csrf_token": owner.csrf(), "base_url": "http://tcgdex.local:3000", "language": "", "concurrency": "", "background_rate": ""})
    with SessionLocal() as db:
        assert provider_config(db, "pokemon")["background_rate"] == 30.0    # own server default
    owner.post("/settings/catalog/pokemon/config", follow_redirects=False,
               data={"csrf_token": owner.csrf(), "base_url": "", "language": "", "concurrency": "", "background_rate": "0.5"})
    with SessionLocal() as db:
        assert provider_config(db, "pokemon")["background_rate"] == 0.5
    owner.post("/settings/catalog/pokemon/config", follow_redirects=False,
               data={"csrf_token": owner.csrf(), "base_url": "", "language": "", "concurrency": "", "background_rate": "9999"})
    with SessionLocal() as db:
        assert provider_config(db, "pokemon")["background_rate"] == 0.5     # rejected, previous value kept
    owner.post("/settings/catalog/pokemon/config", follow_redirects=False,
               data={"csrf_token": owner.csrf(), "base_url": "", "language": "", "concurrency": "", "background_rate": ""})


def test_catalog_page_shows_running_download(owner, monkeypatch):
    sync._states["pokemon"] = sync.SyncState(game="pokemon", mode="auto", running=True, phase="Downloading card details (background, throttled)",
                                             total=20000, done=500, unit="cards", rate=2.0)
    try:
        html = owner.get("/catalog").text
        assert "Setting up catalog" in html and "500/20000 cards" in html and "remaining" in html and "Stop" in html
    finally:
        sync._states.pop("pokemon")


def test_limiter_slows_down_when_throttled_and_recovers():
    lim = sync._Limiter(10.0)
    lim.report(True)
    assert lim.rate == 5.0
    for _ in range(10):
        lim.report(True)
    assert lim.rate == lim.floor == 1.0                                       # never below the floor
    for _ in range(25 * 20):
        lim.report(False)
    assert lim.rate == 10.0                                                   # recovers to the configured rate, no further


def test_background_phase_backs_off_on_429(fake_ts, clean_catalog, monkeypatch):
    seen = {"n": 0}

    def handler(request):
        p = request.url.path
        if p == "/v2/en/sets":
            return httpx.Response(200, json=[{"id": "swsh3", "name": "Darkness Ablaze"}])
        if p == "/v2/en/sets/swsh3":
            return httpx.Response(200, json=SET)
        seen["n"] += 1
        if seen["n"] <= 2:
            return httpx.Response(429, headers={"retry-after": "0"})
        cid = p.rsplit("/", 1)[1]
        return httpx.Response(200, json={**RAW, "id": cid, "localId": cid.split("-")[1]})

    monkeypatch.setattr(sync, "provider_config", lambda db, game: {"background_rate": 400.0})
    monkeypatch.setattr(sync, "build_provider", lambda db, game: TCGdexProvider(
        "http://x", "en", retry_delay=0, client=httpx.AsyncClient(transport=httpx.MockTransport(handler))))
    state = sync.SyncState(game="pokemon", mode="auto", running=True)
    asyncio.run(sync._run("pokemon", "auto", state))
    assert state.error == "" and all(c.details_loaded for c in rows().values())   # retried through the 429s
    assert state.rate < 400.0                                                      # and slowed down because of them


def test_card_popup(owner, seeded):
    r = owner.get("/cards/pokemon/swsh3-136")
    assert r.status_code == 200
    assert "Furret" in r.text and "Tail Smash" in r.text and "/img/pokemon/high/swsh3-136" in r.text
    assert owner.get("/cards/pokemon/nope").status_code == 404


def test_card_popup_guest_privacy(owner, seeded):
    from app.models import Entry, Library
    with SessionLocal() as db:
        lib = Library(name="Secret box", game="pokemon", guest_visible=False)
        db.add(lib)
        db.flush()
        card = db.query(CatalogCard).filter_by(source_id="swsh3-136").one()
        db.add(Entry(library_id=lib.id, catalog_card_id=card.id, location="Hidden shelf"))
        db.commit()
        lib_id = lib.id
    guest = TestClient(app)
    r = guest.get("/cards/pokemon/swsh3-136")
    assert "Secret box" not in r.text and "Hidden shelf" not in r.text
    with SessionLocal() as db:
        db.get(Library, lib_id).guest_visible = True
        db.commit()
    r = guest.get(f"/cards/pokemon/swsh3-136?library={lib_id}")
    assert r.status_code == 200 and "Secret box" in r.text and "Hidden shelf" not in r.text
    with SessionLocal() as db:
        db.delete(db.get(Library, lib_id))
        db.commit()


def test_sets_progress_and_checklist(owner, seeded):
    from app.models import Entry, Library
    with SessionLocal() as db:
        lib = Library(name="Sets box", game="pokemon", guest_visible=True)
        db.add(lib)
        db.commit()
        lib_id = lib.id
    base = f"/library/{lib_id}/sets"
    assert "Darkness Ablaze" in owner.get(base).text
    assert "Furret" in owner.get(f"{base}/swsh3?show=missing").text
    with SessionLocal() as db:
        card = db.query(CatalogCard).filter_by(source_id="swsh3-136").one()
        db.add(Entry(library_id=lib_id, catalog_card_id=card.id, quantity=3, finish="Normal"))
        db.add(Entry(library_id=lib_id, catalog_card_id=card.id, quantity=1, finish="Reverse Holo"))
        db.commit()
    assert "1 / " in owner.get(base).text           # two finishes of one number count once
    assert "×4" in owner.get(f"{base}/swsh3?show=owned").text
    assert "Furret" not in owner.get(f"{base}/swsh3?show=missing").text
    assert owner.get(f"{base}/nope").status_code == 404
    guest = TestClient(app).get(base, follow_redirects=False)
    assert guest.status_code != 200
    with SessionLocal() as db:
        db.delete(db.get(Library, lib_id))
        db.commit()


def test_set_toggles():
    from app import sets

    def slot(secret, finishes, have, qty):
        return sets.Slot(None, secret, finishes, set(have), qty)

    s = {"slots": [slot(False, ["Normal", "Reverse Holo"], ["Normal"], 2), slot(False, ["Holo"], [], 0),
                   slot(True, ["Holo"], [], 0)]}
    assert [sets.progress(s, False, None)[k] for k in ("owned", "total", "secret_on")] == [1, 2, False]
    assert [sets.progress(s, True, None)[k] for k in ("owned", "total")] == [1, 3]
    s["slots"][2] = slot(True, ["Holo"], ["Holo"], 1)
    assert [sets.progress(s, False, None)[k] for k in ("owned", "total", "secret_on")] == [2, 3, True]
    assert sets.progress(s, False, "0")["total"] == 2      # can still be switched off
