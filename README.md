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
