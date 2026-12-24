"""Metinsiz düzeltme kaydı: durum klasöründe corrections.jsonl (yalnız stdlib).

Satırda yalnız zaman, oturum özeti (hash), proje adı, sınıf, kural özeti (hash)
ve gösterildi bayrağı bulunur. Mesaj metni asla yazılmaz.
"""

import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from brain_eleven.infrastructure.locking import file_lock
from brain_eleven.vault.paths import state_dir_for_vault

LOG_NAME = "corrections.jsonl"
MAX_ENTRIES = 200
MAX_AGE_DAYS = 30
KINDS = ("kural_vardi", "yeni")
_HEX12 = re.compile(r"^[0-9a-f]{12}$")
_LOCK_TIMEOUT = 2.0


def _path(vault) -> Path:
    return state_dir_for_vault(vault) / LOG_NAME


def _session_hash(session_id: str) -> str:
    return hashlib.sha256(str(session_id).encode("utf-8", "replace")).hexdigest()[:12]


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


def _read(path: Path) -> list:
    try:
        data = path.read_bytes().decode("utf-8", "replace")
    except OSError:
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


def _write(path: Path, entries: list) -> None:
    tmp = path.with_name(path.name + ".tmp")
    body = "".join(json.dumps(e, ensure_ascii=True, separators=(",", ":")) + "\n" for e in entries)
    tmp.write_bytes(body.encode("ascii"))
    os.replace(tmp, path)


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
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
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
        with file_lock(path, timeout=_LOCK_TIMEOUT):
            entries = _read(path)
            entries.append(entry)
            # Eskiliği, kayıtların en yenisine göre ölç (geriye tarihli satır kalıcı olmasın).
            newest = max([now] + [_parse_ts(e["ts"]) for e in entries])
            cutoff = newest - timedelta(days=MAX_AGE_DAYS)
            entries = [e for e in entries if _parse_ts(e["ts"]) >= cutoff]
            _write(path, entries[-MAX_ENTRIES:])
        return True
    except Exception:
        return False


def pending_reminder(vault, *, project, session_id: str):
    try:
        me = _session_hash(session_id)
        proj = project or ""
        best = None
        for e in read_entries(vault):
            if e["shown"] or e["project"] != proj or e["session"] == me:
                continue
            if best is None or _parse_ts(e["ts"]) >= _parse_ts(best["ts"]):
                best = e
        if best is None:
            return None
        return {"id": _entry_id(best), "ts": best["ts"], "kind": best["kind"], "rule": best["rule"]}
    except Exception:
        return None


def mark_shown(vault, entry_id: str) -> bool:
    try:
        path = _path(vault)
        if not path.exists():
            return False
        with file_lock(path, timeout=_LOCK_TIMEOUT):
            entries = _read(path)
            hit = False
            for e in entries:
                if _entry_id(e) == entry_id and not e["shown"]:
                    e["shown"] = True
                    hit = True
            if hit:
                _write(path, entries)
            return hit
    except Exception:
        return False


def count_last_7_days(vault, now=None) -> dict:
    counts = {"kural_vardi": 0, "yeni": 0}
    try:
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        cutoff = now - timedelta(days=7)
        for e in read_entries(vault):
            if _parse_ts(e["ts"]) >= cutoff:
                counts[e["kind"]] += 1
    except Exception:
        pass
    return counts
