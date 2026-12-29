"""Metinsiz düzeltme kaydı: durum klasöründe corrections.jsonl (yalnız stdlib).

Satırda yalnız zaman, oturum özeti (hash), proje adı, sınıf, kural özeti (hash)
ve gösterildi bayrağı bulunur. Mesaj metni asla yazılmaz.
corrections-print.json: proje özeti -> kural/karar dosyalarının içerik özeti (yalnız hash).
"""

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from brain_eleven.infrastructure.locking import file_lock
from brain_eleven.runtime.path_safety import replace_with_retry
from brain_eleven.vault.paths import state_dir_for_vault

LOG_NAME = "corrections.jsonl"
PRINT_NAME = "corrections-print.json"
MAX_ENTRIES = 200
MAX_AGE_DAYS = 30
KINDS = ("kural_vardi", "yeni")
_HEX12 = re.compile(r"^[0-9a-f]{12}$")
_LOCK_TIMEOUT = 2.0
# record() runs in the prompt hook: past this wait the record is dropped rather than delaying the user.
_RECORD_LOCK_TIMEOUT = 0.2
_LOCK_POLL = 0.01
# Entries dated later than this come from a wrong clock.
_MAX_AHEAD = timedelta(days=1)


def _path(vault) -> Path:
    return state_dir_for_vault(vault) / LOG_NAME


def _session_hash(session_id: str) -> str:
    identity = str(session_id)
    if not identity.strip():
        identity = ""
    return hashlib.sha256(identity.encode("utf-8", "replace")).hexdigest()[:12]


# The hook substitutes "default" for a missing ID. Only hashes survive in the log.
_UNKNOWN_SESSIONS = {_session_hash("default"), _session_hash("")}


def _parse_ts(value):
    try:
        dt = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _entry_id(entry: dict) -> str:
    raw = f"{entry['ts']}|{entry['session']}|{entry['rule']}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _valid(obj) -> bool:
    if not isinstance(obj, dict):
        return False
    if not isinstance(obj.get("ts"), str) or _parse_ts(obj["ts"]) is None:
        return False
    if not isinstance(obj.get("session"), str) or not _HEX12.match(obj["session"]):
        return False
    if not isinstance(obj.get("project"), str):
        return False
    if obj.get("kind") not in KINDS:
        return False
    rule = obj.get("rule")
    if rule is not None and not (isinstance(rule, str) and _HEX12.match(rule)):
        return False
    return isinstance(obj.get("shown"), bool)


def _utc(now) -> datetime:
    now = now or datetime.now(timezone.utc)
    return now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now


def _read(path: Path) -> list:
    """Valid entries; a missing file is empty, but an unreadable one raises so a writer cannot wipe it."""
    try:
        data = path.read_bytes().decode("utf-8", "replace")
    except FileNotFoundError:
        return []
    out = []
    for line in data.splitlines():
        try:
            obj = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if _valid(obj):
            out.append(obj)
    return out


def _write_bytes(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    replace_with_retry(tmp, path, timeout=0.1)  # a reader may hold the file open on Windows


def _write(path: Path, entries: list) -> None:
    body = "".join(json.dumps(e, ensure_ascii=True, separators=(",", ":")) + "\n" for e in entries)
    _write_bytes(path, body.encode("ascii"))


def _project_key(project) -> str:
    # "2|": rules_print covers more notes than in 2.11.0; under the old key every rule would look changed once.
    return hashlib.sha256(("2|" + (project or "")).encode("utf-8", "replace")).hexdigest()[:12]


def _read_prints(vault) -> dict:
    try:
        data = json.loads(_path(vault).with_name(PRINT_NAME).read_bytes())
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def rules_print(vault, project):
    """Hash of the contents of the rule, Core and decision notes that can answer a correction in *project*.

    None when something could not be read just now: that must not look like a change.
    """
    root = Path(vault)
    rels = ["Companion/Kurallar.md", "Companion/Core.md"]
    if project:
        rels.append(f"Projeler/{project}/Kurallar.md")
    digest = hashlib.sha256()
    for rel in rels:
        try:
            data = (root / rel).read_bytes().replace(b"\r\n", b"\n")
        except FileNotFoundError:
            data = b""
        except OSError:
            return None
        digest.update(hashlib.sha256(data).digest())
    rows = []
    db_path = state_dir_for_vault(vault) / "index.sqlite"
    if db_path.is_file():
        # shortcut: decisions use the index's own content hash, so one edited outside Brain in the last minute
        # before the correction can read as "changed after it"; hash the files if that ever loses a reminder.
        try:
            with closing(sqlite3.connect(str(db_path), timeout=0.1)) as conn:
                rows = conn.execute(
                    "SELECT rel_path, sha256 FROM notes"
                    # Without a project only Eleven's own word counts: compaction writes Companion/Kararlar.md by itself.
                    " WHERE (project = ? AND project <> '' AND LOWER(COALESCE(note_type,'')) IN ('decision','karar'))"
                    " OR (project IN ('', ?) AND frontmatter_json LIKE '%eleven-karar%') ORDER BY rel_path",
                    (project or "", project or ""),
                ).fetchall()
        except sqlite3.Error:
            return None
    digest.update(repr(rows).encode("utf-8", "replace"))
    return digest.hexdigest()[:16]


def rules_changed(vault, project) -> bool:
    """True if those notes differ from what they were at the project's last recorded correction."""
    old = _read_prints(vault).get(_project_key(project))
    current = rules_print(vault, project)
    return isinstance(old, str) and current is not None and old != current


def read_entries(vault) -> list:
    try:
        return _read(_path(vault))
    except Exception:
        return []


def record(vault, *, session_id: str, project, kind: str, rule_hash, now=None) -> bool:
    try:
        if kind not in KINDS:
            return False
        if rule_hash is not None and not (isinstance(rule_hash, str) and _HEX12.match(rule_hash)):
            return False
        now = _utc(now)
        entry = {
            "ts": now.astimezone(timezone.utc).isoformat(timespec="seconds"),
            "session": _session_hash(session_id),
            "project": project or "",
            "kind": kind,
            "rule": rule_hash,
            "shown": False,
        }
        path = _path(vault)
        path.parent.mkdir(parents=True, exist_ok=True)
        key, current = _project_key(project), rules_print(vault, project)
        with file_lock(path, timeout=_RECORD_LOCK_TIMEOUT, poll_interval=_LOCK_POLL):
            entries = _read(path)
            prints = _read_prints(vault)
            if current is not None and prints.get(key) != current:
                if key in prints:  # the rules changed since the older corrections: those are answered
                    _close(entries, entry["project"], ruled=True)
                prints[key] = current
                _write_bytes(path.with_name(PRINT_NAME), json.dumps(prints).encode("ascii"))
            entries.append(entry)
            cutoff = now - timedelta(days=MAX_AGE_DAYS)
            limit = max(now, _utc(None)) + _MAX_AHEAD
            entries = [e for e in entries if cutoff <= _parse_ts(e["ts"]) <= limit]
            entries.sort(key=lambda e: _parse_ts(e["ts"]))
            _write(path, entries[-MAX_ENTRIES:])
        return True
    except Exception:
        return False


def _close(entries: list, project: str, keep_session: str | None = None, ruled: bool = False) -> None:
    for e in entries:
        if e["project"] == project and e["session"] != keep_session:
            e["shown"] = True
            if ruled:
                e["ruled"] = True


def pending_reminder(vault, *, project, session_id: str):
    try:
        me = _session_hash(session_id)
        proj = project or ""
        best = None

        def rank(e):  # a violated rule has a name worth showing; then the newest
            return e["kind"] == "kural_vardi", _parse_ts(e["ts"])

        limit = _utc(None) + _MAX_AHEAD
        for e in read_entries(vault):
            if _parse_ts(e["ts"]) > limit or e["shown"] or e["project"] != proj or e["session"] == me:
                continue
            if best is None or rank(e) >= rank(best):
                best = e
        if best is None:
            return None
        return {"id": _entry_id(best), "ts": best["ts"], "kind": best["kind"], "rule": best["rule"]}
    except Exception:
        return None


def mark_shown(vault, entry_id: str, *, session_id: str | None = None) -> bool:
    """Close this record and every other open one of its project; True only for the call that did it.

    Records of *session_id*, the calling session, stay open: a resumed session must leave its own correction
    for a later one.
    """
    try:
        path = _path(vault)
        if not path.exists():
            return False
        with file_lock(path, timeout=_LOCK_TIMEOUT, poll_interval=_LOCK_POLL):
            entries = _read(path)
            hit = next((e for e in entries if _entry_id(e) == entry_id and not e["shown"]), None)
            if hit is None:
                return False
            _close(entries, hit["project"], None if session_id is None else _session_hash(session_id))
            _write(path, entries)
            return True
    except Exception:
        return False


def unanswered(vault, *, project, session_id: str) -> bool:
    """True if Eleven corrected something new in this session and no rule or decision note has changed since."""
    me = _session_hash(session_id)
    found = any(
        e["session"] == me and e["project"] == (project or "") and e["kind"] == "yeni" and not e.get("ruled")
        for e in read_entries(vault)
    )
    # Equal, not "not changed": when either side cannot be read, stay silent.
    return found and _read_prints(vault).get(_project_key(project)) == rules_print(vault, project)


def sessions_last_7_days(vault, now=None) -> tuple[int, int]:
    """(sessions with a correction, those of them after which the rule or decision notes changed)."""
    try:
        now = _utc(now)
        recent = [e for e in read_entries(vault) if now - timedelta(days=7) <= _parse_ts(e["ts"]) <= now + _MAX_AHEAD]
        changed = {p for p in {e["project"] for e in recent} if rules_changed(vault, p)}
        ruled = {e["session"] for e in recent if e.get("ruled") or e["project"] in changed}
        return len({e["session"] for e in recent}), len(ruled)
    except Exception:
        return 0, 0


def count_last_7_days(vault, now=None, *, include_cross_session=False) -> dict:
    counts = {"kural_vardi": 0, "yeni": 0}
    sessions_by_rule = {}
    try:
        now = _utc(now)
        cutoff = now - timedelta(days=7)
        for e in read_entries(vault):
            stamp = _parse_ts(e["ts"])
            if cutoff <= stamp <= now + _MAX_AHEAD:
                counts[e["kind"]] += 1
            if (
                include_cross_session
                and cutoff <= stamp <= now
                and e["kind"] == "kural_vardi"
                and e["rule"]
                and e["project"].strip()
                and e["session"] not in _UNKNOWN_SESSIONS
            ):
                key = (e["project"], e["rule"])
                sessions_by_rule.setdefault(key, set()).add(e["session"])
    except Exception:
        pass
    matched = sum(len(sessions) > 1 for sessions in sessions_by_rule.values())
    if matched:
        counts["cok_oturumlu_kural"] = matched
    return counts
