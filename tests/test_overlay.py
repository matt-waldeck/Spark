import re

from fastapi.testclient import TestClient

from app.catalog import sync


def test_settings_url_opens_the_overlay_over_the_dashboard(owner):
    r = owner.get("/settings", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/#settings"      # JS opens the overlay on arrival
    page = owner.get("/").text
    assert '<dialog id="settings"' in page and 'id="settings-body"' in page and "location.hash === '#settings'" in page


def test_htmx_request_gets_just_the_settings_panel(owner):
    html = owner.get("/settings", headers={"HX-Request": "true"}).text
    assert "<html" not in html and "<header" not in html
    assert "drawertabs" in html and 'hx-post="/settings/libraries"' in html and "Download backup" in html


def test_every_settings_form_posts_through_htmx_except_the_file_download(owner):
    html = owner.settings()
    forms = re.findall(r"<form\b[^>]*>", html)
    assert len(forms) >= 10                                                                  # (more once libraries exist)
    plain = [f for f in forms if "hx-post" not in f]
    assert len(plain) == 1 and 'action="/settings/backup/download"' in plain[0]          # downloads must not go through htmx
    assert not [f for f in forms if "onsubmit" in f]                                       # confirmations use hx-confirm


def test_htmx_requests_never_get_a_whole_page_swapped_in(fake_ts):
    from app.main import app
    c = TestClient(app)
    r = c.get("/settings", headers={"HX-Request": "true"}, follow_redirects=False)
    assert r.status_code == 200 and r.headers["hx-redirect"] == "/login"                  # browser navigates to the login page
    plain = c.get("/settings", follow_redirects=False)
    assert plain.status_code == 303 and plain.headers["location"] == "/login"


def test_messages_appear_inside_the_overlay(owner):
    owner.post("/settings/password", follow_redirects=False,
               data={"csrf_token": owner.csrf(), "current": "wrong", "new": "anotherpass1", "confirm": "anotherpass1"})
    html = owner.settings()
    assert "Current password is incorrect." in html and 'class="card flash"' in html
    assert "Current password is incorrect." not in owner.settings()                       # shown once


def test_stop_button_refreshes_only_the_progress_box(owner):
    sync._states["pokemon"] = sync.SyncState(game="pokemon", mode="auto", running=True, total=10, done=2, unit="cards")
    try:
        r = owner.post("/settings/catalog/pokemon/stop", headers={"HX-Request": "true"}, data={"csrf_token": owner.csrf()})
        assert 'id="sync-pokemon"' in r.text and "<html" not in r.text and sync.get_state("pokemon").cancel
        assert 'hx-post="/settings/catalog/pokemon/stop"' in owner.settings()
    finally:
        sync._states.pop("pokemon")


def test_links_to_settings_exist_and_are_overlay_friendly(owner):
    page = owner.get("/").text
    assert 'href="/settings"' in page                                                        # header link; JS intercepts it
    assert owner.get("/settings/catalog/pokemon/progress").status_code == 200                # polling endpoint still works
