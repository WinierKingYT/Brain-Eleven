"""Brain-Eleven v2 CLI. Safe locked writes into Markdown vault; index/state outside vault."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys
from typing import Any

from . import __version__
from .runtime.cli_output import use_utf8_stdout
from .runtime.mcp_server import RECEIPT_CLIENTS
from .vault import get_default_vault, state_dir_for_vault


def _build_contract_payload() -> dict[str, object]:
    return {
        "contract": 1,
        "version": __version__,
        "mode_env": {"var": "BRAIN_ELEVEN_MODE", "silent_value": "orchestra"},
        "trace_env": "ORCHESTRA_TRACE_ID",
        "commands": [
            {"name": "contract", "flags": ["--json"], "vault_required": False},
            {
                "name": "context",
                "args": ["<request>"],
                "flags": ["--project", "--all-projects", "--type", "--tag", "--trace-id", "--with-links", "--limit", "--max-chars", "--explain"],
                "hit_fields": ["rel_path", "title", "note_type", "project", "trace_id", "sha256", "score", "snippet"],
            },
            {
                "name": "context-pack",
                "flags": ["--task", "--project", "--budget", "--type", "--tag", "--all-projects", "--json", "--index", "--skip-section"],
                "sections": ["rules", "standards", "linked", "knowledge", "open_questions"],
            },
            {
                "name": "links",
                "args": ["<note>"],
                "flags": ["--json"],
                "relations": ["replaces", "based_on"],
            },
            {
                "name": "search",
                "args": ["<query>"],
                "flags": ["--project", "--all-projects", "--type", "--tag", "--trace-id", "--limit"],
                "hit_fields": ["rel_path", "title", "note_type", "project", "trace_id", "sha256", "score", "snippet"],
            },
            {
                "name": "receipt",
                "args": ["<summary>"],
                "flags": ["--next", "--source", "--project-root", "--project", "--client", "--event-id", "--trace-id", "--description"],
                "clients": list(RECEIPT_CLIENTS),
            },
            {
                "name": "standard-init",
                "args": ["<name>"],
                "flags": ["--domain", "--reference", "--summary", "--project", "--tag", "--paths", "--description"],
            },
            {
                "name": "standard-list",
                "flags": ["--json"],
                "fields": ["slug", "title", "domain", "project", "tags", "card_path", "trials_path", "paths", "description"],
            },
            {
                "name": "standard-load",
                "args": ["[<slug>]"],
                "flags": ["--project", "--tag", "--max-chars", "--json"],
                "fields": ["slug", "title", "card_path", "chars", "text"],
            },
            {
                "name": "standard-rules",
                "flags": ["--project-dir", "--project", "--dry-run", "--exclude", "--format", "--json"],
                "formats": ["rules", "agents"],
            },
            {
                "name": "standard-record",
                "args": ["<slug>"],
                "flags": [
                    "--outcome",
                    "--feedback",
                    "--mode",
                    "--tokens",
                    "--turns",
                    "--diff-note",
                    "--source",
                    "--supersedes",
                    "--promote",
                    "--verdict",
                    "--reason",
                    "--soz",
                ],
            },
            {"name": "note-read", "args": ["<path>"]},
            {"name": "note-create", "args": ["<path>"], "flags": ["--content", "--frontmatter", "--new", "--description", "--yerine", "--dayanir", "--soz"]},
            {
                "name": "note-edit",
                "args": ["<path>"],
                "flags": ["--expected-hash", "--content", "--body", "--append", "--replace-old", "--replace-new", "--frontmatter"],
            },
            {"name": "note-delete", "args": ["<path>"], "flags": ["--expected-hash", "--reason"]},
            {"name": "note-history", "args": ["[<path>]"], "flags": ["--show"]},
            {"name": "note-restore", "args": ["<path>"], "flags": ["--version"]},
            {"name": "task-create", "args": ["<title>"], "flags": ["--project", "--priority", "--status", "--body"]},
            {"name": "task-update", "args": ["<task_ref>"], "flags": ["--expected-revision", "--status", "--priority", "--title", "--body", "--append"]},
            {"name": "learn", "args": ["<title>", "<content>"], "flags": ["--project", "--tag", "--source", "--trace-id", "--new", "--domain", "--review-at", "--description", "--yerine", "--dayanir", "--soz"]},
            {"name": "stale", "flags": ["--domain", "--today", "--project", "--json"], "fields": ["rel_path", "title", "review_at", "source", "date"]},
            {"name": "ask", "args": ["<question>"], "flags": ["--project", "--context", "--client", "--trace-id"]},
            {"name": "questions", "flags": ["--project", "--all-projects", "--open", "--answered", "--json"]},
            {"name": "recap", "flags": ["--days", "--since", "--until", "--project", "--limit", "--json"]},
            {"name": "map", "args": ["[project]"], "flags": ["--all"]},
            {"name": "tags", "flags": ["--json"]},
            {"name": "compile-candidates", "flags": ["--project", "--min", "--all-projects", "--json"]},
            {"name": "compile-prepare", "flags": ["--tag", "--cluster", "--project", "--budget", "--all-projects", "--json"]},
            {"name": "compile-apply", "flags": ["--tag", "--file", "--project"]},
            {
                "name": "mine",
                "args": ["<prepare|apply|report>"],
                "flags": ["--job", "--next", "--file", "--client", "--last", "--budget", "--json"],
            },
            {"name": "sync", "flags": ["--force"]},
            {"name": "doctor", "flags": ["--home", "--fix", "--fix-tags", "--ozet", "--mesaj", "--project"]},
            {"name": "dream", "args": ["<prepare|apply>", "[<plan.json>]"], "flags": ["--project", "--days", "--budget"]},
            {"name": "rapor", "flags": ["--days", "--ozet"]},
            {
                "name": "project",
                # The first arg string is kept as it was published (the baseline only grows); ``actions`` lists them all.
                "args": ["<add|liste|arsivle|geri-al>", "[<root>]", "[<new-root>]"],
                "actions": ["add", "liste", "arsivle", "geri-al", "tasi"],
                "flags": ["--label", "--client-project", "--ozet"],
            },
            {"name": "yedek", "args": ["<ac|kapat|durum|simdi>"]},
            {"name": "exam", "args": ["<build>"], "flags": ["--dry-run", "--json"]},
            {
                "name": "embed",
                "args": ["<enable|disable|status|sync>"],
                "flags": ["--model", "--dims", "--url", "--auto", "--batch-size"],
            },
            {
                "name": "eval-retrieval",
                "flags": ["--set", "--json", "--save", "--compare"],
                "vault_required": False,
            },
            {
                "name": "mcp",
                "flags": ["--project", "--client", "--read-only", "--allow-all-projects"],
                "transport": "stdio",
            },
            {
                "name": "mcp-config",
                "args": ["<claude|codex|gemini|opencode>"],
                "flags": ["--project", "--read-only", "--allow-all-projects", "--json"],
            },
        ],
    }



def _record_standard_usage(vault: Any, event: str, rel_path: Any, *, slug: str | None = None, **extra: Any) -> None:
    """B2: count a standard card read / trial from the CLI (fail-open, out of vault)."""
    try:
        from .vault.standard_usage import record_usage, standard_slug_from_rel, usage_source

        clean_slug = slug or standard_slug_from_rel(str(rel_path) if rel_path else None)
        if not clean_slug:
            return
        from .vault import resolve_project_label

        try:
            project = resolve_project_label(vault, os.getcwd())
        except Exception:
            project = None
        record_usage(vault, event, clean_slug, source=usage_source("cli"), project=project, **extra)
    except Exception:
        pass


_STATUS_TR = {"active": "aktif", "archived": "arşivli"}


# B50: commands that report on or set up a vault work on any path; every other command needs a real vault,
# so a mistyped --vault fails clearly instead of returning empty results or writing into a random folder.
_NO_VAULT_CHECK_COMMANDS = frozenset({"doctor", "install", "uninstall", "measure", "mcp-config"})


def _require_vault(vault: str) -> None:
    from .vault import is_v2_vault

    if is_v2_vault(vault):
        return
    shown = str(Path(vault).expanduser())
    if not Path(shown).exists():
        raise ValueError(
            f"Vault folder not found: {shown}. Check --vault (doctor shows the installed vault), "
            f"or create a new vault with init-vault"
        )
    raise ValueError(f"Not a Brain-Eleven vault (no Companion/ folder): {shown}. Check --vault, or run init-vault on it")


def format_project_list(result: dict) -> str:
    """B45: one Turkish line per enrolled project folder."""
    rows = result.get("projects") or []
    if not rows:
        return "Kayıtlı proje yok. Eklemek için: project add <klasör> --label <ad>"
    lines = [f"Kayıtlı proje: {len(rows)}"]
    for row in rows:
        extra = []
        if row.get("status") != "active":
            extra.append(_STATUS_TR.get(str(row.get("status")), str(row.get("status"))))
        if row.get("client_project"):
            extra.append("müşteri")
        if not row.get("root_exists"):
            extra.append("klasör yok")
        tail = f" ({', '.join(extra)})" if extra else ""
        lines.append(f"- {row.get('project_label')}: {row.get('root')}{tail}")
    return "\n".join(lines)

def main(argv: list[str] | None = None) -> int:
    use_utf8_stdout()
    default_vault = get_default_vault()
    parser = argparse.ArgumentParser(prog="python -m brain_eleven")
    parser.add_argument(
        "--vault",
        default=default_vault,
        help="Path to v2 Obsidian vault (defaults to configured default vault)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    init_cmd = sub.add_parser("init-vault", help="initialize a v2 Obsidian vault layout and SQLite index")
    init_cmd.add_argument("path", nargs="?", default=None)

    sync_cmd = sub.add_parser("sync", help="synchronize vault Markdown notes into out-of-vault index.sqlite")
    sync_cmd.add_argument("--force", action="store_true")

    ctx_cmd = sub.add_parser("context", help="search vault notes for a query")
    ctx_cmd.add_argument("request", nargs="?", default="")
    ctx_cmd.add_argument("--project", default=None)
    ctx_cmd.add_argument("--all-projects", action="store_true")
    ctx_cmd.add_argument("--type", action="append", dest="note_types", default=[])
    ctx_cmd.add_argument("--tag", action="append", dest="tags", default=[])
    ctx_cmd.add_argument("--trace-id", default=None)
    ctx_cmd.add_argument("--with-links", action="store_true")
    ctx_cmd.add_argument("--limit", type=int, default=6)
    ctx_cmd.add_argument("--max-chars", type=int, default=3500)
    ctx_cmd.add_argument("--explain", action="store_true")

    cp_cmd = sub.add_parser("context-pack", help="build a deterministic token-budgeted context pack for a task")
    cp_cmd.add_argument("--task", required=True)
    cp_cmd.add_argument("--project", default=None)
    cp_cmd.add_argument("--budget", type=int, default=2000)
    cp_cmd.add_argument("--type", action="append", dest="note_types", default=[])
    cp_cmd.add_argument("--tag", action="append", dest="tags", default=[])
    cp_cmd.add_argument("--all-projects", action="store_true")
    cp_cmd.add_argument("--json", action="store_true")
    cp_cmd.add_argument("--index", action="store_true", help="prepend a 'Dizin' section (title — description — path)")
    cp_cmd.add_argument(
        "--skip-section", action="append", dest="skip_sections", default=[], choices=["rules", "standards", "linked", "knowledge", "open_questions"],
        help="leave a section out (repeatable), e.g. standards",
    )

    lnk_cmd = sub.add_parser("links", help="list outgoing links and incoming backlinks for a note")
    lnk_cmd.add_argument("note")
    lnk_cmd.add_argument("--json", action="store_true")

    srch_cmd = sub.add_parser("search", help="search indexed vault notes and return JSON hits")
    srch_cmd.add_argument("query", nargs="?", default="")
    srch_cmd.add_argument("--project", default=None)
    srch_cmd.add_argument("--all-projects", action="store_true")
    srch_cmd.add_argument("--type", action="append", dest="note_types", default=[])
    srch_cmd.add_argument("--tag", action="append", dest="tags", default=[])
    srch_cmd.add_argument("--trace-id", default=None)
    srch_cmd.add_argument("--limit", type=int, default=8)

    nr_cmd = sub.add_parser("note-read", help="read a vault note with its sha256 hash")
    nr_cmd.add_argument("path")

    nc_cmd = sub.add_parser("note-create", help="create a vault note safely")
    nc_cmd.add_argument("path")
    nc_cmd.add_argument("--content", default="")
    nc_cmd.add_argument("--frontmatter", default=None, help="JSON object string")
    nc_cmd.add_argument("--new", action="store_true", help="create even if similar notes exist and record similar_to")
    nc_cmd.add_argument("--description", default="", help="one-line note description (max 160 chars)")
    nc_cmd.add_argument("--yerine", action="append", default=[], help="this note replaces that note (hidden from search)")
    nc_cmd.add_argument("--dayanir", action="append", default=[], help="this note is based on that note")
    nc_cmd.add_argument("--soz", default="", help="whose word this is: eleven-karar, eleven-fikir or ajan")

    ne_cmd = sub.add_parser("note-edit", help="edit a vault note with expected sha256 verification")
    ne_cmd.add_argument("path")
    ne_cmd.add_argument("--expected-hash", required=True)
    ne_cmd.add_argument("--content", default=None)
    ne_cmd.add_argument("--body", default=None)
    ne_cmd.add_argument("--append", default=None)
    ne_cmd.add_argument("--replace-old", default=None)
    ne_cmd.add_argument("--replace-new", default=None)
    ne_cmd.add_argument("--frontmatter", default=None, help="JSON object updates")

    nd_cmd = sub.add_parser("note-delete", help="delete a vault note; note-restore brings it back")
    nd_cmd.add_argument("path")
    nd_cmd.add_argument("--expected-hash", required=True)
    nd_cmd.add_argument("--reason", required=True, help="why the note is removed (shown in Günlük/)")

    nh_cmd = sub.add_parser("note-history", help="list a note's saved versions; without a path, list deleted notes")
    nh_cmd.add_argument("path", nargs="?", default=None)
    nh_cmd.add_argument("--show", default=None, metavar="VERSION", help="print that version's content")

    nrs_cmd = sub.add_parser("note-restore", help="bring back a saved version (default: the newest)")
    nrs_cmd.add_argument("path")
    nrs_cmd.add_argument("--version", default=None)

    tc_cmd = sub.add_parser("task-create", help="create a Markdown task under Görevler/")
    tc_cmd.add_argument("title")
    tc_cmd.add_argument("--project", default="")
    tc_cmd.add_argument("--priority", default="normal", choices=["low", "normal", "high"])
    tc_cmd.add_argument("--status", default="open", choices=["open", "in_progress", "blocked", "done", "cancelled"])
    tc_cmd.add_argument("--body", default="")

    tu_cmd = sub.add_parser("task-update", help="update a Markdown task with optimistic revision check")
    tu_cmd.add_argument("task_ref")
    tu_cmd.add_argument("--expected-revision", type=int, required=True)
    tu_cmd.add_argument("--status", default=None, choices=["open", "in_progress", "blocked", "done", "cancelled"])
    tu_cmd.add_argument("--priority", default=None, choices=["low", "normal", "high"])
    tu_cmd.add_argument("--title", default=None)
    tu_cmd.add_argument("--body", default=None)
    tu_cmd.add_argument("--append", default=None)

    rcpt_cmd = sub.add_parser("receipt", help="record a Markdown work outcome under Sonuçlar/ + Günlük/")
    rcpt_cmd.add_argument("summary")
    rcpt_cmd.add_argument("--next", dest="next_step", default=None)
    rcpt_cmd.add_argument("--source", action="append", default=[])
    rcpt_cmd.add_argument("--project-root", default=None)
    rcpt_cmd.add_argument("--project", default=None)
    rcpt_cmd.add_argument("--client", default="manual", choices=RECEIPT_CLIENTS)
    rcpt_cmd.add_argument("--event-id", default=None)
    rcpt_cmd.add_argument("--trace-id", default=None)
    rcpt_cmd.add_argument("--description", default="", help="one-line note description (max 160 chars)")

    learn_cmd = sub.add_parser("learn", help="record an immature learning note under Bilgi/Kavramlar/")
    learn_cmd.add_argument("title")
    learn_cmd.add_argument("content")
    learn_cmd.add_argument("--project", default="")
    learn_cmd.add_argument("--tag", action="append", default=[])
    learn_cmd.add_argument("--source", default="")
    learn_cmd.add_argument("--trace-id", default=None)
    learn_cmd.add_argument("--domain", default="", help="write to Bilgi/<domain>/ (requires --source)")
    learn_cmd.add_argument("--review-at", default="", help="YYYY-MM-DD review date (needs --domain)")
    learn_cmd.add_argument("--new", action="store_true", help="create even if similar notes exist and record similar_to")
    learn_cmd.add_argument("--description", default="", help="one-line note description (max 160 chars)")
    learn_cmd.add_argument("--yerine", action="append", default=[], help="this note replaces that note (hidden from search)")
    learn_cmd.add_argument("--dayanir", action="append", default=[], help="this note is based on that note")
    learn_cmd.add_argument("--soz", default="", help="whose word this is: eleven-karar, eleven-fikir or ajan")

    ask_cmd = sub.add_parser("ask", help="record a non-blocking open question in Açık-Sorular.md")
    ask_cmd.add_argument("question")
    ask_cmd.add_argument("--project", default="")
    ask_cmd.add_argument("--context", default="")
    ask_cmd.add_argument("--client", default="manual")
    ask_cmd.add_argument("--trace-id", default=None)

    q_cmd = sub.add_parser("questions", help="list open and answered questions in scope")
    q_cmd.add_argument("--project", default="")
    q_cmd.add_argument("--all-projects", action="store_true")
    q_status = q_cmd.add_mutually_exclusive_group()
    q_status.add_argument("--open", action="store_true", dest="only_open")
    q_status.add_argument("--answered", action="store_true", dest="only_answered")
    q_cmd.add_argument("--json", action="store_true")

    recap_cmd = sub.add_parser("recap", help="summarize recent Markdown receipts")
    recap_cmd.add_argument("--days", type=int, default=None)
    recap_cmd.add_argument("--since", default=None)
    recap_cmd.add_argument("--until", default=None)
    recap_cmd.add_argument("--project", default=None)
    recap_cmd.add_argument("--limit", type=int, default=50)
    recap_cmd.add_argument("--json", action="store_true")

    yakala_cmd = sub.add_parser("yakala", help="inbox under Gelen/: ekle, pano, liste, bitti, kur")
    yakala_cmd.add_argument("action", choices=["ekle", "pano", "liste", "bitti", "kur"])
    yakala_cmd.add_argument("value", nargs="?", default=None)
    yakala_cmd.add_argument("--not", dest="note", default=None)
    yakala_cmd.add_argument("--hepsi", action="store_true")

    compact_cmd = sub.add_parser("companion-compact", help="archive old handoff cards and closed topics of Companion notes verbatim")
    compact_cmd.add_argument("--max-chars", type=int, default=3000)
    compact_cmd.add_argument("--keep-sections", type=int, default=2)
    compact_cmd.add_argument("--kurtar", action="store_true", help="list open topics that older versions archived from Threads.md")
    compact_cmd.add_argument("--uygula", action="store_true", help="with --kurtar: put them back into Threads.md")

    proj_cmd = sub.add_parser("project", help="enroll, list, archive, restore or move project folders for v2 context matching")
    proj_cmd.add_argument("action", choices=["add", "liste", "arsivle", "geri-al", "tasi"])
    proj_cmd.add_argument("root", nargs="?", default=None)
    proj_cmd.add_argument("new_root", nargs="?", default=None, help="tasi: the folder's new place")
    proj_cmd.add_argument("--ozet", action="store_true", help="liste: short Turkish lines instead of JSON")
    proj_cmd.add_argument("--label", default=None)
    proj_cmd.add_argument("--client-project", action="store_true", help="mark as client project (blocks free: miners)")
    proj_cmd.add_argument("--konu", default=None, help="add: what the project is about; writes Projeler/<ad>/Başlangıç.md from earlier work")
    proj_cmd.add_argument("--benzer", action="append", default=[], help="add: earlier project to take rules and lessons from (repeatable, with --konu)")

    karne_cmd = sub.add_parser("karne", help="print active Model karnesi notes")
    karne_cmd.add_argument("--project-root", default=None)

    install_cmd = sub.add_parser("install", help="install Claude Code hooks and v2 skills")
    install_cmd.add_argument("--home", default=None)
    install_cmd.add_argument("--no-default", action="store_true")
    install_cmd.add_argument(
        "--client",
        action="append",
        choices=["claude", "codex", "antigravity"],
        default=None,
        help="hook client(s) to install (repeatable; default: claude)",
    )

    uninstall_cmd = sub.add_parser("uninstall", help="remove Brain-Eleven hooks and unmodified skills")
    uninstall_cmd.add_argument("--home", default=None)

    yedek_cmd = sub.add_parser("yedek", help="daily vault git backup: ac, kapat, durum, simdi")
    yedek_cmd.add_argument("action", choices=["ac", "kapat", "durum", "simdi"])

    doc_cmd = sub.add_parser("doctor", help="check v2 vault, SQLite index, quality, hooks, and skills")
    doc_cmd.add_argument("--home", default=None)
    doc_cmd.add_argument("--fix", action="store_true", help="regenerate project Harita.md map notes")
    doc_cmd.add_argument("--fix-tags", action="store_true", help="canonicalize existing note tags via Bilgi/Etiketler.md")
    doc_cmd.add_argument("--ozet", action="store_true", help="short Turkish summary with next steps instead of JSON")
    doc_cmd.add_argument("--mesaj", default=None, help="show which notes the message hook would give for this text and why not the others; writes nothing")
    doc_cmd.add_argument("--project", default="", help="project for --mesaj (default: from the current folder)")

    tags_cmd = sub.add_parser("tags", help="list canonical tags and unknown tag counts")
    tags_cmd.add_argument("--json", action="store_true")

    cc_cmd = sub.add_parser("compile-candidates", help="list lesson clusters/tags ready to compile")
    cc_cmd.add_argument("--project", default="")
    cc_cmd.add_argument("--min", type=int, default=8, dest="min_lessons")
    cc_cmd.add_argument("--all-projects", action="store_true")
    cc_cmd.add_argument("--json", action="store_true")

    cprep_cmd = sub.add_parser("compile-prepare", help="prepare token-bounded lesson bundle for compilation")
    cprep_cmd.add_argument("--tag", default="")
    cprep_cmd.add_argument("--cluster", default="")
    cprep_cmd.add_argument("--project", default="")
    cprep_cmd.add_argument("--budget", type=int, default=6000)
    cprep_cmd.add_argument("--all-projects", action="store_true")
    cprep_cmd.add_argument("--json", action="store_true")

    capp_cmd = sub.add_parser("compile-apply", help="validate and apply an agent-written compilation note")
    capp_cmd.add_argument("--tag", required=True)
    capp_cmd.add_argument("--file", required=True, dest="file_path")
    capp_cmd.add_argument("--project", default="")

    map_cmd = sub.add_parser("map", help="generate or update Projeler/<project>/Harita.md map note")
    map_cmd.add_argument("project", nargs="?", default=None)
    map_cmd.add_argument("--all", action="store_true", dest="all_projects")

    probe_cmd = sub.add_parser("recall-probe", help="measure recall across SessionStart or UserPromptSubmit")
    probe_cmd.add_argument("--project-root", default=None)
    probe_cmd.add_argument("--questions", default=None)
    probe_cmd.add_argument("--mode", choices=["bootstrap", "prompt"], default="bootstrap")

    eval_cmd = sub.add_parser(
        "eval-retrieval",
        help="measure retrieval quality across context, hook, and pack doors",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Run G18 retrieval exam on fixture, hard, vault, both, or standard sets.\n\n"
            "Output shape per set:\n"
            "  context : hit_at_1, hit_at_3, mrr, expected_in_output, silence_precision (with silence_note: not gated), scope_leaks, tokens_mean/p95, latency_median_ms/p95_ms\n"
            "  hook    : hit_at_1, hit_at_3, mrr, expected_in_output, silence_precision (gated on fixture), scope_leaks, tokens_mean/p95, latency_median_ms/p95_ms\n"
            "  pack    : expected_in_output, scope_leaks, tokens_mean/p95, latency_median_ms/p95_ms (no hit@1/hit@3 because pack prioritizes rules first)\n"
            "  hard    : same doors + gated=false + by_category breakdown (paraphrase, language_switch, typo_ascii, concept, update, temporal, abstain, multi_note; never gated)\n"
            "  no_answer: noise_rate (messages that got a note / all) for hook and context, with by_split and by_category (never gated)\n"
            "  long: hook hit@3 and noise for the same questions wrapped in small talk (gated by the test suite)\n"
            "  uzun_not: is the answer sentence of a long note in the hook text and in that note's excerpt, by_split (dev gated by the test suite)\n"
            "  standard: SessionStart/SubagentStart/UserPromptSubmit standard-card delivery on empty and full vault copies (content_hits, false_injections, std_chars/tokens; never gated)"
        ),
    )
    eval_cmd.add_argument("--set", dest="case_set", choices=["fixture", "hard", "vault", "both", "standard", "no_answer", "long", "uzun_not"], default="fixture")
    eval_cmd.add_argument("--json", action="store_true")
    eval_cmd.add_argument("--save", action="store_true")
    eval_cmd.add_argument("--compare", default=None)

    mcp_cmd = sub.add_parser("mcp", help="run stdio JSON-RPC 2.0 MCP server over the vault")
    mcp_cmd.add_argument("--project", default=None)
    mcp_cmd.add_argument("--client", default="mcp")
    mcp_cmd.add_argument("--read-only", action="store_true")
    mcp_cmd.add_argument("--allow-all-projects", action="store_true")

    mcpcfg_cmd = sub.add_parser("mcp-config", help="print client MCP config snippet")
    mcpcfg_cmd.add_argument("client_name", choices=["claude", "codex", "gemini", "opencode"])
    mcpcfg_cmd.add_argument("--project", default=None)
    mcpcfg_cmd.add_argument("--read-only", action="store_true")
    mcpcfg_cmd.add_argument("--allow-all-projects", action="store_true")
    mcpcfg_cmd.add_argument("--json", action="store_true")

    meas_cmd = sub.add_parser("measure", help="snapshot vault size, token estimates, quality, and hook status")
    meas_cmd.add_argument("--project-root", default=None)
    meas_cmd.add_argument("--home", default=None)
    meas_cmd.add_argument("--no-save", action="store_true")

    si_cmd = sub.add_parser("standard-init", help="create a reusable standard card under Bilgi/Standartlar/")
    si_cmd.add_argument("name")
    si_cmd.add_argument("--domain", default="")
    si_cmd.add_argument("--reference", default="")
    si_cmd.add_argument("--summary", default="")
    si_cmd.add_argument("--project", default="")
    si_cmd.add_argument("--tag", action="append", dest="tags", default=[])
    si_cmd.add_argument(
        "--paths", action="append", dest="paths", default=[], help="glob for path-scoped rules (repeatable), e.g. **/*.blend"
    )
    si_cmd.add_argument("--description", default="", help="one-line note description (max 160 chars)")

    sl_cmd = sub.add_parser("standard-list", help="list standards under Bilgi/Standartlar/")
    sl_cmd.add_argument("--json", action="store_true")

    sload_cmd = sub.add_parser(
        "standard-load",
        help="print a standard card essence (kontrol listesi, öğrenilen farklar, teknikler) by slug or for a project",
    )
    sload_cmd.add_argument("slug", nargs="?", default=None)
    sload_cmd.add_argument("--project", default=None, help="load the best matching standards of this project (max 2)")
    sload_cmd.add_argument("--tag", action="append", default=None, help="extra tag to match (repeatable)")
    sload_cmd.add_argument("--max-chars", dest="max_chars", type=int, default=2000)
    sload_cmd.add_argument("--json", action="store_true")

    srules_cmd = sub.add_parser(
        "standard-rules",
        help="write .claude/rules/brain-<slug>.md for the project's standards with paths, or print an AGENTS.md block",
    )
    srules_cmd.add_argument("--project-dir", dest="project_dir", required=True)
    srules_cmd.add_argument("--project", default=None)
    srules_cmd.add_argument("--dry-run", dest="dry_run", action="store_true")
    srules_cmd.add_argument("--exclude", action="store_true", help="add .claude/rules/brain-*.md to .git/info/exclude")
    srules_cmd.add_argument("--format", dest="fmt", choices=["rules", "agents"], default="rules")
    srules_cmd.add_argument("--json", action="store_true")

    st_cmd = sub.add_parser("stale", help="list Bilgi notes whose review_at is before today")
    st_cmd.add_argument("--domain", default="")
    st_cmd.add_argument("--today", default="", help="YYYY-MM-DD (default: today)")
    st_cmd.add_argument("--project", default="", help="only notes with this project")
    st_cmd.add_argument("--json", action="store_true")

    c_cmd = sub.add_parser("contract", help="print stable JSON CLI contract for orchestration")
    c_cmd.add_argument("--json", action="store_true")

    sr_cmd = sub.add_parser("standard-record", help="record a standard evaluation into Denemeler.md (and Kart.md)")
    sr_cmd.add_argument("slug")
    sr_cmd.add_argument("--outcome", default="", help="trial result (required unless --promote)")
    sr_cmd.add_argument("--feedback", default="")
    sr_cmd.add_argument("--mode", choices=["with_card", "without_card"], default="with_card")
    sr_cmd.add_argument("--tokens", type=int, default=None)
    sr_cmd.add_argument("--turns", type=int, default=None)
    sr_cmd.add_argument("--diff-note", default="")
    sr_cmd.add_argument("--source", default="", help="where the difference came from (card line: date · source · fark)")
    sr_cmd.add_argument("--supersedes", type=int, default=None, help="move Öğrenilen Farklar item N to Denemeler.md")
    sr_cmd.add_argument("--promote", type=int, default=None, help="move Aday Farklar item N from Denemeler.md to the card")
    sr_cmd.add_argument("--verdict", choices=["begendi", "begenmedi"], default="", help="Eleven's verdict on --source")
    sr_cmd.add_argument("--reason", default="", help="why; written as the agent's guess unless --soz says otherwise")
    sr_cmd.add_argument("--soz", default="", help="whose word --reason is: eleven-karar, eleven-fikir, ajan")

    mine_cmd = sub.add_parser("mine", help="prepare, apply, and report session mining jobs")
    mine_sub = mine_cmd.add_subparsers(dest="mine_action", required=True)
    mp_cmd = mine_sub.add_parser("prepare", help="prepare bounded transcript extract for an agent")
    mp_cmd.add_argument("--job", default=None, dest="job_id")
    mp_cmd.add_argument("--next", action="store_true", dest="pick_next")
    mp_cmd.add_argument("--client", required=True)
    mp_cmd.add_argument("--budget", type=int, default=6000)
    mp_cmd.add_argument("--json", action="store_true")

    ma_cmd = mine_sub.add_parser("apply", help="validate and apply mined items JSON to the vault")
    ma_cmd.add_argument("--job", required=True, dest="job_id")
    ma_cmd.add_argument("--file", required=True, dest="file_path")
    ma_cmd.add_argument("--client", default="")

    mr_cmd = mine_sub.add_parser("report", help="list recent mined notes and pending queue count")
    mr_cmd.add_argument("--last", type=int, default=10)
    mr_cmd.add_argument("--json", action="store_true")

    rapor_cmd = sub.add_parser(
        "rapor", help="one-page weekly report: hook silence/tokens, standard use, new notes, upkeep (read-only)"
    )
    rapor_cmd.add_argument("--days", type=int, default=7)
    rapor_cmd.add_argument("--ozet", action="store_true", help="print only the Turkish report page instead of JSON")

    dream_cmd = sub.add_parser("dream", help="weekly tidy-up: prepare a review packet or apply an agent's plan")
    dream_sub = dream_cmd.add_subparsers(dest="dream_action", required=True)
    dp_cmd = dream_sub.add_parser("prepare", help="build the review packet (no model call)")
    dp_cmd.add_argument("--project", default="")
    dp_cmd.add_argument("--days", type=int, default=7)
    dp_cmd.add_argument("--budget", type=int, default=6000)
    da_cmd = dream_sub.add_parser("apply", help="validate and apply a tidy-up plan JSON")
    da_cmd.add_argument("plan_file")
    da_cmd.add_argument("--project", default="")

    exam_cmd = sub.add_parser(
        "exam", help="build a frozen dev/holdout retrieval exam from real vault questions (writes outside the vault)"
    )
    exam_sub = exam_cmd.add_subparsers(dest="exam_action", required=True)
    eb_cmd = exam_sub.add_parser("build", help="collect Hafıza-Sınavı.md and answered linked questions")
    eb_cmd.add_argument("--dry-run", action="store_true", help="count only, do not write the exam file")
    eb_cmd.add_argument("--json", action="store_true")

    embed_cmd = sub.add_parser("embed", help="manage optional local Ollama vector embeddings")
    embed_sub = embed_cmd.add_subparsers(dest="embed_action", required=True)
    ee_cmd = embed_sub.add_parser("enable", help="enable local vector embeddings")
    ee_cmd.add_argument("--model", default=None)
    ee_cmd.add_argument("--dims", type=int, default=None)
    ee_cmd.add_argument("--url", default=None)
    ee_cmd.add_argument(
        "--auto", action="store_true", help="use vectors only while local Ollama answers and the model is installed"
    )
    embed_sub.add_parser("disable", help="disable local vector embeddings")
    embed_sub.add_parser("status", help="show embedding config, Ollama reachability, and vector counts")
    es_cmd = embed_sub.add_parser("sync", help="embed new, changed, or pending notes")
    es_cmd.add_argument("--batch-size", type=int, default=4)

    args = parser.parse_args(argv)
    try:
        if args.command == "contract":
            result = _build_contract_payload()
        elif args.command == "eval-retrieval":
            from .runtime.retrieval_eval import format_retrieval_eval_text, run_retrieval_eval

            target_vault = args.vault if args.case_set in {"vault", "both"} else None
            result = run_retrieval_eval(
                target_vault,
                case_set=args.case_set,
                save=args.save,
                compare=args.compare,
            )
            if not args.json:
                print(format_retrieval_eval_text(result))
                return 0
        elif args.command == "init-vault":
            from .vault import init_vault

            target = args.vault if args.path is None else args.path
            if target is None:
                raise ValueError("Provide a vault path: init-vault <path> or --vault <path>")
            result = init_vault(target)
        else:
            if not args.vault:
                raise ValueError("Vault path required: pass --vault <path> or run install/init-vault first")
            vault = args.vault
            if args.command not in _NO_VAULT_CHECK_COMMANDS:
                _require_vault(vault)

            if args.command == "sync":
                from .vault import sync_vault

                result = sync_vault(vault, force=args.force)
            elif args.command == "context":
                from .vault import build_query_context

                result = build_query_context(
                    vault,
                    args.request,
                    project=args.project,
                    limit=args.limit,
                    max_chars=args.max_chars,
                    all_projects=args.all_projects,
                    note_types=args.note_types or None,
                    tags=args.tags or None,
                    trace_id=args.trace_id,
                    with_links=args.with_links,
                    explain=args.explain,
                )
            elif args.command == "context-pack":
                from .vault import build_context_pack

                result = build_context_pack(
                    vault,
                    args.task,
                    project=args.project,
                    budget=args.budget,
                    note_types=args.note_types or None,
                    tags=args.tags or None,
                    all_projects=args.all_projects,
                    index=args.index,
                    skip_sections=args.skip_sections or None,
                )
                if not args.json:
                    print(result["markdown"], end="")
                    return 0
            elif args.command == "links":
                from .vault import get_note_links

                result = get_note_links(vault, args.note)
                if not args.json:
                    out_lines = [f"Note: {result['note']}"]
                    out_lines.append("Outgoing:")
                    for item in result["outgoing"]:
                        tgt = item["target_rel"] or "-"
                        mark = f" {item['trust']}" if item.get("trust") else ""
                        rel = f" {{{item['relation']}}}" if item.get("relation") else ""
                        out_lines.append(f"  - [{item['kind']}]{rel} {item['target_raw']} -> {tgt} ({item['status']}){mark}")
                    out_lines.append("Backlinks:")
                    for item in result["backlinks"]:
                        rel = f", {item['relation']}" if item.get("relation") else ""
                        mark = f" {item['trust']}" if item.get("trust") else ""
                        out_lines.append(f"  - {item['src_rel']} ({item['kind']}{rel}){mark}")
                    print("\n".join(out_lines))
                    return 0
            elif args.command == "search":
                from .vault import search_notes, validate_trace_id

                clean_trace = validate_trace_id(args.trace_id) if args.trace_id is not None else None
                hits = search_notes(
                    vault,
                    args.query,
                    project=args.project,
                    limit=args.limit,
                    all_projects=args.all_projects,
                    note_types=args.note_types or None,
                    tags=args.tags or None,
                    trace_id=clean_trace,
                )
                result = {
                    "status": "OK",
                    "query": args.query,
                    "project": args.project,
                    "trace_id": clean_trace,
                    "count": len(hits),
                    "hits": [{k: v for k, v in hit.items() if k != "body"} for hit in hits],
                }
            elif args.command == "note-read":
                from .vault import note_read

                result = note_read(vault, args.path)
                _record_standard_usage(vault, "read", result.get("path"))
            elif args.command == "note-create":
                from .vault import note_create

                fm = json.loads(args.frontmatter) if args.frontmatter else None
                if fm is not None and not isinstance(fm, dict):
                    raise ValueError("--frontmatter must be a JSON object")
                content = args.content
                if args.description or args.yerine or args.dayanir or args.soz:
                    from .vault.frontmatter import relation_links, update_frontmatter

                    given, fm = fm, dict(fm or {})
                    if args.description:
                        fm["description"] = args.description
                    if relation_links(args.yerine):
                        fm["yerine"] = relation_links(args.yerine)
                    if relation_links(args.dayanir):
                        fm["dayanir"] = relation_links(args.dayanir)
                    if args.soz:
                        fm["soz"] = args.soz
                    if given is None:
                        content, fm = update_frontmatter(content, fm), None
                result = note_create(vault, args.path, content, frontmatter=fm, allow_similar=args.new)
            elif args.command == "note-edit":
                from .vault import note_edit

                fm_updates = json.loads(args.frontmatter) if args.frontmatter else None
                if fm_updates is not None and not isinstance(fm_updates, dict):
                    raise ValueError("--frontmatter must be a JSON object")
                result = note_edit(
                    vault,
                    args.path,
                    expected_hash=args.expected_hash,
                    content=args.content,
                    body=args.body,
                    append=args.append,
                    replace_old=args.replace_old,
                    replace_new=args.replace_new,
                    frontmatter_updates=fm_updates,
                )
            elif args.command == "note-delete":
                from .vault import note_delete

                result = note_delete(vault, args.path, expected_hash=args.expected_hash, reason=args.reason)
            elif args.command == "note-history":
                from .vault import deleted_notes, note_history, note_version_read

                if args.show and not args.path:
                    raise ValueError("--show needs a note path")
                if args.show:
                    result = note_version_read(vault, args.path, args.show)
                else:
                    result = note_history(vault, args.path) if args.path else deleted_notes(vault)
            elif args.command == "note-restore":
                from .vault import note_restore

                result = note_restore(vault, args.path, args.version)
            elif args.command == "task-create":
                from .vault import task_create

                result = task_create(
                    vault, args.title, project=args.project, priority=args.priority, status=args.status, body=args.body
                )
            elif args.command == "task-update":
                from .vault import task_update

                result = task_update(
                    vault,
                    args.task_ref,
                    expected_revision=args.expected_revision,
                    status=args.status,
                    priority=args.priority,
                    title=args.title,
                    body=args.body,
                    append=args.append,
                )
            elif args.command == "receipt":
                from .vault import resolve_project_label, write_receipt
                from .vault.hooks import _repo_name_hint

                cwd_target = args.project_root or os.getcwd()
                target_dir = Path(cwd_target).resolve()
                proj_name = (
                    args.project
                    or resolve_project_label(vault, cwd_target)
                    or _repo_name_hint(Path(vault), str(target_dir))  # one name for a repo's subfolders and worktrees
                    or target_dir.name
                )
                result = write_receipt(
                    vault,
                    args.summary,
                    project=proj_name,
                    next_step=args.next_step,
                    sources=args.source,
                    client=args.client,
                    event_id=args.event_id,
                    trace_id=args.trace_id,
                    description=args.description,
                )
            elif args.command == "learn":
                from .vault import write_learning

                result = write_learning(
                    vault,
                    args.title,
                    args.content,
                    project=args.project,
                    tags=args.tag,
                    source=args.source,
                    trace_id=args.trace_id,
                    allow_similar=args.new,
                    domain=args.domain,
                    review_at=args.review_at,
                    description=args.description,
                    yerine=args.yerine or None,
                    dayanir=args.dayanir or None,
                    soz=args.soz,
                )
            elif args.command == "stale":
                from .vault import stale_notes

                result = stale_notes(vault, domain=args.domain, today=args.today, project=args.project)
            elif args.command == "ask":
                from .vault import ask_question

                result = ask_question(
                    vault,
                    args.question,
                    project=args.project,
                    context_note=args.context,
                    client=args.client,
                    trace_id=args.trace_id,
                )
            elif args.command == "questions":
                from .vault import list_questions

                q_filter = "open" if args.only_open else ("answered" if args.only_answered else "all")
                result = list_questions(
                    vault,
                    project=args.project,
                    status=q_filter,
                    all_projects=args.all_projects,
                )
                if not args.json:
                    if not result["items"]:
                        print("Soru bulunamadı.")
                        return 0
                    lines = []
                    for item in result["items"]:
                        tag = "[x]" if item["status"] == "answered" else "[ ]"
                        ans = f" -> {item['answer']}" if item["answer"] else ""
                        lines.append(f"{tag} ({item['rel_path']}) {item['question']}{ans}")
                    print("\n".join(lines))
                    return 0
            elif args.command == "recap":
                from .vault import vault_recap

                result = vault_recap(
                    vault, days=args.days, since=args.since, until=args.until, project=args.project, limit=args.limit
                )
                if not args.json:
                    print(result["text"], end="")
                    return 0
            elif args.command == "yakala":
                from .vault import vault_yakala

                result = vault_yakala(vault, args.action, args.value, note=args.note, include_all=args.hepsi)
            elif args.command == "companion-compact":
                from .vault.compact import companion_compact, recover_threads

                if args.uygula and not args.kurtar:
                    raise ValueError("--uygula yalnız --kurtar ile kullanılır")
                if args.kurtar:
                    result = recover_threads(vault, apply=args.uygula)
                else:
                    result = companion_compact(vault, max_chars=args.max_chars, keep_sections=args.keep_sections)
            elif args.command == "project" and args.action != "add":
                from .projects.registry import ProjectRegistry, normalize_registry_root

                reg_file = state_dir_for_vault(vault) / "project-registry.json"
                reg = ProjectRegistry(reg_file) if reg_file.is_file() else None
                if args.action == "liste":
                    rows = []
                    for item in sorted(reg.list_projects() if reg else [], key=lambda p: str(p.get("project_label") or "").lower()):
                        root = str(item.get("root") or "")
                        rows.append(
                            {
                                "project_label": item.get("project_label"),
                                "root": root,
                                "status": item.get("status"),
                                "client_project": bool(item.get("client_project")),
                                "root_exists": bool(root) and Path(root).is_dir(),
                            }
                        )
                    result = {"status": "OK", "count": len(rows), "projects": rows}
                else:
                    if not args.root:
                        raise ValueError(f"project {args.action} needs the project folder")
                    existing = reg.resolve(args.root) if reg else None
                    if not existing:
                        raise ValueError(f"Project folder is not enrolled: {normalize_registry_root(args.root)}")
                    if args.action == "tasi":
                        # B48: the folder moved on disk; keep the enrollment (label, id, settings) at the new place.
                        if not args.new_root:
                            raise ValueError("project tasi needs the old and the new project folder")
                        if not Path(args.new_root).expanduser().is_dir():
                            raise ValueError(f"New project folder is not a directory: {args.new_root}")
                        entry = reg.relocate(existing["project_id"], args.new_root)
                        result = {
                            **entry,
                            "status": "MOVED",
                            "project_status": entry.get("status"),
                            "previous_root": existing.get("root"),
                        }
                    else:
                        if args.new_root:
                            raise ValueError(f"project {args.action} takes one project folder")
                        if args.action == "arsivle":
                            entry = reg.set_status(existing["project_id"], "archived")
                        else:
                            reg.set_status(existing["project_id"], "active")
                            entry = reg.set_proactive_capture(existing["project_id"], True)
                        result = {
                            **entry,
                            "status": "ARCHIVED" if args.action == "arsivle" else "RESTORED",
                            "project_status": entry.get("status"),
                        }
            elif args.command == "project":
                from .projects.registry import ProjectRegistry
                from .vault import ensure_project_companion_files

                if not args.root:
                    raise ValueError("project add needs the project folder")
                if args.new_root:
                    raise ValueError("project add takes one project folder")
                if not Path(args.root).expanduser().is_dir():
                    raise ValueError(f"Project root is not a directory: {args.root}")
                if args.konu is not None:
                    from .vault.start_note import clean_topic

                    clean_topic(args.konu)
                if args.benzer and args.konu is None:
                    raise ValueError("--benzer needs --konu")
                if args.label is not None and (
                    not args.label.strip()
                    or "/" in args.label
                    or "\\" in args.label
                    or ".." in args.label
                    or ":" in args.label
                    or any(ord(c) < 32 for c in args.label)
                ):
                    raise ValueError(f"Invalid project label: {args.label}")
                sd = state_dir_for_vault(vault)
                sd.mkdir(parents=True, exist_ok=True)
                reg = ProjectRegistry(sd / "project-registry.json")
                existing = reg.resolve(args.root)
                if existing:
                    if existing.get("status") != "active":
                        # B47: enrolling an archived folder again brings it back.
                        reg.set_status(existing["project_id"], "active")
                        existing = reg.set_proactive_capture(existing["project_id"], True)
                    if args.client_project and not existing.get("client_project"):
                        existing = reg.set_client_project(existing["project_id"], True)
                    proj_label = str(existing.get("project_label") or Path(args.root).resolve().name)
                    ensure_project_companion_files(vault, proj_label)
                    result = {**existing, "status": "ALREADY_ENROLLED", "project_status": existing.get("status")}
                else:
                    entry = reg.register(
                        args.root,
                        project_label=args.label,
                        proactive_capture=True,
                        client_project=args.client_project,
                    )
                    proj_label = str(entry.get("project_label") or Path(args.root).resolve().name)
                    ensure_project_companion_files(vault, proj_label)
                    result = {**entry, "status": "ENROLLED", "project_status": entry.get("status")}
                if args.konu is not None:
                    from .vault.start_note import write_start_note

                    result["start_note"] = write_start_note(vault, proj_label, args.konu, similar=args.benzer)
            elif args.command == "yedek":
                from .runtime import backup as _backup

                result = getattr(_backup, args.action)(vault)
            elif args.command == "karne":
                from .vault import get_model_cards_text, resolve_project_label

                proj_name = resolve_project_label(vault, args.project_root or os.getcwd())
                result = {"text": get_model_cards_text(vault, proj_name).rstrip()}
            elif args.command == "install":
                from .runtime.install import install

                clients = tuple(dict.fromkeys(args.client)) if args.client else ("claude",)
                result = install(vault, home=args.home, clients=clients, set_default=not args.no_default)
            elif args.command == "uninstall":
                from .runtime.install import uninstall

                result = uninstall(vault, home=args.home)
            elif args.command == "doctor" and args.mesaj is not None:
                from .vault.doctor import explain_message

                _require_vault(vault)
                print(explain_message(vault, args.mesaj, project=args.project or None))
                return 0
            elif args.command == "doctor":
                from .vault import doctor

                result = doctor(vault, home=args.home, fix=args.fix, fix_tags=args.fix_tags)
            elif args.command == "tags":
                from .vault import list_tags

                result = list_tags(vault)
                if not args.json:
                    lines = ["Canonical tags:"]
                    for item in result["canonical"]:
                        al = f" <- {', '.join(item['aliases'])}" if item["aliases"] else ""
                        lines.append(f"  - {item['tag']} ({item['count']}){al}")
                    if result["unknown"]:
                        lines.append("Unknown tags:")
                        for u in result["unknown"]:
                            sug = f" -> suggestion: {u['suggestion']}" if u["suggestion"] else ""
                            lines.append(f"  - {u['tag']} ({u['count']}){sug}")
                    print("\n".join(lines))
                    return 0
            elif args.command == "compile-candidates":
                from .vault import compile_candidates

                result = compile_candidates(
                    vault,
                    project=args.project,
                    min_lessons=args.min_lessons,
                    all_projects=args.all_projects,
                )
                if not args.json:
                    if not result["candidates"]:
                        print("Derlemeye hazır aday küme yok.")
                        return 0
                    lines = [f"Derleme adayları (min {result['min_lessons']}):"]
                    for c in result["candidates"]:
                        lines.append(f"  - [{c['kind']}] {c['key']} ({c['count']} ders)")
                    print("\n".join(lines))
                    return 0
            elif args.command == "compile-prepare":
                from .vault import compile_prepare

                result = compile_prepare(
                    vault,
                    tag=args.tag,
                    cluster=args.cluster,
                    project=args.project,
                    token_cap=args.budget,
                    all_projects=args.all_projects,
                )
                if not args.json:
                    lines = [
                        f"Hazır: {len(result['included'])} ders ({result['used_tokens']}/{result['token_cap']} token), "
                        f"dışlanan: {len(result['omitted'])}"
                    ]
                    for item in result["included"]:
                        lines.append(f"  - {item['rel_path']} ({item['title']})")
                    print("\n".join(lines))
                    return 0
            elif args.command == "compile-apply":
                from .vault import compile_apply

                result = compile_apply(
                    vault,
                    tag=args.tag,
                    file_path=args.file_path,
                    project=args.project,
                )
            elif args.command == "map":
                from .vault import generate_all_project_maps, generate_project_map

                if args.all_projects:
                    result = generate_all_project_maps(vault)
                elif args.project:
                    result = generate_project_map(vault, args.project)
                else:
                    raise ValueError("Specify <project> or --all for map")
            elif args.command == "recall-probe":
                from .runtime.recall_probe import probe

                result = probe(vault, args.project_root, questions_path=args.questions, mode=args.mode)
            elif args.command == "measure":
                from .runtime.measure import measure

                result = measure(vault, home=args.home, project_root=args.project_root, save=not args.no_save)
            elif args.command == "mcp":
                from .runtime.mcp_server import BrainMcpServer

                server = BrainMcpServer(
                    vault,
                    project=args.project,
                    client=args.client,
                    read_only=args.read_only,
                    allow_all_projects=args.allow_all_projects,
                )
                return server.serve_stdio()
            elif args.command == "mcp-config":
                from .runtime.mcp_server import build_mcp_config_snippet

                result = build_mcp_config_snippet(
                    args.client_name,
                    vault,
                    project=args.project,
                    read_only=args.read_only,
                    allow_all_projects=args.allow_all_projects,
                )
                if not args.json:
                    print(result["snippet"])
                    return 0
            elif args.command == "standard-init":
                from .vault import standard_init

                result = standard_init(
                    vault,
                    args.name,
                    domain=args.domain,
                    reference=args.reference,
                    summary=args.summary,
                    project=args.project,
                    tags=args.tags or None,
                    paths=args.paths or None,
                    description=args.description,
                )
            elif args.command == "standard-list":
                from .vault import standard_list

                result = standard_list(vault)
            elif args.command == "standard-load":
                from .vault import standard_load

                if not args.slug and not args.project and not args.tag:
                    raise ValueError("standard-load needs <slug>, --project or --tag")
                result = standard_load(
                    vault, args.slug, project=args.project, tags=args.tag, max_chars=args.max_chars
                )
                for card in result.get("standards") or []:
                    if card.get("text"):
                        _record_standard_usage(vault, "read", None, slug=card["slug"], via="standard-load")
                if not args.json:
                    print((result["text"] or "(eşleşen standart özü yok)").rstrip())
                    return 0
            elif args.command == "standard-rules":
                if args.fmt == "agents":
                    from .vault import agents_block
                    from .vault.hooks import resolve_project_label

                    proj = args.project or resolve_project_label(vault, str(Path(args.project_dir).expanduser().resolve()))
                    if not proj:
                        raise ValueError("Project not resolved; pass --project or enroll the project directory")
                    text = agents_block(vault, proj)
                    if args.json:
                        result = {"status": "OK", "project": proj, "format": "agents", "lines": len(text.splitlines()), "text": text}
                    else:
                        print(text or "(eşleşen standart yok)")
                        return 0
                else:
                    from .vault import standard_rules

                    result = standard_rules(
                        vault, args.project_dir, project=args.project, dry_run=args.dry_run, exclude=args.exclude
                    )
            elif args.command == "standard-record" and args.promote is not None:
                from .vault.standards import standard_promote

                if args.verdict or args.reason or args.soz:
                    raise ValueError("--promote cannot be combined with --verdict, --reason or --soz")

                result = standard_promote(vault, args.slug, args.promote)
            elif args.command == "standard-record":
                from .vault import standard_record

                if not args.outcome.strip():
                    raise ValueError("--outcome is required (or use --promote)")
                result = standard_record(
                    vault,
                    args.slug,
                    outcome=args.outcome,
                    feedback=args.feedback,
                    mode=args.mode,
                    tokens=args.tokens,
                    turns=args.turns,
                    diff_note=args.diff_note,
                    source=args.source,
                    supersedes=args.supersedes,
                    verdict=args.verdict,
                    reason=args.reason,
                    soz=args.soz,
                )
                _record_standard_usage(
                    vault, "recorded", None, slug=result.get("slug") or args.slug, mode=args.mode, outcome=args.outcome
                )
            elif args.command == "mine":
                from .vault import mine_apply, mine_prepare, mine_report

                if args.mine_action == "prepare":
                    result = mine_prepare(
                        vault,
                        client=args.client,
                        job_id=args.job_id,
                        pick_next=args.pick_next,
                        token_cap=args.budget,
                    )
                    if not args.json and result["status"] == "OK":
                        print(result["extract"])
                        return 0
                elif args.mine_action == "apply":
                    result = mine_apply(
                        vault,
                        job_id=args.job_id,
                        file_path=args.file_path,
                        client=args.client,
                    )
                elif args.mine_action == "report":
                    result = mine_report(vault, last=args.last)
                    if not args.json:
                        lines = [f"Bekleyen maden işi: {result['pending_jobs_count']}"]
                        for n in result["notes"]:
                            lines.append(f"  - {n['rel_path']} ({n['author']}, geri bağlantı: {n['backlinks_count']})")
                        print("\n".join(lines))
                        return 0
            elif args.command == "rapor":
                from .runtime.weekly_report import format_weekly_report, weekly_report

                if args.days < 1:
                    raise ValueError("--days must be >= 1")
                data = weekly_report(vault, days=args.days)
                result = {"status": "OK", **data, "text": format_weekly_report(data).rstrip()}
            elif args.command == "dream":
                from .vault.dream import dream_apply, dream_prepare

                if args.dream_action == "prepare":
                    result = dream_prepare(vault, project=args.project, days=args.days, token_cap=args.budget)
                else:
                    result = dream_apply(vault, args.plan_file, project=args.project)
            elif args.command == "exam":
                from .runtime.exam_build import build_vault_exam, format_exam_build_text

                result = build_vault_exam(vault, write=not args.dry_run)
                if not args.json:
                    print(format_exam_build_text(result))
                    return 0
            elif args.command == "embed":
                from .vault import disable_embeddings, enable_embeddings, get_embed_status, sync_embeddings

                if args.embed_action == "enable":
                    en_kwargs: dict[str, object] = {}
                    if args.model is not None:
                        en_kwargs["model"] = args.model
                    if args.dims is not None:
                        en_kwargs["dims"] = args.dims
                    if args.url is not None:
                        en_kwargs["url"] = args.url
                    if args.auto:
                        en_kwargs["auto"] = True
                    result = enable_embeddings(vault, **en_kwargs)
                elif args.embed_action == "disable":
                    result = disable_embeddings(vault)
                elif args.embed_action == "status":
                    result = get_embed_status(vault)
                elif args.embed_action == "sync":
                    def _prog(done: int, total: int, rp: str) -> None:
                        print(f"[embed sync] {done}/{total}: {rp}", file=sys.stderr, flush=True)

                    result = sync_embeddings(vault, batch_size=args.batch_size, progress_cb=_prog)
                else:
                    raise ValueError(f"Unknown embed action: {args.embed_action}")
            else:
                raise ValueError(f"Unknown command: {args.command}")

        if args.command == "doctor" and getattr(args, "ozet", False):
            from .vault.doctor import format_doctor_summary

            print(format_doctor_summary(result))
        elif args.command == "rapor" and getattr(args, "ozet", False):
            print(result["text"])
        elif args.command == "project" and args.action == "liste" and getattr(args, "ozet", False):
            print(format_project_list(result))
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.command == "doctor" and result.get("status") != "READY":
            return 1
        if args.command == "yedek" and result.get("status") in _backup.STOPPED:
            return 1
        return 0
    except (ValueError, OSError, sqlite3.Error, RuntimeError, OverflowError) as exc:
        print(json.dumps({"status": "FAILED", "error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
