from app import search
from app.db import SessionLocal
from app.models import CatalogCard, Entry, Library


def test_ownership_stays_indexed_and_scopes_results(owner, fake_ts, monkeypatch):
    with SessionLocal() as db:
        db.query(Entry).delete()
        card = CatalogCard(game="pokemon", source_id="scope-1", name="Zzowned", data={})
        other = CatalogCard(game="pokemon", source_id="scope-2", name="Zzother", data={})
        lib = Library(name="Scope", game="pokemon")
        db.add_all([card, other, lib])
        db.commit()
        docs = lambda: fake_ts.data["cards_pokemon"]["docs"]
        db.add(Entry(library_id=lib.id, catalog_card_id=card.id, quantity=2))
        db.commit()
        assert docs()["scope-1"]["library_ids"] == [lib.id]

        def down(*a, **k):
            raise ConnectionError
        with monkeypatch.context() as m:  # database fallback
            m.setattr(search, "client", down)
            get = lambda scope, extra="": owner.get(f"/catalog/results?q=Zz&scope={scope}&library={lib.id}{extra}").text
            assert "Zzowned" in get("mine") and "Zzother" not in get("mine")
            assert "×2 in this library" in get("catalog") and "Zzother" in get("catalog")
            assert "Zzother" not in get("all") and "section=other" in get("all")  # collection first
            assert "Zzother" in get("all", "&section=other") and "Zzowned" not in get("all", "&section=other")

        second = Library(name="Second", game="pokemon")
        db.add(second)
        db.commit()
        db.add(Entry(library_id=second.id, catalog_card_id=other.id, quantity=1))
        db.commit()
        with monkeypatch.context() as m:  # another library's cards never count as this one's
            m.setattr(search, "client", down)
            assert "Zzother" not in owner.get(f"/catalog/results?q=Zz&scope=mine&library={lib.id}").text
        db.delete(second)
        db.delete(db.get(Library, lib.id))
        db.commit()
        assert docs()["scope-1"]["library_ids"] == [0]
        db.delete(card)
        db.delete(other)
        db.commit()
