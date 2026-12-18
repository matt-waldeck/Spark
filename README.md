# ⚡ Spark

A self-hosted, dashboard-first trading card collection manager. Multiple **libraries**,
each tied to a game (starting with Pokémon TCG), with fast Typesense-powered search.

## Run

```bash
cp .env.example .env        # set TYPESENSE_API_KEY
docker compose up -d --build
# http://localhost:8080
```

## Update (data is never touched)

```bash
git pull && docker compose up -d --build
```
On start, Spark snapshots the database to `data/spark/backups/` if a migration is pending, then migrates.

## Data layout

| Path | What | Back up? |
|------|------|----------|
| `data/spark/` | SQLite DB, settings, backups | **Yes** |
| `data/cache/` | Cached card images | No (re-downloaded) |
| `data/typesense/` | Search index | No (rebuilt from the DB) |

## Local dev (no Docker)

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m app.startup && uvicorn app.main:app --reload
```

## Access

- First visit shows a setup screen to create the single Spark account (stored, hashed, in the database settings table).
- Everything that changes data (and Settings) requires sign-in.
- Optional **guest view**: in Settings, mark individual libraries "visible" to let signed-out visitors browse them read-only. Off by default; private libraries return 404 to guests.
- Serving over HTTPS? Set `SPARK_COOKIE_SECURE=1` in `.env`.
- The session signing key lives in `data/spark/secret.key` and is included in the backup folder.

## Catalog sources

Each game declares a catalog provider. Pokémon uses [TCGdex](https://tcgdex.dev). In **Settings → Catalog** you can:

- use the public API (default, no key needed), or point Spark at your own self-hosted `tcgdex/server` (enter `http://host:3000`; `/v2` is added automatically);
- choose the language and how many requests run in parallel (4 for the public API, 16 for your own server by default);
- **Sync catalog** (new cards only, resumable), **Full refresh**, or **Rebuild search index**.

The catalog lives in SQLite; Typesense is just an index and is rebuilt automatically if it is missing or out of date.
Card images are downloaded on first view into `data/cache/` and served locally from then on.

## Tests

```bash
pip install -r requirements.txt -r requirements-dev.txt
pytest
```
