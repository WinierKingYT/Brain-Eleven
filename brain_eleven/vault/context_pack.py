"""G20 Deterministic, budget-bounded, deduplicated context pack builder."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
from typing import Any

from brain_eleven.runtime.capture_safety import has_secret
from brain_eleven.runtime.token_estimate import ConservativeTokenEstimator

from .frontmatter import escape_headings, extract_links, first_meaningful_sentence, note_description, soz_suffix
from .index import (
    _connect,
    _cycle_title,
    _visible_cycles,
    _SQL_CHUNK,
    _same_note_version,
    _ensure_schema,
    _norm_rel_fold,
    _resolve_link,
    _replaced_paths,
    _index_target_lookup,
    _row_in_scope,
    _row_soz,
    _safe_meta,
    _scrub_secret_lines,
    build_match_excerpt,
    index_db_path,
    origin_suffix,
    row_is_untrusted,
    search_notes,
    sync_vault,
)
from .paths import validate_vault_root
from .questions import parse_questions_markdown
from .search_text import normalize_turkish, tokenize
from .standard_usage import standard_slug_from_rel
from .standards import _EXCLUSION_RE, active_standard_body, essence_from_body

DEFAULT_PACK_BUDGET = 2000
MAX_PACK_BUDGET = 8000
MIN_PACK_BUDGET = 200

_SECTION_SHARES: tuple[tuple[str, float], ...] = (
    ("rules", 0.20),
    ("standards", 0.30),
    ("linked", 0.20),
    ("knowledge", 0.30),
    ("open_questions", 0.0),
)
_SECTION_LABELS: dict[str, str] = {
    "rules": "Kurallar ve Sabit Notlar",
    "standards": "Standart Kartları",
    "linked": "Bağlı Notlar ve Model Karneleri",
    "knowledge": "Kararlar, Derlemeler ve Öğrenimler",
    "open_questions": "Açık Sorular",
}
PACK_SECTIONS: tuple[str, ...] = tuple(name for name, _ in _SECTION_SHARES)
# B7: optional "Dizin" (title — description — path) at the top of the pack, taken out of the budget.
INDEX_MAX_TOKENS = 300
INDEX_LABEL = "Dizin"
_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
_SENTENCE_END_RE = re.compile(r"[.!?…](?:\s|$)")
_NO_MEASUREMENT_RE = re.compile(r"(?:kanıt:\s*)?\bölçüm yok\b", re.IGNORECASE)


def _has_real_content(body: str) -> bool:
    stripped = _HTML_COMMENT_RE.sub("", body or "")
    for line in stripped.splitlines():
        s = line.strip()
        if s and not s.startswith("# "):
            return True
    return False


def _trim_text_to_tokens(text: str, max_tokens: int, est: ConservativeTokenEstimator) -> str:
    clean = (text or "").strip()
    if not clean or max_tokens <= 0:
        return ""
    if est.estimate(clean).count <= max_tokens:
        return clean

    # Binary search largest character prefix within token limit, then snap back to paragraph/sentence boundary.
    lo, hi = 1, len(clean)
    best = 0
    while lo <= hi:
        mid = (lo + hi) // 2
        if est.estimate(clean[:mid]).count <= max_tokens:
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1
    if best <= 0:
        return ""

    prefix = clean[:best]
    para_idx = prefix.rfind("\n\n")
    if para_idx >= int(best * 0.4):
        return prefix[:para_idx].rstrip()
    line_idx = prefix.rfind("\n")
    if line_idx >= int(best * 0.5):
        return prefix[:line_idx].rstrip()

    last_sent = -1
    for m in _SENTENCE_END_RE.finditer(prefix):
        last_sent = m.start() + 1
    if last_sent >= int(best * 0.4):
        return prefix[:last_sent].rstrip()

    sp_idx = prefix.rfind(" ")
    if sp_idx >= int(best * 0.5):
        return prefix[:sp_idx].rstrip() + "…"
    return prefix.rstrip()


def _learning_units(excerpt: str) -> Iterator[tuple[str, bool]]:
    """Keep a stand-alone limit with the preceding line, including Markdown quotes."""
    pending = ""
    limited = False
    for line in excerpt.splitlines():
        limit = _EXCLUSION_RE.search(line) or _NO_MEASUREMENT_RE.search(line)
        if pending and limit and not line[:limit.start()].strip("-* "):
            yield pending + "\n" + line, True
            pending = ""
            continue
        if pending:
            yield pending, limited
        pending = line
        limited = bool(limit)
    if pending:
        yield pending, limited


def _trim_learning_excerpt(
    excerpt: str, trimmed: str, query_tokens: list[str], max_tokens: int, est: ConservativeTokenEstimator
) -> str:
    """Prefer a complete matching line. Keep an explicit limit with the preceding claim."""
    cut = len(trimmed.removesuffix("…").rstrip())
    start = 0
    best = ""
    score = 0
    has_match = False
    terms = set(query_tokens)
    for unit, limited in _learning_units(excerpt):
        end = start + len(unit)
        if limited and start < cut < end:
            return excerpt[:start].rstrip() if has_match else unit
        start = end + 1
        if unit.startswith("#"):
            continue
        matches = len(terms.intersection(tokenize(unit)))
        if matches and end <= cut:
            has_match = True
        if not unit.startswith(">") and matches > score:
            best, score = unit, matches
    if not has_match and best and est.estimate(best).count <= max_tokens:
        return best
    return trimmed


def _parse_fm(row: sqlite3.Row) -> dict[str, Any]:
    try:
        fm = json.loads(row["frontmatter_json"] or "{}")
        return fm if isinstance(fm, dict) else {}
    except json.JSONDecodeError:
        return {}


def _compiled_covered_paths(
    row: sqlite3.Row,
    src_rel: str,
    lookup: Any,
) -> set[str]:
    fm = _parse_fm(row)
    covered: set[str] = set()
    sources = fm.get("sources")
    if isinstance(sources, list):
        for raw_src in sources:
            for t_raw, kind in extract_links(None, str(raw_src)):
                target_rel, status = _resolve_link(src_rel, t_raw, kind, lookup)
                if status == "resolved" and target_rel:
                    covered.add(target_rel)
    return covered


def _format_open_questions_excerpt(body: str, q_tokens: list[str]) -> str:
    """Format open/answered checklist items deterministically, prioritizing task-relevant ones."""
    items = parse_questions_markdown(body)
    if not items:
        return ""
    q_set = set(q_tokens)
    scored: list[tuple[int, int, dict[str, Any]]] = []
    for idx, it in enumerate(items):
        raw_text = f"{it.get('raw_line', '')} {it.get('answer', '')}"
        if has_secret(raw_text):
            continue
        it_toks = set(
            tokenize(f"{it.get('question', '')} {it.get('context_link', '')} {it.get('answer', '')}")
        )
        overlap = len(q_set & it_toks) if q_set else 0
        scored.append((overlap, -idx, it))
    if not scored:
        return ""
    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
    open_lines: list[str] = []
    answered_lines: list[str] = []
    for _, _, it in scored:
        line = it["raw_line"]
        if it["status"] == "open":
            open_lines.append(line)
        else:
            ans = str(it.get("answer") or "").strip()
            if ans and "→" not in line and "->" not in line:
                line = f"{line} → {ans}"
            answered_lines.append(line)
    blocks: list[str] = []
    if open_lines:
        blocks.append("Açık (henüz karar verilmedi):\n" + "\n".join(open_lines))
    if answered_lines:
        blocks.append("Yanıtlanan kararlar:\n" + "\n".join(answered_lines))
    return "\n\n".join(blocks)


def build_context_pack(
    vault: str | Path,
    task: str,
    *,
    project: str | None = None,
    budget: int = DEFAULT_PACK_BUDGET,
    note_types: list[str] | None = None,
    tags: list[str] | None = None,
    all_projects: bool = False,
    index: bool = False,
    skip_sections: list[str] | None = None,
) -> dict[str, Any]:
    """Build a deterministic, deduplicated, token-budgeted context pack for *task*.

    B7: ``index=True`` prepends a "Dizin" section (one line per chosen note, at most ``INDEX_MAX_TOKENS``,
    reserved from the budget). ``skip_sections`` leaves named sections out (e.g. ``["standards"]`` when the
    caller already hands the worker the standard card). Defaults keep the pre-B7 output byte for byte.
    """
    skip = {str(s).strip() for s in (skip_sections or []) if str(s).strip()}
    unknown = skip - set(PACK_SECTIONS)
    if unknown:
        raise ValueError(f"unknown section(s) {sorted(unknown)}; choose from {list(PACK_SECTIONS)}")
    if isinstance(budget, bool) or not isinstance(budget, int) or budget < MIN_PACK_BUDGET or budget > MAX_PACK_BUDGET:
        raise ValueError(f"budget must be an integer between {MIN_PACK_BUDGET} and {MAX_PACK_BUDGET}")

    vault_root = validate_vault_root(vault)
    sync_vault(vault_root)
    est = ConservativeTokenEstimator()

    task_text = (task or "").strip()
    q_tokens = list(dict.fromkeys(tokenize(task_text)))
    proj_clean = project.strip() if isinstance(project, str) and project.strip() else None
    project_norm = normalize_turkish(proj_clean) if proj_clean else ""
    wanted_types = {str(t).strip().lower() for t in (note_types or []) if str(t).strip()}
    wanted_tags: set[str] = set()
    tag_dict_data: dict[str, Any] | None = None
    if tags:
        from .tags import canonicalize_tags, load_tag_dictionary

        tag_dict_data = load_tag_dictionary(vault_root)
        wanted_tags = set(canonicalize_tags(vault_root, tags, dict_data=tag_dict_data))

    db_path = index_db_path(vault_root)
    with closing(_connect(db_path)) as conn:
        _ensure_schema(conn, vault_root)
        cycles: list[list[str]] = []
        replaced = _replaced_paths(conn, cycles=cycles)
        all_rows = conn.execute(
            """
            SELECT rel_path, sha256, title, note_type, project, validity, visibility,
                   topic, tags_json, frontmatter_json, updated_at, body
            FROM notes
            ORDER BY rel_path ASC
            """
        ).fetchall()
        links_rows = conn.execute(
            "SELECT src_rel, target_rel FROM links WHERE status = 'resolved' AND target_rel IS NOT NULL ORDER BY src_rel, target_rel"
        ).fetchall()

    rows_by_rel: dict[str, sqlite3.Row] = {r["rel_path"]: r for r in all_rows}
    lookup = _index_target_lookup(all_rows, vault_root)
    outgoing_map: dict[str, list[str]] = {}
    for lrow in links_rows:
        outgoing_map.setdefault(lrow["src_rel"], []).append(lrow["target_rel"])

    def _row_eligible(row: sqlite3.Row) -> bool:
        if row["rel_path"] in replaced:
            return False
        if not _row_in_scope(row, project_norm=project_norm, all_projects=all_projects):
            return False
        if wanted_types and str(row["note_type"] or "").strip().lower() not in wanted_types:
            return False
        if wanted_tags:
            assert tag_dict_data is not None
            from .tags import canonicalize_tags

            try:
                raw_tags = json.loads(row["tags_json"] or "[]")
            except json.JSONDecodeError:
                raw_tags = []
            note_tags = set(canonicalize_tags(vault_root, raw_tags, dict_data=tag_dict_data))
            if not wanted_tags.issubset(note_tags):
                return False
        return True

    # 1. Section 'rules': Companion/Kurallar.md, Projeler/<p>/Kurallar.md, pin: true notes
    rules_cands: list[tuple[float, sqlite3.Row]] = []
    rule_priority_paths = ["Companion/Kurallar.md"]
    if proj_clean:
        rule_priority_paths.append(f"Projeler/{proj_clean}/Kurallar.md")
    rule_priority_folds = {_norm_rel_fold(p) for p in rule_priority_paths}
    for prio_rel in rule_priority_paths:
        r = rows_by_rel.get(prio_rel)
        if r is not None and _row_eligible(r) and _has_real_content(r["body"]):
            rules_cands.append((10.0, r))
    for r in all_rows:
        if _norm_rel_fold(r["rel_path"]) in rule_priority_folds:
            continue
        fm = _parse_fm(r)
        if fm.get("pin") is True and _row_eligible(r) and not row_is_untrusted(r):
            rules_cands.append((9.0, r))

    # 2. Section 'standards': matching Bilgi/Standartlar/*/Kart.md (type == 'standard')
    std_cands: list[tuple[float, sqlite3.Row]] = []
    std_hits = (
        search_notes(
            vault_root,
            task_text,
            project=proj_clean,
            limit=12,
            all_projects=all_projects,
            note_types=["standard"],
            tags=tags,
            auto_sync=False,
            _pack_replaced=replaced,
        )
        if task_text
        else []
    )
    seen_std: set[str] = set()
    for hit in std_hits:
        r = rows_by_rel.get(hit["rel_path"])
        if r is not None and _row_eligible(r):
            seen_std.add(r["rel_path"])
            std_cands.append((float(hit["score"]), r))
    if proj_clean:
        for r in all_rows:
            if r["rel_path"] in seen_std:
                continue
            if str(r["note_type"] or "").lower() == "standard" and _row_eligible(r):
                if normalize_turkish((r["project"] or "").strip()) == project_norm:
                    std_cands.append((0.5, r))

    # 4 (gather candidates first so top knowledge hits can contribute one-hop links to section 3):
    # Section 'knowledge': matching decisions, compilations, lessons, etc., newest first on equal score
    vec_meta: dict[str, Any] = {}
    search_hits = (
        search_notes(
            vault_root,
            task_text,
            project=proj_clean,
            limit=24,
            all_projects=all_projects,
            note_types=note_types,
            tags=tags,
            auto_sync=False,
            meta_out=vec_meta,
            _pack_replaced=replaced,
        )
        if task_text
        else []
    )
    vector_parts = {hit["rel_path"]: hit["vector_part"] for hit in search_hits if hit.get("vector_part")}
    kn_ranked: list[tuple[float, str, sqlite3.Row]] = []
    seen_kn: set[str] = set()
    for hit in search_hits:
        r = rows_by_rel.get(hit["rel_path"])
        if r is None or not _row_eligible(r):
            continue
        nt = str(r["note_type"] or "").strip().lower()
        if nt in {"standard", "model_card", "open_questions", "project_map"}:
            continue
        sc = float(hit["score"])
        if nt == "compilation":
            sc = round(sc * 1.25, 3)
        else:
            sc = round(sc, 3)
        seen_kn.add(r["rel_path"])
        kn_ranked.append((sc, str(r["updated_at"] or ""), r))
    if not task_text:
        for r in all_rows:
            nt = str(r["note_type"] or "").strip().lower()
            if nt in {"standard", "model_card", "open_questions", "project_map", "session_card", "threads"}:
                continue
            if _row_eligible(r) and _has_real_content(r["body"]):
                kn_ranked.append((0.5, str(r["updated_at"] or ""), r))
    # Sort by (-score, -updated_at, +rel_path) deterministically
    kn_ranked.sort(key=lambda item: item[2]["rel_path"])
    kn_ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)

    # 3. Section 'linked': model_cards in scope + one-hop links from rules, standards, top 3 knowledge hits
    linked_cands: list[tuple[float, sqlite3.Row]] = []
    seen_linked: set[str] = set()
    for r in all_rows:
        if str(r["note_type"] or "").strip().lower() == "model_card" and _row_eligible(r):
            seen_linked.add(r["rel_path"])
            linked_cands.append((5.0, r))
    seed_paths = (
        [r["rel_path"] for _, r in rules_cands]
        + [r["rel_path"] for _, r in std_cands]
        + [r["rel_path"] for _, _, r in kn_ranked[:3]]
    )
    for src in seed_paths:
        for target in outgoing_map.get(src, []):
            if target in seen_linked or not target.lower().endswith(".md"):
                continue
            tr = rows_by_rel.get(target)
            if tr is not None and _row_eligible(tr):
                seen_linked.add(target)
                linked_cands.append((2.0, tr))

    # 5. Section 'open_questions': open_questions notes matching scope
    oq_cands: list[tuple[float, sqlite3.Row]] = []
    oq_hits = (
        search_notes(
            vault_root,
            task_text,
            project=proj_clean,
            limit=8,
            all_projects=all_projects,
            note_types=["open_questions"],
            tags=tags,
            auto_sync=False,
            _pack_replaced=replaced,
        )
        if task_text
        else []
    )
    seen_oq: set[str] = set()
    for hit in oq_hits:
        r = rows_by_rel.get(hit["rel_path"])
        if r is not None and _row_eligible(r) and _has_real_content(r["body"]):
            seen_oq.add(r["rel_path"])
            oq_cands.append((float(hit["score"]), r))
    for r in all_rows:
        if r["rel_path"] in seen_oq:
            continue
        if str(r["note_type"] or "").strip().lower() == "open_questions" and _row_eligible(r) and _has_real_content(r["body"]):
            seen_oq.add(r["rel_path"])
            oq_cands.append((0.5, r))

    # Assemble within soft budget shares and deterministic deduplication
    seen_paths: set[str] = set()
    seen_hashes: set[str] = set()
    suppressed_by_compilation: set[str] = set()
    omitted: list[dict[str, Any]] = []
    omitted_paths: set[str] = set()

    # Reserve slight headroom (~24 tokens) for pack header / section titles in Markdown rendering
    overhead_reserve = 28
    usable_budget = max(100, budget - overhead_reserve)
    index_reserve = min(INDEX_MAX_TOKENS, usable_budget // 5) if index else 0
    usable_budget -= index_reserve
    used_tokens = 0
    unused_rollover = 0

    candidates_by_section: dict[str, list[tuple[float, sqlite3.Row]]] = {
        "rules": rules_cands,
        "standards": std_cands,
        "linked": linked_cands,
        "knowledge": [(sc, r) for sc, _, r in kn_ranked],
        "open_questions": oq_cands,
    }

    if task_text:
        # Search can wait for a model while another connection edits even a pinned or linked note.
        paths = {row["rel_path"] for candidates in candidates_by_section.values() for _, row in candidates}
        companions = {
            path: path.removesuffix("Kart.md") + "Denemeler.md"
            for path in paths if rows_by_rel[path]["note_type"] == "standard"
        }
        wanted = paths | set(companions.values())
        current = {}
        with closing(_connect(db_path)) as conn:
            conn.execute("BEGIN")
            cycles.clear()
            replaced = _replaced_paths(conn, cycles=cycles)
            wanted.update(path for cycle in cycles if paths.intersection(cycle) for path in cycle)
            wanted = sorted(wanted)
            for start in range(0, len(wanted), _SQL_CHUNK):
                batch = wanted[start : start + _SQL_CHUNK]
                placeholders = ",".join("?" for _ in batch)
                for row in conn.execute(
                    "SELECT rel_path, sha256, visibility, project, validity, frontmatter_json "
                    f"FROM notes WHERE rel_path IN ({placeholders})", batch
                ):
                    current[row["rel_path"]] = row
        changed = {
            path for path in wanted
            if (path in rows_by_rel) != (path in current)
            or (path in current and not _same_note_version(rows_by_rel[path], current[path]))
        }
        changed.update(path for path, log in companions.items() if log in changed)
        changed.update(replaced)
        if changed.intersection(seed_paths):
            targets = {target for src in seed_paths if src not in changed for target in outgoing_map.get(src, [])}
            linked_cands[:] = [(score, row) for score, row in linked_cands
                               if row["note_type"] == "model_card" or row["rel_path"] in targets]
        for candidates in candidates_by_section.values():
            candidates[:] = [(score, row) for score, row in candidates if row["rel_path"] not in changed]

    eligible_peers = set()
    for cycle in cycles:
        for path in cycle:
            peer = rows_by_rel.get(path)
            if peer is None or (task_text and path in changed):
                continue
            if _row_eligible(peer) and not row_is_untrusted(peer) and not has_secret(peer["title"]):
                eligible_peers.add(path)
    conflicts = _visible_cycles(cycles, eligible_peers)
    sections_out: list[dict[str, Any]] = []
    for sec_name, share in _SECTION_SHARES:
        base_alloc = int(usable_budget * share) if share > 0 else (usable_budget - used_tokens)
        sec_cap = min(usable_budget - used_tokens, base_alloc + unused_rollover)
        sec_used = 0
        sec_items: list[dict[str, Any]] = []

        for score, row in ([] if sec_name in skip else candidates_by_section[sec_name]):
            rel_path = row["rel_path"]
            sha = row["sha256"]
            title = _cycle_title(row, conflicts)

            if sec_name == "knowledge" and rel_path in suppressed_by_compilation:
                continue
            if rel_path in seen_paths or sha in seen_hashes:
                continue
            if has_secret(rel_path) or has_secret(title):
                continue

            if sec_name == "knowledge":
                fm = _parse_fm(row)
                comp_into = str(fm.get("compiled_into") or "").strip()
                if comp_into:
                    for t_raw, kind in extract_links(None, comp_into):
                        t_rel, st = _resolve_link(rel_path, t_raw, kind, lookup)
                        if st == "resolved" and t_rel and t_rel in seen_paths:
                            suppressed_by_compilation.add(rel_path)
                    if rel_path in suppressed_by_compilation:
                        continue

            std_slug = standard_slug_from_rel(rel_path) if sec_name == "standards" else None
            body = row["body"]
            if row["note_type"] == "standard_log":
                body = active_standard_body(body, body, log=True)
            elif row["note_type"] == "standard":
                log = rows_by_rel.get(rel_path.removesuffix("Kart.md") + "Denemeler.md")
                trials = log["body"] if log is not None and not row_is_untrusted(log) and _row_in_scope(
                    log, project_norm=project_norm, all_projects=all_projects
                ) else ""
                body = active_standard_body(body, trials)
            if sec_name == "open_questions":
                raw_excerpt = _format_open_questions_excerpt(body, q_tokens)
                if not raw_excerpt:
                    raw_excerpt = build_match_excerpt(body, q_tokens, max_chars=2400)
            elif std_slug:
                # B3: a standard card contributes its essence (kontrol listesi, öğrenilen farklar, teknikler), not a head clip.
                raw_excerpt = essence_from_body(body, std_slug, max_chars=2400) or build_match_excerpt(
                    body, q_tokens, max_chars=2400
                )
            else:
                raw_excerpt = build_match_excerpt(body, q_tokens, max_chars=2400, part=vector_parts.get(rel_path, ""))
            if not raw_excerpt:
                safe_lines = _scrub_secret_lines(body)
                raw_excerpt = "\n".join(safe_lines[:8])
            if not raw_excerpt:
                continue
            if row_is_untrusted(row):
                raw_excerpt = escape_headings(raw_excerpt)

            link_target = re.sub(r"\.md$", "", rel_path, flags=re.IGNORECASE)
            soz = "" if row_is_untrusted(row) else _row_soz(row["frontmatter_json"])
            origin = origin_suffix(row["project"] or "", proj_clean)
            header_prefix = f"### [[{link_target}]] ({title}){soz_suffix(soz)}{origin}\n*Kaynak: [[{link_target}]]*\n\n"
            header_tok = est.estimate(header_prefix).count
            rem_sec = sec_cap - sec_used
            rem_total = usable_budget - used_tokens
            allowed = min(rem_sec, rem_total)

            trimmed = ""
            item_tokens = 0
            if allowed > header_tok + 6:
                trimmed = _trim_text_to_tokens(raw_excerpt, allowed - header_tok, est)
                if trimmed and trimmed != raw_excerpt and row["note_type"] == "learning":
                    trimmed = _trim_learning_excerpt(raw_excerpt, trimmed, q_tokens, allowed - header_tok, est)
                if trimmed and trimmed != raw_excerpt and row["note_type"] in {"standard", "standard_log"}:
                    # Never send a partial instruction when the exclusion is on the same line.
                    prefix = trimmed.removesuffix("…").rstrip()
                    if not raw_excerpt[len(prefix):].startswith("\n"):
                        trimmed = prefix.rpartition("\n")[0].rstrip()
                if trimmed:
                    item_tokens = est.estimate(header_prefix + trimmed).count
            if not trimmed or item_tokens > allowed:
                if rel_path not in omitted_paths:
                    omitted_paths.add(rel_path)
                    omitted.append({"rel_path": rel_path, "title": title, "score": round(score, 3), "section": sec_name})
                continue

            seen_paths.add(rel_path)
            seen_hashes.add(sha)
            if str(row["note_type"] or "").strip().lower() == "compilation":
                suppressed_by_compilation |= _compiled_covered_paths(row, rel_path, lookup)

            sec_used += item_tokens
            used_tokens += item_tokens
            item: dict[str, Any] = {
                "rel_path": rel_path,
                "title": title,
                "sha256": sha,
                "score": round(score, 3),
                "tokens": item_tokens,
                "text": trimmed,
            }
            if soz:
                item["soz"] = soz
            if origin:
                item["origin"] = origin
            if index:
                desc = note_description(_parse_fm(row)) or first_meaningful_sentence(
                    "\n".join(_scrub_secret_lines(body))
                )
                item["description"] = _safe_meta(desc)
            sec_items.append(item)

        unused_rollover = max(0, sec_cap - sec_used)
        sec_out: dict[str, Any] = {"name": sec_name, "items": sec_items}
        if sec_name in skip:
            sec_out["skipped"] = True
        sections_out.append(sec_out)

    # A note that exceeded one section's share may have fit in a later section.
    omitted = [item for item in omitted if item["rel_path"] not in seen_paths]
    md_lines: list[str] = [f"# Bağlam Paketi ({proj_clean or 'Genel'})"]
    index_lines: list[str] = []
    if index:
        index_used = est.estimate(f"## {INDEX_LABEL}\n\n").count
        for sec in sections_out:
            for item in sec["items"]:
                link_target = re.sub(r"\.md$", "", item["rel_path"], flags=re.IGNORECASE)
                desc = item.get("description") or ""
                line = f"- {item['title']} — {desc} — [[{link_target}]]" if desc else f"- {item['title']} — [[{link_target}]]"
                line_tok = est.estimate(line + "\n").count
                if index_used + line_tok > index_reserve:
                    break
                index_used += line_tok
                index_lines.append(line)
        if index_lines:
            used_tokens += index_used
            md_lines.extend(["", f"## {INDEX_LABEL}", ""])
            md_lines.extend(index_lines)
    for sec in sections_out:
        if not sec["items"]:
            continue
        md_lines.extend(["", f"## {_SECTION_LABELS[sec['name']]}", ""])
        for item in sec["items"]:
            link_target = re.sub(r"\.md$", "", item["rel_path"], flags=re.IGNORECASE)
            md_lines.append(f"### [[{link_target}]] ({item['title']}){soz_suffix(item.get('soz', ''))}{item.get('origin', '')}")
            md_lines.append(f"*Kaynak: [[{link_target}]]*")
            md_lines.append("")
            md_lines.append(item["text"])
            md_lines.append("")
    if omitted:
        md_lines.extend(["## Bütçe Dışında Kalanlar", ""])
        for om in omitted[:15]:
            link_target = re.sub(r"\.md$", "", om["rel_path"], flags=re.IGNORECASE)
            md_lines.append(f"- [[{link_target}]] ({om['title']}, skor {om['score']})")

    markdown = "\n".join(md_lines).rstrip() + "\n"
    out: dict[str, Any] = {
        "status": "OK",
        "task": task_text,
        "project": proj_clean,
        "budget": budget,
        "used": used_tokens,
        "sections": sections_out,
        "omitted": omitted,
        "markdown": markdown,
        "vector": vec_meta.get("vector", "off"),
    }
    if index:
        out["index"] = index_lines
    if skip:
        out["skipped_sections"] = sorted(skip)
    if "vector_reason" in vec_meta:
        out["vector_reason"] = vec_meta["vector_reason"]
    if "vector_model" in vec_meta:
        out["vector_model"] = vec_meta["vector_model"]
    return out
