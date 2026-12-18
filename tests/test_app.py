import asyncio
import json
from pathlib import Path

import httpx
import pytest

from app import images, search, settings_store
from app.catalog import sync
from app.catalog.tcgdex import TCGdexProvider
from app.db import SessionLocal
from app.models import CatalogCard
from sqlalchemy import func, select

RAW = json.loads((Path(__file__).parent / "fixtures" / "swsh3-136.json").read_text())


def mock_provider():
    def handler(request):
        p = request.url.path
        if p == "/v2/en/sets":
            return httpx.Response(200, json=[{"id": "swsh3", "name": "Darkness Ablaze"}])
        if p == "/v2/en/sets/swsh3":
            return httpx.Response(200, json={"cards": [{"id": "swsh3-136"}]})
        if p == "/v2/en/cards/swsh3-136":
            return httpx.Response(200, json=RAW)
        return httpx.Response(404)
    return TCGdexProvider("http://x", "en", concurrency=2, retry_delay=0,
                          client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def card_count():
    with SessionLocal() as db:
        return db.scalar(select(func.count(CatalogCard.id)))


def test_sync_stores_indexes_and_is_incremental(fake_ts, monkeypatch):
    monkeypatch.setattr(sync, "build_provider", lambda db, game: mock_provider())
    state = sync.SyncState(game="pokemon", running=True)
    asyncio.run(sync._run("pokemon", False, state))
    assert state.error == "" and state.cards_added == 1 and state.sets_done == 1
    assert card_count() == 1
    doc = fake_ts.data["cards_pokemon"]["docs"]["swsh3-136"]
    assert doc["name"] == "Furret" and doc["types"] == ["Colorless"] and doc["hp"] == 110 and "image" not in doc

    state2 = sync.SyncState(game="pokemon", running=True)
    asyncio.run(sync._run("pokemon", False, state2))
    assert state2.cards_added == 0 and card_count() == 1            # incremental: nothing new

    state3 = sync.SyncState(game="pokemon", running=True)
    asyncio.run(sync._run("pokemon", True, state3))
    assert state3.cards_added == 1 and card_count() == 1            # full refresh updates in place, no duplicates
    with SessionLocal() as db:
        assert settings_store.get(db, "catalog.pokemon.last_sync")


def test_sync_survives_typesense_outage(monkeypatch):
    def boom(timeout=5):
        raise ConnectionError("typesense down")
    monkeypatch.setattr(search, "client", boom)
    monkeypatch.setattr(sync, "build_provider", lambda db, game: mock_provider())
    with SessionLocal() as db:
        db.query(CatalogCard).delete()
        db.commit()
    state = sync.SyncState(game="pokemon", running=True)
    asyncio.run(sync._run("pokemon", False, state))
    assert card_count() == 1 and "Search index unavailable" in state.warning and state.error == ""


def test_reindex_rebuilds_from_database(fake_ts):
    assert search.reindex_all("pokemon") == 1
    assert "swsh3-136" in fake_ts.data["cards_pokemon"]["docs"]
    fake_ts.data.clear()
    search.reindex_if_needed("pokemon")                              # restore scenario: index missing
    assert search.num_documents("pokemon") == 1


def test_filter_building():
    fb = search._filter_by("pokemon", {"types": "Fire", "rarity": "", "set_name": "Base `Set`", "evil": "x"})
    assert fb == "types:=[`Fire`] && set_name:=[`Base Set`]"


def test_catalog_search_page_and_fallback(owner, fake_ts):
    search.reindex_all("pokemon")
    html = owner.get("/catalog/results?game=pokemon&q=furr&types=Colorless").text
    assert "Furret" in html and "/img/pokemon/low/swsh3-136" in html
    sent = fake_ts.searches[-1]
    assert sent["query_by"] == "name,number,set_name" and sent["filter_by"] == "types:=[`Colorless`]"
    assert "Colorless" in owner.get("/catalog").text                  # filter dropdown populated from facets

    fake_ts.data.clear()                                              # index disappears -> DB fallback keeps working
    html = owner.get("/catalog/results?game=pokemon&q=furr").text
    assert "Furret" in html and "basic search" in html


def test_catalog_requires_login(fake_ts):
    from fastapi.testclient import TestClient
    from app.main import app
    r = TestClient(app).get("/catalog", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_image_cached_after_first_view(owner, monkeypatch):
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
    assert hits["n"] == 1
    assert images.cache_stats()[0] == 1
    assert owner.get("/img/pokemon/low/does-not-exist").status_code == 404
    assert owner.get("/img/pokemon/huge/swsh3-136").status_code == 404


def test_settings_page_and_source_config(owner):
    html = owner.get("/settings").text
    assert "Catalog source URL" in html and "TCGdex" in html and "Image cache" in html

    owner.post("/settings/catalog/pokemon/config", follow_redirects=False,
               data={"csrf_token": owner.csrf(), "base_url": "http://tcgdex.local:3000", "language": "fr", "concurrency": "12"})
    with SessionLocal() as db:
        from app.catalog import build_provider, provider_config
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
    assert "Connection failed: connection refused" in owner.get("/settings").text


def test_sync_endpoints_run_in_background(owner, monkeypatch):
    monkeypatch.setattr(sync, "build_provider", lambda db, game: mock_provider())
    r = owner.post("/settings/catalog/pokemon/sync", data={"csrf_token": owner.csrf()}, follow_redirects=False)
    assert r.status_code == 303
    assert "sync-pokemon" in owner.get("/settings/catalog/pokemon/progress").text
