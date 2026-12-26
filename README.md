# Brain-Eleven v2

Obsidian-first **Markdown second brain** for Claude Code and Codex, built strictly on the Python >=3.11 standard library with an out-of-vault SQLite inverted index, locked SHA-256 safe writes, and fail-open hooks.

> Legacy v1.5 (FastAPI service + `MemoryStore` + approval queue) is preserved under git tag `v1.5-final`.

Projenin amacı, hedefi ve sınırları: [AMAC.md](AMAC.md).

## Core Principles

- **Obsidian-first, Markdown is the single source of truth:** Every note, decision, concept, task, receipt, inbox item, and companion card lives in plain `.md` files with YAML frontmatter.
- **Zero hidden files inside the vault:** SQLite `index.sqlite`, file locks, crash-recovery intents, hook session caches, fallback cards, installation manifests, and project mappings live outside the vault (`~/.brain-eleven/state/<digest>/` or `BRAIN_ELEVEN_STATE_DIR/<digest>/`, with `~/.brain-eleven/vault.json` storing the default vault path).
- **Pure Python stdlib core:** No runtime `pip install` needed. Requires Python 3.11+.
- **Locked + hash-checked writes:** Cross-process locks (`msvcrt.locking` on Windows, `fcntl.flock` on POSIX), expected SHA-256 verification before edits, crash intent logs, and secret rejection before writing.
- **Fail-open hooks:** Hook events (`SessionStart`, `UserPromptSubmit`, `PreCompact`, `Stop`, `SessionEnd`, `SubagentStart`, `PostToolUse`, `UserPromptExpansion`) budget context and never crash or block a Claude Code session.

## Vault Layout

- `Companion/` — `Core.md`, `Kurallar.md`, `Last-Session.md`, `Threads.md`
- `Projeler/` — Per-project rules, decisions, and notes (`Projeler/<proje>/...`)
- `Bilgi/` — `index.md`, `Kavramlar/`, `Bağlantılar/`, `Standartlar/`
- `Görevler/` — Active and completed Markdown task notes (`gorev-XXXX`)
- `Sonuçlar/` — Work outcome receipts (`YYYY-MM-DD-HHMMSS-<slug>.md`)
- `Günlük/` — Daily summary Markdown logs (`YYYY-MM-DD.md`)
- `Gelen/` — Quick capture (`YYYY-MM-DD-HHMMSS-<slug>.md`) + attachments (`Ekler/`)
- `Arşiv/` — Archived notes and compacted Companion sections (`Arşiv/Last-Session-YYYY-MM.md`, `Arşiv/Threads-YYYY-MM.md`)

## Quick Start

Türkçe kurulum ve kullanım kılavuzu: [KULLANIM.md](KULLANIM.md).

```powershell
# 1. Initialize a v2 vault (or upgrade an existing directory)
python -m brain_eleven init-vault C:\path\to\Brain-Eleven-Kasa

# 2. Enroll current repo (optional)
python -m brain_eleven --vault C:\path\to\Brain-Eleven-Kasa project add .

# 3. Install Claude Code hooks & Turkish v2 skills (additive, reversible)
python -m brain_eleven --vault C:\path\to\Brain-Eleven-Kasa install

# 4. Verify vault, index, note quality, and installation (JSON; `--ozet` prints a short Turkish summary with next steps)
python -m brain_eleven --vault C:\path\to\Brain-Eleven-Kasa doctor --ozet
```

When running skills from outside the Brain-Eleven repo, install editable once (`pip install --no-build-isolation --no-deps -e .`) or run `.\kur.ps1 -Kasa <yol>` on Windows to register the repo path in Python's user site-packages (`-Guncelle` pulls updates cleanly, `-Codex` also installs the Codex hooks and skills). `kur.ps1` ends with the `doctor --ozet` summary; a "dikkat gerekiyor" status there is not an install failure, it lists the steps left (e.g. approving hooks in Codex `/hooks`).

## CLI Highlights

- **Vault & search:** `init-vault`, `sync [--force]`, `search`, `context <query> [--explain]`, `context-pack`, `links`, `map`, `tags`, `karne`
- **Safe note I/O:** `note-read <path>`, `note-create <path> [--yerine/--dayanir] [--soz eleven-karar|eleven-fikir|ajan]`, `note-edit <path> --expected-hash <sha256>`, `note-delete <path> --expected-hash <sha256> --reason <text>`, `note-history [<path>] [--show <version>]`, `note-restore <path> [--version <version>]` (old versions are kept outside the vault)
- **Tasks & records:** `task-create`, `task-update --expected-revision <n>`, `receipt`, `learn [--domain --review-at]`, `stale`, `ask`/`questions`, `recap`, `yakala`, `companion-compact`
- **Standards:** `standard-init`, `standard-list`, `standard-load`, `standard-rules`, `standard-record`
- **Upkeep:** `mine` (session mining), `compile-candidates`/`compile-prepare`/`compile-apply`, `dream prepare/apply` (weekly tidy), `rapor [--days 7] [--ozet]` (weekly hook and note report; `--ozet` prints the Turkish page instead of JSON)
- **Search quality & extras:** `eval-retrieval --set fixture|hard|standard|vault`, `exam build` (freezes real questions from `Hafıza-Sınavı.md` and answered `Açık-Sorular` into a dev/holdout exam outside the vault; `--set vault` then uses it), `embed enable --auto` (optional local Ollama vectors; `install` turns auto mode on and SessionStart keeps vectors current in the background), `mcp` / `mcp-config` (stdlib MCP server)
- **Installation & health:** `install [--client codex]`, `uninstall`, `doctor`, `project add|liste|arsivle|geri-al|tasi`, `contract --json`

## Skills Installed (`~/.claude/skills/`)

- `beyin` — Search, read, write, link, task, receipt, learn, recap, and `companion-compact` via Brain-Eleven CLI
- `beyin-doktor` — Run health diagnostics and resolve broken links, stale drafts, conflicts, or oversized Companion files
- `beyin-guncelle` — Check, pull, and verify Brain-Eleven git repo updates (and roll back cleanly)
- `beyin-yakala` — Quick capture text, links, clipboard, or files into `Gelen/YYYY-MM-DD-HHMMSS-<slug>.md`
- `beyin-maden` — Turn finished long sessions (mining queue) into evidence-backed decisions, lessons and open questions
- `beyin-derle` — Compile many lessons on one topic into a single reusable checklist note
- `beyin-toparla` — Weekly tidy: merge duplicates, retire outdated decisions (never deletes notes)
- `/devam`, `/durum`, `/birlestir`, `/konus` — Owner-typed short commands: continue, read-only status, merge when green and reviewed, talk only (in Codex: `$devam` …)

## Releases

Semantic versioning; release notes and cadence are in [CHANGELOG.md](CHANGELOG.md). Releases are published on GitHub Releases only.

## Tests & Notices

```powershell
python -m pytest tests -q
```

Third-party attributions (including MIT-licensed patterns adapted from `avenoxai/avenoxbeyin`) are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
