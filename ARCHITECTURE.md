# Brain-Eleven v2 Architecture

## Overview

Brain-Eleven v2 eliminates background HTTP services, vector databases, and approval queues in favor of direct, locked Markdown file operations backed by a disposable out-of-vault SQLite inverted index.

```
Claude Code Hooks / Skills / CLI
        │
        ▼
brain_eleven/vault/          (Pure stdlib core)
  ├── init_vault.py          Initialize v2 folder structure & templates
  ├── paths.py               Vault path safety, symlink/reparse rejection, default vault config
  ├── frontmatter.py         Minimal deterministic YAML/JSON frontmatter parser/serializer
  ├── search_text.py         Turkish ASCII folding, suffix normalization & query expansion
  ├── index.py               Out-of-vault SQLite index (notes + note_terms prefix scoring, incremental sync)
  ├── writer.py              Locking (msvcrt/flock), sha256 verification, crash intent log, secret filter
  ├── history.py             Old note versions (state_dir/history/), reversible delete, restore
  ├── tasks.py               Markdown tasks under Görevler/ with optimistic revision checks
  ├── records.py             Receipts (Sonuçlar/ + Günlük/), learning drafts, recap, inbox (yakala)
  ├── compact.py             Verbatim Companion/ archival into Arşiv/<Dosya>-YYYY-MM.md
  ├── standards.py           Stage 8 reusable standards under Bilgi/Standartlar/<slug>/
  ├── hooks.py               Fail-open budgeted context delivery & session deduplication
  ├── session_fit.py         Fits SessionStart sections into the budget; counts every rule or topic left out
  └── doctor.py              Layout, SQLite sync, wikilink/draft/topic quality, hook & skill checks
        │
        ├──► Markdown Vault  (Single source of truth; zero hidden index/lock/json files inside)
        └──► State Dir       (~/.brain-eleven/state/<sha256[:16]>/ or BRAIN_ELEVEN_STATE_DIR/<sha256[:16]>/)
```

## Runtime & Infrastructure (`brain_eleven/runtime/`, `brain_eleven/infrastructure/`, `brain_eleven/projects/`)

- `runtime/launcher.py`: Entry point invoked by Claude Code hooks; normalizes stdin payloads, calls `vault/hooks.py`, updates `last-hook.json`, and always exits `0` (fail-open).
- `runtime/install.py`: Additive & reversible hook/skill installer for `~/.claude/settings.json` and `~/.claude/skills/`, tracking owned entries in `installation.json` without overwriting user edits.
- `runtime/capture_safety.py`, `runtime/secret_check.py`: Deterministic secret/credential, transcript, and payload size guards enforced before writing notes.
- `infrastructure/locking.py`: Cross-platform advisory file lock (`msvcrt.locking` / `fcntl.flock`).
- `projects/registry.py`: Out-of-vault `project-registry.json` with revisioned optimistic writes.

## Hook Context Budgets (`brain_eleven/vault/hooks.py`)

| Event | Budget / Behavior |
|---|---|
| `SessionStart` | `<= 9500` chars (`Companion/` + enrolled project brief + top model cards + open tasks + recent receipts) |
| `UserPromptSubmit` | `<= 3500` chars per turn; `note_terms` inverted index search with session-level dedup by note piece: `given.py` keeps the numbers of the whole sentences/items printed per note SHA (`sessions/<hash>.json`), so an unseen section of the same note can still come |
| `SubagentStart` | `<= 2500` chars |
| `PreCompact` | Writes the session's own card and the shared fallback card outside the vault (`state_dir/fallback-cards/`). Claude: plain stdout joins the summarizer's instructions. Codex: `systemMessage`, shown to the user only. Antigravity has no such event |
| `SessionStart` (`compact`) | Gives back only this client + session's own card: the user's limits that still hold (`limits.py` follows later messages: lifted, replaced, partial, conflicting; unclear ones say `UNKNOWN` with their source), the last request, count of later messages and what was cut. The hook's message list is compared with the transcript; a request is called the last one only when both agree. No card: says `UNKNOWN`, never another session's card |
| `Stop` / `SessionEnd` | Single-shot reminder when session touched repo without a `receipt` |
| `PostToolUse` / `UserPromptExpansion` | `<= 800` chars (Skill note) |

## Concurrency & Crash Safety

Every write acquires a digest-scoped lock file inside `state_dir/locks/`, checks expected file SHA-256 (or revision for tasks), scans content against `capture_safety`, writes an intent file under `state_dir/intents/{lock_digest}--*.json`, replaces the target Markdown file atomically via temp file + `fsync`, and cleans up its intent only after the write completes. Stale intents for the same lock digest are recovered inside the lock on the next operation or during `doctor`.
