import json
from pathlib import Path

import httpx

from app.catalog.tcgdex import TCGdexProvider

FIX = Path(__file__).parent / "fixtures"
RAW = json.loads((FIX / "swsh3-136.json").read_text())
SET = json.loads((FIX / "swsh3-set.json").read_text())


def mock_provider(counts=None, fail=False):
    counts = counts if counts is not None else {"card": 0}

    def handler(request):
        p = request.url.path
        if fail:
            return httpx.Response(500)
        if p == "/v2/en/sets":
            return httpx.Response(200, json=[{"id": "swsh3", "name": "Darkness Ablaze"}])
        if p == "/v2/en/sets/swsh3":
            return httpx.Response(200, json=SET)
        if p.startswith("/v2/en/cards/"):
            counts["card"] = counts.get("card", 0) + 1
            cid = p.rsplit("/", 1)[1]
            return httpx.Response(200, json={**RAW, "id": cid, "localId": cid.split("-")[1], "name": f"Card {cid}"})
        return httpx.Response(404)
    return TCGdexProvider("http://x", "en", concurrency=2, retry_delay=0,
                          client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
