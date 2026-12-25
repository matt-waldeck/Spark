from dataclasses import dataclass, field

DEFAULT_CONDITIONS = ("Near Mint", "Lightly Played", "Moderately Played", "Heavily Played", "Damaged")
DEFAULT_LANGUAGES = ("English", "Japanese", "German", "French", "Spanish", "Italian", "Portuguese", "Korean", "Chinese")


@dataclass(frozen=True)
class SearchField:
    """One field of the game's Typesense collection."""
    name: str
    type: str = "string"        # Typesense type: string, string[], int32, ...
    facet: bool = False
    optional: bool = True


@dataclass(frozen=True)
class EntryField:
    """A game-specific field on a collection entry (stored in Entry.extra)."""
    name: str
    label: str
    kind: str = "text"          # text | select | checkbox
    options: tuple[str, ...] = ()
    depends_on: str = ""        # only kept when this other entry field is set (e.g. grade only if graded)


@dataclass(frozen=True)
class GameModule:
    """Everything the core app needs to know about a game."""
    key: str
    label: str
    catalog_provider: str = ""                    # key into app.catalog.PROVIDERS
    search_fields: tuple[SearchField, ...] = ()
    query_by: str = "name"
    query_by_weights: str = ""
    # Extra per-entry fields beyond the common ones (quantity, finish, condition, language, location, acquired, notes)
    entry_fields: tuple[EntryField, ...] = ()
    conditions: tuple[str, ...] = DEFAULT_CONDITIONS
    languages: tuple[str, ...] = DEFAULT_LANGUAGES
    # Catalog variant key -> label shown as the card's "finish" (in display order)
    variant_labels: dict = field(default_factory=dict)
    # Default dashboard widgets for a new library of this game
    default_widgets: tuple[dict, ...] = field(default_factory=tuple)
    detail_fields: tuple = ()   # (card data key, label) pairs shown in the card popup

    def finish_options(self, card_data: dict | None) -> list[str]:
        """The finishes this particular card exists in (falls back to every finish the game has)."""
        keys = (card_data or {}).get("variants") or []
        labels = [self.variant_labels.get(k, k) for k in keys]
        return labels or list(self.variant_labels.values())
