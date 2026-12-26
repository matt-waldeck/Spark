"""Run inside a THROWAWAY container (CI does this): checks search against a real Typesense.
Not collected by pytest. It adds fake cards, so it refuses to run on a database that has any."""
from sqlalchemy import func, select

from app import search
from app.db import SessionLocal
from app.models import CatalogCard, Entry, Library

with SessionLocal() as db:
    assert not db.scalar(select(func.count(CatalogCard.id))), "refusing: this database already has cards"
    cards = [CatalogCard(game="pokemon", source_id=f"smoke-{i}", name=name, number=str(i), set_name="Smoke Set",
                         rarity="Common", data={"types": [kind]})
             for i, (name, kind) in enumerate([("Pikachu", "Lightning"), ("Charizard", "Fire")], 1)]
    library = Library(name="smoke", game="pokemon")
    db.add_all([*cards, library])
    db.commit()
    search.reindex_all("pokemon")

    def names(q, filters=None, **kw):
        res = search.search_catalog(db, "pokemon", q, filters or {}, **kw)
        assert res["mode"] == "typesense", "fell back to database search"
        return [h["name"] for h in res["hits"]]

    assert names("pikchu") == ["Pikachu"], "typo search failed"
    assert names("char") == ["Charizard"], "prefix search failed"
    assert names("", {"types": "Fire"}) == ["Charizard"], "filter failed"
    assert search.facet_values(db, "pokemon")["types"] == ["Fire", "Lightning"], "facets failed"

    db.add(Entry(library_id=library.id, catalog_card_id=cards[0].id))
    db.commit()  # the ownership hook updates the index
    assert names("", section="mine", libs=[library.id]) == ["Pikachu"], "ownership sync failed"

print("Typesense smoke test passed")
