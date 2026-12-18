from dataclasses import dataclass, field


@dataclass(frozen=True)
class SearchField:
    """One field of the game's Typesense collection."""
    name: str
    type: str = "string"        # Typesense type: string, string[], int32, ...
    facet: bool = False
    optional: bool = True


@dataclass(frozen=True)
class GameModule:
    """Everything the core app needs to know about a game."""
    key: str
    label: str
    catalog_provider: str = ""                    # key into app.catalog.PROVIDERS
    search_fields: tuple[SearchField, ...] = ()
    query_by: str = "name"
    query_by_weights: str = ""
    # Extra per-entry fields beyond the common ones (condition, finish, language, location, notes)
    entry_fields: tuple[str, ...] = ()
    # Default dashboard widgets for a new library of this game
    default_widgets: tuple[dict, ...] = field(default_factory=tuple)
