from .base import GameModule

POKEMON = GameModule(
    key="pokemon",
    label="Pokémon TCG",
    search_fields=("name", "set_name", "number", "subtypes"),
    facet_fields=("types", "supertype", "set_name", "rarity", "subtypes"),
    entry_fields=("graded", "grading_company", "grade"),
    default_widgets=(
        {"id": "total_cards", "type": "stat", "title": "Total cards", "x": 0, "y": 0, "w": 3, "h": 2},
        {"id": "unique_cards", "type": "stat", "title": "Unique cards", "x": 3, "y": 0, "w": 3, "h": 2},
        {"id": "by_type", "type": "chart", "facet": "types", "title": "Cards by type", "x": 0, "y": 2, "w": 6, "h": 5},
        {"id": "by_rarity", "type": "chart", "facet": "rarity", "title": "Cards by rarity", "x": 6, "y": 2, "w": 6, "h": 5},
        {"id": "recent", "type": "recent", "title": "Recently added", "x": 6, "y": 0, "w": 6, "h": 2},
    ),
)
