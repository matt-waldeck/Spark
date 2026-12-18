from dataclasses import dataclass


class ProviderError(Exception):
    """Anything that goes wrong talking to a catalog source (message is user-presentable)."""


@dataclass(frozen=True)
class SetRef:
    id: str
    name: str
    card_count: int | None = None


# A provider implements (duck-typed):
#   async ping() -> str                      human-readable "connected" message, or raises ProviderError
#   async list_sets() -> list[SetRef]
#   async get_set_cards(set_id) -> list[dict]   lightweight rows (details_loaded=False), one request per set
#   async get_card(card_id) -> dict          full row (details_loaded=True), one request per card
#   async aclose()
#   @staticmethod image_url(data, size) -> str | None     size is "low" or "high"
