# Brain-Eleven v2 — Project Rules

## Purpose

Read [AMAC.md](AMAC.md) before any work: it defines what Brain-Eleven is for, how success is judged, and its limits. Do not start work that does not serve it. Only Eleven approves changes to that page.

## Source of Truth & Architecture

1. **Obsidian Markdown files are the single source of truth.** Never introduce a shadow memory store (`MemoryStore`), approval queue, or background HTTP service.
2. **Keep runtime artifacts out of the vault.** SQLite (`index.sqlite`), locks, crash intents, session caches, fallback cards, note history (`history/`), installation manifests, measurements, and `project-registry.json` belong exclusively under `state_dir_for_vault(vault)` (`~/.brain-eleven/state/<digest>/` or `BRAIN_ELEVEN_STATE_DIR/<digest>/`), plus `~/.brain-eleven/vault.json` (or `BRAIN_ELEVEN_STATE_DIR/vault.json`) for default vault selection.
3. **Pure Python >=3.11 stdlib core.** Do not add third-party runtime dependencies to `brain_eleven/` or `pyproject.toml` `[project].dependencies`.

## Safe Vault Writes

- Always write, modify or delete vault notes through `brain_eleven/vault/{writer,history,tasks,records,compact,standards}.py` (`note_create`, `note_edit`, `note_delete`, `note_restore`, `task_create`, `task_update`, `write_receipt`, `write_learning`, `vault_yakala`, `companion_compact`, `standard_init`, `standard_record`) so file locking, SHA-256 conflict detection, intent logging, secret filtering, saved old versions, and index updates stay intact.
- Use `contextlib.closing(sqlite3.connect(...))` with `isolation_level=None` + explicit `BEGIN IMMEDIATE` for write transactions so Windows does not leak open file handles.

## Repository Hygiene & Testing

- **Untracked files in the working tree** may belong to the user (e.g., local vault notes, plan `.docx`, docs). Never run `git add -A`, `git add .`, or clean untracked files; stage explicit paths only.
- **Test isolation:** Always isolate tests with `BRAIN_ELEVEN_STATE_DIR` pointing inside `tmp_path` and pass `home=tmp_path` / `set_default=False` to `install`/`uninstall`/`doctor`. Never touch `~/.claude/` or `~/.brain-eleven/` during tests.
- **Verification commands:**
  - `python -m compileall -q brain_eleven tests`
  - `python -m pytest tests -q`
- **Status tracking:** Update only the top of `NEXT.md` with 2–3 concise lines per completed stage/session. Never create extra report, contract, or audit `.md` files.
