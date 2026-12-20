import os
import re
import tempfile

# Must be set before the app is imported
_tmp = tempfile.mkdtemp(prefix="spark-test-")
os.environ["SPARK_DATA_DIR"] = f"{_tmp}/data"
os.environ["SPARK_CACHE_DIR"] = f"{_tmp}/cache"
os.environ["TYPESENSE_API_KEY"] = "test-key"

import pytest  # noqa: E402
import typesense  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import auth, search, settings_store  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.startup import main as migrate  # noqa: E402

migrate()
PASSWORD = "correct horse battery"


class FakeDocuments:
    def __init__(self, ts, name):
        self.ts, self.name = ts, name

    def import_(self, docs, params=None):
        store = self.ts.data[self.name]["docs"]
        for d in docs:
            store[d["id"]] = d
        return [{"success": True} for _ in docs]

    def search(self, params):
        self.ts.searches.append(params)
        docs = list(self.ts.data[self.name]["docs"].values())
        q = params["q"].lower()
        if q != "*":
            docs = [d for d in docs if q in d["name"].lower()]
        facets = []
        for f in filter(None, params.get("facet_by", "").split(",")):
            counts = {}
            for d in docs:
                for v in (d.get(f) if isinstance(d.get(f), list) else [d.get(f)]):
                    if v:
                        counts[v] = counts.get(v, 0) + 1
            facets.append({"field_name": f, "counts": [{"value": k, "count": n} for k, n in counts.items()]})
        return {"found": len(docs), "hits": [{"document": d} for d in docs], "facet_counts": facets}


class FakeCollection:
    def __init__(self, ts, name):
        self.ts, self.name = ts, name

    def retrieve(self):
        if self.name not in self.ts.data:
            raise typesense.exceptions.ObjectNotFound("nope")
        return {"name": self.name, "num_documents": len(self.ts.data[self.name]["docs"])}

    def delete(self):
        if self.name not in self.ts.data:
            raise typesense.exceptions.ObjectNotFound("nope")
        del self.ts.data[self.name]

    @property
    def documents(self):
        return FakeDocuments(self.ts, self.name)


class FakeCollections:
    def __init__(self, ts):
        self.ts = ts

    def create(self, schema):
        self.ts.data[schema["name"]] = {"schema": schema, "docs": {}}

    def retrieve(self):
        return [{"name": n} for n in self.ts.data]

    def __getitem__(self, name):
        return FakeCollection(self.ts, name)


class FakeTypesense:
    def __init__(self):
        self.data, self.searches = {}, []
        self.collections = FakeCollections(self)


@pytest.fixture
def fake_ts(monkeypatch):
    ts = FakeTypesense()
    monkeypatch.setattr(search, "client", lambda timeout=5: ts)
    search._facet_cache.clear()
    return ts


def _csrf(client, path):
    return re.search(r'name="csrf_token" value="([^"]+)"', client.get(path).text).group(1)


@pytest.fixture
def owner(fake_ts):
    with SessionLocal() as db:
        if not settings_store.get(db, "account_password_hash"):
            settings_store.set_many(db, account_username="me", account_password_hash=auth.hash_password(PASSWORD))
    from app.main import app
    auth._fails.clear()
    c = TestClient(app)
    r = c.post("/login", data={"csrf_token": _csrf(c, "/login"), "username": "me", "password": PASSWORD},
               follow_redirects=False)
    assert r.status_code == 303
    c.csrf = lambda path="/catalog": _csrf(c, path)
    c.settings = lambda: c.get("/settings", headers={"HX-Request": "true"}).text   # Settings is an htmx overlay
    return c
