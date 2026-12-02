# Third-Party Notices

Brain-Eleven adapts architectural patterns and selected workflows from open-source projects. Their license notices are reproduced below.

## avenoxai/avenoxbeyin

- **Source:** https://github.com/avenoxai/avenoxbeyin (V3.20.0)
- **License:** MIT License

```text
MIT License

Copyright (c) 2026 Avenox

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### Adapted Modules and Patterns

| Brain-Eleven Module | Adapted Pattern | Intentionally Omitted / Notes |
|---|---|---|
| `brain_eleven/runtime/companion.py` | Companion notes (`Core.md`, `Kurallar.md`) and continuity prompt patterns | External runtime/panel adapters omitted |
| `brain_eleven/runtime/receipts.py` | Immutable per-outcome receipts pattern | Adapted for Brain-Eleven project registry & safety checks |
| `brain_eleven/runtime/session_cards.py` | Verbatim monthly archiving of session cards (`Arşiv/`) | Replaced by `compact.py` in v2 |
| `brain_eleven/runtime/yakala.py` | Inbox capture (`Gelen/`) workflow | Windows Start Menu hotkey implemented natively without listener |
| `brain_eleven/vault/records.py` | v2 Markdown receipts (`Sonuçlar/` + `Günlük/`), learnings, and `Gelen/` yakala inbox | Zero-dependency stdlib Markdown workflow |
| `brain_eleven/vault/writer.py` | Hash-checked note edits, cross-platform locks, and write-ahead intent recovery | Locks/intents kept outside vault; Jev/web panel adapters omitted |
| `brain_eleven/vault/tasks.py` | Markdown task notes under `Görevler/` with monotonic revision checks | Client-specific task bridges omitted |
| `brain_eleven/vault/hooks.py` | SessionStart continuity ordering, per-session dedup, PreCompact fallback card, and one-time Stop receipt nudge | Multi-client adapters (OMP/Kiro/Pi), web panel, and Jev omitted |
| `brain_eleven/vault/compact.py` | Verbatim monthly archiving of oversized Companion notes (`Arşiv/`) | Uses locked hash-checked writer; no summarization |
| `templates/claude/skills/beyin*/SKILL.md` | Agent-driven vault note writing protocol (`beyin` skill suite) | Adapted for Turkish numberless folders and Brain-Eleven CLI |
