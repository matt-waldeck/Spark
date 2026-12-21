# ⚡ Spark

A self-hosted, dashboard-first trading card collection manager. Multiple **libraries**,
each tied to a game (starting with Pokémon TCG), with fast Typesense-powered search.

## Quick start (Docker)

**You need:** Docker with Compose v2 (`docker compose version` should print a version).

1. **Get the code** and open a terminal in the `spark` folder.

2. **Create a `.env` file** with a random search key. Spark and its search engine (Typesense) share this key; it is never typed in again.

   ```bash
   echo "TYPESENSE_API_KEY=$(openssl rand -hex 32)" > .env
   ```

   No `openssl`? Use this instead:

   ```bash
   echo "TYPESENSE_API_KEY=$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')" > .env
   ```

   Or copy `.env.example` to `.env` and paste in any random string of 32+ letters and digits.
   **Don't put a `$`, quotes or spaces in the key**: Docker Compose treats `$` as a variable and the two services end up with different keys
   (you'd see `WARN The "x" variable is not set`, and Settings would say the search index rejected the key).

3. **Start it:**

   ```bash
   docker compose up -d --build
   ```

   The first build takes a few minutes. Check on it with `docker compose ps` (both services should be "running")
   and `docker compose logs -f spark`.

4. **Open <http://localhost:8080>.** The first visit asks you to create your account.

5. **Create a library** (⚙ Settings, top right → Libraries → pick a game). Settings opens as an overlay on top of whatever you're looking at. The first library of a game automatically sets up that game's
   card catalog in the background (see below). You can start using Spark right away.

To stop: `docker compose down` (your data is kept). To use another port, change `8080:8080` in `docker-compose.yml`.

## Updating

```bash
git pull                       # or unpack the new version over the old one
docker compose up -d --build
```

Your data lives in `./data` and is never touched by an update. If the update changes the database, Spark first saves a snapshot to
`data/spark/backups/` and then migrates.

## Data layout

| Path | What | Back up? |
|------|------|----------|
| `data/spark/spark.db` | Your database: libraries, cards, catalog, settings, account | **Yes** (use Settings → Backup, below) |
| `data/spark/backups/` | Backups saved on the server, plus automatic safety copies | keep a copy elsewhere |
| `data/cache/` | Cached card images | No (re-downloaded as needed) |
| `data/typesense/` | Search index | No (rebuilt from the database) |

## Backup & restore

Open **⚙ Settings → Backup**.

- **Download backup** builds one `.zip` and downloads it. It contains your libraries, cards, catalog, settings and account.
  Card images are left out by default because they can be downloaded again; tick the box to include them.
  The backup is made from a consistent snapshot, so it is safe to take while Spark is running.
- **Restore from a backup** takes a `.zip` made by Spark. Before changing anything Spark checks the file (it must be a Spark
  backup, its checksum must match, and the database inside must pass SQLite's integrity check). It then saves a **safety copy**
  of your current data in `data/spark/backups/pre-restore-….db`, replaces your data with the backup's, and rebuilds the search
  index. If anything fails after the replacement starts, the safety copy is put back automatically.
- **Backups from older versions** are upgraded automatically on restore. A backup from a *newer* version is refused (update Spark first).
- **Saved on this server** lets you keep backups in `data/spark/backups/` and restore, download or delete them from the same screen.
- Spark also saves an automatic safety copy before an update changes the database.

Good to know:

- A backup contains your account's **password hash**: keep backup files private.
- Restoring replaces *everything*, including the account. If the backup came from a different account you'll be asked to sign in with that account's credentials.
- Don't restore while a catalog download is running; Spark will ask you to stop it first.
- Backups don't include the search index or the session key. After a restore you'll see search catch up within a minute or so.

**Disaster recovery without the app:** unzip a backup, stop Spark (`docker compose down`), put the `spark.db` from the zip at
`data/spark/spark.db` (delete any `spark.db-wal` / `spark.db-shm` next to it), start Spark again. The database is upgraded
automatically if needed.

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
- The session signing key lives in `data/spark/secret.key`. It is not part of backups; restoring never needs it.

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
then full card details download in the background (10 requests/second against the public TCGdex API, which is about 35 minutes for
20,000 cards; 30 per second against your own server; adjustable in Settings). If the source answers with rate-limit responses,
Spark automatically slows down and speeds back up once things are going through cleanly. Progress shows on Settings and the Catalog page, you can **Stop** and **Resume** any time, and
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

**`TYPESENSE_API_KEY is not set`** — you skipped step 2 of the quick start; create the `.env` file and run `docker compose up -d --build` again.

## For developers and AI agents

`agent/CONTEXT.md` (decisions, conventions, what's verified, roadmap) and `agent/MANIFEST.md` (every file, route and table) describe the project in detail; read them before changing anything significant.

## Search

Use the centered search box; a preview appears as you type. On All libraries it searches every library plus the catalog. On a library page it searches that library and its game's catalog, listing the library's cards first. A dropdown narrows it to one or the other. Notes and storage locations are not searched.
