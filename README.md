# ⚡ Spark

A self-hosted, dashboard-first trading card collection manager. Multiple **libraries**,
each tied to a game (starting with Pokémon TCG), with fast Typesense-powered search.

## Run

```bash
./start.sh                  # creates .env with a random Typesense key on first run, then starts everything
# http://localhost:8080
```

Prefer running Compose yourself? Put `TYPESENSE_API_KEY=<output of openssl rand -hex 32>` in `.env`, then `docker compose up -d --build`.

## Update (data is never touched)

```bash
git pull && ./start.sh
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

### First-library setup

Creating the **first library of a game** sets up that game's catalog automatically (once): the quick index runs at full speed,
then full card details download slowly in the background (2 requests/second against the public TCGdex API, 10 against your own
server; adjustable in Settings). Progress shows on Settings and the Catalog page, you can **Stop** and **Resume** any time, and
it continues by itself after a restart. Other games are not touched until you create a library for them.

### Catalog sync modes

| Button | What it does | Cost |
|--------|--------------|------|
| **Update catalog** (default) | One request per set: every card's id, number, name, set and image. Searchable and browsable immediately. | ~a couple hundred requests |
| **Download all card details** | Full details (type, rarity, HP, attacks…) for cards that lack them. Resumable. | one request per card |
| **Re-download everything** | Refreshes details for every card. | one request per card |

Full details for a single card are fetched on demand when it is added to a library, so everything you own always has types and rarity for the dashboard.
Catalog filters for type/rarity/HP only cover cards whose details have been downloaded.

## Troubleshooting

**"Search index unavailable: RequestUnauthorized"** — Spark and Typesense disagree about `TYPESENSE_API_KEY`.
Run `docker compose config | grep -i api` to see the value each service will receive; they must match.
Use a key made of letters and digits only (`openssl rand -hex 32`); a `$` in `.env` is interpreted by Compose.
After fixing `.env`, run `docker compose up -d` (it recreates the containers). The search index rebuilds itself.
