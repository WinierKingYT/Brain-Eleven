"""G19 Pure-stdlib stdio MCP server (newline-delimited JSON-RPC 2.0) and client snippet generator."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from typing import Any, BinaryIO, Iterator

from brain_eleven import __version__
from brain_eleven.vault import (
    ask_question,
    build_context_pack,
    build_query_context,
    deleted_notes,
    get_note_links,
    note_create,
    note_delete,
    note_edit,
    note_history,
    note_read,
    note_restore,
    note_version_read,
    resolve_project_label,
    standard_list,
    standard_load,
    write_learning,
    write_receipt,
)
from brain_eleven.vault.frontmatter import SOZ_LABELS, is_private, parse_note, update_frontmatter
from brain_eleven.vault.index import _norm_rel_fold, closest_notes, note_summaries
from brain_eleven.vault.writer import NoteNotFoundError, check_not_root_card, sha256_bytes
from brain_eleven.vault.paths import resolve_vault_note, validate_vault_root
from brain_eleven.vault.search_text import normalize_turkish
from brain_eleven.vault.standard_usage import record_usage, standard_slug_from_rel, usage_source

RECEIPT_CLIENTS = ["claude", "manual", "orchestra", "codex", "antigravity", "opencode", "gemini"]

SUPPORTED_PROTOCOL_VERSIONS: tuple[str, ...] = (
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)

_READ_ONLY_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
_WRITE_ANNOTATIONS = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": False,
}


_RESPONSE_FORMAT: dict[str, Any] = {
    "type": "string",
    "enum": ["concise", "detailed"],
    "description": "concise: only title, description and path per note; detailed (default): full output",
}
_SOZ_PROP: dict[str, Any] = {
    "type": "string",
    "enum": list(SOZ_LABELS),
    "description": "whose word: owner's decision, owner's idea, or agent's inference",
}
_DESCRIPTION_PROP: dict[str, Any] = {"type": "string", "description": "optional one-line description, max 160 chars"}


# B7: the pack index was meant to default on over MCP, but on the eval it cost +10% pack tokens and lost
# 2 dev cases of expected_in_output (decision rule in the task packet), so it stays opt-in (index=true).
MCP_PACK_INDEX_DEFAULT = False


def _concise(args: dict[str, Any]) -> bool:
    fmt = str(args.get("response_format") or "detailed").strip().lower()
    if fmt not in ("concise", "detailed"):
        raise ValueError("response_format must be 'concise' or 'detailed'")
    return fmt == "concise"


class ToolHintError(Exception):
    """A tool failure that carries a next step for the agent (e.g. closest notes, which tool to call)."""

    def __init__(self, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.extra = extra


def _tool_definitions(*, read_only: bool) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = [
        {
            "name": "brain_context",
            "description": "Search the vault within fixed scope and return bounded excerpts.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "types": {"type": "array", "items": {"type": "string"}},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                    "with_links": {"type": "boolean"},
                    "trace_id": {"type": "string"},
                    "all_projects": {"type": "boolean"},
                    "response_format": _RESPONSE_FORMAT,
                },
                "required": ["query"],
            },
            "annotations": _READ_ONLY_ANNOTATIONS,
        },
        {
            "name": "brain_context_pack",
            "description": (
                "Build a deterministic token-budgeted context pack for a task. index=true adds a 'Dizin' (title — "
                "description — path) at the top so you can open only the notes you need."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "task": {"type": "string"},
                    "budget": {"type": "integer", "minimum": 200, "maximum": 8000},
                    "types": {"type": "array", "items": {"type": "string"}},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "all_projects": {"type": "boolean"},
                    "index": {"type": "boolean"},
                    "skip_sections": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["rules", "standards", "linked", "knowledge", "open_questions"]},
                    },
                    "response_format": _RESPONSE_FORMAT,
                },
                "required": ["task"],
            },
            "annotations": _READ_ONLY_ANNOTATIONS,
        },
        {
            "name": "brain_note_read",
            "description": "Read a note's content, frontmatter, and sha256 inside scope.",
            "inputSchema": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
            "annotations": _READ_ONLY_ANNOTATIONS,
        },
        {
            "name": "brain_note_history",
            "description": "List a note's saved older versions, or read one with version. Without path: deleted notes that can be restored.",
            "inputSchema": {
                "type": "object",
                "properties": {"path": {"type": "string"}, "version": {"type": "string"}},
            },
            "annotations": _READ_ONLY_ANNOTATIONS,
        },
        {
            "name": "brain_links",
            "description": "List outgoing links and incoming backlinks for a note.",
            "inputSchema": {
                "type": "object",
                "properties": {"note": {"type": "string"}, "response_format": _RESPONSE_FORMAT,},
                "required": ["note"],
            },
            "annotations": _READ_ONLY_ANNOTATIONS,
        },
        {
            "name": "brain_standard_list",
            "description": "List reusable quality standards under Bilgi/Standartlar/.",
            "inputSchema": {"type": "object", "properties": {"response_format": _RESPONSE_FORMAT,}},
            "annotations": _READ_ONLY_ANNOTATIONS,
        },
        {
            "name": "brain_standard_load",
            "description": (
                "Load the short essence (kontrol listesi, öğrenilen farklar, teknikler) of a quality standard card, by slug or "
                "for the server project. Example: {\"slug\": \"roblox-sahne\"} or {} for the project's best match."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "slug": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "max_chars": {"type": "integer", "minimum": 200, "maximum": 6000},
                },
            },
            "annotations": _READ_ONLY_ANNOTATIONS,
        },
        {
            "name": "brain_contract",
            "description": (
                "Return Brain-Eleven CLI/tool version and contract metadata (commands, flags, JSON fields). "
                "Example: {} — call once to check a flag exists before relying on it."
            ),
            "inputSchema": {"type": "object", "properties": {}},
            "annotations": _READ_ONLY_ANNOTATIONS,
        },
    ]
    if not read_only:
        tools.extend(
            [
                {
                    "name": "brain_note_create",
                    "description": "Safely create a new Markdown note (checks duplicates unless allow_similar=true).",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "content": {"type": "string"},
                            "frontmatter": {"type": "object"},
                            "description": _DESCRIPTION_PROP,
                            "soz": _SOZ_PROP,
                            "allow_similar": {"type": "boolean"},
                        },
                        "required": ["path"],
                    },
                    "annotations": _WRITE_ANNOTATIONS,
                },
                {
                    "name": "brain_note_edit",
                    "description": "Safely edit an existing note using its expected_sha256.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "expected_sha256": {"type": "string"},
                            "content": {"type": "string"},
                            "body": {"type": "string"},
                            "append": {"type": "string"},
                            "replace_old": {"type": "string"},
                            "replace_new": {"type": "string"},
                            "frontmatter": {"type": "object"},
                        },
                        "required": ["path", "expected_sha256"],
                    },
                    "annotations": _WRITE_ANNOTATIONS,
                },
                {
                    "name": "brain_note_delete",
                    "description": "Delete a wrong or useless note using its expected_sha256. Reversible with brain_note_restore. Give the reason; fix the returned backlinks.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "expected_sha256": {"type": "string"},
                            "reason": {"type": "string"},
                        },
                        "required": ["path", "expected_sha256", "reason"],
                    },
                    "annotations": _WRITE_ANNOTATIONS,
                },
                {
                    "name": "brain_note_restore",
                    "description": "Bring back an older version of a note, or a deleted note (default: the newest saved version). The current text is saved first.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"path": {"type": "string"}, "version": {"type": "string"}},
                        "required": ["path"],
                    },
                    "annotations": _WRITE_ANNOTATIONS,
                },
                {
                    "name": "brain_receipt",
                    "description": "Record an idempotent work outcome receipt.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "summary": {"type": "string"},
                            "next_step": {"type": "string"},
                            "sources": {"type": "array", "items": {"type": "string"}},
                            "event_id": {"type": "string"},
                            "trace_id": {"type": "string"},
                            "description": _DESCRIPTION_PROP,
                            "client": {"type": "string", "enum": list(RECEIPT_CLIENTS)},
                        },
                        "required": ["summary"],
                    },
                    "annotations": _WRITE_ANNOTATIONS,
                },
                {
                    "name": "brain_learn",
                    "description": (
                        "Record a shared learning note under Bilgi/Kavramlar/. Example: {\"title\": \"Blender FBX "
                        "ölçeği\", \"content\": \"Dışa aktarırken Apply Scalings: FBX All seç.\", \"tags\": "
                        "[\"blender\"], \"source\": \"deneme 12\", \"description\": \"FBX ölçek hatasının çözümü\"}"
                    ),
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "content": {"type": "string"},
                            "tags": {"type": "array", "items": {"type": "string"}},
                            "source": {"type": "string"},
                            "trace_id": {"type": "string"},
                            "allow_similar": {"type": "boolean"},
                            "description": _DESCRIPTION_PROP,
                            "soz": _SOZ_PROP,
                        },
                        "required": ["title", "content"],
                    },
                    "annotations": _WRITE_ANNOTATIONS,
                },
                {
                    "name": "brain_ask",
                    "description": "Record a non-blocking open question in Projeler/<p>/Açık-Sorular.md or Bilgi/Açık-Sorular.md.",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            "question": {"type": "string"},
                            "context": {"type": "string"},
                            "trace_id": {"type": "string"},
                        },
                        "required": ["question"],
                    },
                    "annotations": _WRITE_ANNOTATIONS,
                },
            ]
        )
    return tools


class BrainMcpServer:
    """Fixed-scope, stdio JSON-RPC 2.0 MCP server over Brain-Eleven vault tools."""

    def __init__(
        self,
        vault: str | Path,
        *,
        project: str | None = None,
        client: str = "mcp",
        read_only: bool = False,
        allow_all_projects: bool = False,
        cwd: str | None = None,
    ) -> None:
        self.vault_root = validate_vault_root(vault)
        resolved_proj = project.strip() if isinstance(project, str) and project.strip() else resolve_project_label(
            self.vault_root, cwd or os.getcwd()
        )
        self.project: str | None = resolved_proj or None
        self.project_norm = normalize_turkish(self.project) if self.project else ""
        self.client = " ".join((client or "mcp").split()).strip() or "mcp"
        self.read_only = bool(read_only)
        self.allow_all_projects = bool(allow_all_projects)
        self._tools = _tool_definitions(read_only=self.read_only)
        self._tool_names = {t["name"] for t in self._tools}

    def _assert_path_in_scope(self, rel_path: str | Path, *, frontmatter: dict[str, Any] | None = None, for_read: bool = False) -> str:
        _, clean_rel = resolve_vault_note(self.vault_root, rel_path)
        folded = _norm_rel_fold(clean_rel)
        if not self.allow_all_projects and folded.startswith("projeler/"):
            parts = clean_rel.split("/")
            target_proj = normalize_turkish(parts[1]) if len(parts) >= 2 else ""
            if not self.project_norm or target_proj != self.project_norm:
                raise PermissionError(f"Path outside server project scope ({self.project or 'global'}): {clean_rel}")
        if frontmatter is not None:
            if for_read and is_private(frontmatter.get("visibility")):
                raise PermissionError(f"Private note cannot be read over MCP: {clean_rel}")
            if not self.allow_all_projects:
                fm_proj = normalize_turkish(str(frontmatter.get("project") or "").strip())
                fm_scope = str(frontmatter.get("scope") or "").strip().lower()
                if fm_proj and fm_scope != "shared" and fm_proj != self.project_norm:
                    raise PermissionError(f"Note belongs to another project ({frontmatter.get('project')}): {clean_rel}")
        return clean_rel

    def _assert_current_in_scope(self, clean_rel: str) -> None:
        """Refuse when the note as it stands is private or belongs to another project; a missing note passes."""
        try:
            cur = note_read(self.vault_root, clean_rel)
        except NoteNotFoundError:
            return
        self._assert_path_in_scope(clean_rel, frontmatter=cur["frontmatter"], for_read=True)

    def _assert_version_in_scope(self, rel_path: str, version: str | None) -> dict[str, Any]:
        """Read one saved version, under the same scope and privacy rules as the live note.

        A version older than one that is private or out of scope is refused too: the note was closed after it.
        """
        for item in self._visible_versions(rel_path):
            if version is None or item["version"] == version:
                return item
        raise PermissionError(f"Version is unknown, private or outside server project scope: {rel_path}")

    def _visible_versions(self, rel_path: str) -> Iterator[dict[str, Any]]:
        """Yield saved versions, newest first, up to the first one this server may not show."""
        for item in note_history(self.vault_root, rel_path, sync=False)["versions"]:
            try:
                old = note_version_read(self.vault_root, rel_path, item["version"])
                self._assert_path_in_scope(rel_path, frontmatter=old["frontmatter"], for_read=True)
            except (PermissionError, OSError, ValueError):  # a damaged copy cannot prove it was public
                return
            yield old

    def _may_show(self, rel_path: str) -> bool:
        """True when the note at *rel_path* may be named to this client (not private, inside scope)."""
        try:
            self._assert_path_in_scope(rel_path)
            cur = note_read(self.vault_root, rel_path)  # a note that is gone cannot prove it was public
            self._assert_path_in_scope(rel_path, frontmatter=cur["frontmatter"], for_read=True)
            return True
        except (PermissionError, OSError, ValueError):
            return False

    def _show_kept(self, res: dict[str, Any]) -> dict[str, Any]:
        """Name only the kept decisions this client may see; with none left, the warning goes too."""
        if "kept_decisions" not in res:
            return res
        shown = [rel for rel in res["kept_decisions"] if self._may_show(rel)]
        if shown:
            return {**res, "kept_decisions": shown}
        return {k: v for k, v in res.items() if k not in ("kept_decisions", "soz_warning")}

    def _summaries(self, rel_paths: list[Any]) -> list[dict[str, str]]:
        paths = [str(p) for p in rel_paths if p]
        info = note_summaries(self.vault_root, paths)
        out = []
        for rel in dict.fromkeys(paths):
            meta = info.get(rel, {})
            item = {"title": meta.get("title", ""), "description": meta.get("description", ""), "rel_path": rel}
            out.append({**item, "soz": meta["soz"]} if meta.get("soz") else item)
        return out

    def _call_tool(self, name: str, args: dict[str, Any]) -> Any:
        if name == "brain_context":
            req_all = bool(args.get("all_projects", False))
            if req_all and not self.allow_all_projects:
                raise PermissionError("all_projects is disabled (server started without --allow-all-projects)")
            if "project" in args and args["project"] is not None:
                req_proj = normalize_turkish(str(args["project"]).strip())
                if not self.allow_all_projects and req_proj != self.project_norm:
                    raise PermissionError("Cannot widen or switch fixed server project scope via arguments")
            ctx = build_query_context(
                self.vault_root,
                str(args.get("query") or ""),
                project=self.project,
                limit=int(args.get("limit", 6)),
                all_projects=req_all,
                note_types=args.get("types") or None,
                tags=args.get("tags") or None,
                trace_id=args.get("trace_id"),
                with_links=bool(args.get("with_links", False)),
            )
            if _concise(args):
                return {
                    "status": ctx.get("status", "OK"),
                    "query": ctx.get("query"),
                    "count": ctx.get("count"),
                    "notes": self._summaries([h.get("rel_path") for h in ctx.get("hits") or []]),
                }
            return ctx

        if name == "brain_context_pack":
            req_all = bool(args.get("all_projects", False))
            if req_all and not self.allow_all_projects:
                raise PermissionError("all_projects is disabled (server started without --allow-all-projects)")
            if "project" in args and args["project"] is not None:
                req_proj = normalize_turkish(str(args["project"]).strip())
                if not self.allow_all_projects and req_proj != self.project_norm:
                    raise PermissionError("Cannot widen or switch fixed server project scope via arguments")
            pack = build_context_pack(
                self.vault_root,
                str(args.get("task") or ""),
                project=self.project,
                budget=int(args.get("budget", 2000)),
                note_types=args.get("types") or None,
                tags=args.get("tags") or None,
                all_projects=req_all,
                index=bool(args.get("index", MCP_PACK_INDEX_DEFAULT)),
                skip_sections=args.get("skip_sections") or None,
            )
            if _concise(args):
                paths = [item["rel_path"] for sec in pack["sections"] for item in sec["items"]]
                return {"status": pack["status"], "task": pack["task"], "notes": self._summaries(paths)}
            return pack

        if name == "brain_note_read":
            clean_rel = self._assert_path_in_scope(str(args.get("path") or ""), for_read=True)
            try:
                note = note_read(self.vault_root, clean_rel)
            except NoteNotFoundError as exc:
                near = closest_notes(
                    self.vault_root, clean_rel, project=self.project, all_projects=self.allow_all_projects, limit=3
                )
                hint = "; ".join(f"{n['title']} ({n['rel_path']})" for n in near) or "none"
                raise ToolHintError(
                    f"{exc}. Closest notes: {hint}. Read one with brain_note_read or search with brain_context.",
                    suggestions=near,
                ) from exc
            self._assert_path_in_scope(clean_rel, frontmatter=note["frontmatter"], for_read=True)
            std_slug = standard_slug_from_rel(clean_rel)
            if std_slug:
                record_usage(
                    self.vault_root,
                    "read",
                    std_slug,
                    source=usage_source("mcp"),
                    project=self.project,
                    client=self.client,
                )
            return note

        if name == "brain_links":
            clean_rel = self._assert_path_in_scope(str(args.get("note") or ""), for_read=True)
            note = note_read(self.vault_root, clean_rel)
            self._assert_path_in_scope(clean_rel, frontmatter=note["frontmatter"], for_read=True)
            links = get_note_links(self.vault_root, clean_rel)
            # Private and out-of-scope neighbours are not named.
            links["outgoing"] = [i for i in links["outgoing"] if not i.get("target_rel") or self._may_show(i["target_rel"])]
            links["backlinks"] = [i for i in links["backlinks"] if self._may_show(i["src_rel"])]
            links["outgoing_count"], links["backlinks_count"] = len(links["outgoing"]), len(links["backlinks"])
            if _concise(args):
                out_paths = [i.get("target_rel") for i in links.get("outgoing") or [] if i.get("target_rel")]
                back_paths = [i.get("src_rel") for i in links.get("backlinks") or [] if i.get("src_rel")]
                return {
                    "note": links.get("note"),
                    "outgoing": self._summaries(out_paths),
                    "backlinks": self._summaries(back_paths),
                }
            return links

        if name == "brain_standard_list":
            std = standard_list(self.vault_root)
            std["standards"] = [s for s in std["standards"] if self._may_show(s["card_path"])]
            std["count"] = len(std["standards"])
            if _concise(args):
                cards = [s.get("card_path") for s in std.get("standards") or [] if s.get("card_path")]
                return {"status": std.get("status", "OK"), "standards": self._summaries(cards)}
            return std

        if name == "brain_standard_load":
            max_chars = int(args.get("max_chars") or 2000)
            slug = str(args.get("slug") or "").strip()
            if slug:
                res = standard_load(self.vault_root, slug, max_chars=max_chars)
                cards = res["standards"]
            else:
                if not self.project and not args.get("tags"):
                    raise ValueError("brain_standard_load needs a slug when the server has no project")
                res = standard_load(self.vault_root, project=self.project, tags=args.get("tags") or None, max_chars=max_chars)
                cards = res["standards"]
            kept = []
            for card in cards:
                note = note_read(self.vault_root, card["card_path"])
                try:
                    self._assert_path_in_scope(card["card_path"], frontmatter=note["frontmatter"], for_read=True)
                except PermissionError:
                    if slug:
                        raise
                    continue
                kept.append(card)
                if card.get("text"):
                    record_usage(
                        self.vault_root,
                        "read",
                        card["slug"],
                        source=usage_source("mcp"),
                        project=self.project,
                        client=self.client,
                        via="standard-load",
                    )
            text = "\n\n".join(c["text"] for c in kept if c.get("text"))
            return {"status": "OK" if text else "EMPTY", "count": sum(1 for c in kept if c.get("text")), "standards": kept, "text": text}

        if name == "brain_contract":
            from brain_eleven.__main__ import _build_contract_payload

            return _build_contract_payload()

        if name == "brain_note_history":
            if not args.get("path"):
                if args.get("version"):
                    raise ValueError("version needs a path")
                kept = []
                for item in deleted_notes(self.vault_root)["deleted"]:
                    try:
                        self._assert_version_in_scope(item["path"], item["version"])
                    except (PermissionError, OSError, ValueError):
                        continue
                    kept.append(item)
                return {"status": "OK", "deleted": kept}
            clean_rel = self._assert_path_in_scope(str(args["path"]))
            self._assert_current_in_scope(clean_rel)
            if args.get("version"):
                return self._assert_version_in_scope(clean_rel, str(args["version"]))
            res = note_history(self.vault_root, clean_rel)
            shown = {v["version"] for v in self._visible_versions(clean_rel)}
            if res["versions"] and not shown:
                raise PermissionError(f"Saved versions are private or outside server project scope: {clean_rel}")
            return {**res, "versions": [v for v in res["versions"] if v["version"] in shown]}

        if self.read_only:
            raise PermissionError(f"Write tool disabled in --read-only mode: {name}")

        if name == "brain_note_create":
            fm = args.get("frontmatter")
            if fm is not None and not isinstance(fm, dict):
                raise ValueError("frontmatter must be an object")
            content = str(args.get("content") or "")
            extra = {k: str(args[k]) for k in ("description", "soz") if args.get(k)}
            if extra:
                if fm is None:
                    content = update_frontmatter(content, extra)
                else:
                    fm = {**fm, **extra}
            check_not_root_card(resolve_vault_note(self.vault_root, str(args.get("path") or ""))[1])
            clean_rel = self._assert_path_in_scope(str(args.get("path") or ""), frontmatter=parse_note(content)[0] if fm is None and extra else fm)
            res = note_create(
                self.vault_root,
                clean_rel,
                content,
                frontmatter=fm,
                allow_similar=bool(args.get("allow_similar", False)),
            )
            if isinstance(res, dict) and res.get("status") == "SIMILAR_EXISTS":
                res = {
                    **res,
                    "next": (
                        "Similar notes exist. To add to one, brain_note_read it and call brain_note_edit with its "
                        "sha256 (append=...). To create anyway, call brain_note_create again with allow_similar=true; "
                        "add frontmatter yerine: [[old note]] if the new note replaces it, or dayanir: [[old note]] "
                        "if it builds on it."
                    ),
                }
            return self._show_kept(res)

        if name == "brain_note_edit":
            check_not_root_card(resolve_vault_note(self.vault_root, str(args.get("path") or ""))[1])
            clean_rel = self._assert_path_in_scope(str(args.get("path") or ""))
            if not self.allow_all_projects:
                cur = note_read(self.vault_root, clean_rel)
                self._assert_path_in_scope(clean_rel, frontmatter=cur["frontmatter"])
            fm_up = args.get("frontmatter")
            if fm_up is not None and not isinstance(fm_up, dict):
                raise ValueError("frontmatter must be an object")
            res = note_edit(
                self.vault_root,
                clean_rel,
                expected_hash=str(args.get("expected_sha256") or ""),
                content=args.get("content"),
                body=args.get("body"),
                append=args.get("append"),
                replace_old=args.get("replace_old"),
                replace_new=args.get("replace_new"),
                frontmatter_updates=fm_up,
                # B43: the edited note must stay in scope; a frontmatter change may not move it to another project.
                check_frontmatter=None
                if self.allow_all_projects
                else (lambda fm: self._assert_path_in_scope(clean_rel, frontmatter=fm)),
            )
            return self._show_kept(res)

        if name == "brain_note_delete":
            clean_rel = self._assert_path_in_scope(str(args.get("path") or ""))
            self._assert_current_in_scope(clean_rel)
            res = note_delete(
                self.vault_root,
                clean_rel,
                expected_hash=str(args.get("expected_sha256") or ""),
                reason=str(args.get("reason") or ""),
            )
            backlinks = [rel for rel in res.pop("backlinks", []) if self._may_show(rel)]
            return {**res, "backlinks": backlinks} if backlinks else res

        if name == "brain_note_restore":
            clean_rel = self._assert_path_in_scope(str(args.get("path") or ""))
            self._assert_current_in_scope(clean_rel)
            version = args.get("version") or None
            if version is None:
                note_history(self.vault_root, clean_rel)  # sees a hand change since the last sync
                path = resolve_vault_note(self.vault_root, clean_rel)[0]
                now = sha256_bytes(path.read_bytes()) if path.is_file() else ""
                version = next((v["version"] for v in self._visible_versions(clean_rel) if v["sha256"] != now), None)
            old = self._assert_version_in_scope(clean_rel, version)
            return note_restore(self.vault_root, clean_rel, old["version"])

        if name == "brain_receipt":
            receipt_client = self.client
            if args.get("client") is not None:
                requested = str(args.get("client"))
                if requested not in RECEIPT_CLIENTS:
                    raise ValueError(f"client must be one of: {', '.join(RECEIPT_CLIENTS)}")
                receipt_client = requested
            return write_receipt(
                self.vault_root,
                str(args.get("summary") or ""),
                project=self.project or "",
                next_step=args.get("next_step"),
                sources=args.get("sources"),
                client=receipt_client,
                event_id=args.get("event_id"),
                trace_id=args.get("trace_id"),
                description=str(args.get("description") or ""),
            )

        if name == "brain_learn":
            return write_learning(
                self.vault_root,
                str(args.get("title") or ""),
                str(args.get("content") or ""),
                project=self.project or "",
                tags=args.get("tags"),
                source=str(args.get("source") or ""),
                trace_id=args.get("trace_id"),
                allow_similar=bool(args.get("allow_similar", False)),
                client=self.client,
                description=str(args.get("description") or ""),
                soz=str(args.get("soz") or ""),
            )

        if name == "brain_ask":
            if bool(args.get("all_projects", False)):
                raise PermissionError("all_projects is disabled (server started with fixed scope)")
            if "project" in args and args["project"] is not None:
                req_proj = normalize_turkish(str(args["project"]).strip())
                if not self.allow_all_projects and req_proj != self.project_norm:
                    raise PermissionError("Cannot widen or switch fixed server project scope via arguments")
            return ask_question(
                self.vault_root,
                str(args.get("question") or ""),
                project=self.project or "",
                context_note=str(args.get("context") or ""),
                client=self.client,
                trace_id=args.get("trace_id"),
            )

        raise KeyError(name)

    def handle_message(self, raw_line: str) -> dict[str, Any] | None:
        """Process one JSON-RPC 2.0 request/notification line and return response dict or None."""
        try:
            msg = json.loads(raw_line)
        except json.JSONDecodeError:
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}

        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            req_id = msg.get("id") if isinstance(msg, dict) else None
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32600, "message": "Invalid Request"}}

        has_id = "id" in msg
        req_id = msg.get("id")
        method = msg.get("method")
        if not isinstance(method, str):
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32600, "message": "Invalid Request"}}

        if not has_id:
            # Notifications (e.g. notifications/initialized) must produce zero output.
            return None

        params = msg.get("params")
        if params is not None and not isinstance(params, dict):
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "Invalid params"}}
        params = params or {}

        if method == "initialize":
            client_ver = str(params.get("protocolVersion") or "")
            negotiated = client_ver if client_ver in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": negotiated,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "brain-eleven", "version": __version__},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": self._tools}}

        if method == "tools/call":
            tool_name = params.get("name")
            if not isinstance(tool_name, str) or tool_name not in self._tool_names:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Unknown or disabled tool: {tool_name}"},
                }
            tool_args = params.get("arguments") or {}
            if not isinstance(tool_args, dict):
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": "arguments must be an object"}}
            try:
                payload = self._call_tool(tool_name, tool_args)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                        "structuredContent": payload,
                        "isError": False,
                    },
                }
            except Exception as exc:
                err_payload = {"status": "FAILED", "error": str(exc)}
                if isinstance(exc, ToolHintError):
                    err_payload.update(exc.extra)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(err_payload, ensure_ascii=False)}],
                        "structuredContent": err_payload,
                        "isError": True,
                    },
                }

        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}

    def serve_stdio(self, in_stream: BinaryIO | None = None, out_stream: BinaryIO | None = None) -> int:
        """Serve newline-delimited JSON-RPC 2.0 over stdio until EOF."""
        raw_in = in_stream if in_stream is not None else sys.stdin.buffer
        raw_out = out_stream if out_stream is not None else sys.stdout.buffer
        while True:
            raw_line = raw_in.readline()
            if not raw_line:
                break
            text_line = raw_line.decode("utf-8", errors="replace").strip()
            if not text_line:
                continue
            try:
                resp = self.handle_message(text_line)
            except Exception as exc:
                print(f"[brain-eleven mcp] internal error: {exc}", file=sys.stderr, flush=True)
                resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32603, "message": "Internal error"}}
            if resp is not None:
                raw_out.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8", errors="replace"))
                raw_out.flush()
        return 0


def build_mcp_config_snippet(
    client_name: str,
    vault: str | Path,
    *,
    project: str | None = None,
    read_only: bool = False,
    allow_all_projects: bool = False,
) -> dict[str, Any]:
    """Return copy-paste MCP config snippet for ``claude|codex|gemini|opencode``."""
    target_client = (client_name or "").strip().lower()
    if target_client not in {"claude", "codex", "gemini", "opencode"}:
        raise ValueError(f"Unsupported MCP client: {client_name}")

    vault_str = str(validate_vault_root(vault))
    cmd = sys.executable
    args = ["-m", "brain_eleven", "--vault", vault_str, "mcp", "--client", target_client]
    if project:
        args.extend(["--project", project.strip()])
    if read_only:
        args.append("--read-only")
    if allow_all_projects:
        args.append("--allow-all-projects")

    if target_client == "codex":
        escaped_args = ", ".join(json.dumps(a) for a in args)
        snippet = (
            "[mcp_servers.brain_eleven]\n"
            f"command = {json.dumps(cmd)}\n"
            f"args = [{escaped_args}]\n"
        )
        fmt = "toml"
    elif target_client == "opencode":
        snippet = json.dumps(
            {
                "mcp": {
                    "brain_eleven": {
                        "type": "local",
                        "command": [cmd, *args],
                        "enabled": True,
                    }
                }
            },
            ensure_ascii=False,
            indent=2,
        )
        fmt = "json"
    else:
        snippet = json.dumps(
            {
                "mcpServers": {
                    "brain_eleven": {
                        "command": cmd,
                        "args": args,
                    }
                }
            },
            ensure_ascii=False,
            indent=2,
        )
        fmt = "json"

    return {
        "status": "OK",
        "client": target_client,
        "format": fmt,
        "command": cmd,
        "args": args,
        "snippet": snippet,
    }
