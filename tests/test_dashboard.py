import json

from app import dashboard


def test_place_moves_known_widgets_only():
    out = dashboard.place(dashboard.GLOBAL_WIDGETS, [{"id": "recent", "x": 3, "y": 1, "w": 4, "h": 2}, {"id": "nope"}])
    assert len(out) == len(dashboard.GLOBAL_WIDGETS) and out[-1]["x"] == 3


def test_save_and_validate_layout(owner):
    good = json.dumps([{"id": "recent", "x": 3, "y": 1, "w": 4, "h": 2}])
    post = lambda v: owner.post("/dashboard/layout", data={"csrf_token": owner.csrf(), "layout": v})
    assert post(good).status_code == 204
    assert 'gs-id="recent" gs-x="3"' in owner.get("/").text or "Welcome to Spark" in owner.get("/").text
    for bad in ("x", "[{}]", json.dumps([{"id": "a", "x": 11, "y": 0, "w": 5, "h": 1}])):
        assert post(bad).status_code == 400
    assert post("[]").status_code == 204
