# Spark: CONTEXT

_Read this first, then `MANIFEST.md` (file-by-file inventory, routes, schema). This document is the **why**: what Spark is for, the decisions made with the owner and the reasons, the conventions the code follows, what has and hasn't been verified, and what to build next. Keep it current: when a decision changes, edit the relevant section instead of appending a contradiction._

---

## 1. What Spark is

A **self-hosted trading-card collection manager**. Python backend, Docker Compose deployment, one SQLite database, Typesense for search. Named after 343 Guilty Spark (UI brand: "⚡ Spark").

It was conceived as an alternative to [Bindarr](https://github.com/thenotoriousJeremy/bindarr), which the owner liked but found **too focused on the monetary value of a collection**. Spark's priorities, in the owner's words and order of emphasis:

1. A **customizable, drag-and-drop dashboard** that gives visibility into the collection (counts, breakdown by type/rarity, etc.). *Built (first version).*
2. **Lightning-fast search** (Typesense), for a catalog of tens of thousands of cards.
3. **Ease of use and performance.** Nothing should make the user wonder "what's taking so long?"
4. **Libraries**: any number of collections, created at will, each tied to a **game** (Pokémon first; MTG, Yu-Gi-Oh!, etc. later). The game chosen at creation drives the card schema, the extra fields, the finishes, the dashboard widgets and the catalog source. Several libraries of the same game are allowed.
5. **Very simple, reliable backup and restore**, and **updates that never lose data**.
6. **Flexible for anyone who might self-host it** (e.g. the catalog source can be the public TCGdex API or the user's own server).
7. Value/pricing is **deliberately deferred**: "ignore for now, add later as optional info".

The owner is a capable self-hoster who tests each build in real Docker and reports back (e.g. the Typesense-key problem in §7 was found that way). They value: honest flags about anything unverified, sensible defaults, clear README instructions over helper scripts, and having each feature tested.

---

## 2. Current state (v1.1.0)

**Built and tested (71 automated tests, all green, no network/Docker needed):**

- First-run account setup, login/logout, CSRF on every state-changing request, login throttle, password change that signs out other sessions.
- **Single account** + optional **per-library guest (read-only) visibility** (default off).
- Libraries (create/rename/delete/guest toggle), global dashboard (stat cards only) and per-library dashboard (stat cards only).
- **Catalog**: TCGdex provider (public API or self-hosted), local catalog in SQLite, Typesense index with DB fallback, lazy image cache, catalog browser with instant search + filters + infinite scroll.
- **Catalog sync**: first library of a game bootstraps its catalog automatically; fast index, then a throttled background download of full card details, adaptive to rate limiting, resumable, stoppable.
- **Add cards to a library** from the catalog, with finish/condition/language/location/notes and Pokémon grading fields; stacking rules; on-demand detail fetch; a library **Cards** tab with filter, qty +/-, edit, remove.
- **Backup & restore** (download / upload / save on server), validated, with safety copy and rollback; automatic pre-migration snapshots.
- **Settings is an overlay** (slide-over drawer with Libraries / Catalog / Backup / Account tabs).

**Not built yet:** adding/removing dashboard widgets, collection search, CSV import, photo scanning, scheduled backups, pricing/value, other games, reverse-proxy support. See §9.

**Never run against the real thing:** see §8. This matters. Everything was developed in a sandbox with no access to TCGdex, Typesense or Docker.

---

## 3. Architecture in one page

```
Browser ──htmx/Alpine──> FastAPI (app/main.py + 3 routers) ──> SQLite (SQLAlchemy, WAL)
                              │                                  ▲
                              ├─> Typesense (search index, disposable) ◄── rebuilt from SQLite
                              ├─> Catalog provider (TCGdex) ──> catalog_cards rows
                              └─> Image cache on disk (lazy download)
```

- **Server-rendered Jinja + htmx + Alpine.** No JS build step, no SPA. Dialog content, the Settings drawer, results lists and progress boxes are htmx fragments. Alpine is used only for the Settings tabs. htmx 2.0.4 and Alpine 3.14.8 load from **unpkg** (a CDN dependency; vendoring them is on the roadmap).
- **SQLite is the single source of truth.** Typesense holds only a rebuildable index of the *catalog* (one collection per game, `cards_<game>`), never user data.
- **Catalog vs collection.** `catalog_cards` = every card that exists in a game, shared by all libraries of that game. `entries` = what a library owns (a row is a *stack* of identical cards). Entries reference catalog rows.
- **Games are modules** (`app/games/`). `GameModule` declares: the Typesense schema (`search_fields`, `query_by`), per-entry extra fields (`entry_fields`), conditions, languages, variant→finish labels, default dashboard widgets, and which catalog provider to use. The core app should know nothing Pokémon-specific; if you find yourself writing `if game == "pokemon"` in core code, move it into the module. (Known leftover: several routes default the `game` query param to `"pokemon"`; harmless while there is one game, but replace with the user's first game / a game picker when a second game exists.)
- **Catalog providers** (`app/catalog/`): a duck-typed interface (see `catalog/base.py`) registered in `PROVIDERS`. TCGdex is the only one.
- **Request gate** (`main.gate`, an app-level dependency): redirects everything to `/setup` until an account exists, and rejects any non-GET request whose `csrf_token` form field doesn't match the session's. Every `<form>` and every htmx POST must include `<input type="hidden" name="csrf_token" value="{{ csrf_token }}">`.
- **Auth**: one account stored in the `settings` table (`account_username`, `account_password_hash`, argon2). The session cookie (Starlette `SessionMiddleware`, signed with `data/spark/secret.key`) holds a **fingerprint of the password hash**, so changing the password invalidates every other session. `current_user()` returns an `Account` or `None`; `require_user` redirects to `/login`.
- **htmx redirect rule**: a `Redirect` raised for an htmx request (header `HX-Request`) is turned into an `HX-Redirect` response, so a login/setup page is never swapped into a dialog.

---

## 4. Decisions and the reasons behind them

| Decision | Why |
|---|---|
| **Docker Compose** deployment (not a bare Linux install) | Updates are `git pull && docker compose up -d --build` with data in a mounted `./data`; backup is "one directory"; fewer ways to break an upgrade. Owner was fine with either. |
| **SQLite** (not Postgres) | Single user; up to ~45k catalog cards; the whole database is one file, which makes backup/restore simple and reliable. |
| **Typesense for search**, treated as a disposable index | Owner asked for it by name for "lightning fast search". Because it's rebuildable, it never needs backing up and a restore just reindexes. Search always goes **through Spark** (never browser→Typesense), so permission rules stay enforceable; CORS is deliberately off and the port isn't published. It is bundled in the app image and run by `app/launch.py` (one container, listens on 127.0.0.1 only, new key each start); the version is pinned in the `Dockerfile` and Dependabot PRs are the update notice. |
| **FastAPI + Jinja + htmx** (no SPA) | One container, one language, no build pipeline; "Python for sure" (owner). |
| **Single account** (multi-user was considered and dropped) | Owner first leaned multi-user for sharing, then chose: "axe multi-user but keep the guest access". A `users` table existed briefly and was removed (migration 0003) for simplicity. |
| **Guest visibility is per library, default off** | Owner's explicit choice. Guests are read-only; hidden libraries return **404** (not 403) so their existence isn't revealed. Catalog browsing, Settings and all writes require login. Card images (`/img/...`) are public (catalog art, served only for cards in the catalog). |
| **Pokémon first**, TCGdex as the catalog source | The old Pokémon TCG API/data repo is legacy (API scheduled to go offline 2027-03-01; new registrations closed). Scrydex is paid with no free tier (per comparisons; one roundup disagreed). TCGdex is free, keyless, open source, multilingual, MIT-licensed data, and has a self-hostable server image. Owner required **self-hosted TCGdex support** → catalog source URL is configurable. |
| **Lightweight index by default, full details on demand** | Owner: "grab cards as needed by default, option to sync everything". One request per *set* gives every card's id/number/name/image (searchable immediately). Full details (types, rarity, HP…) are fetched when a card is added to a library, or in bulk by choice. Trade-off (explained in the UI): catalog **type/rarity/HP filters only cover cards whose details are downloaded**. Dashboards only need details for *owned* cards, which the add flow guarantees. |
| **First library of a game bootstraps that game's catalog**, once | Owner: "when I create my first library for Pokémon it fetches Pokémon, not other games, unless I create an MTG library". Fast index first, then a throttled background download that resumes after restarts (`catalog.<game>.background = "1"`), stoppable/resumable in Settings. Guarded by `catalog.<game>.bootstrapped` so deleting/recreating libraries doesn't restart it. |
| **Background download finishes a full game in under an hour by default** | Owner: users shouldn't wonder what's taking so long. Defaults: **10 req/s** against the public TCGdex API (~35 min for 20k cards), **30 req/s** for a self-hosted server. The limiter **halves its rate on 429/503 and recovers gradually**, so it respects limits even though TCGdex's real limits weren't found/verified. On-demand fetches fail fast (2 attempts, 8 s timeout) and never block an add. |
| **No setup script; clear README instead** | A `start.sh` that generated the Typesense key was built and then removed at the owner's request ("if that's all it's doing, don't worry about the script"). The README has numbered steps including a one-line key generator. |
| **Settings as a slide-over overlay**, not a page | Owner: "might make the application feel more streamlined". `GET /settings` returns just the panel for htmx requests; a plain browser visit redirects to `/#settings`, which opens the overlay over the dashboard. Every settings form posts via htmx and the panel re-renders with a one-shot flash message. |
| **Backup is a validated zip with safety copy and rollback** | Owner made backup/restore the top priority once the app could hold real data. Design in §6. |
| **Value/pricing deferred** | Owner: ignore now, add later as optional. TCGdex payloads already include Cardmarket (EUR) and TCGplayer (USD) prices per variant; `normalize()` currently **drops** them. |

---

## 5. Conventions and patterns to follow

**Backend**
- New schema → new Alembic migration (SQLite needs `op.batch_alter_table` for column changes/drops). Never edit an old migration. Startup snapshots an existing DB before migrating. Update `MANIFEST.md`.
- Instance settings go in the `settings` table via `settings_store`. Keys are namespaced: `catalog.<game>.*`, `search.<game>.schema`, `account_*`.
- Anything that spawns background work (`asyncio.create_task`) must be in an **`async def`** route (that's why `create_library` is async). Blocking work (DB bulk writes, Typesense, file IO) goes through `asyncio.to_thread`.
- Never block the user on the network: catalog/Typesense failures degrade gracefully (DB fallback search, "details will fill in later").
- Typesense schema changes: edit `GameModule.search_fields`; the stored schema fingerprint triggers an automatic rebuild at startup (`search.reindex_if_needed`).
- Validate on the server; return user-presentable messages. Put user-facing errors in `request.session["flash"]` (shown once, inside the overlay or page).

**Templates / htmx**
- Fragments are prefixed `_`. Full pages extend `base.html`. `web.render()` supplies the common context (user, nav libraries, csrf token, flash).
- Use **`hx-confirm`**, not `onsubmit="return confirm()"` (htmx would still send the request).
- htmx does **not** swap 4xx responses; validation errors are returned as **200** re-rendered forms. Use `HX-Refresh` / `HX-Redirect` response headers to reload/navigate after a dialog action.
- File downloads (`/settings/backup/download`) must be plain forms, not htmx.
- Jinja autoescape turns `'` into `&#39;` in rendered HTML (matters in test assertions).

**Entries (collection data)**
- Identical cards **stack** into one entry (same library + card + finish + condition + language + location). Entries with extra fields (graded slabs) **never merge**. Extra fields live in `Entry.extra` (JSON) and are declared per game in `EntryField` (with `depends_on`, e.g. grade only if graded).
- `finish` is stored as the human label (`"Reverse Holo"`); the module maps provider variant keys to labels.

**Tests**
- `pytest` from the repo root. `conftest.py` points `SPARK_DATA_DIR`/`SPARK_CACHE_DIR` at temp dirs *before* importing the app and runs migrations once; **all tests share one database**, so tests must reset what they touch. Delete `Entry` rows **before** `CatalogCard` rows (foreign key).
- Typesense is faked (`fake_ts` fixture patches `search.client`); the catalog source is faked with `httpx.MockTransport` (`tests/helpers.py::mock_provider`). The two JSON fixtures are **real TCGdex responses pasted by the owner**: treat them as the source of truth for the API shape.
- `owner` fixture = logged-in `TestClient`; `owner.csrf()` fetches a token; `owner.settings()` returns the Settings fragment (it needs the `HX-Request` header).
- Every feature gets tests, including failure paths. Run the suite in a couple of different file orders before declaring done (shared-DB isolation bugs only show up that way).

---

## 6. Subsystem notes worth knowing

**Catalog sync (`catalog/sync.py`)**: modes `auto` (index → throttled details; what first-library bootstrap runs), `index` ("Update catalog"), `details` (all cards lacking details), `refresh` (everything), `reindex` (Typesense only). One job per game at a time (`SyncState`). `_store()` upserts, **never downgrades** a detailed row to a brief one, merges `data` so index-only fields (series, release date) survive, then indexes into Typesense (failure there only sets a warning). `fetch_details(game, ids)` is the on-demand path used by add-to-library. `resume_background()` runs at startup.

**TCGdex shape (confirmed from owner-pasted payloads)**: `GET {base}/v2/{lang}/sets/{id}` → set metadata + `cards:[{id, localId, name, image}]`; `GET .../cards/{id}` → full card (types, hp, stage, rarity, variants, attacks, `pricing`, `variants_detailed`…); `image` is a base URL. The code builds `{image}/{low|high}.webp` (**from TCGdex docs, not yet confirmed live**).

**Search (`search.py`)**: `search_catalog()` queries Typesense; on *any* error it falls back to a basic SQL search so the page keeps working. Facet dropdown values come from a cached facet query (DB fallback for rarity/set). Typesense client is configured with `num_retries=1` so a down server fails fast.

**Backup (`backup.py`)**: zip = `manifest.json` (format, app version, schema revision, sha256 of the DB, counts) + `spark.db` (+ `images/` optional). Created with SQLite's online-backup API (safe while running) and integrity-checked. **Restore** validates everything first (zip, manifest, format, known schema revision, checksum, integrity, safe image paths) → makes `pre-restore-*.db` → copies the backup **into the live database** (no file swap, so connections/WAL stay valid; `engine.dispose()` after) → runs migrations → on any failure after the copy, copies the safety copy back. Older-schema backups are upgraded; newer ones refused. Refuses to run while a sync is running. Restoring replaces the account too. Typesense is rebuilt afterwards; `secret.key` is not part of backups.

**Image cache (`images.py`)**: files under `data/cache/cards/<game>/<set>/<id>_<size>.<ext>`; atomic writes; only fetches for cards that exist in the catalog (so it can't be used as an open proxy).

---

## 7. Gotchas already hit (don't rediscover)

- TCGdex image URLs, rate limits and the self-hosted server were not verifiable from the sandbox (see §8).
- `asyncio.Semaphore`/tasks and htmx polling: closing the Settings overlay **empties its body** so progress polling stops.
- Backup/restore: close the request's DB session before restoring (`db.close()`), and don't restore during a sync.
- The login throttle keys on `request.client.host`; behind a reverse proxy that's the proxy's address (owner plans proper reverse-proxy support later).

---

## 8. Verified vs unverified

**Verified by automated tests** (fakes/mocks): all logic listed in §2, including migrations from older schemas, restore edge cases, htmx fragment contracts, guest/auth rules, rate-limit backoff.

**Verified against real data pasted by the owner:** the shape of a TCGdex card and set response; the owner ran the Docker build, saw the catalog sync working, and reported "everything looks good so far" for the version before add-to-library.

**NOT verified: treat as risks and ask the owner to test:**
1. **Browser behaviour of the htmx UI**: the add/edit dialog, the Settings drawer (open/close, tabs persisted in `sessionStorage`, refresh-on-close after changes), `hx-confirm`, multipart restore via `hx-encoding`, and the assumption that an XHR redirect (303 → `GET /settings`) **keeps the `HX-Request` header**. No browser was ever run.
2. **Real Typesense** (`typesense` python client calls, schema creation, `import_` result shape, facets). Only a fake was used.
3. **Real Docker build/run** of everything added after the owner's last test (add-to-library, backup/restore, overlay, the adaptive limiter).
4. **TCGdex specifics**: image URL pattern `/{low|high}.webp`; the actual public rate limits (10 req/s default is a guess, protected by adaptive backoff); the optional self-hosted `tcgdex/server` image (compose template is untested; one third-party report said its memory use can be heavy).
5. Large real-world data volumes (a 20k-card synthetic test showed backup 0.3 s / restore 0.2 s, but synthetic data compresses far better than real data).

---

## 9. Roadmap (suggested order)

1. **Dashboard** (first version built: `app/dashboard.py`, vendored GridStack 12.2.1, CSS bar charts, saved layouts for global and per library, guests read-only). Left: add/remove/configure widgets; browser testing.
2. **Collection search** (built: owner decision: search covers only the CURRENT library plus its game's catalog, never other libraries; default both, filter for one. `/catalog?library=ID`. The All libraries page searches all libraries plus catalog. Centered search box with live preview (`_searchbox.html`, `/search/preview`). Dashboards are locked until "Edit layout" is pressed. Search defaults to pokemon when no library; loop over games when a second is added. Instead of an `entries_<game>` collection, `cards_<game>` docs carry derived `library_ids` (`[0]` = unowned), kept current by SQLAlchemy session hooks in `search.py`; bulk `query.delete/update` bypasses them. Notes and location are not searched; guests have no search.) Original plan: **Collection search with Typesense** (owner wants fast search for the collection too, not just the catalog): an `entries_<game>` collection with `library_id` facet; keep it in sync on add/edit/remove and rebuild on restore; search must go through Spark and respect guest visibility.
3. **Import**: CSV import (owner said "all of these options": manual, bulk, photo scanning; scanning "later"). Moxfield/Deckbox/TCGplayer formats; map rows to catalog cards; queue detail fetches for imported cards.
4. **Scheduled automatic backups** with retention (owner: "down the road"); the backups directory and `create_backup()` are ready for it.
5. **Value/pricing** as optional info: stop dropping TCGdex `pricing`/`variants_detailed` in `normalize()`, add price fields/tables, per-currency handling, value widgets on dashboards (never the headline).
6. **More games** (MTG, Yu-Gi-Oh! were named by the owner): write a `GameModule` + a provider and register both. Candidate sources I suggested but did **not** verify: Scryfall (MTG), YGOPRODeck (Yu-Gi-Oh!). Remove the `"pokemon"` route defaults when this happens.
7. **Reverse-proxy support** (owner's note: "later"): trusted forwarded headers for the client address; `SPARK_COOKIE_SECURE=1` already exists for HTTPS.
8. **Housekeeping**: vendor htmx/Alpine/GridStack instead of unpkg; a card-detail view (attacks, set completion using `set_total_official`); photo scanning; mobile polish; wishlist/set-completion ideas (none requested yet).

---

## 10. How to work on this

```bash
# tests (no Docker needed)
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
pytest

# run locally without Docker (Typesense optional: search falls back to SQL)
export TYPESENSE_API_KEY=anything   # local dev does not use app/launch.py
python -m app.startup && uvicorn app.main:app --reload     # http://localhost:8000

# real stack (owner's way)
docker compose up -d --build                                # http://localhost:8080
```

Working agreements that have served well:
- **Say what you couldn't test.** The owner relies on this; end each delivery with what is verified vs. not.
- Prefer defaults that need no thought; make behaviour configurable in Settings rather than env vars when a normal user might want to change it.
- Keep user-visible messages plain and actionable (what happened, what to do).
- After a change: run the full suite (and in a second file order), update `README.md` if user-facing, update `MANIFEST.md` if files/routes/tables changed, and update this file if a decision changed.
- Deliver as a zip of the repo (without `data/`) when working in a sandbox.

**Suggested opening prompt for a new session:** "Read `agent/CONTEXT.md` and `agent/MANIFEST.md`, run the test suite to confirm the baseline, then build roadmap item 1 (the dashboard). Ask me before changing any decision in section 4."

## v1.0.0 notes
- Settings has an About tab (version, DB revision, repo link https://github.com/matt-waldeck/Spark, license, credits).
- `start.sh` is not referenced by the README (which creates `.env` by hand); decide whether to keep or delete it.

## v1.1.0 notes
- Typesense is bundled in the app image (one container, `app/launch.py`); the owner reports it works well.
- Card detail popup; "Date First Acquired" (a stack keeps its earliest date); themed dropdowns; settings layout.
- "My Cards" tab; Sets tab with Master Set and Secret Rares toggles (`app/sets.py`).
- Abilities and Trainer/Energy effect text are now stored; older catalogs need "Re-download everything".
