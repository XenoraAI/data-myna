# Contributing to DataMyna

Bug reports, ideas and pull requests are welcome. By taking part you agree to the [code of conduct](CODE_OF_CONDUCT.md). For a larger change, open an issue first so we can agree on the shape of it.

## Set up

`npm run setup`, then `npm run dev`. The README lists what you need. On macOS the app runs from `.dev/DataMyna.app`, a copy of Electron with the app's name and icon (`scripts/dev-app.mjs`). It is made again when Electron, the name, the version or the icon changes, and can be deleted at any time.

## Checks

```sh
npm test                    # types, lint, unit tests and the engine's tests
npm run test:app            # the real app, driven by Playwright; pictures go to test-results/shots
```

- On Linux without a screen: `xvfb-run -a npm run test:app`.
- `PG_TEST_URL=postgresql://user@host/db` also runs the tests that need a PostgreSQL server. `MYSQL_TEST_URL`, `MARIADB_TEST_URL`, `MSSQL_TEST_URL` and `MONGO_TEST_URL` do the same for the SQL Editor tests. Use empty throwaway servers and an administrator login: the tests create and drop tables, databases (`dm_own`, `dm_second`, `dm_closed`, `dm_walk_second`) and a login (`dm_login`). The app walk needs at least two tables in the PostgreSQL database.
- `bash scripts/test-like-ci.sh` runs the engine's tests as the checks of your pull request do: on Linux, with all five kinds of databases. It needs only Docker, and about 5 GB for the images. For a part: `bash scripts/test-like-ci.sh tests/test_terms.py`.
- `DM_APP=path/to/the/executable npx playwright test` tests a packaged app. Do this after changing `engine/engine.spec` or a Python package: a module can be missing only there.
- No test calls a real AI provider. `engine/tests/fake_ai.py` stands in, also by hand: run it with `engine/.venv/bin/python engine/tests/fake_ai.py 9999`, then connect `http://127.0.0.1:9999/v1` with the key `test-key` as a custom server.

## Send a change

1. Branch off `main`, for example `fix/filter-crash`. One subject per pull request.
2. Run the checks above, and add a test when behavior changes.
3. Write commit messages as [conventional commits](https://www.conventionalcommits.org): `fix(editor): keep the filter after a sort`.
4. Open a pull request against `main` and fill in the template.

## Where things are

| Folder | What |
|---|---|
| `electron/` | Window, menu, encryption key, starting the engine, the shells of the terminal |
| `src/` | The interface: `ask/`, `editor/`, `sources/`, `settings/`, `terminal/`; shared parts in `ui/` and `lib/` |
| `.github/workflows/` | `ci.yml` runs the same checks for every pull request, and builds and opens the installers for Linux and Windows; `release.yml` builds all of them after a merge |
| `src/styles.css` | Every color, size and shadow, for light and dark |
| `engine/src/adapters/` | One file per kind of database |
| `engine/src/security/` | The read-only SQL check, what kind of change a statement is, and encryption |
| `engine/src/llm/` | AI providers and prompts |
| `engine/src/service/` | What the app does; `routers/` is the thin HTTP layer above it |
| `engine/src/repository/` | SQLite. Add a migration at the end of the list, never change an old one |

## Rules

- AI must never change the user's data. Only `editor_service.py` may use `adapters/changes.py`, and only for statements the person confirmed on a data source that allows changes. A new way to run a query goes through `security/` and gets tests that try to break it.
- Secrets are encrypted at rest and never logged or sent back to the interface.
- Only what the person types or pastes may reach the terminal. The app never writes to it, least of all text from an AI or a database.
- No telemetry, and no network calls the user did not ask for.
- Keep it small: a new dependency needs a reason, and its license must allow redistribution under Apache 2.0.
- Write interface text in plain words.

By contributing you agree that your work is licensed under the Apache License 2.0.
