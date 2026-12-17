from dataclasses import dataclass, field


@dataclass(frozen=True)
class GameModule:
    """Everything the core app needs to know about a game."""
    key: str
    label: str
    # Typesense: which catalog fields are indexed, and which are facets (filters/charts)
    search_fields: tuple[str, ...] = ()
    facet_fields: tuple[str, ...] = ()
    # Extra per-entry fields beyond the common ones (condition, finish, language, location, notes)
    entry_fields: tuple[str, ...] = ()
    # Default dashboard widgets for a new library of this game
    default_widgets: tuple[dict, ...] = field(default_factory=tuple)
