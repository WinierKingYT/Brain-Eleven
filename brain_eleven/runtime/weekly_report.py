"""One-page weekly report: how often hooks speak and what they cost, standard use, new notes, upkeep.

Read-only. Sources are runtime files outside the vault (``hook_events.jsonl``, ``standard_usage.jsonl``,
dream/mining state) and the SQLite index. Nothing is written to the vault; the text is printed.
"""

from __future__ import annotations

import json
import statistics
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from brain_eleven.vault.hook_events import CONTEXT_EVENTS, read_hook_events
from brain_eleven.vault.index import _connect, index_db_path, sync_vault
from brain_eleven.vault.paths import state_dir_for_vault, validate_vault_root
from brain_eleven.vault.standard_usage import usage_summary

_TRACKED_TYPES = ("decision", "learning", "receipt", "mined", "compilation", "standard")


def _parse_ts(raw: Any) -> datetime | None:
    try:
        ts = datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=timezone.utc)


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1)))))
    return round(float(ordered[idx]), 2)


def _hook_section(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_event: dict[str, list[dict[str, Any]]] = defaultdict(list)
    clients: Counter[str] = Counter()
    for row in rows:
        by_event[str(row.get("event") or "?")].append(row)
        clients[str(row.get("client") or "?")] += 1
    events: dict[str, Any] = {}
    for event in sorted(by_event):
        items = by_event[event]
        lat = [float(r.get("latency_ms") or 0.0) for r in items]
        entry: dict[str, Any] = {
            "runs": len(items),
            "errors": sum(1 for r in items if r.get("status") == "ERROR"),
            "latency_median_ms": round(statistics.median(lat), 2) if lat else 0.0,
            "latency_p95_ms": _p95(lat),
        }
        if event in CONTEXT_EVENTS:
            spoke = [r for r in items if int(r.get("chars") or 0) > 0]
            tokens = [float(r.get("tokens") or 0) for r in spoke]
            entry.update(
                {
                    "spoke": len(spoke),
                    "silent_rate": round(1 - len(spoke) / len(items), 4) if items else 0.0,
                    "tokens_mean_when_spoke": round(statistics.mean(tokens), 1) if tokens else 0.0,
                    "tokens_p95_when_spoke": _p95(tokens),
                    "notes_mean_when_spoke": round(statistics.mean([float(r.get("notes") or 0) for r in spoke]), 2)
                    if spoke
                    else 0.0,
                    "standard_rate": round(sum(1 for r in items if r.get("standard")) / len(items), 4)
                    if items
                    else 0.0,
                }
            )
        events[event] = entry
    return {"events": events, "clients": dict(sorted(clients.items())), "runs_total": sum(clients.values())}


def _notes_section(vault_root: Path, cutoff: datetime) -> dict[str, Any]:
    db_path = index_db_path(vault_root)
    new_by_type: Counter[str] = Counter()
    total = 0
    projects: Counter[str] = Counter()
    if not db_path.is_file():
        return {"total": 0, "new_by_type": {}, "new_by_project": {}}
    with closing(_connect(db_path)) as conn:
        for row in conn.execute("SELECT rel_path, note_type, project, frontmatter_json FROM notes"):
            total += 1
            try:
                fm = json.loads(row["frontmatter_json"] or "{}")
            except (TypeError, ValueError):
                fm = {}
            created = _parse_ts((fm or {}).get("created_at")) if isinstance(fm, dict) else None
            if created is None or created < cutoff:
                continue
            note_type = str(row["note_type"] or "untyped")
            if note_type in _TRACKED_TYPES:
                new_by_type[note_type] += 1
                projects[str(row["project"] or "-")] += 1
    return {
        "total": total,
        "new_by_type": dict(sorted(new_by_type.items())),
        "new_by_project": dict(projects.most_common(5)),
    }


def _upkeep_section(vault_root: Path) -> dict[str, Any]:
    state_dir = state_dir_for_vault(vault_root)
    dream: dict[str, Any] = {}
    try:
        raw = json.loads((state_dir / "dream-state.json").read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict):
            dream = {k: v for k, v in raw.items() if k != "reminded_on"}
    except (OSError, ValueError):
        dream = {}
    pending = 0
    try:
        from brain_eleven.vault.mining import _live_pending, _queue_path, _read_queue_unlocked

        pending = len(_live_pending(_read_queue_unlocked(_queue_path(vault_root))))
    except Exception:
        pending = 0
    return {"dream_last_by_project": dict(sorted(dream.items())), "mining_pending": pending}


def weekly_report(vault: str | Path, *, days: int = 7, now: datetime | None = None) -> dict[str, Any]:
    """Collect the report data for the last *days* days.

    note_usage.used_rate is the legacy ratio of (read + cited) to given, or zero
    without deliveries. Signals can refer to earlier deliveries, so this ratio
    can exceed one and cannot establish use of the notes given in this period.
    """
    vault_root = validate_vault_root(vault)
    stamp = now or datetime.now(timezone.utc)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    cutoff = stamp - timedelta(days=days)
    try:
        sync_vault(vault_root)
    except Exception:
        pass
    usage = usage_summary(vault_root, days=days, now=stamp)
    from brain_eleven.vault.note_usage import usage_summary as note_usage_summary

    hook_rows = []
    note_rows = []
    for row in read_hook_events(vault_root):
        ts = _parse_ts(row.get("ts"))
        if ts is None or not cutoff <= ts <= stamp:
            continue
        if row.get("event") == "NoteUsage":
            note_rows.append(row)
        else:
            hook_rows.append(row)
    return {
        "days": days,
        "generated_at": stamp.isoformat(timespec="seconds"),
        "hooks": _hook_section(hook_rows),
        "note_usage": note_usage_summary(note_rows),
        "standards": {"events_total": usage["events_total"], "lines": usage["lines"]},
        "notes": _notes_section(vault_root, cutoff),
        "upkeep": _upkeep_section(vault_root),
        "data_sufficiency": _data_sufficiency(vault_root),
        "corrections": _corrections_section(vault_root, stamp),
    }


def _corrections_section(vault_root: Path, stamp: datetime) -> dict[str, Any]:
    # Hedef: --days ne olursa olsun sayım son 7 gün; kayıt bozuksa iki sayı 0.
    counts = {"kural_vardi": 0, "yeni": 0}
    sessions = ruled = 0
    try:
        from brain_eleven.vault.correction_log import count_last_7_days, sessions_last_7_days

        counts = count_last_7_days(vault_root, stamp, include_cross_session=True)
        sessions, ruled = sessions_last_7_days(vault_root, stamp)
    except Exception:
        pass
    return {"days": 7, **counts, "oturum": sessions, "kurala_donusen": ruled, "estimate": True}


def _data_sufficiency(vault_root: Path) -> dict[str, Any]:
    from brain_eleven.runtime.data_gate import data_sufficiency

    try:
        return data_sufficiency(vault_root, synced=True)
    except Exception:
        return {}


_EVENT_LABELS = {
    "SessionStart": "Oturum başı",
    "SubagentStart": "Alt ajan başı",
    "UserPromptSubmit": "Mesaj",
}


def format_weekly_report(data: dict[str, Any]) -> str:
    """Render the report as one short Markdown page (Turkish)."""
    lines = [f"# Brain haftalık rapor (son {data['days']} gün)", ""]
    hooks = data["hooks"]
    lines.append("## Hook'lar")
    if not hooks["events"]:
        lines.append("- Bu dönemde hook kaydı yok.")
    for event, e in hooks["events"].items():
        label = _EVENT_LABELS.get(event, event)
        line = f"- {label}: {e['runs']} çalışma"
        if "spoke" in e:
            line += (
                f", {e['spoke']} kez bağlam verdi (sessiz %{round(e['silent_rate'] * 100)})"
                f", konuşunca ort. {e['tokens_mean_when_spoke']} token (p95 {e['tokens_p95_when_spoke']})"
                f", standart özü %{round(e['standard_rate'] * 100)}"
            )
        line += f", gecikme p95 {e['latency_p95_ms']} ms"
        if e["errors"]:
            line += f", {e['errors']} hata"
        lines.append(line)
    nu = data.get("note_usage") or {}
    if nu.get("given") or nu.get("read") or nu.get("cited"):
        line = (
            f"- Mesajda verilen not: {nu['given']}, sonra okunan {nu['read']}, yanıtta anılan {nu['cited']} "
        )
        if nu["read"] or nu["cited"]:
            line += "(Açma ve anma kayıtları önceki dönemlerde verilen notlara da ait olabilir.) "
        else:
            line += "(açma veya anma sinyaliyle kullanılan %0). "
        lines.append(line + "Doğru uygulama bilinmiyor.")
    else:
        lines.append("- Not kullanımı ölçülemedi.")
    if hooks["clients"]:
        lines.append("- İstemci: " + ", ".join(f"{k} {v}" for k, v in hooks["clients"].items()))
    lines += ["", "## Standartlar"]
    std_lines = data["standards"]["lines"]
    lines += [f"- {ln}" for ln in std_lines] if std_lines else ["- Bu dönemde standart kullanımı yok."]
    notes = data["notes"]
    lines += ["", "## Notlar", f"- Kasada {notes['total']} not."]
    if notes["new_by_type"]:
        lines.append("- Yeni: " + ", ".join(f"{k} {v}" for k, v in notes["new_by_type"].items()))
        lines.append("- En çok yeni not: " + ", ".join(f"{k} {v}" for k, v in notes["new_by_project"].items()))
    else:
        lines.append("- Bu dönemde yeni karar/ders/sonuç notu yok.")
    upkeep = data["upkeep"]
    lines += ["", "## Bakım"]
    dream = upkeep["dream_last_by_project"]
    lines.append(
        "- Son toparlama: " + ", ".join(f"{k} {v}" for k, v in dream.items()) if dream else "- Henüz toparlama yok."
    )
    lines.append(f"- Bekleyen madencilik işi: {upkeep['mining_pending']}")
    corr = data.get("corrections")
    if isinstance(corr, dict):
        lines.append(
            f"- Düzeltmeler (son 7 gün, tahmin): kuralla eşleşen düzeltme {corr.get('kural_vardi', 0)}, "
            f"yeni düzeltme {corr.get('yeni', 0)}; düzeltme olan oturum {corr.get('oturum', 0)}, "
            f"sonrasında kural ya da karar yazılan {corr.get('kurala_donusen', 0)}"
        )
        if corr.get("cok_oturumlu_kural"):
            lines.append(f"- Aynı projede birden fazla oturumda eşleşen kural {corr['cok_oturumlu_kural']}")
    gate = data.get("data_sufficiency") or {}
    if gate.get("line"):
        lines += ["", "## Ölçüm verisi", f"- {gate['line']}"]
    return "\n".join(lines) + "\n"
