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
#   async list_set_card_ids(set_id) -> list[str]
#   async get_card(card_id) -> dict          a normalized row (see tcgdex.normalize)
#   async aclose()
#   @staticmethod image_url(data, size) -> str | None     size is "low" or "high"
