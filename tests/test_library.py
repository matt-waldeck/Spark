import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import search
from app.catalog import sync
from app.catalog.tcgdex import normalize
from app.db import SessionLocal
from app.models import CatalogCard, Entry, Library
from helpers import RAW, mock_provider


def reset():
    with SessionLocal() as db:
        db.query(Entry).delete()
        db.query(Library).delete()
        db.query(CatalogCard).delete()
        db.commit()


def make_library(name="Main", game="pokemon", guest=False):
    with SessionLocal() as db:
        lib = Library(name=name, game=game, guest_visible=guest)
        db.add(lib)
        db.commit()
        return lib.id


def add_card(source_id="swsh3-136", full=True, name="Furret", variants=("normal", "reverse")):
    from app.catalog.tcgdex import normalize_brief
    from helpers import SET
    with SessionLocal() as db:
        if full:
            row = normalize(RAW)
            row.update(source_id=source_id, name=name)
            row["data"]["variants"] = list(variants)
        else:
            row = normalize_brief(SET, {"id": source_id, "localId": source_id.split("-")[1], "name": name,
                                        "image": f"https://assets.tcgdex.net/en/swsh/swsh3/{source_id.split('-')[1]}"})
        db.add(CatalogCard(game="pokemon", **row))
        db.commit()


@pytest.fixture
def lib(owner):
    reset()
    add_card()
    return make_library()


def entries():
    with SessionLocal() as db:
        return list(db.scalars(select(Entry).order_by(Entry.id)))


def post_add(owner, lib_id, source_id="swsh3-136", **fields):
    data = {"csrf_token": owner.csrf(), "library_id": str(lib_id), "source_id": source_id, "quantity": "1",
            "finish": "Normal", "condition": "Near Mint", "language": "English", "location": "", "acquired_on": "",
            "notes": ""}
    data.update(fields)
    return owner.post("/entries", data=data)


def test_add_form_offers_this_cards_finishes_and_game_fields(owner, lib):
    html = owner.get("/catalog/pokemon/add/swsh3-136").text
    assert "Furret" in html and "Main" in html
    assert "Reverse Holo" in html and "1st Edition" not in html                  # only the finishes this card has
    assert "Near Mint" in html and "Graded" in html and "Grading company" in html
    assert owner.get("/catalog/pokemon/add/does-not-exist").status_code == 404


def test_add_form_without_a_library(owner):
    reset()
    add_card()
    assert "don't have a Pokémon TCG library yet" in owner.get("/catalog/pokemon/add/swsh3-136").text


def test_add_creates_entry_and_remembers_library(owner, lib):
    other = make_library("Kids")
    r = post_add(owner, other, quantity="2", finish="Reverse Holo", location="Binder 1", notes="from a trade",
                 acquired_on="2026-12-01")
    assert r.status_code == 200 and "Added" in r.text and "Kids" in r.text
    (e,) = entries()
    assert (e.library_id, e.quantity, e.finish, e.condition, e.location, e.notes) == (other, 2, "Reverse Holo", "Near Mint", "Binder 1", "from a trade")
    assert e.acquired_on.isoformat() == "2026-12-01" and e.extra is None
    assert 'value="%d" selected' % other in owner.get("/catalog/pokemon/add/swsh3-136").text   # last-used library preselected


def test_identical_cards_stack_and_different_ones_do_not(owner, lib):
    post_add(owner, lib)
    r = post_add(owner, lib, quantity="2")
    assert "now have 3" in r.text
    post_add(owner, lib, finish="Reverse Holo")                                  # different finish: new entry
    post_add(owner, lib, location="Box A")                                       # different location: new entry
    assert [(e.finish, e.location, e.quantity) for e in entries()] == [("Normal", None, 3), ("Reverse Holo", None, 1), ("Normal", "Box A", 1)]


def test_graded_cards_are_stored_separately_with_extras(owner, lib):
    post_add(owner, lib, graded="1", grading_company="PSA", grade="10")
    post_add(owner, lib, graded="1", grading_company="PSA", grade="10")          # two slabs, two entries
    post_add(owner, lib, grading_company="BGS", grade="9")                       # not graded: dependents dropped
    es = entries()
    assert len(es) == 3
    assert es[0].extra == {"graded": True, "grading_company": "PSA", "grade": "10"} == es[1].extra
    assert es[2].extra is None and es[2].quantity == 1


def test_validation_errors_keep_the_form_and_add_nothing(owner, lib):
    for bad, msg in [({"quantity": "0"}, "Quantity must be"), ({"quantity": "abc"}, "Quantity must be"),
                     ({"condition": "Pristine"}, "Pick a condition"), ({"acquired_on": "yesterday"}, "Date First Acquired"),
                     ({"grading_company": "Bob", "graded": "1"}, "valid grading company"), ({"notes": "x" * 3000}, "too long")]:
        r = post_add(owner, lib, **bad)
        assert r.status_code == 200 and msg in r.text and "Add to library" in r.text, bad
    assert entries() == []
    assert owner.post("/entries", data={"csrf_token": owner.csrf(), "library_id": "99999", "source_id": "x"}).status_code == 400


def test_adding_fetches_full_details_on_demand(owner, monkeypatch):
    reset()
    add_card("swsh3-137", full=False, name="Dunsparce")
    lib_id, counts = make_library(), {"card": 0}
    monkeypatch.setattr(sync, "build_provider", lambda db, game: mock_provider(counts))
    r = post_add(owner, lib_id, source_id="swsh3-137")
    assert "Added" in r.text and "fill in later" not in r.text
    assert counts["card"] == 1
    with SessionLocal() as db:
        c = db.scalar(select(CatalogCard).where(CatalogCard.source_id == "swsh3-137"))
        assert c.details_loaded and c.rarity == "Uncommon" and c.data["types"] == ["Colorless"]
    post_add(owner, lib_id, source_id="swsh3-137")
    assert counts["card"] == 1                                                   # already loaded: no second download


def test_adding_still_works_when_the_catalog_source_is_down(owner, monkeypatch):
    reset()
    add_card("swsh3-137", full=False, name="Dunsparce")
    lib_id = make_library()
    monkeypatch.setattr(sync, "build_provider", lambda db, game: mock_provider(fail=True))
    r = post_add(owner, lib_id, source_id="swsh3-137")
    assert "Added" in r.text and "fill in later" in r.text
    assert len(entries()) == 1
    with SessionLocal() as db:
        assert not db.scalar(select(CatalogCard).where(CatalogCard.source_id == "swsh3-137")).details_loaded


def test_cards_page_lists_filters_and_totals(owner, lib):
    add_card("swsh3-135", name="Sentret", variants=("normal",))
    post_add(owner, lib, quantity="3", location="Binder 1")
    post_add(owner, lib, source_id="swsh3-135", location="Box A", graded="1", grading_company="PSA", grade="9")
    html = owner.get(f"/library/{lib}/cards").text
    assert "Furret" in html and "Sentret" in html and "Binder 1" in html and "PSA 9" in html and "(4)" in html
    assert "/img/pokemon/low/swsh3-136" in html and "Edit" in html and "Remove" in html
    only = owner.get(f"/library/{lib}/cards?q=sentr").text
    assert "Sentret" in only and "Furret" not in only
    assert "Furret" in owner.get(f"/library/{lib}/cards?q=binder").text            # matches location
    assert "No cards match" in owner.get(f"/library/{lib}/cards?q=zzz").text
    assert "(4)" in owner.get(f"/library/{lib}").text                              # tab on the dashboard too


def test_quantity_buttons_edit_and_remove(owner, lib):
    post_add(owner, lib, quantity="2")
    (e,) = entries()
    nxt = f"/library/{lib}/cards?q=fur"
    r = owner.post(f"/entries/{e.id}/qty", data={"csrf_token": owner.csrf(), "delta": "1", "next": nxt}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == nxt and entries()[0].quantity == 3
    owner.post(f"/entries/{e.id}/qty", data={"csrf_token": owner.csrf(), "delta": "-1", "next": "https://evil.example/"})
    owner.post(f"/entries/{e.id}/qty", data={"csrf_token": owner.csrf(), "delta": "-1"})
    owner.post(f"/entries/{e.id}/qty", data={"csrf_token": owner.csrf(), "delta": "-1"})
    owner.post(f"/entries/{e.id}/qty", data={"csrf_token": owner.csrf(), "delta": "-1"})
    assert entries()[0].quantity == 1                                              # never below 1
    redirect = owner.post(f"/entries/{e.id}/qty", data={"csrf_token": owner.csrf(), "delta": "1", "next": "//evil.example"}, follow_redirects=False)
    assert redirect.headers["location"] == f"/library/{lib}/cards"                 # open redirects refused

    form = owner.get(f"/entries/{e.id}/edit").text
    assert "Save changes" in form and "Furret" in form
    r = owner.post(f"/entries/{e.id}", data={"csrf_token": owner.csrf(), "quantity": "5", "finish": "Reverse Holo", "condition": "Lightly Played",
                                             "language": "Japanese", "location": "Binder 2", "acquired_on": "", "notes": "edited", "graded": "1",
                                             "grading_company": "CGC", "grade": "9.5"})
    assert r.status_code == 200 and r.headers["hx-refresh"] == "true"
    e = entries()[0]
    assert (e.quantity, e.finish, e.condition, e.language, e.location, e.notes) == (5, "Reverse Holo", "Lightly Played", "Japanese", "Binder 2", "edited")
    assert e.extra == {"graded": True, "grading_company": "CGC", "grade": "9.5"}
    bad = owner.post(f"/entries/{e.id}", data={"csrf_token": owner.csrf(), "quantity": "0"})
    assert "Quantity must be" in bad.text and entries()[0].quantity == 5

    owner.post(f"/entries/{e.id}/delete", data={"csrf_token": owner.csrf()})
    assert entries() == []
    assert owner.get("/entries/999/edit").status_code == 404


def test_guests_can_view_but_not_change(owner, fake_ts):
    reset()
    add_card()
    public, private = make_library("Public", guest=True), make_library("Private")
    post_add(owner, public)
    post_add(owner, private)
    from app.main import app
    g = TestClient(app)
    html = g.get(f"/library/{public}/cards").text
    assert "Furret" in html and "Remove" not in html and "Edit" not in html and "Add cards" not in html
    assert g.get(f"/library/{private}/cards").status_code == 404                  # hidden library: not even its existence
    token = re.search(r'name="csrf_token" value="([^"]+)"', g.get("/login").text).group(1)
    for path, data in [("/entries", {"library_id": str(public), "source_id": "swsh3-136"}),
                       (f"/entries/{entries()[0].id}/delete", {})]:
        r = g.post(path, data={"csrf_token": token, **data}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login"
    assert g.get(f"/entries/{entries()[0].id}/edit", follow_redirects=False).headers["location"] == "/login"
    assert len(entries()) == 2


def test_catalog_tiles_have_add_buttons_and_dashboard_counts_cards(owner, lib, fake_ts):
    search.reindex_all("pokemon")
    assert f'hx-get="/catalog/pokemon/add/swsh3-136"' in owner.get("/catalog/results?game=pokemon&q=furret").text
    assert 'id="dlg"' in owner.get("/catalog").text
    post_add(owner, lib, quantity="4")
    html = owner.get("/").text
    assert ">4<" in html and "Main" in html                                         # global dashboard total reflects quantities
