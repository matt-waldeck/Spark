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

        with monkeypatch.context() as m:  # preview and the All libraries page
            m.setattr(search, "client", down)
            assert "Scope ×2" in owner.get("/search/preview?q=Zz").text
            assert "×2 in this library" in owner.get(f"/search/preview?q=Zz&library={lib.id}").text
            assert owner.get("/search/preview?q=").text == ""
            assert "Search everything" in owner.get("/").text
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


def test_card_without_artwork_is_404_so_placeholder_shows(owner):
    with SessionLocal() as db:
        card = CatalogCard(game="pokemon", source_id="noart-1", name="Noart", data={})
        db.add(card)
        db.commit()
        assert owner.get("/img/pokemon/low/noart-1").status_code == 404
        assert "No" in owner.get("/static/card-placeholder.svg").text
        db.delete(card)
        db.commit()


def test_about_tab(owner):
    body = owner.get("/settings", headers={"HX-Request": "true"}).text
    assert "github.com/matt-waldeck/Spark" in body and "Database revision" in body
