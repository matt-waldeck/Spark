# Spark: MANIFEST

_What every file is and what the app exposes. Read `CONTEXT.md` first for the why. This file is generated from the repository and checked for completeness (every file must have a description); if you add, move or delete files, update it._

**App version:** 1.1.0 · **Schema revision:** 0004 · **Tests:** see the Tests section · **Python:** 3.12

## Files

### Project root

| File | Lines | Purpose |
|---|---:|---|
| `.env.example` | 6 | Optional settings only (`SPARK_COOKIE_SECURE`). |
| `.gitignore` | 5 | Ignores `data/`, `.env`, caches, venvs. |
| `Dockerfile` | 9 | Python 3.12-slim image. Start command: `python -m app.startup && uvicorn app.main:app` (migrate, then serve). |
| `README.md` | 153 | User-facing docs: quick start, updating, data layout, backup & restore, catalog sources/sync modes, access model, troubleshooting, tests. |
| `alembic.ini` | 18 | Alembic config. `script_location = migrations`; DB URL comes from `app/config.py`, not this file. |
| `docker-compose.yml` | 34 | One service, `spark` (:8080), with Typesense inside it. Commented template for an optional self-hosted `tcgdex` service. Volumes under `./data/`. |
| `pytest.ini` | 3 | `pythonpath = .`, `testpaths = tests`. Run pytest from the repo root. |
| `requirements-dev.txt` | 1 | pytest. |
| `requirements.txt` | 10 | Pinned runtime deps: fastapi, uvicorn, sqlalchemy, alembic, jinja2, python-multipart, typesense, httpx, argon2-cffi, itsdangerous. |

### `app/` backend

| File | Lines | Purpose |
|---|---:|---|
| `app/__init__.py` | 1 | `__version__` (currently 1.1.0). |
| `app/auth.py` | 57 | argon2 password hashing, login throttle (5 failures / 5 min per `request.client.host`, in memory), CSRF token helper, session fingerprint of the password hash. |
| `app/backup.py` | 283 | Backup & restore engine (zip = manifest.json + spark.db [+ images/]). Validate-then-swap with a safety copy and automatic rollback. SQLite online-backup API; restores INTO the live DB (no file swap). Threading lock so only one backup/restore runs at a time. |
| `app/launch.py` | 90 | Container entry point: starts the bundled Typesense, waits for it, runs `app.startup`, then uvicorn; exits if either process dies. |
| `.github/dependabot.yml`, `.github/workflows/test.yml` | | Monthly Typesense update PRs; unit tests plus a real-container search test (`tests/smoke_typesense.py`). |
| `app/static/dropdown.js` | | Themed replacements for `<select>` and `<input list>` popups; native fields stay in the forms. |
| `app/templates/_card_detail.html`, `_detail_pokemon.html` | | Card popup (`GET /cards/{game}/{source_id}`); game-specific sections in `_detail_<game>.html`, fact rows from `GameModule.detail_fields`. |
| `app/templates/library_sets.html`, `library_set.html` | | Sets tab (signed-in only): per-set progress and owned/missing checklist. Toggles: Master Set (each finish counts) and Secret Rares (auto-on per set if one is owned); logic in `app/sets.py`. Logos via `GET /setimg/{game}/{set_id}`. |
| `app/config.py` | 27 | Env/paths: `SPARK_DATA_DIR`, `SPARK_CACHE_DIR`, `BACKUP_DIR`, `DB_PATH`, Typesense settings, session `SECRET_KEY` (generated once into `data/spark/secret.key`), `SPARK_COOKIE_SECURE`. |
| `app/dashboard.py` | — | Widget data, layout placement, `POST /dashboard/layout` and `POST /library/{id}/layout` (login). Global layout in setting `dashboard.global`. |
| `app/templates/_widgets.html` | — | Widget grid shared by both dashboards. |
| `app/static/dashboard.js` | — | GridStack setup, save and reset. |
| `app/static/vendor/` | — | GridStack 12.2.1 script, CSS and license. |
| `tests/test_search_scope.py` | — | Ownership indexing and search scopes. |
| `tests/test_dashboard.py` | — | Layout placement, saving and validation. |
| `app/db.py` | 31 | SQLAlchemy engine/session (SQLite, WAL, foreign keys ON), `get_db` dependency. |
| `app/images.py` | 74 | Lazy image cache under `CACHE_DIR/cards/`: download on first view, atomic writes, size cap, per-file locks, stats, clear. |
| `app/main.py` | 272 | App assembly + core routes: first-run gate (setup redirect + CSRF check on every non-GET), lifespan (index check + resume background download), setup/login/logout, global & library dashboards, Settings overlay endpoint and settings POSTs (libraries, guests, password). Includes the three routers. |
| `app/models.py` | 67 | SQLAlchemy models: `Setting`, `Library`, `CatalogCard`, `Entry`. |
| `app/routes_backup.py` | 123 | Backup download/save/list/delete and restore (upload or saved) routes. |
| `app/routes_catalog.py` | 180 | Catalog browser + search results, image route, `settings_context()`, catalog-source settings/test/sync/stop/resume/reindex, cache clear. |
| `app/routes_library.py` | 261 | Add-to-library form/POST (stacking rules, on-demand detail fetch), a library's Cards page, edit/qty/delete entry routes, entry-form validation (`parse_entry`). |
| `app/search.py` | 218 | Typesense integration: collection per game (`cards_<game>`), documents, import, query/filter building, DB fallback search, facet values, health, schema fingerprint, `reindex_all`/`reindex_if_needed`. |
| `app/settings_store.py` | 18 | `get`/`set_many` over the `settings` key/value table. |
| `app/startup.py` | 50 | Runs before the server: if migrations are pending on an existing DB, snapshot it to `backups/pre-migration-*.db`, then `alembic upgrade head`. |
| `app/web.py` | 83 | Shared web helpers: `templates`, `Account`, `Redirect` exception, `current_user`, `require_user`, `visible_libraries`, `render()` (adds nav libraries, csrf token, one-shot flash), `log_in`. |

### `app/games/`

| File | Lines | Purpose |
|---|---:|---|
| `app/games/__init__.py` | 9 | `GAMES` registry. Add a game by writing a module and registering it here. |
| `app/games/base.py` | 48 | `GameModule`, `SearchField` (Typesense schema), `EntryField` (game-specific per-entry fields), default conditions/languages, `finish_options()`. |
| `app/games/pokemon.py` | 37 | The Pokémon TCG module: search schema, entry fields (graded/company/grade), variant->finish labels, default dashboard widgets, provider = tcgdex. |

### `app/catalog/`

| File | Lines | Purpose |
|---|---:|---|
| `app/catalog/__init__.py` | 44 | Provider registry (`PROVIDERS`), `provider_config()` (effective + override settings per game), `build_provider()`. |
| `app/catalog/base.py` | 21 | `ProviderError`, `SetRef`, and the documented (duck-typed) provider interface. |
| `app/catalog/sync.py` | 340 | Background catalog sync. Modes `auto|index|details|refresh|reindex`, `SyncState`, adaptive `_Limiter`, `fetch_details()` (on-demand), `resume_background()`, stop/cancel. |
| `app/catalog/tcgdex.py` | 184 | TCGdex provider (public API or self-hosted). `normalize()` (full card), `normalize_brief()` (card as listed in a set payload), URL normalization, default concurrency/background rate, retry/backoff, `throttled_count`. |

### `app/templates/` and `app/static/`

| File | Lines | Purpose |
|---|---:|---|
| `app/static/style.css` | 90 | All CSS (dark theme, cards, tables, dialogs, settings drawer). |
| `app/templates/_catalog_page.html` | 12 | htmx fragment: catalog result tiles + infinite-scroll sentinel + '+ Add' buttons. |
| `app/templates/_catalog_results.html` | 2 | htmx fragment: result count + tile grid (first page). |
| `app/templates/_entry_added.html` | 10 | htmx fragment shown in the dialog after adding a card. |
| `app/templates/_entry_form.html` | 59 | htmx fragment: the add/edit entry form (used for both modes, rendered into `#dlg`). |
| `app/templates/_library_tabs.html` | 4 | Dashboard | Cards tab bar for a library. |
| `app/templates/_settings_body.html` | 159 | The whole Settings panel (tabs: Libraries, Catalog, Backup, Account). Alpine for tabs, htmx for every form. Rendered into the `#settings` drawer. |
| `app/templates/_sync_progress.html` | 24 | htmx fragment: sync/download progress box with Stop button; polls itself every 2s only while running. |
| `app/templates/base.html` | 86 | Layout: header (library switcher, Catalog/Settings links, sign out), flash, the `#dlg` dialog and `#settings` drawer, and the single inline script that wires them. |
| `app/templates/catalog.html` | 32 | Catalog browser page (search box + filter selects + results; background-download banner). |
| `app/templates/global_dashboard.html` | 36 | Home: totals across (visible) libraries, cards per game, library list. |
| `app/templates/library_cards.html` | 62 | A library's Cards tab: table of entries, filter box, qty +/-, edit/remove (signed-in only). |
| `app/templates/library_dashboard.html` | 15 | A library's Dashboard tab (currently just stat cards; widgets not built yet). |
| `app/templates/login.html` | 14 | Sign-in form. |
| `app/templates/setup.html` | 16 | First-run account creation form. |

### `migrations/`

| File | Lines | Purpose |
|---|---:|---|
| `migrations/env.py` | 19 | Alembic env (SQLite batch mode on; DB URL from app config). |
| `migrations/script.py.mako` | 21 | Alembic revision template. |
| `migrations/versions/0001_initial.py` | 56 | libraries, catalog_cards, entries. |
| `migrations/versions/0002_auth.py` | 30 | users table + libraries.guest_visible (the users table was dropped again in 0003). |
| `migrations/versions/0003_single_account.py` | 45 | Replaces `users` with the key/value `settings` table (carries an existing account over). |
| `migrations/versions/0004_card_details_flag.py` | 26 | catalog_cards.details_loaded (+ index); existing rows marked loaded. |

### `tests/`

| File | Lines | Purpose |
|---|---:|---|
| `tests/conftest.py` | 114 | Sets env to temp dirs BEFORE importing the app, runs migrations, `FakeTypesense`, `fake_ts` and `owner` (logged-in TestClient with `.csrf()` and `.settings()`) fixtures. |
| `tests/fixtures/swsh3-136.json` | 1 | REAL TCGdex card response (Furret) pasted by the user. Source of truth for the card shape. |
| `tests/fixtures/swsh3-set.json` | 1 | REAL TCGdex set response (Darkness Ablaze) pasted by the user, trimmed to 4 cards. Source of truth for the set shape. |
| `tests/helpers.py` | 30 | Shared `mock_provider()` (httpx.MockTransport TCGdex) and fixtures loaders. |
| `tests/test_app.py` | 418 | Sync modes (index/details/auto/refresh), adaptive limiter, stop/resume, first-library bootstrap, search page + DB fallback, images, catalog-source config, schema-fingerprint reindex. |
| `tests/test_backup.py` | 276 | Backup contents, round-trip restore, older-version restore, 7 kinds of bad backup, rollback on failure, image handling, web routes. |
| `tests/test_library.py` | 218 | Add/stack/graded rules, validation, on-demand details, source-down behaviour, Cards page, qty/edit/remove, guest read-only, dashboard totals. |
| `tests/test_overlay.py` | 60 | Settings-as-overlay behaviour: fragment vs redirect, HX-Redirect, flash, all-forms-via-htmx, stop button fragment. |
| `tests/test_tcgdex.py` | 88 | Normalizers against the real fixtures, URL normalization, provider against a mock server incl. 429 retry. |

## HTTP routes

`login` = requires the signed-in account (`require_user`; signed-out requests redirect to `/login`, or send `HX-Redirect` for htmx requests). `guest-aware` = works signed-out only for libraries marked guest-visible (others return 404). `public` = no auth. **Every non-GET request must carry a `csrf_token` form field** (checked in `gate`).

| Method | Path | Handler | Access |
|---|---|---|---|
| GET | `/` | `main.global_dashboard` | guest-aware |
| GET | `/backups/{name}` | `routes_backup.download_saved` | login |
| GET | `/catalog` | `routes_catalog.catalog_page` | login |
| GET | `/catalog/results` | `routes_catalog.catalog_results` | login |
| GET | `/catalog/{game}/add/{source_id:path}` | `routes_library.add_form` | login |
| POST | `/entries` | `routes_library.add_entry` | login |
| POST | `/entries/{entry_id}` | `routes_library.update_entry` | login |
| POST | `/entries/{entry_id}/delete` | `routes_library.delete_entry` | login |
| GET | `/entries/{entry_id}/edit` | `routes_library.edit_form` | login |
| POST | `/entries/{entry_id}/qty` | `routes_library.change_quantity` | login |
| GET | `/healthz` | `main.healthz` | public |
| GET | `/img/{game}/{size}/{source_id:path}` | `routes_catalog.card_image` | public |
| GET | `/library/{library_id}` | `main.library_dashboard` | guest-aware |
| GET | `/library/{library_id}/cards` | `routes_library.library_cards` | guest-aware |
| GET | `/login` | `main.login_page` | public |
| POST | `/login` | `main.login` | public |
| POST | `/logout` | `main.logout` | public |
| GET | `/settings` | `main.settings` | login |
| POST | `/settings/backup/download` | `routes_backup.download_backup` | login |
| POST | `/settings/backup/save` | `routes_backup.save_backup` | login |
| POST | `/settings/backup/{name}/delete` | `routes_backup.delete_saved` | login |
| POST | `/settings/backup/{name}/restore` | `routes_backup.restore_saved` | login |
| POST | `/settings/cache/clear` | `routes_catalog.clear_cache` | login |
| POST | `/settings/catalog/{game}/config` | `routes_catalog.save_config` | login |
| GET | `/settings/catalog/{game}/progress` | `routes_catalog.sync_progress` | login |
| POST | `/settings/catalog/{game}/reindex` | `routes_catalog.start_reindex` | login |
| POST | `/settings/catalog/{game}/resume` | `routes_catalog.resume_download` | login |
| POST | `/settings/catalog/{game}/stop` | `routes_catalog.stop_download` | login |
| POST | `/settings/catalog/{game}/sync` | `routes_catalog.start_sync` | login |
| POST | `/settings/catalog/{game}/test` | `routes_catalog.test_connection` | login |
| POST | `/settings/libraries` | `main.create_library` | login |
| POST | `/settings/libraries/{library_id}/delete` | `main.delete_library` | login |
| POST | `/settings/libraries/{library_id}/guest` | `main.toggle_guest` | login |
| POST | `/settings/libraries/{library_id}/rename` | `main.rename_library` | login |
| POST | `/settings/password` | `main.change_password` | login |
| POST | `/settings/restore` | `routes_backup.restore_upload` | login |
| GET | `/setup` | `main.setup_page` | public |
| POST | `/setup` | `main.setup` | public |

Static: `/static/*` (CSS). Images are served by `GET /img/{game}/{size}/{source_id}` (public; only for cards in the catalog).

## Database (SQLite, `data/spark/spark.db`)

Migrations are Alembic (batch mode for SQLite): `0001` initial → `0002` auth → `0003` single account → `0004` card details flag. **Every schema change needs a new migration**; `app/startup.py` snapshots an existing DB before applying one.

| Table | Key columns / notes |
|---|---|
| `catalog_cards` | id, game, source_id, name, set_id, set_name, number, rarity, data, details_loaded |
| `libraries` | id, name, game, created_at, dashboard_layout, guest_visible |
| `settings` | key, value |
| `entries` | id, library_id, catalog_card_id, quantity, condition, finish, language, location, acquired_on, notes, extra |

`settings` key/value keys in use: `account_username`, `account_password_hash`, `catalog.<game>.base_url|language|concurrency|background_rate|last_sync|bootstrapped|background`, `search.<game>.schema` (Typesense schema fingerprint).

## On-disk layout (`data/`, created at runtime, git-ignored)

| Path | Contents |
|---|---|
| `data/spark/spark.db` (+ `-wal`, `-shm`) | The database |
| `data/spark/secret.key` | Session signing key (generated once; NOT in backups) |
| `data/spark/backups/` | `spark-backup-*.zip` (saved backups), `pre-restore-*.db`, `pre-migration-*.db` (automatic safety copies), temporary `.tmp-*`/`dl-*`/`.upload-*` entries during operations |
| `data/cache/cards/<game>/<set>/<id>_<size>.<ext>` | Image cache |
| `data/typesense/` | Typesense data (rebuildable index) |

## Typesense

One collection per game: `cards_<game>` (catalog, shared; **not** per-library). Schema comes from `GameModule.search_fields`; a fingerprint of it is stored in `settings` so a schema change triggers an automatic rebuild at startup. The index is disposable: SQLite is the source of truth.

## Tests

Run from the repo root: `pip install -r requirements.txt -r requirements-dev.txt && pytest` (71 tests, ~10 s, no network, no Docker, no Typesense: a `FakeTypesense` and `httpx.MockTransport` stand in).

| File | Tests |
|---|---:|
| `tests/test_app.py` | 24 |
| `tests/test_backup.py` | 22 |
| `tests/test_library.py` | 12 |
| `tests/test_overlay.py` | 7 |
| `tests/test_tcgdex.py` | 6 |
