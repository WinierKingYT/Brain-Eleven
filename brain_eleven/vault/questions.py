"""G22 Open questions (Açık-Sorular.md): non-blocking agent question log & Q&A parsing."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
import re
from typing import Any

from brain_eleven.runtime.capture_safety import has_secret

from .frontmatter import UNTRUSTED_LABEL
from .index import (
    _connect,
    _ensure_schema,
    _row_in_scope,
    index_db_path,
    row_is_untrusted,
    sync_vault,
)
from .paths import validate_vault_root
from .records import _local_now, log_daily_activity, resolve_trace_id
from .search_text import normalize_turkish, tokenize
from .writer import note_create, note_edit, note_read

GLOBAL_QUESTIONS_REL_PATH = "Bilgi/Açık-Sorular.md"

_CHECKLIST_RE = re.compile(r"^\s*[-*]\s+\[([ xX])\]\s+(.+?)\s*$")
_INDENTED_ARROW_RE = re.compile(r"^[ \t]+(?:[-*]\s*)?(?:→|->)\s*(.+?)\s*$")
_SAME_LINE_ARROW_RE = re.compile(r"\s+(?:→|->)\s*(.+?)\s*$")
_DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})$")
_CONTEXT_SUFFIX_RE = re.compile(r"(?:^|\s*·\s*)bağlam:\s*\[\[([^\]]+)\]\]\s*$", re.IGNORECASE)

_MEANINGFUL_STOPWORDS = frozenset(
    {
        "ve",
        "veya",
        "ile",
        "icin",
        "için",
        "bir",
        "bu",
        "şu",
        "o",
        "da",
        "de",
        "mi",
        "mu",
        "mı",
        "mü",
        "ne",
        "nasıl",
        "hangi",
        "baglam",
        "bağlam",
        "the",
        "and",
        "or",
        "for",
        "with",
        "this",
        "that",
        "is",
        "are",
        "what",
        "how",
        "which",
    }
)


def questions_rel_path(project: str = "") -> str:
    """Return project-scoped or global ``Açık-Sorular.md`` relative path."""
    proj = " ".join((project or "").split()).strip()
    if proj:
        return f"Projeler/{proj}/Açık-Sorular.md"
    return GLOBAL_QUESTIONS_REL_PATH


def _clean_single_line(text: str) -> str:
    return " ".join((text or "").replace("\r", " ").replace("\n", " ").replace("\t", " ").split()).strip()


def _clean_context_link(context_note: str) -> str:
    raw = _clean_single_line(context_note)
    if raw.startswith("[[") and raw.endswith("]]"):
        raw = raw[2:-2].strip()
    if "|" in raw:
        raw = raw.split("|", 1)[0].strip()
    if raw.lower().endswith(".md"):
        raw = raw[:-3]
    return raw.strip()


def _meaningful_tokens(text: str) -> set[str]:
    return {t for t in tokenize(text) if len(t) >= 2 and t not in _MEANINGFUL_STOPWORDS}


def parse_questions_markdown(text: str) -> list[dict[str, Any]]:
    """Parse checklist open/answered questions from ``Açık-Sorular.md`` text."""
    lines = (text or "").splitlines()
    items: list[dict[str, Any]] = []
    idx = 0
    while idx < len(lines):
        raw_line = lines[idx]
        m = _CHECKLIST_RE.match(raw_line)
        if not m:
            idx += 1
            continue

        checked = m.group(1).lower() == "x"
        rest = m.group(2).strip()
        answer = ""

        arrow_m = _SAME_LINE_ARROW_RE.search(rest)
        if arrow_m:
            answer = arrow_m.group(1).strip()
            rest = rest[: arrow_m.start()].strip()

        date_str = ""
        client = ""
        body_part = rest
        parts = [p.strip() for p in rest.split("·")]
        if len(parts) >= 3 and _DATE_PREFIX_RE.match(parts[0]):
            date_str = parts[0]
            client = parts[1]
            body_part = " · ".join(parts[2:]).strip()

        context_link = ""
        ctx_m = _CONTEXT_SUFFIX_RE.search(body_part)
        if ctx_m:
            context_link = _clean_context_link(ctx_m.group(1))
            body_part = body_part[: ctx_m.start()].strip()

        # Check indented answer continuation line(s) right below the checklist item.
        look = idx + 1
        extra_answers: list[str] = []
        while look < len(lines):
            ind_m = _INDENTED_ARROW_RE.match(lines[look])
            if not ind_m:
                break
            extra_answers.append(ind_m.group(1).strip())
            look += 1
        if extra_answers:
            joined = " ".join(extra_answers).strip()
            answer = f"{answer} {joined}".strip() if answer else joined

        status = "answered" if (checked or bool(answer)) else "open"
        items.append(
            {
                "line_index": idx + 1,
                "raw_line": raw_line.strip(),
                "date": date_str,
                "client": client,
                "question": body_part,
                "context_link": context_link,
                "status": status,
                "answer": answer,
            }
        )
        idx = look if look > idx + 1 else idx + 1

    return items


def _find_duplicate_open_question(question_text: str, existing_items: list[dict[str, Any]]) -> dict[str, Any] | None:
    q_norm = normalize_turkish(question_text)
    q_tok = _meaningful_tokens(question_text)
    for item in existing_items:
        if item.get("status") != "open":
            continue
        ex_q = str(item.get("question") or "")
        ex_norm = normalize_turkish(ex_q)
        if not ex_norm:
            continue
        if sorted(re.findall(r"\d+(?:\.\d+)*", q_norm)) != sorted(re.findall(r"\d+(?:\.\d+)*", ex_norm)):
            continue  # "3.1 yayınlansın mı" and "3.2 yayınlansın mı" are two questions
        if q_norm == ex_norm or SequenceMatcher(None, q_norm, ex_norm).ratio() >= 0.78:
            return item
        ex_tok = _meaningful_tokens(ex_q)
        if len(q_tok) >= 3 and len(ex_tok) >= 3:
            union = q_tok | ex_tok
            if union and (len(q_tok & ex_tok) / len(union)) >= 0.65:
                return item
    return None


def ask_question(
    vault: str | Path,
    question: str,
    *,
    project: str = "",
    context_note: str = "",
    client: str = "manual",
    trace_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Append a non-blocking open question to project or global ``Açık-Sorular.md``."""
    vault_root = validate_vault_root(vault)
    clean_q = _clean_single_line(question)
    if not clean_q:
        raise ValueError("Soru boş olamaz")
    # " → " marks an answer in this file; in the question's own words it would close the question at once.
    clean_q = re.sub(r"(^|\s)(?:→|->)", r"\1⇒", clean_q)
    clean_ctx = _clean_context_link(context_note)
    if has_secret(clean_q) or (clean_ctx and has_secret(clean_ctx)):
        raise ValueError("Soru metninde olası gizli bilgi/anahtar tespit edildi")

    clean_trace_id = resolve_trace_id(trace_id)
    proj_clean = _clean_single_line(project)
    clean_client = _clean_single_line(client) or "manual"
    rel_path = questions_rel_path(proj_clean)

    stamp = now if now is not None else _local_now()
    date_str = stamp.strftime("%Y-%m-%d")
    line = f"- [ ] {date_str} · {clean_client} · {clean_q}"
    if clean_ctx:
        line += f" · bağlam: [[{clean_ctx}]]"

    target_abs = vault_root / rel_path
    if target_abs.is_file():
        existing = note_read(vault_root, rel_path)
        parsed = parse_questions_markdown(existing["body"])
        dup = _find_duplicate_open_question(clean_q, parsed)
        if dup is not None:
            return {
                "status": "DUPLICATE_OPEN",
                "path": rel_path,
                "existing": dup,
                "message": f"Benzer açık soru zaten kayıtlı: {dup['raw_line']}",
            }
        write_res = note_edit(
            vault_root,
            rel_path,
            expected_hash=existing["sha256"],
            append=line,
        )
    else:
        title = f"{proj_clean} Açık Sorular" if proj_clean else "Açık Sorular"
        fm = {
            "title": title,
            "type": "open_questions",
            "scope": "project" if proj_clean else "global",
            "project": proj_clean,
        }
        write_res = note_create(
            vault_root,
            rel_path,
            f"# {title}\n\n{line}\n",
            frontmatter=fm,
            allow_similar=True,
            log_daily=False,
        )

    try:
        daily_rel = log_daily_activity(
            vault_root,
            rel_path=rel_path,
            summary=f"soru: {clean_q}",
            project=proj_clean,
            action="soru",
            trace_id=clean_trace_id,
            now=stamp,
        )
    except Exception:
        daily_rel = "skipped"

    return {
        "status": "ASKED",
        "path": rel_path,
        "sha256": write_res["sha256"],
        "line": line,
        "project": proj_clean,
        "client": clean_client,
        "trace_id": clean_trace_id,
        "daily_note": daily_rel,
    }


def list_questions(
    vault: str | Path,
    *,
    project: str = "",
    status: str = "all",
    all_projects: bool = False,
) -> dict[str, Any]:
    """List open/answered questions within G2 project scope."""
    clean_status = (status or "all").strip().lower()
    if clean_status not in {"all", "open", "answered"}:
        raise ValueError(f"Geçersiz soru durumu filtresi: {status}")

    vault_root = validate_vault_root(vault)
    sync_vault(vault_root)
    proj_clean = _clean_single_line(project)
    project_norm = normalize_turkish(proj_clean)

    db_path = index_db_path(vault_root)
    with closing(_connect(db_path)) as conn:
        _ensure_schema(conn, vault_root)
        rows = conn.execute(
            """
            SELECT rel_path, title, note_type, project, validity, visibility, frontmatter_json, body
            FROM notes
            WHERE lower(note_type) = 'open_questions'
            ORDER BY rel_path ASC
            """
        ).fetchall()

    all_items: list[dict[str, Any]] = []
    for row in rows:
        if not _row_in_scope(row, project_norm=project_norm, all_projects=all_projects):
            continue
        rel_path = row["rel_path"]
        row_proj = str(row["project"] or "").strip()
        if not row_proj and rel_path.startswith("Projeler/") and len(rel_path.split("/")) >= 3:
            row_proj = rel_path.split("/")[1]
        for parsed in parse_questions_markdown(row["body"] or ""):
            item = dict(parsed)
            item["rel_path"] = rel_path
            item["project"] = row_proj
            if has_secret(f"{item['raw_line']} {item['answer']}"):
                item.update({k: "[redacted]" for k in ("raw_line", "question", "context_link", "answer") if item[k]})
            if row_is_untrusted(row):
                item["question"] += f" {UNTRUSTED_LABEL}"
            all_items.append(item)

    all_items.sort(key=lambda it: (it["rel_path"], it["line_index"]))
    open_count = sum(1 for it in all_items if it["status"] == "open")
    answered_count = sum(1 for it in all_items if it["status"] == "answered")
    if clean_status == "all":
        filtered = all_items
    else:
        filtered = [it for it in all_items if it["status"] == clean_status]

    return {
        "status": "OK",
        "project": proj_clean,
        "filter": clean_status,
        "count": len(filtered),
        "open_count": open_count,
        "answered_count": answered_count,
        "items": filtered,
    }
