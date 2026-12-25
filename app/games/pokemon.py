from .base import EntryField, GameModule, SearchField as F

POKEMON = GameModule(
    key="pokemon",
    label="Pokémon TCG",
    catalog_provider="tcgdex",
    search_fields=(
        F("name", optional=False),
        F("number"),
        F("series", facet=True),
        F("set_id", facet=True),
        F("set_name", facet=True),
        F("rarity", facet=True),
        F("supertype", facet=True),
        F("types", "string[]", facet=True),
        F("subtypes", "string[]", facet=True),
        F("hp", "int32"),
        F("illustrator", facet=True),
        F("regulation_mark", facet=True),
    ),
    query_by="name,number,set_name",
    query_by_weights="4,2,1",
    entry_fields=(
        EntryField("graded", "Graded", "checkbox"),
        EntryField("grading_company", "Grading company", "select", ("PSA", "BGS", "CGC", "SGC", "Other"), depends_on="graded"),
        EntryField("grade", "Grade", "text", depends_on="graded"),
    ),
    variant_labels={"normal": "Normal", "reverse": "Reverse Holo", "holo": "Holo",
                    "firstEdition": "1st Edition", "wPromo": "W Promo"},
    detail_fields=(
        ("rarity", "Rarity"), ("supertype", "Category"), ("types", "Type"), ("subtypes", "Subtype"),
        ("hp", "HP"), ("evolve_from", "Evolves from"), ("weaknesses", "Weakness"), ("resistances", "Resistance"),
        ("retreat", "Retreat cost"), ("variants", "Finishes"), ("illustrator", "Illustrator"),
        ("series", "Series"), ("set_release_date", "Released"), ("regulation_mark", "Regulation mark"),
        ("legal_standard", "Standard"), ("legal_expanded", "Expanded"), ("dex_ids", "Pokédex number"),
    ),
    default_widgets=(
        {"id": "total_cards", "type": "stat", "title": "Total cards", "x": 0, "y": 0, "w": 3, "h": 2},
        {"id": "unique_cards", "type": "stat", "title": "Unique cards", "x": 3, "y": 0, "w": 3, "h": 2},
        {"id": "by_type", "type": "chart", "facet": "types", "title": "Cards by type", "x": 0, "y": 2, "w": 6, "h": 5},
        {"id": "by_rarity", "type": "chart", "facet": "rarity", "title": "Cards by rarity", "x": 6, "y": 2, "w": 6, "h": 5},
        {"id": "recent", "type": "recent", "title": "Recently added", "x": 6, "y": 0, "w": 6, "h": 2},
    ),
)
