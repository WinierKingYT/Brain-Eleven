"""B8 weekly tidy-up ("brain dream"): prepare a bounded review packet, then apply an agent's decisions.

``dream_prepare`` never calls a model: it gathers the last N days of session notes, mined notes, open
questions and recent decisions into a ~6,000-token packet and flags likely conflicts, duplicates,
orphans and broken links with simple rules. An agent (skill ``beyin-toparla``) reads the packet and
writes a JSON plan; ``dream_apply`` validates it and applies it only through the safe writers.
Nothing is deleted or moved: ``eskit`` / ``birlestir`` mark the old note ``validity: rejected`` and the
new note gets ``yerine: [[old]]`` (Görev 9 direction: the newer note names the one it replaces).
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta
import json
from pathlib import Path
import re
from typing import Any

from brain_eleven.runtime.capture_safety import has_secret, scrub_text
from brain_eleven.runtime.token_estimate import ConservativeTokenEstimator

from .frontmatter import SOZ_DECISION, FrontmatterEditError, note_soz, relation_links, soz_section_line, validate_soz
from .index import (
    _build_target_lookup,
    _connect,
    _ensure_schema,
    _is_similarity_eligible,
    _norm_rel_fold,
    _replace_cycles,
    _resolve_link,
    _row_in_scope,
    _safe_meta,
    find_similar_notes,
    index_db_path,
    row_is_untrusted,
    sync_vault,
)
from .paths import resolve_vault_note, state_dir_for_vault, validate_vault_root
from .questions import questions_rel_path
from .records import _local_now, log_daily_activity
from .search_text import meaningful_tokens, normalize_turkish
from .writer import NoteConflictError, note_create, note_edit, note_read

DEFAULT_DREAM_DAYS = 7
DEFAULT_DREAM_TOKEN_CAP = 6000
# Max notes one run may retire (eskit + birlestir); the rest wait for the next run (tahmin).
MAX_RETIRE_PER_RUN = 10
DREAM_REMIND_DAYS = 7
VALID_ACTIONS = ("ekle", "guncelle", "birlestir", "eskit", "dokunma")
_DECISION_TYPES = frozenset({"decision", "karar", "learning", "lesson", "mistake"})
_SESSION_HEADING = re.compile(r"^##\s+(\d{4}-\d{2}-\d{2})\b.*$", re.MULTILINE)
_MAX_SIMILAR_PROBES = 40
_ITEM_BODY_CHARS = 1200


def _clean_line(text: Any) -> str:
    return " ".join(str(text or "").split()).strip()


def _fold_ws(text: str) -> str:
    return normalize_turkish(" ".join(str(text or "").split()))


def _state_path(vault_root: Path) -> Path:
    return state_dir_for_vault(vault_root) / "dream-state.json"


def _read_state(vault_root: Path) -> dict[str, Any]:
    path = _state_path(vault_root)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_state(vault_root: Path, data: dict[str, Any]) -> None:
    path = _state_path(vault_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _parse_dt(raw: Any) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = datetime.strptime(text[:10], "%Y-%m-%d")
        except ValueError:
            return None
    return dt.replace(tzinfo=None) if dt.tzinfo else dt


def _fm(row: Any) -> dict[str, Any]:
    try:
        data = json.loads(row["frontmatter_json"] or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _tags(row: Any) -> list[str]:
    try:
        data = json.loads(row["tags_json"] or "[]")
    except (TypeError, ValueError):
        return []
    return [normalize_turkish(str(t)) for t in data if str(t).strip()] if isinstance(data, list) else []


def _recent_session_sections(body: str, since: datetime) -> list[str]:
    """``## YYYY-MM-DD`` sections of a Last-Session note that are on or after *since*."""
    matches = list(_SESSION_HEADING.finditer(body or ""))
    out: list[str] = []
    for i, m in enumerate(matches):
        day = _parse_dt(m.group(1))
        if day is None or day < since:
            continue
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        out.append(body[m.start() : end].strip())
    return out


def _is_decision_row(row: Any, fm: dict[str, Any]) -> bool:
    note_type = str(row["note_type"] or "").strip().lower()
    return note_type in _DECISION_TYPES or bool(fm.get("mined_from"))


def _decision_sentence(body: str) -> str:
    for raw in (body or "").splitlines():
        line = raw.strip().lstrip("-*> ").strip()
        if not line or line.startswith("#"):
            continue
        return line[:200]
    return ""


def dream_prepare(
    vault: str | Path,
    *,
    project: str = "",
    days: int = DEFAULT_DREAM_DAYS,
    token_cap: int = DEFAULT_DREAM_TOKEN_CAP,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build the review packet (no model call) and flag candidates with simple rules."""
    if days < 1:
        raise ValueError("days >= 1 olmalıdır")
    if token_cap < 200:
        raise ValueError("token_cap >= 200 olmalıdır")
    vault_root = validate_vault_root(vault)
    sync_vault(vault_root)
    proj = _clean_line(project)
    project_norm = normalize_turkish(proj)
    stamp = (now or _local_now()).replace(tzinfo=None)
    since = stamp - timedelta(days=days)

    with closing(_connect(index_db_path(vault_root))) as conn:
        _ensure_schema(conn, vault_root)
        rows = conn.execute(
            """
            SELECT rel_path, sha256, title, note_type, project, validity, visibility,
                   tags_json, frontmatter_json, updated_at, body
            FROM notes ORDER BY rel_path ASC
            """
        ).fetchall()
        link_rows = conn.execute("SELECT src_rel, target_raw, target_rel, status FROM links").fetchall()

    scoped = [
        r for r in rows if _row_in_scope(r, project_norm=project_norm, all_projects=not proj) and not row_is_untrusted(r)
        and not has_secret(r["rel_path"])
    ]
    session_rel = f"Projeler/{proj}/Last-Session.md" if proj else "Companion/Last-Session.md"
    questions_rel = questions_rel_path(proj)

    sessions: list[str] = []
    questions = ""
    decisions: list[Any] = []
    for row in scoped:
        rel_fold = _norm_rel_fold(row["rel_path"])
        if rel_fold == _norm_rel_fold(session_rel):
            sessions = _recent_session_sections(scrub_text(row["body"]), since)
        elif rel_fold == _norm_rel_fold(questions_rel):
            questions = scrub_text(row["body"])
        elif _is_similarity_eligible(row["rel_path"], row["note_type"]):
            fm = _fm(row)
            if not _is_decision_row(row, fm):
                continue
            updated = _parse_dt(row["updated_at"]) or _parse_dt(fm.get("date"))
            if updated is not None and updated >= since:
                decisions.append(row)
    decisions.sort(key=lambda r: (str(r["updated_at"] or ""), r["rel_path"]), reverse=True)
    # The project's own notes first, so global notes never crowd them out of the token budget.
    decisions.sort(key=lambda r: bool(proj) and normalize_turkish(str(r["project"] or "")) != project_norm)

    # Notes with the same tag as a recent decision come along, so old and new can be compared.
    recent_tags = {t for r in decisions for t in _tags(r)}
    recent_paths = {r["rel_path"] for r in decisions}
    related = [
        r
        for r in scoped
        if r["rel_path"] not in recent_paths
        and _is_similarity_eligible(r["rel_path"], r["note_type"])
        and _is_decision_row(r, _fm(r))
        and recent_tags & set(_tags(r))
    ]
    related.sort(key=lambda r: (str(r["updated_at"] or ""), r["rel_path"]), reverse=True)
    related.sort(key=lambda r: bool(proj) and normalize_turkish(str(r["project"] or "")) != project_norm)

    est = ConservativeTokenEstimator()
    used = 0
    capped = False
    packet: dict[str, Any] = {"sessions": [], "questions": "", "notes": []}
    omitted: list[str] = []

    def _fits(text: str) -> bool:
        nonlocal used, capped
        tok = est.estimate(text).count + 16
        if capped or used + tok > token_cap:
            capped = True
            return False
        used += tok
        return True

    for section in sessions:
        if _fits(section):
            packet["sessions"].append(section)
    if questions and _fits(questions[:2000]):
        packet["questions"] = questions[:2000]
    for row in [*decisions, *related]:
        body = scrub_text(row["body"])[:_ITEM_BODY_CHARS]
        item = {
            "rel_path": row["rel_path"],
            "title": _safe_meta(row["title"]),
            "sha256": row["sha256"],
            "updated_at": str(row["updated_at"] or ""),
            "tags": [t for t in _tags(row) if not has_secret(t)],
            "recent": row["rel_path"] in recent_paths,
            "own_project": bool(proj) and normalize_turkish(str(row["project"] or "")) == project_norm,
            "body": body,
        }
        soz = note_soz(_fm(row))
        if soz:
            item["soz"] = soz
        if _fits(f"{item['title']}\n{item['rel_path']}\n{body}"):
            packet["notes"].append(item)
        else:
            omitted.append(row["rel_path"])

    included = {n["rel_path"]: n for n in packet["notes"]}
    candidates = _flag_candidates(vault_root, included, link_rows, proj)
    return {
        "status": "OK",
        "project": proj,
        "days": days,
        "since": since.strftime("%Y-%m-%d"),
        "token_cap": token_cap,
        "used_tokens": used,
        "packet": packet,
        "omitted": omitted,
        "candidates": candidates,
        "actions": list(VALID_ACTIONS),
        "max_retire_per_run": MAX_RETIRE_PER_RUN,
        "plan_format": {
            "project": proj,
            "items": [
                {
                    "action": "eskit",
                    "target": "<eski notun yolu>",
                    "new": "<yerine geçen notun yolu>",
                    "reason": "kısa gerekçe",
                    "quote": "hedef ya da yeni nottan birebir alıntı",
                }
            ],
        },
    }


def _title_key(title: str) -> str:
    # Exact title, ignoring case and spacing only: "Kayıt #020" and "Kayıt #110" are different notes.
    return " ".join(str(title or "").casefold().split())


def _title_overlap(a: str, b: str) -> float:
    ta, tb = set(meaningful_tokens(a)), set(meaningful_tokens(b))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def _flag_candidates(
    vault_root: Path, included: dict[str, dict[str, Any]], link_rows: list[Any], project: str
) -> dict[str, list[dict[str, Any]]]:
    notes = list(included.values())
    conflicts: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for i, a in enumerate(notes):
        a_title = _title_key(a["title"])
        a_tags = set(a["tags"])
        a_sentence = _fold_ws(_decision_sentence(a["body"]))
        for b in notes[i + 1 :]:
            if not (a["recent"] or b["recent"]):
                continue
            same_title = bool(a_title) and a_title == _title_key(b["title"])
            shared = sorted(a_tags & set(b["tags"]))
            # A shared tag alone is too weak (a project's notes share most tags): titles must overlap too.
            if not same_title and not (shared and _title_overlap(a["title"], b["title"]) >= 0.5):
                continue
            b_sentence = _fold_ws(_decision_sentence(b["body"]))
            if a_sentence and b_sentence and a_sentence != b_sentence:
                key = tuple(sorted((a["rel_path"], b["rel_path"])))
                if key not in seen:
                    seen.add(key)  # type: ignore[arg-type]
                    newer, older = (a, b) if a["updated_at"] >= b["updated_at"] else (b, a)
                    conflicts.append(
                        {
                            "newer": newer["rel_path"],
                            "older": older["rel_path"],
                            "reason": "same_title" if same_title else "shared_tags:" + ",".join(shared),
                        }
                    )

    own = {n["rel_path"] for n in notes if n.get("own_project")}
    conflicts.sort(key=lambda c: (not (c["newer"] in own and c["older"] in own), c["reason"] != "same_title", c["older"]))
    duplicates: list[dict[str, Any]] = []
    for item in [n for n in notes if n["recent"]][:_MAX_SIMILAR_PROBES]:
        try:
            similar = find_similar_notes(
                vault_root, item["title"], item["body"], project=project, rel_path=item["rel_path"], limit=3
            )
        except Exception:
            similar = []
        for cand in similar:
            other = str(cand.get("rel_path") or "")
            key = tuple(sorted((item["rel_path"], other)))
            if other and key not in seen:
                seen.add(key)  # type: ignore[arg-type]
                duplicates.append({"a": item["rel_path"], "b": other, "score": cand.get("score")})

    linked: set[str] = set()
    broken: list[dict[str, str]] = []
    for row in link_rows:
        src, tgt, status = row["src_rel"], row["target_rel"], row["status"]
        if status == "resolved" and tgt:
            linked.add(src)
            linked.add(tgt)
        elif src in included and status != "resolved":
            broken.append({"source": src, "target": _safe_meta(str(row["target_raw"] or "")), "status": str(status)})
    orphans = [rel for rel, item in included.items() if item["recent"] and rel not in linked]
    return {"conflicts": conflicts, "duplicates": duplicates, "orphans": orphans, "broken_links": broken}


def _load_plan(file_path: str | Path, vault_root: Path) -> dict[str, Any]:
    path = Path(file_path).expanduser()
    if not path.is_absolute() and not path.is_file():
        path = vault_root / file_path
    if not path.is_file():
        raise FileNotFoundError(f"Toparlama dosyası bulunamadı: {file_path}")
    raw = path.read_text(encoding="utf-8-sig")
    if has_secret(raw):
        raise ValueError("Toparlama planında olası gizli bilgi tespit edildi; reddedildi.")
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ValueError(f"Toparlama planı geçerli JSON değil: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise ValueError("Toparlama planı {\"items\": [...]} biçiminde olmalıdır")
    return data


def _note_path(raw: Any) -> str:
    text = _clean_line(raw)
    if text.startswith("[[") and text.endswith("]]"):
        text = text[2:-2].strip()
    return text


def _validate_items(
    vault_root: Path, items: list[Any], scoped: set[str], lookup: dict[str, list[str]]
) -> list[dict[str, Any]]:
    def resolve(raw: Any, field: str, idx: int) -> str:
        ref = _note_path(raw)
        if not ref:
            raise ValueError(f"Madde {idx}: `{field}` boş")
        rel, status = _resolve_link("", ref.removesuffix(".md"), "wikilink", lookup)
        if status != "resolved" or not rel:
            raise ValueError(f"Madde {idx}: `{field}` notu bulunamadı: {ref}")
        if rel not in scoped:
            raise ValueError(f"Madde {idx}: `{field}` kapsam dışı ya da zaten eskimiş: {rel}")
        return rel

    out: list[dict[str, Any]] = []
    for idx, raw in enumerate(items, start=1):
        if not isinstance(raw, dict):
            raise ValueError(f"Madde {idx}: nesne olmalı")
        action = _clean_line(raw.get("action")).lower()
        if action not in VALID_ACTIONS:
            raise ValueError(f"Madde {idx}: geçersiz işlem {action!r} (izinli: {', '.join(VALID_ACTIONS)})")
        reason = _clean_line(raw.get("reason"))
        if not reason:
            raise ValueError(f"Madde {idx}: `reason` gerekli")
        item: dict[str, Any] = {"index": idx, "action": action, "reason": reason[:300]}
        quote = _clean_line(raw.get("quote"))
        if action == "dokunma":
            item["target"] = _note_path(raw.get("target"))
            out.append(item)
            continue
        if not quote:
            raise ValueError(f"Madde {idx}: `quote` (kaynak alıntı) gerekli")
        item["quote"] = quote
        if action == "ekle":
            rel = _note_path(raw.get("path"))
            content = str(raw.get("content") or "").strip()
            if not rel.lower().endswith(".md") or not content:
                raise ValueError(f"Madde {idx}: `ekle` için `path` (.md) ve `content` gerekli")
            _, clean_rel = resolve_vault_note(vault_root, rel)
            if (vault_root / clean_rel).exists():
                raise ValueError(f"Madde {idx}: `ekle` hedefi zaten var: {clean_rel}")
            try:
                soz = validate_soz(raw.get("soz"))
            except ValueError as exc:
                raise ValueError(f"Madde {idx}: {exc}") from None
            item.update({"path": clean_rel, "content": content, "soz": soz})
        else:
            item["target"] = resolve(raw.get("target"), "target", idx)
            if action == "guncelle":
                append = str(raw.get("append") or "").strip()
                if not append:
                    raise ValueError(f"Madde {idx}: `guncelle` için `append` gerekli")
                try:
                    item["soz"] = validate_soz(raw.get("soz")) or "ajan"
                except ValueError as exc:
                    raise ValueError(f"Madde {idx}: {exc}") from None
                item["append"] = append
            else:
                item["new"] = resolve(raw.get("new"), "new", idx)
                if item["new"] == item["target"]:
                    raise ValueError(f"Madde {idx}: `new` ile `target` aynı not olamaz")
        out.append(item)
    cycles = _replace_cycles([(i["new"], i["target"]) for i in out if i["action"] in ("eskit", "birlestir")])
    if cycles:
        raise ValueError(f"Notlar birbirini eskitiyor, hiçbiri kalmazdı: {' ↔ '.join(cycles[0])}")
    return out


def _quote_found(vault_root: Path, rels: list[str], quote: str) -> bool:
    folded = _fold_ws(quote)
    for rel in rels:
        try:
            text = note_read(vault_root, rel)["content"]
        except Exception:
            continue
        if folded and folded in _fold_ws(text):
            return True
    return False


def dream_apply(
    vault: str | Path,
    file_path: str | Path,
    *,
    project: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Validate an agent's tidy-up plan and apply it with the safe writers (nothing is deleted)."""
    vault_root = validate_vault_root(vault)
    plan = _load_plan(file_path, vault_root)
    proj = _clean_line(project or plan.get("project"))
    project_norm = normalize_turkish(proj)

    sync_vault(vault_root)
    with closing(_connect(index_db_path(vault_root))) as conn:
        _ensure_schema(conn, vault_root)
        rows = conn.execute(
            "SELECT rel_path, project, validity, visibility, frontmatter_json FROM notes ORDER BY rel_path"
        ).fetchall()
    scoped = {r["rel_path"] for r in rows if _row_in_scope(r, project_norm=project_norm, all_projects=not proj)}
    lookup = _build_target_lookup([r["rel_path"] for r in rows], vault_root)

    items = _validate_items(vault_root, plan["items"], scoped, lookup)
    for item in items:
        if item["action"] in ("dokunma", "ekle"):
            continue
        rels = [item["target"], *([item["new"]] if item.get("new") else [])]
        if not _quote_found(vault_root, rels, item["quote"]):
            raise ValueError(f"Madde {item['index']}: alıntı hedef notlarda geçmiyor")

    applied: list[dict[str, Any]] = []
    deferred: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    retired = 0
    for item in items:
        action = item["action"]
        if action == "dokunma":
            skipped.append({"index": item["index"], "action": action, "target": item.get("target", "")})
            continue
        if action in ("eskit", "birlestir"):
            if retired >= MAX_RETIRE_PER_RUN:
                deferred.append({"index": item["index"], "action": action, "target": item["target"]})
                continue
        try:
            if action == "ekle":
                fm = {"type": "learning", "project": proj, "scope": "project" if proj else "global"}
                if item["soz"]:
                    fm["soz"] = item["soz"]
                res = note_create(vault_root, item["path"], item["content"] + "\n", frontmatter=fm, log_daily=False)
                if res.get("status") == "SIMILAR_EXISTS":
                    skipped.append({"index": item["index"], "action": action, "reason": "similar_exists", "candidates": res.get("candidates", [])})
                    continue
                applied.append({"index": item["index"], "action": action, "path": item["path"]})
            elif action == "guncelle":
                cur = note_read(vault_root, item["target"])
                own = note_soz(cur["frontmatter"])
                if item["soz"] == SOZ_DECISION != own:
                    # Buried in another note the decision would have no label and no protection.
                    skipped.append({"index": item["index"], "action": action, "target": item["target"], "reason": "eleven_karari_ayri_not"})
                    continue
                line = soz_section_line(own, item["soz"]) if own else ""
                text = f"{item['append']}\n\n{line}" if line else item["append"]
                note_edit(vault_root, item["target"], expected_hash=cur["sha256"], append=text)
                applied.append({"index": item["index"], "action": action, "path": item["target"]})
            else:
                old_rel, new_rel = item["target"], item["new"]
                new_note = note_read(vault_root, new_rel)
                if (
                    note_soz(note_read(vault_root, old_rel)["frontmatter"]) == SOZ_DECISION
                    and note_soz(new_note["frontmatter"]) != SOZ_DECISION
                ):
                    skipped.append({"index": item["index"], "action": action, "target": old_rel, "reason": "eleven_karari"})
                    continue
                old_link = relation_links([old_rel.removesuffix(".md")])
                prev = relation_links(new_note["frontmatter"].get("yerine") or [])
                merged = list(dict.fromkeys([*prev, *old_link]))
                if merged != prev:
                    note_edit(vault_root, new_rel, expected_hash=new_note["sha256"], frontmatter_updates={"yerine": merged})
                old_note = note_read(vault_root, old_rel)
                note_edit(
                    vault_root,
                    old_rel,
                    expected_hash=old_note["sha256"],
                    frontmatter_updates={"validity": "rejected"},
                )
                retired += 1
                applied.append({"index": item["index"], "action": action, "path": old_rel, "new": new_rel})
        except NoteConflictError as exc:
            skipped.append({"index": item["index"], "action": action, "reason": f"conflict: {exc}"})
        except FrontmatterEditError as exc:
            skipped.append({"index": item["index"], "action": action, "reason": str(exc)})

    stamp = now or _local_now()
    counts = {a: sum(1 for x in applied if x["action"] == a) for a in VALID_ACTIONS if a != "dokunma"}
    summary = ", ".join(f"{a} {n}" for a, n in counts.items() if n) or "değişiklik yok"
    log_daily_activity(
        vault_root,
        rel_path=applied[0]["path"] if applied else "Bilgi/Toparlama.md",
        summary=f"Toparlama: {summary}" + (f", {len(deferred)} sonraya kaldı" if deferred else ""),
        project=proj,
        action="dream",
        now=stamp,
    )
    state = _read_state(vault_root)
    state[normalize_turkish(proj) or "_global"] = stamp.strftime("%Y-%m-%d")
    _write_state(vault_root, state)
    return {
        "status": "OK",
        "project": proj,
        "applied": applied,
        "deferred": deferred,
        "skipped": skipped,
        "retired": retired,
        "max_retire_per_run": MAX_RETIRE_PER_RUN,
    }


def session_start_dream_reminder(
    vault: str | Path, *, project: str = "", now: datetime | None = None
) -> str | None:
    """Return a once-per-day line when no tidy-up ran for ``DREAM_REMIND_DAYS`` days (decision notes must exist)."""
    vault_root = validate_vault_root(vault)
    stamp = (now or _local_now()).replace(tzinfo=None)
    today = stamp.strftime("%Y-%m-%d")
    state = _read_state(vault_root)
    key = normalize_turkish(_clean_line(project)) or "_global"
    if state.get("reminded_on") == today:
        return None
    last = _parse_dt(state.get(key))
    if last is not None and (stamp - last).days < DREAM_REMIND_DAYS:
        return None
    if last is None:
        # Only nag vaults that actually have something to tidy: a decision/learning note at least
        # DREAM_REMIND_DAYS old, so a vault set up today is not told it is overdue.
        db_path = index_db_path(vault_root)
        if not db_path.is_file():
            return None
        try:
            with closing(_connect(db_path)) as conn:
                found = conn.execute(
                    "SELECT updated_at FROM notes WHERE LOWER(COALESCE(note_type,'')) IN ('decision','karar','learning','lesson','mistake')"
                ).fetchall()
        except Exception:
            return None
        # Hand-written dates may not parse; one bad value must not silence the reminder.
        dates = [dt for dt in (_parse_dt(row[0]) for row in found) if dt is not None]
        if not dates or (stamp - min(dates)).days < DREAM_REMIND_DAYS:
            return None
    state["reminded_on"] = today
    _write_state(vault_root, state)
    if last is None:
        return "Toparlama henüz hiç yapılmadı: `beyin-toparla`"
    return f"Toparlama {(stamp - last).days} gündür yapılmadı: `beyin-toparla`"
