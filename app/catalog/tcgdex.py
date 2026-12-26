"""TCGdex provider. Works with the public API or a self-hosted tcgdex/server."""
import asyncio
import os
from urllib.parse import urlparse

import httpx

from .. import __version__
from .base import ProviderError, SetRef

DEFAULT_BASE_URL = os.environ.get("TCGDEX_BASE_URL", "https://api.tcgdex.net/v2")
PUBLIC_HOST = "api.tcgdex.net"


def normalize_base_url(url: str) -> str:
    """Accepts 'http://host:3000', 'http://host:3000/', or '.../v2' and returns '.../v2'."""
    url = (url or "").strip().rstrip("/")
    if url and not url.endswith("/v2"):
        url += "/v2"
    return url


def is_valid_url(url: str) -> bool:
    p = urlparse(url)
    return p.scheme in ("http", "https") and bool(p.netloc)


def default_concurrency(base_url: str) -> int:
    # Parallel requests for the fast index phase. A server you host yourself can take much more.
    return 8 if urlparse(base_url).hostname == PUBLIC_HOST else 32


def default_background_rate(base_url: str) -> float:
    """Requests/second for the background details download: ~20,000 cards in about 35 minutes on the public API.
    The download slows itself down automatically if the server answers with rate-limit responses."""
    return 10.0 if urlparse(base_url).hostname == PUBLIC_HOST else 30.0


def normalize_brief(set_raw: dict, card: dict) -> dict:
    """A card as listed inside a set payload (id, number, name, image) -> lightweight index row."""
    cc = set_raw.get("cardCount") or {}
    data = {
        "image": card.get("image"),
        "set_logo": set_raw.get("logo"),
        "set_symbol": set_raw.get("symbol"),
        "set_total_official": cc.get("official"),
        "set_total": cc.get("total"),
        "series": (set_raw.get("serie") or {}).get("name"),
        "set_release_date": set_raw.get("releaseDate"),
    }
    return {
        "source_id": card["id"],
        "name": card.get("name") or card["id"],
        "set_id": set_raw.get("id"),
        "set_name": set_raw.get("name"),
        "number": card.get("localId"),
        "rarity": None,
        "data": {k: v for k, v in data.items() if v is not None},
        "details_loaded": False,
    }


def normalize(raw: dict) -> dict:
    """Full TCGdex card JSON -> Spark catalog row. Pricing is intentionally not stored yet."""
    s = raw.get("set") or {}
    legal = raw.get("legal") or {}
    subtypes = [x for x in (raw.get("stage"), raw.get("suffix"), raw.get("trainerType"), raw.get("energyType")) if x]
    data = {
        "supertype": raw.get("category"),
        "types": raw.get("types") or [],
        "subtypes": subtypes,
        "hp": raw.get("hp"),
        "stage": raw.get("stage"),
        "evolve_from": raw.get("evolveFrom"),
        "illustrator": raw.get("illustrator"),
        "dex_ids": raw.get("dexId") or [],
        "regulation_mark": raw.get("regulationMark"),
        "retreat": raw.get("retreat"),
        "variants": [k for k, v in (raw.get("variants") or {}).items() if v],
        "legal_standard": legal.get("standard"),
        "legal_expanded": legal.get("expanded"),
        "description": raw.get("description"),
        "attacks": raw.get("attacks") or [],
        "abilities": raw.get("abilities") or [],
        "effect": raw.get("effect"),
        "weaknesses": raw.get("weaknesses") or [],
        "resistances": raw.get("resistances") or [],
        "image": raw.get("image"),
        "set_logo": s.get("logo"),
        "set_symbol": s.get("symbol"),
        "set_total_official": (s.get("cardCount") or {}).get("official"),
        "set_total": (s.get("cardCount") or {}).get("total"),
        "updated": raw.get("updated"),
    }
    data = {k: v for k, v in data.items() if v is not None}
    return {
        "source_id": raw["id"],
        "name": raw.get("name") or raw["id"],
        "set_id": s.get("id"),
        "set_name": s.get("name"),
        "number": raw.get("localId"),
        "rarity": raw.get("rarity"),
        "data": data,
        "details_loaded": True,
    }


class TCGdexProvider:
    key = "tcgdex"
    label = "TCGdex"

    def __init__(self, base_url: str = DEFAULT_BASE_URL, language: str = "en", concurrency: int | None = None,
                 client: httpx.AsyncClient | None = None, retry_delay: float = 1.0):
        self.base = normalize_base_url(base_url) or DEFAULT_BASE_URL
        self.lang = language or "en"
        self._sem = asyncio.Semaphore(concurrency or default_concurrency(self.base))
        self._retry_delay = retry_delay
        self.max_attempts = 5            # on-demand lookups lower this so a down server fails fast
        self.throttled_count = 0          # times the server told us to slow down (429/503)
        self._client = client or httpx.AsyncClient(
            timeout=30, follow_redirects=True, headers={"User-Agent": f"Spark/{__version__}"})

    def set_concurrency(self, n: int) -> None:
        self._sem = asyncio.Semaphore(max(1, n))

    async def aclose(self):
        await self._client.aclose()

    def _url(self, path: str) -> str:
        return f"{self.base}/{self.lang}/{path.lstrip('/')}"

    async def _get_json(self, path: str):
        url, delay = self._url(path), self._retry_delay
        last = ""
        for attempt in range(self.max_attempts):
            try:
                async with self._sem:
                    r = await self._client.get(url)
            except httpx.HTTPError as e:
                last = f"{type(e).__name__}: {e}"
            else:
                if r.status_code == 200:
                    try:
                        return r.json()
                    except ValueError as e:
                        raise ProviderError(f"{url} did not return JSON") from e
                if r.status_code == 404:
                    raise ProviderError(f"Not found: {url}")
                last = f"HTTP {r.status_code}"
                if r.status_code in (429, 503):
                    self.throttled_count += 1
                if r.status_code not in (429, 500, 502, 503, 504):
                    break
                retry_after = r.headers.get("retry-after")
                if retry_after and retry_after.isdigit():
                    delay = max(delay, min(int(retry_after), 60))
            if attempt < self.max_attempts - 1:
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)
        raise ProviderError(f"Could not fetch {url} ({last})")

    async def ping(self) -> str:
        sets = await self._get_json("sets")
        if not isinstance(sets, list):
            raise ProviderError("Unexpected response from the catalog source (is the URL correct?)")
        return f"Connected to {self.base} — {len(sets)} sets available"

    async def list_sets(self) -> list[SetRef]:
        data = await self._get_json("sets")
        return [SetRef(id=s["id"], name=s.get("name") or s["id"], card_count=(s.get("cardCount") or {}).get("total"))
                for s in data]

    async def get_set_cards(self, set_id: str) -> list[dict]:
        """One request per set: every card's id, number, name and image (lightweight index rows)."""
        data = await self._get_json(f"sets/{set_id}")
        return [normalize_brief(data, c) for c in (data.get("cards") or [])]

    async def get_card(self, card_id: str) -> dict:
        return normalize(await self._get_json(f"cards/{card_id}"))

    @staticmethod
    def logo_url(base: str | None) -> str | None:
        return f"{base}.webp" if base else None

    @staticmethod
    def image_url(data: dict, size: str) -> str | None:
        base = (data or {}).get("image")
        if not base:
            return None
        return f"{base}/{'high' if size == 'high' else 'low'}.webp"
