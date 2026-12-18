from .. import settings_store
from ..games import GAMES
from .base import ProviderError, SetRef  # noqa: F401
from .tcgdex import (DEFAULT_BASE_URL, TCGdexProvider, default_background_rate, default_concurrency,
                     normalize_base_url)

# Register new catalog sources here; games select one via GameModule.catalog_provider.
PROVIDERS = {"tcgdex": TCGdexProvider}


def _key(game: str, name: str) -> str:
    return f"catalog.{game}.{name}"


def provider_config(db, game_key: str) -> dict:
    """Effective + raw-override settings for a game's catalog source (UI shows both)."""
    url_override = settings_store.get(db, _key(game_key, "base_url"), "") or ""
    lang_override = settings_store.get(db, _key(game_key, "language"), "") or ""
    conc_override = settings_store.get(db, _key(game_key, "concurrency"), "") or ""
    rate_override = settings_store.get(db, _key(game_key, "background_rate"), "") or ""
    base_url = normalize_base_url(url_override) or normalize_base_url(DEFAULT_BASE_URL)
    try:
        rate = float(rate_override)
        if not 0.1 <= rate <= 100:
            raise ValueError
    except ValueError:
        rate = default_background_rate(base_url)
    return {
        "background_rate": rate,
        "background_rate_override": rate_override,
        "default_background_rate": default_background_rate(base_url),
        "default_base_url": normalize_base_url(DEFAULT_BASE_URL),
        "base_url_override": url_override,
        "base_url": base_url,
        "language": lang_override or "en",
        "concurrency": int(conc_override) if conc_override.isdigit() else default_concurrency(base_url),
        "concurrency_override": conc_override,
    }


def build_provider(db, game_key: str):
    cfg = provider_config(db, game_key)
    cls = PROVIDERS[GAMES[game_key].catalog_provider]
    return cls(base_url=cfg["base_url"], language=cfg["language"], concurrency=cfg["concurrency"])
