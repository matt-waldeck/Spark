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
