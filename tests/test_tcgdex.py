import asyncio
import json
from pathlib import Path

import httpx

from app.catalog.base import ProviderError
from app.catalog.tcgdex import TCGdexProvider, normalize, normalize_base_url, normalize_brief

RAW = json.loads((Path(__file__).parent / "fixtures" / "swsh3-136.json").read_text())
SET = json.loads((Path(__file__).parent / "fixtures" / "swsh3-set.json").read_text())  # real set payload (trimmed to 4 cards)


def test_normalize_real_response():
    row = normalize(RAW)
    assert (row["source_id"], row["name"], row["number"]) == ("swsh3-136", "Furret", "136")
    assert (row["set_id"], row["set_name"], row["rarity"]) == ("swsh3", "Darkness Ablaze", "Uncommon")
    d = row["data"]
    assert d["supertype"] == "Pokemon" and d["types"] == ["Colorless"] and d["hp"] == 110
    assert d["subtypes"] == ["Stage1"] and d["evolve_from"] == "Sentret" and d["regulation_mark"] == "D"
    assert d["variants"] == ["normal", "reverse"]
    assert d["set_total_official"] == 189 and d["legal_standard"] is False
    assert "pricing" not in d and "variants_detailed" not in d  # value tracking comes later


def test_normalize_brief_from_real_set_payload():
    row = normalize_brief(SET, SET["cards"][1])
    assert (row["source_id"], row["name"], row["number"], row["set_name"]) == ("swsh3-136", "Furret", "136", "Darkness Ablaze")
    assert row["details_loaded"] is False and row["rarity"] is None
    assert row["data"]["series"] == "Sword & Shield" and row["data"]["set_release_date"] == "2020-08-14"
    assert row["data"]["image"] == "https://assets.tcgdex.net/en/swsh/swsh3/136" and row["data"]["set_total_official"] == 189
    assert normalize(RAW)["details_loaded"] is True


def test_normalize_trainer_without_types_or_hp():
    row = normalize({"id": "x-1", "localId": "1", "name": "Potion", "category": "Trainer",
                     "trainerType": "Item", "set": {"id": "x", "name": "X"}})
    assert row["data"]["subtypes"] == ["Item"] and "hp" not in row["data"] and row["data"]["types"] == []


def test_base_url_normalization():
    assert normalize_base_url("http://tcgdex:3000") == "http://tcgdex:3000/v2"
    assert normalize_base_url("http://tcgdex:3000/") == "http://tcgdex:3000/v2"
    assert normalize_base_url("https://api.tcgdex.net/v2") == "https://api.tcgdex.net/v2"


def make_provider(handler, base="http://tcgdex.local:3000"):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return TCGdexProvider(base, "en", concurrency=2, client=client, retry_delay=0)


def test_provider_against_mock_server_with_retry():
    calls = {"card": 0}

    def handler(request: httpx.Request):
        p = request.url.path
        if p == "/v2/en/sets":
            return httpx.Response(200, json=[{"id": "swsh3", "name": "Darkness Ablaze", "cardCount": {"total": 201}}])
        if p == "/v2/en/sets/swsh3":
            return httpx.Response(200, json=SET)
        if p == "/v2/en/cards/swsh3-136":
            calls["card"] += 1
            return httpx.Response(429, headers={"retry-after": "0"}) if calls["card"] == 1 else httpx.Response(200, json=RAW)
        return httpx.Response(404)

    async def go():
        prov = make_provider(handler)
        assert "1 sets" in await prov.ping()
        sets = await prov.list_sets()
        assert sets[0].id == "swsh3" and sets[0].card_count == 201
        rows = await prov.get_set_cards("swsh3")
        assert [r["source_id"] for r in rows] == ["swsh3-135", "swsh3-136", "swsh3-137", "swsh3-201"]
        assert (await prov.get_card("swsh3-136"))["name"] == "Furret"
        try:
            await prov.get_card("nope")
        except ProviderError:
            pass
        else:
            raise AssertionError("expected ProviderError")
        await prov.aclose()

    asyncio.run(go())
    assert calls["card"] == 2  # first was rate-limited, second succeeded


def test_image_url():
    assert TCGdexProvider.image_url(normalize(RAW)["data"], "low") == "https://assets.tcgdex.net/en/swsh/swsh3/136/low.webp"
    assert TCGdexProvider.image_url({}, "high") is None
