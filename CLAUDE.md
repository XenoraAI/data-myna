# For coding agents

Read CONTRIBUTING.md first: set-up, checks, folder map and rules.

- The engine's API answers in camelCase. `src/lib/api.ts` is its one client and holds the types; change both sides together. Exceptions: investigation `steps` and `forecasts` keep snake_case.
- `allowed=None` in `security/sql_guard.py` means SQL a person wrote, on any table their login can read. AI-written SQL always gets the chosen tables.
- AI only reads. The one write path is `adapters/changes.py`, used only by `service/editor_service.py` after a one-time confirmation (`_confirmed`). `sql_guard.py` stays read-only; `security/statements.py` splits and classifies what it refuses.
- Loaded files are one DuckDB file per source, always opened with `LOCKED` (`adapters/files.py`). `_Gate` decides who opens it how; only `Writer` writes, one checked statement at a time. `DatasourceService.change_files` writes down which tables were edited before a change runs, and `update_files` never replaces those without `lose`. It copies the database first, for `undo_load`.
- The SQL Editor can run in another database or schema of the same server (`EditorService._open`). Only names that the server lists are taken, and only `adapter.database` and `adapter.schema` change. Changes may run by default; a person can make one database Read-only (`read_only` in `domain/models.py`; `""` is the source's own). AI stays in the source's own database.
- A question about several sources (`service/cross_service.py`): each query passes its own source's guard, the rows meet in `adapters/joined.py` (DuckDB in memory, locked), and nothing runs until the person confirmed the match (`match_repo`). An incomplete or doubtful result always carries a warning.
- Personal columns (`pii` in the business context): `security/personal.py` decides. Every query of the AI goes through `checked()` in `service/sql_query_service.py`, runs as `.run`, and its rows through `.cover()` before anything reads them. Error texts for the AI go through `told()`. Never send or log rows or errors of an AI query past these.
- Nothing goes to the AI before the person asked for it. Its libraries never read the shell's variables (`_forget_shell` in `llm/client.py`); `security/address.py` decides where an own server may be.
- No source changes its provider unasked: not one set to a local model (`custom/…` on this computer or an agreed private network), and not one whose provider was removed. `llm/consent.py` decides; `providers.resolve` refuses as the last line. Give every new AI call the model from there.
- The app opens without its saved keys when the keychain refuses (`electron/keys.ts`): the engine then gets no key, and `security/crypto.py` neither saves nor opens a secret. A refusal lasts as long as the process, so only a new start asks again. Never show a message box without a window as its parent: macOS then stops the whole app, Quit included.
- Tests use keychain entries with a suffix, made by the app itself, so that macOS asks nobody (`tests/app/keys.spec.ts`).
- A vote is part of the answer's message in the chat. Table `answer` is only an index of the answers, written with the chat (`repository/quality_repo.py`), so what is deleted from a chat is gone there too. Votes and notes never go to the AI. A test of a verified question starts only by a click, asks without the saved query (`fresh`), and never on a schedule.
- State that must survive a change of screen lives in stores (`src/lib/state.ts`, `src/lib/chats.ts`), not in components. The SQL Editor stays mounted.
- Use the tokens in `src/styles.css` and the parts in `src/ui/primitives.tsx`. No new colors in components.
- After changing the interface, run `npm run test:app` and look at the pictures in `test-results/shots`, light and dark.
