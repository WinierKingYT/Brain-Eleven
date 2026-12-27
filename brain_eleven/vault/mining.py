"""G24 Session mining: queue Hook jobs, parse transcripts safely, validate & apply extractions."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

from brain_eleven.infrastructure.locking import file_lock
from brain_eleven.projects.registry import ProjectRegistry
from brain_eleven.runtime.capture_safety import contains_any_secret
from brain_eleven.runtime.secret_check import contains_secret
from brain_eleven.runtime.token_estimate import ConservativeTokenEstimator
from brain_eleven.runtime.path_safety import replace_with_retry

from .frontmatter import SOZ_DECISION, note_soz, soz_section_line, validate_soz
from .index import (
    _connect,
    _ensure_schema,
    _norm_rel_fold,
    find_similar_notes,
    index_db_path,
    sync_vault,
)
from .paths import state_dir_for_vault, validate_vault_root
from .questions import ask_question
from .records import _local_now, log_daily_activity, write_learning
from .search_text import is_harness_report, is_setting_command
from .writer import note_edit, note_read

MIN_USER_TURNS = 6
DEFAULT_EXTRACT_TOKEN_CAP = 6000
STALE_MINED_DAYS = 60
MAX_MINED_ITEMS = 5
VALID_MINED_KINDS = frozenset({"decision", "lesson", "mistake", "question", "technique"})
VALID_CONFIDENCES = frozenset({"low", "medium", "high"})

_EDIT_TOOL_NAMES = frozenset(
    {
        "edit",
        "write",
        "multiedit",
        "notebookedit",
        "write_file",
        "edit_file",
        "create_file",
        "apply_patch",
        "patch_file",
    }
)


def _clean_line(text: str) -> str:
    return " ".join((text or "").replace("\r", " ").replace("\n", " ").replace("\t", " ").split()).strip()


def _has_secret(text: str) -> bool:
    s = str(text or "")
    return bool(contains_secret(s) or contains_any_secret(s))


def _mining_dir(vault_root: Path) -> Path:
    return state_dir_for_vault(vault_root) / "mining"


def _queue_path(vault_root: Path) -> Path:
    return _mining_dir(vault_root) / "queue.jsonl"


def _extract_cache_path(vault_root: Path, job_id: str) -> Path:
    return _mining_dir(vault_root) / "extracts" / f"{job_id}.json"


def _reminder_state_path(vault_root: Path) -> Path:
    return _mining_dir(vault_root) / "reminder_state.json"


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    replace_with_retry(tmp, path)


def _read_queue_unlocked(q_path: Path) -> list[dict[str, Any]]:
    if not q_path.is_file():
        return []
    jobs: list[dict[str, Any]] = []
    for raw in q_path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("job_id"):
            jobs.append(obj)
    return jobs


def _write_queue_unlocked(q_path: Path, jobs: list[dict[str, Any]]) -> None:
    body = "".join(json.dumps(j, ensure_ascii=False) + "\n" for j in jobs)
    _atomic_write_text(q_path, body)


# B29: finished jobs only serve de-duplication; transcripts are gone long before this (tahmin: 30 days).
FINISHED_JOB_KEEP_DAYS = 60


def _drop_extracts(vault_root: Path, job_ids: set[str]) -> None:
    """B31: the cached extract is a scrubbed copy of the conversation; keep it only while the job is open."""
    for jid in job_ids:
        try:
            _extract_cache_path(vault_root, jid).unlink(missing_ok=True)
        except OSError:
            pass


def _transcript_alive(job: dict[str, Any]) -> bool:
    raw = str(job.get("transcript_path") or "").strip()
    if not raw:
        return False
    try:
        return Path(raw).expanduser().is_file()
    except OSError:
        return False


def _live_pending(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pending jobs whose transcript still exists (a deleted transcript can never be mined)."""
    return [j for j in jobs if j.get("status") == "pending" and _transcript_alive(j)]


def _expire_dead_jobs(jobs: list[dict[str, Any]], stamp: datetime) -> int:
    """Mark pending jobs with a missing transcript as ``expired``; return how many changed."""
    changed = 0
    for j in jobs:
        if j.get("status") == "pending" and not _transcript_alive(j):
            j["status"] = "expired"
            j["applied_at"] = stamp.isoformat(timespec="seconds")
            j["summary"] = "transkript bulunamadı"
            changed += 1
    return changed


def _prune_finished_jobs(jobs: list[dict[str, Any]], stamp: datetime) -> list[dict[str, Any]]:
    """Drop done/expired jobs older than ``FINISHED_JOB_KEEP_DAYS``; pending jobs are always kept."""
    kept: list[dict[str, Any]] = []
    for j in jobs:
        if j.get("status") in ("done", "expired"):
            raw = str(j.get("applied_at") or j.get("ended_at") or "")
            try:
                when = datetime.fromisoformat(raw)
                ref = stamp
                if when.tzinfo is None and ref.tzinfo is not None:
                    ref = ref.astimezone().replace(tzinfo=None)
                elif when.tzinfo is not None and ref.tzinfo is None:
                    when = when.astimezone().replace(tzinfo=None)
                age = ref - when
            except (ValueError, OverflowError, OSError):
                age = None
            if age is not None and age > timedelta(days=FINISHED_JOB_KEEP_DAYS):
                continue
        kept.append(j)
    return kept


def _quick_count_user_turns(transcript_path: Path, *, max_bytes: int = 2_000_000) -> int:
    if not transcript_path.is_file():
        return 0
    count = 0
    read_bytes = 0
    with transcript_path.open("r", encoding="utf-8-sig", errors="replace") as stream:
        for line in stream:
            read_bytes += len(line.encode("utf-8", errors="replace"))
            if read_bytes > max_bytes:
                break
            s = line.strip()
            # Assistant and tool lines (most of the bytes) carry no "user" token; skip decoding them.
            if not s or ('"user"' not in s and '"user_message"' not in s):
                continue
            try:
                obj = json.loads(s)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            typ = str(obj.get("type") or "").strip().lower()
            msg = obj.get("message")
            role = str(obj.get("role") or (msg.get("role") if isinstance(msg, dict) else "") or "").strip().lower()
            if typ == "user" or role == "user":
                count += 1
            elif typ == "event_msg":
                # B28: Codex rollout prompt line.
                payload = obj.get("payload")
                if isinstance(payload, dict) and payload.get("type") == "user_message":
                    count += 1
    return count


def enqueue_mining_job(
    vault: str | Path,
    payload: dict[str, Any],
    *,
    project: str = "",
    client: str = "claude",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Queue a session mining job under ``<state>/mining/queue.jsonl`` (skipping short/orchestra runs)."""
    if os.environ.get("BRAIN_ELEVEN_MODE", "").strip().lower() == "orchestra":
        return {"status": "SKIPPED", "reason": "orchestra_mode"}
    if not isinstance(payload, dict):
        return {"status": "SKIPPED", "reason": "invalid_payload"}

    vault_root = validate_vault_root(vault)
    session_id = str(payload.get("session_id") or "").strip()
    transcript_raw = str(payload.get("transcript_path") or "").strip()
    if not session_id or not transcript_raw:
        return {"status": "SKIPPED", "reason": "missing_transcript"}

    clean_client = _clean_line(client) or "claude"
    t_path = Path(transcript_raw).expanduser()
    session_hash = hashlib.sha256(f"{clean_client}:{session_id}".encode("utf-8")).hexdigest()[:16]
    job_id = f"mine-{session_hash}"
    q_path = _queue_path(vault_root)

    # B28: Stop calls this after every turn; once the session is queued, don't read the transcript again.
    try:
        if q_path.is_file() and f'"{job_id}"' in q_path.read_text(encoding="utf-8-sig", errors="replace"):
            for existing in _read_queue_unlocked(q_path):
                if existing.get("job_id") == job_id:
                    return {"status": "ALREADY_QUEUED", "job": existing}
    except OSError:
        pass

    raw_turns = payload.get("turn_count")
    if isinstance(raw_turns, int) and not isinstance(raw_turns, bool) and raw_turns >= 0:
        turn_count = raw_turns
    else:
        turn_count = _quick_count_user_turns(t_path)

    if turn_count < MIN_USER_TURNS:
        return {"status": "SKIPPED", "reason": "too_short", "turn_count": turn_count}

    stamp = now if now is not None else _local_now()

    job = {
        "job_id": job_id,
        "session_hash": session_hash,
        "transcript_path": str(t_path),
        "project": _clean_line(project),
        "client": clean_client,
        "ended_at": stamp.isoformat(timespec="seconds"),
        "turn_count": turn_count,
        "status": "pending",
        "applied_at": None,
        "summary": None,
    }

    q_path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(q_path):
        jobs = _read_queue_unlocked(q_path)
        for existing in jobs:
            if existing.get("job_id") == job_id:
                return {"status": "ALREADY_QUEUED", "job": existing}
        jobs.append(job)
        kept = _prune_finished_jobs(jobs, stamp)
        _write_queue_unlocked(q_path, kept)
    _drop_extracts(vault_root, {str(j["job_id"]) for j in jobs} - {str(j["job_id"]) for j in kept})

    return {"status": "QUEUED", "job": job}


def _extract_claude_blocks(blocks: Any) -> tuple[list[str], list[str], list[str]]:
    """Return ``(texts, tool_errors, changed_files)`` from Claude message content blocks."""
    texts: list[str] = []
    errors: list[str] = []
    files: list[str] = []
    if isinstance(blocks, str):
        if blocks.strip():
            texts.append(blocks.strip())
        return texts, errors, files
    if not isinstance(blocks, list):
        return texts, errors, files

    for blk in blocks:
        if not isinstance(blk, dict):
            continue
        btype = str(blk.get("type") or "").strip().lower()
        if btype == "text":
            txt = str(blk.get("text") or "").strip()
            if txt:
                texts.append(txt)
        elif btype == "tool_use":
            tname = str(blk.get("name") or "").strip().lower()
            tin = blk.get("input")
            if tname in _EDIT_TOOL_NAMES and isinstance(tin, dict):
                fp = tin.get("file_path") or tin.get("path") or tin.get("target_file")
                if isinstance(fp, str) and fp.strip():
                    files.append(Path(fp.strip()).name)
        elif btype == "tool_result":
            # Drop normal tool outputs/file contents completely; keep short error summary only on is_error
            if blk.get("is_error") is True:
                rc = blk.get("content")
                err_txt = rc if isinstance(rc, str) else json.dumps(rc, ensure_ascii=False)
                clean_err = _clean_line(err_txt)  # clipped later, after the secret check
                if clean_err:
                    errors.append(clean_err)
    return texts, errors, files


_TRANSCRIPT_NOISE_PREFIXES = (
    "<command-",
    "<local-command",
    "<system-reminder",
    "<user-prompt-submit-hook",
    "caveat:",
    # Codex injects these as user-role messages.
    "<environment_context",
    "<user_instructions",
    "# agents.md instructions",
)

_CODEX_INJECTED_PREFIXES = ("<environment_context", "<user_instructions", "# agents.md instructions")
_CODEX_LINE_TYPES = frozenset({"session_meta", "response_item", "event_msg", "turn_context", "compacted"})
_PATCH_FILE_RE = re.compile(r"^\*\*\* (?:Update File|Add File|Delete File|Move to): (.+?)\s*$", re.MULTILINE)


def _strings_in(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings_in(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings_in(v)]
    return []


def _patch_files(raw: Any) -> list[str]:
    """File names from Codex apply_patch text (``*** Update File: path``), wherever it sits in a tool call."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            pass
    names: list[str] = []
    for text in _strings_in(raw):
        if "*** " not in text:
            continue
        for match in _PATCH_FILE_RE.finditer(text):
            name = Path(match.group(1).strip()).name
            if name and name not in names:
                names.append(name)
    return names


def _codex_to_claude(entry: dict[str, Any], *, response_user: bool) -> dict[str, Any] | None:
    """Map one Codex rollout line (``{timestamp, type, payload}``) to the Claude entry shape used here.

    Returns the entry unchanged when it is not a Codex line, ``None`` for lines to skip. Real user prompts
    come from ``event_msg``/``user_message``; ``response_item`` user messages repeat them (plus injected
    context), so they are used only when the file has no ``user_message`` events (``response_user``).
    """
    etype = str(entry.get("type") or "")
    payload = entry.get("payload")
    if etype not in _CODEX_LINE_TYPES or not isinstance(payload, dict):
        return entry
    ptype = str(payload.get("type") or "")
    if etype == "event_msg":
        if ptype == "user_message" and isinstance(payload.get("message"), str):
            return {"type": "user", "message": {"role": "user", "content": payload["message"]}}
        return None
    if etype != "response_item":
        return None
    if ptype == "message":
        role = str(payload.get("role") or "")
        blocks = payload.get("content") if isinstance(payload.get("content"), list) else []
        texts = [
            {"type": "text", "text": str(b.get("text") or "")}
            for b in blocks
            if isinstance(b, dict) and b.get("type") in ("input_text", "output_text") and b.get("text")
        ]
        if role == "user" and response_user:
            texts = [t for t in texts if not t["text"].lstrip().casefold().startswith(_CODEX_INJECTED_PREFIXES)]
            return {"type": "user", "message": {"role": "user", "content": texts}} if texts else None
        if role == "assistant":
            return {"type": "assistant", "message": {"role": "assistant", "content": texts}}
        return None
    if ptype in ("function_call", "custom_tool_call"):
        files = _patch_files(payload.get("arguments") if ptype == "function_call" else payload.get("input"))
        if files:
            uses = [{"type": "tool_use", "name": "Edit", "input": {"file_path": f}} for f in files]
            return {"type": "assistant", "message": {"role": "assistant", "content": uses}}
    return None


TYPED_REQUESTS_KEPT = 20


_COMMAND_RE = re.compile(r"<command-(name|args)>(.*?)</command-\1>", re.DOTALL)


def _typed_command(text: str) -> str:
    """``/name arguments`` as the user typed it; settings commands stay noise."""
    if not text.lstrip().startswith("<command-"):
        return text
    parts = {name: value.strip() for name, value in _COMMAND_RE.findall(text)}
    name = parts.get("name", "").lstrip("/")
    typed = f"/{name} {parts.get('args', '')}".strip()
    return typed if name and not is_setting_command(typed) else text


def _queued_to_user(entry: dict[str, Any]) -> dict[str, Any]:
    """Claude keeps what the user typed while the agent was working as a ``queued_command`` attachment only."""
    att = entry.get("attachment")
    if entry.get("type") != "attachment" or not isinstance(att, dict) or att.get("type") != "queued_command":
        return entry
    origin = att.get("origin")
    kind = origin.get("kind") if isinstance(origin, dict) else origin
    if att.get("commandMode") != "prompt" or att.get("isMeta") or kind not in (None, "human"):
        return entry
    return {"type": "user", "message": {"role": "user", "content": att.get("prompt")}}


def _meta_ids(payload: dict[str, Any]) -> list[str]:
    """Codex writes the thread's id and the session's; they differ, and either may reach the hook."""
    return [str(payload[key]) for key in ("id", "session_id") if payload.get(key)]


def _codex_session_ids(t_path: Path) -> list[str]:
    """Ids on the first line of a Codex transcript, none for any other file."""
    with t_path.open("rb") as stream:
        first = stream.readline(262_144)
    if b'"session_meta"' not in first:
        return []
    try:
        return _meta_ids(json.loads(first)["payload"])
    except (ValueError, KeyError, TypeError, AttributeError):
        return []


def recent_requests_from_transcript(
    transcript_path: str | Path,
    *,
    max_bytes: int = 262_144,
    limit: int = 3,
) -> dict[str, Any]:
    """B17: last real user requests and edited file names from the tail of a Claude/Codex JSONL transcript.

    Reads at most ``max_bytes`` from the end (hook-safe on long sessions). Tool results, meta entries,
    slash-command echoes, system reminders and anything with a secret are dropped.
    """
    t_path = Path(transcript_path).expanduser()
    if not t_path.is_file():
        return {"requests": [], "changed_files": []}
    size = t_path.stat().st_size
    with t_path.open("rb") as stream:
        if size > max_bytes:
            stream.seek(size - max_bytes)
            stream.readline()  # drop the partial first line
        raw = stream.read().decode("utf-8", errors="replace")
    events: list[dict[str, Any]] = []
    files: list[str] = []
    response_user = '"user_message"' not in raw
    codex_ids = _codex_session_ids(t_path)
    asked: str | None = None
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue
        at = str(entry.get("timestamp") or "")
        if entry.get("type") == "session_meta" and isinstance(entry.get("payload"), dict):
            codex_ids = _meta_ids(entry["payload"])
        sids = [str(entry["sessionId"])] if entry.get("sessionId") else codex_ids
        entry = _codex_to_claude(entry, response_user=response_user)
        if not isinstance(entry, dict) or any(entry.get(k) is True for k in ("isMeta", "isCompactSummary", "isSidechain")):
            continue
        entry = _queued_to_user(entry)
        msg = entry.get("message") if isinstance(entry.get("message"), dict) else None
        etype = str(entry.get("type") or "").strip().lower()
        role = str(entry.get("role") or (msg.get("role") if msg else "") or "").strip().lower()
        content = msg.get("content") if msg is not None else entry.get("content")
        texts, _errs, changed = _extract_claude_blocks(content)
        for fn in changed:
            clean_fn = _clean_line(fn)
            if clean_fn:
                if clean_fn in files:
                    files.remove(clean_fn)
                files.append(clean_fn)
        if texts and (etype == "assistant" or role == "assistant"):
            asked = texts[-1]
        if etype == "user" or (not etype and role == "user"):
            texts = [_typed_command(t) for t in texts]
            # One message can hold typed text and harness blocks: only the typed ones are the user's words.
            texts = [t for t in texts if t.strip() and not t.lstrip().casefold().startswith(_TRANSCRIPT_NOISE_PREFIXES) and not is_harness_report(t)]
            if not _clean_line(" ".join(texts)):
                continue
            events.append({"text": "\n".join(texts), "at": at, "sids": sids, "asked": asked})
            asked = None
    # The secret check is the costly part; run it only on the newest items until enough clean ones are kept
    # (B24: Stop calls this every turn). Same result as checking every item.
    # "events": the newest requests with their line breaks, time, session id and the agent's text before them,
    # NOT checked for secrets.
    return {
        "requests": newest_requests(events, limit),
        "changed_files": _newest_clean(files, 8),
        "events": events[-TYPED_REQUESTS_KEPT:],
        "partial": size > max_bytes or len(events) > TYPED_REQUESTS_KEPT,
    }


def newest_requests(events: list[dict[str, Any]], limit: int = 3) -> list[str]:
    """The newest *limit* requests without a secret, each on one line, oldest first."""
    return _newest_clean([_clean_line(e["text"]) for e in events], limit)


def _newest_clean(items: list[str], limit: int) -> list[str]:
    kept: list[str] = []
    for item in reversed(items):
        if len(kept) >= limit:
            break
        if not _has_secret(item):
            kept.append(item)
    kept.reverse()
    return kept


def parse_transcript_jsonl(
    transcript_path: str | Path,
    *,
    token_cap: int = DEFAULT_EXTRACT_TOKEN_CAP,
) -> dict[str, Any]:
    """Defensively parse Claude/OpenAI/event JSONL into a compact, secret-scrubbed extract."""
    t_path = Path(transcript_path).expanduser()
    if not t_path.is_file():
        raise FileNotFoundError(f"Transkript dosyası bulunamadı: {transcript_path}")

    turns: list[dict[str, str]] = []
    current_user = ""
    current_auto = False
    current_assistant_final = ""
    decisions: list[str] = []
    tool_errors: list[str] = []
    changed_files: list[str] = []
    seen_files: set[str] = set()
    user_turns = 0
    skipped_entries = 0

    def _add_file(name: str) -> None:
        clean_name = Path(_clean_line(name)).name if name else ""
        if clean_name and not _has_secret(clean_name) and clean_name not in seen_files:
            seen_files.add(clean_name)
            changed_files.append(clean_name)

    def _add_error(err: str) -> None:
        clean_err = _clean_line(err)
        if clean_err and not _has_secret(clean_err) and clean_err[:200] not in tool_errors:
            tool_errors.append(clean_err[:200])

    def _flush_turn() -> None:
        nonlocal current_user, current_assistant_final
        if current_user or current_assistant_final:
            label = "Otomatik" if current_auto else "Kullanıcı"
            turns.append({"user": current_user, "assistant": current_assistant_final, "label": label})
            current_user = ""
            current_assistant_final = ""

    with t_path.open("r", encoding="utf-8-sig", errors="replace") as stream:
        response_user = not any('"user_message"' in raw_line for raw_line in stream)
    with t_path.open("r", encoding="utf-8-sig", errors="replace") as stream:
        for raw_line in stream:
            line = raw_line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                skipped_entries += 1
                continue
            if not isinstance(entry, dict):
                skipped_entries += 1
                continue
            normalized = _codex_to_claude(entry, response_user=response_user)
            if normalized is None:
                continue
            entry = normalized

            etype = str(entry.get("type") or "").strip().lower()
            msg = entry.get("message") if isinstance(entry.get("message"), dict) else None
            role = str(entry.get("role") or (msg.get("role") if msg else "") or "").strip().lower()

            if etype == "decision":
                dec_txt = _clean_line(str(entry.get("text") or entry.get("content") or entry.get("summary") or ""))
                if dec_txt and not _has_secret(dec_txt):
                    decisions.append(dec_txt[:300])
                continue
            if etype == "tool_error":
                _add_error(str(entry.get("error") or entry.get("message") or entry.get("content") or ""))
                continue
            if etype == "file_change":
                fp = entry.get("path") or entry.get("file_path") or entry.get("file") or ""
                if isinstance(fp, str):
                    _add_file(fp)
                continue

            # Claude/OpenAI conversation entries
            if etype == "user" or (not etype and role == "user"):
                _flush_turn()
                user_turns += 1
                content = msg.get("content") if msg is not None else entry.get("content")
                texts, errs, files = _extract_claude_blocks(content)
                for fn in files:
                    _add_file(fn)
                for er in errs:
                    _add_error(er)
                safe_texts = [_clean_line(t) for t in texts if t.strip() and not _has_secret(t)]
                # Not typed by the owner: harness text, a compaction summary, a sub-agent's prompt.
                typed = [t for t in safe_texts if not t.casefold().startswith((*_TRANSCRIPT_NOISE_PREFIXES, "<task-notification"))]
                current_auto = not typed or any(
                    entry.get(k) is True for k in ("isMeta", "isCompactSummary", "isSidechain")
                )
                # One message can hold the owner's text and harness blocks: keep only what was typed.
                current_user = " ".join(typed or safe_texts).strip()
                continue

            if etype == "assistant" or (not etype and role == "assistant"):
                content = msg.get("content") if msg is not None else entry.get("content")
                texts, errs, files = _extract_claude_blocks(content)
                for fn in files:
                    _add_file(fn)
                for er in errs:
                    _add_error(er)
                # OpenAI tool_calls support (filename only, drop arguments)
                tool_calls = entry.get("tool_calls")
                if isinstance(tool_calls, list):
                    for tc in tool_calls:
                        if not isinstance(tc, dict):
                            continue
                        fn_obj = tc.get("function") or {}
                        tname = str(fn_obj.get("name") or tc.get("name") or "").strip().lower()
                        if tname in _EDIT_TOOL_NAMES:
                            raw_args = fn_obj.get("arguments")
                            if isinstance(raw_args, str):
                                try:
                                    raw_args = json.loads(raw_args)
                                except json.JSONDecodeError:
                                    raw_args = {}
                            if isinstance(raw_args, dict):
                                fp = raw_args.get("file_path") or raw_args.get("path")
                                if isinstance(fp, str):
                                    _add_file(fp)
                safe_texts = [_clean_line(t) for t in texts if t.strip() and not _has_secret(t)]
                if safe_texts:
                    # Keep ONLY assistant's final text message per turn
                    current_assistant_final = " ".join(safe_texts).strip()
                continue

            if etype == "tool_result" or role == "tool":
                # Drop raw tool outputs; record short error only if flagged error
                if entry.get("is_error") is True:
                    _add_error(str(entry.get("error") or entry.get("content") or ""))
                continue

            # Unknown entry types are silently skipped
            skipped_entries += 1

    _flush_turn()

    est = ConservativeTokenEstimator()
    blocks: list[str] = []
    used_tokens = 0

    meta_lines: list[str] = []
    if changed_files:
        meta_lines.append("Değişen dosyalar: " + ", ".join(changed_files))
    if tool_errors:
        meta_lines.append("Araç hataları:\n" + "\n".join(f"- {e}" for e in tool_errors))
    if decisions:
        meta_lines.append("Açık kararlar:\n" + "\n".join(f"- {d}" for d in decisions))
    if meta_lines:
        meta_block = "\n".join(meta_lines)
        meta_tok = est.estimate(meta_block).count
        if meta_tok <= token_cap:
            blocks.append(meta_block)
            used_tokens += meta_tok

    for idx, tr in enumerate(turns, start=1):
        parts: list[str] = []
        if tr["user"]:
            parts.append(f"[{tr['label']} {idx}] {tr['user']}")
        if tr["assistant"]:
            parts.append(f"[Asistan {idx}] {tr['assistant']}")
        if not parts:
            continue
        turn_block = "\n".join(parts)
        tok = est.estimate(turn_block).count + 2
        if used_tokens + tok > token_cap and tok > token_cap // 4:
            # One pasted log must not hide the rest of the session: keep its start.
            room = len(turn_block) * (token_cap // 4) // tok // len(parts)
            turn_block = "\n".join(p[:room].rstrip() for p in parts)
            tok = est.estimate(turn_block).count + 2
        if used_tokens + tok > token_cap:
            break
        blocks.append(turn_block)
        used_tokens += tok

    extract_text = "\n\n".join(blocks).strip()
    return {
        "extract_text": extract_text,
        "used_tokens": used_tokens,
        "token_cap": token_cap,
        "user_turns": user_turns,
        "changed_files": changed_files,
        "tool_errors": tool_errors,
        "skipped_entries": skipped_entries,
    }


def mine_prepare(
    vault: str | Path,
    *,
    client: str,
    job_id: str | None = None,
    pick_next: bool = False,
    token_cap: int = DEFAULT_EXTRACT_TOKEN_CAP,
) -> dict[str, Any]:
    """Prepare a compact, secret-scrubbed transcript extract for an agent using ``beyin-maden``."""
    clean_client = _clean_line(client)
    if not clean_client:
        raise ValueError("`mine prepare` için `--client` gereklidir")

    vault_root = validate_vault_root(vault)
    q_path = _queue_path(vault_root)
    stamp = _local_now()
    with file_lock(q_path):
        jobs = _read_queue_unlocked(q_path)
        # B29: a deleted transcript used to block `--next` forever; retire such jobs and move on.
        expired_count = _expire_dead_jobs(jobs, stamp)
        pruned = _prune_finished_jobs(jobs, stamp)
        if expired_count or len(pruned) != len(jobs):
            _write_queue_unlocked(q_path, pruned)
    kept_ids = {str(j["job_id"]) for j in pruned}
    _drop_extracts(
        vault_root,
        {str(j["job_id"]) for j in jobs if j["job_id"] not in kept_ids or j.get("status") == "expired"},
    )
    jobs = pruned

    target: dict[str, Any] | None = None
    if job_id:
        for j in jobs:
            if j.get("job_id") == job_id:
                target = j
                break
        if target is None:
            raise KeyError(f"Maden işi bulunamadı: {job_id}")
        if target.get("status") == "expired":
            raise FileNotFoundError(
                f"Maden işinin transkripti silinmiş, iş kapatıldı: {job_id}"
            )
    else:
        for j in jobs:
            if j.get("status") == "pending":
                target = j
                break
        if target is None:
            return {
                "status": "EMPTY",
                "job": None,
                "extract": "",
                "used_tokens": 0,
                "token_cap": token_cap,
                "changed_files": [],
                "tool_errors": [],
                "skipped_entries": 0,
                "client": clean_client,
                "expired_count": expired_count,
            }

    # G25: Enforce client-project guard BEFORE parsing or returning any extract
    job_proj = _clean_line(str(target.get("project") or ""))
    reg = ProjectRegistry(state_dir_for_vault(vault_root) / "project-registry.json")
    if job_proj and clean_client.lower().startswith("free:") and reg.is_client_project(job_proj):
        raise PermissionError(
            f"Müşteri projesi ({job_proj}) için `{clean_client}` (free:) istemcisine maden özeti verilmez."
        )

    parsed = parse_transcript_jsonl(target["transcript_path"], token_cap=token_cap)
    cache_path = _extract_cache_path(vault_root, target["job_id"])
    _atomic_write_text(
        cache_path,
        json.dumps(
            {
                "job_id": target["job_id"],
                "prepared_by_client": clean_client,
                "extract_text": parsed["extract_text"],
                "used_tokens": parsed["used_tokens"],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
    )

    return {
        "status": "OK",
        "job": target,
        "client": clean_client,
        "extract": parsed["extract_text"],
        "used_tokens": parsed["used_tokens"],
        "token_cap": token_cap,
        "changed_files": parsed["changed_files"],
        "tool_errors": parsed["tool_errors"],
        "skipped_entries": parsed["skipped_entries"],
        "expired_count": expired_count,
    }


_SHAREABLE_KINDS = ("lesson", "mistake", "technique")  # a decision or a question belongs to its project
_MIN_OWNER_EVIDENCE_CHARS = 4  # "evet" counts, a stray letter does not
_OWNER_LINE = re.compile(r"\[Kullanıcı \d+\] ")


def _norm_ws_fold(text: str) -> str:
    return " ".join((text or "").split()).casefold()


def _validate_apply_items(raw_payload: Any, job_project: str) -> list[dict[str, Any]]:
    if isinstance(raw_payload, dict) and "items" in raw_payload:
        items = raw_payload["items"]
    elif isinstance(raw_payload, list):
        items = raw_payload
    else:
        raise ValueError("Maden JSON çıktısı bir liste veya `items` anahtarlı nesne olmalıdır")

    if not isinstance(items, list):
        raise ValueError("`items` bir liste olmalıdır")
    if len(items) > MAX_MINED_ITEMS:
        raise ValueError(f"Tek oturumda en fazla {MAX_MINED_ITEMS} maden öğesi olabilir (gelen: {len(items)})")

    validated: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"Öğe #{idx} sözlük değil")
        kind = str(item.get("kind") or "").strip().lower()
        if kind not in VALID_MINED_KINDS:
            raise ValueError(f"Geçersiz kind: {kind!r}")
        title = _clean_line(str(item.get("title") or ""))
        if not title:
            raise ValueError(f"Öğe #{idx} title boş olamaz")
        body = str(item.get("body") or "").strip()
        if not body or len(body) > 600:
            raise ValueError(f"Öğe #{idx} body 1..600 karakter olmalıdır")
        evidence = _clean_line(str(item.get("evidence") or ""))
        if not evidence or len(evidence) > 200:
            raise ValueError(f"Öğe #{idx} evidence 1..200 karakter olmalıdır")
        confidence = str(item.get("confidence") or "").strip().lower()
        if confidence not in VALID_CONFIDENCES:
            raise ValueError(f"Geçersiz confidence: {confidence!r}")
        item_proj = _clean_line(str(item.get("project") if item.get("project") is not None else job_project))
        if job_project and item_proj and item_proj.casefold() != job_project.casefold():
            raise ValueError(f"Öğe #{idx} proje kapsamı ({item_proj}) iş projesiyle ({job_project}) uyuşmuyor")

        standard = _clean_line(str(item.get("standard") or ""))
        if standard and kind != "technique":
            raise ValueError(f"Öğe #{idx}: `standard` alanı yalnız `technique` için")
        try:
            soz = validate_soz(item.get("soz"))
        except ValueError as exc:
            raise ValueError(f"Öğe #{idx} {exc}") from None
        scope = _clean_line(str(item.get("scope") or "project")).lower()
        if scope not in ("project", "shared"):
            raise ValueError(f"Öğe #{idx} geçersiz scope: {scope!r}")
        if scope == "shared" and kind not in _SHAREABLE_KINDS:
            raise ValueError(f"Öğe #{idx}: `scope: shared` yalnız {', '.join(_SHAREABLE_KINDS)} için")
        validated.append(
            {
                "scope": scope,
                "soz": soz,
                "kind": kind,
                "title": title,
                "body": body,
                "project": item_proj or job_project,
                "evidence": evidence,
                "confidence": confidence,
                "standard": standard,
            }
        )
    return validated


def mine_apply(
    vault: str | Path,
    *,
    job_id: str,
    file_path: str | Path,
    client: str = "",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Validate and apply agent-extracted session notes with anti-hallucination, safety, and scope guards."""
    vault_root = validate_vault_root(vault)
    q_path = _queue_path(vault_root)
    with file_lock(q_path):
        jobs = _read_queue_unlocked(q_path)
    job = next((j for j in jobs if j.get("job_id") == job_id), None)
    if job is None:
        raise KeyError(f"Maden işi bulunamadı: {job_id}")

    in_path = Path(file_path).expanduser()
    if not in_path.is_file():
        raise FileNotFoundError(f"Maden JSON dosyası bulunamadı: {file_path}")
    raw_payload = json.loads(in_path.read_text(encoding="utf-8-sig"))

    job_proj = _clean_line(str(job.get("project") or ""))
    items = _validate_apply_items(raw_payload, job_proj)
    effective_client = _clean_line(client or str(job.get("client") or "manual")) or "manual"

    # Client-project gate: refuse free: models on client projects
    reg = ProjectRegistry(state_dir_for_vault(vault_root) / "project-registry.json")
    proj_refs = {p for p in [job_proj, *(it["project"] for it in items)] if p}
    if effective_client.lower().startswith("free:") and any(reg.is_client_project(p) for p in proj_refs):
        raise PermissionError(
            f"Müşteri projesi için `{effective_client}` (free:) istemcisinin maden çıktısı reddedildi."
        )

    cache_path = _extract_cache_path(vault_root, job_id)
    if cache_path.is_file():
        cached = json.loads(cache_path.read_text(encoding="utf-8-sig"))
        prepared_by = _clean_line(str(cached.get("prepared_by_client") or ""))
        if prepared_by and prepared_by.casefold() != effective_client.casefold():
            raise PermissionError(
                f"Maden özeti `{prepared_by}` istemcisi için hazırlandı, `{effective_client}` ile uygulanamaz."
            )
        extract_text = str(cached.get("extract_text") or "")
    else:
        extract_text = parse_transcript_jsonl(job["transcript_path"])["extract_text"]
    norm_extract = _norm_ws_fold(extract_text)
    # Only what the owner typed can be the owner's word; one line per message in the extract.
    owner_lines = [_norm_ws_fold(ln) for ln in extract_text.splitlines() if _OWNER_LINE.match(ln)]

    stamp = now if now is not None else _local_now()
    date_str = stamp.strftime("%Y-%m-%d")
    session_hash = str(job.get("session_hash") or job_id.removeprefix("mine-"))
    miner_author = f"miner:{effective_client}"

    created: list[str] = []
    updated: list[str] = []
    questions: list[dict[str, Any]] = []
    candidates: list[dict[str, str]] = []
    dropped: list[dict[str, str]] = []
    soz_lowered: list[str] = []

    for it in items:
        if it["confidence"] == "low":
            dropped.append({"title": it["title"], "reason": "low_confidence"})
            continue
        norm_ev = _norm_ws_fold(it["evidence"])
        if not norm_ev or norm_ev not in norm_extract:
            dropped.append({"title": it["title"], "reason": "evidence_not_in_extract"})
            continue
        if _has_secret(it["title"]) or _has_secret(it["body"]) or _has_secret(it["evidence"]):
            dropped.append({"title": it["title"], "reason": "secret_detected"})
            continue

        soz = it["soz"]
        if soz.startswith("eleven-") and (
            len(norm_ev) < _MIN_OWNER_EVIDENCE_CHARS or not any(norm_ev in ln for ln in owner_lines)
        ):
            soz = "ajan"
            soz_lowered.append(it["title"])

        item_proj = it["project"]
        if it["kind"] == "question":
            q_body = it["body"]
            q_title = it["title"]
            q_text = q_title if q_title.endswith("?") and q_title in q_body else (
                f"{q_title}: {q_body}" if q_title.casefold() not in q_body.casefold() else q_body
            )
            q_res = ask_question(
                vault_root,
                q_text,
                project=item_proj,
                client=miner_author,
                now=stamp,
            )
            questions.append(q_res)
            continue

        client_project = bool(item_proj) and reg.is_client_project(item_proj)
        shared = not item_proj or (it["scope"] == "shared" and not client_project)
        if it["kind"] == "technique" and it["standard"] and not client_project:
            # B10: a technique tied to a standard becomes a candidate in Denemeler.md, never a card line.
            from .standards import standard_add_candidate

            try:
                c_res = standard_add_candidate(
                    vault_root,
                    it["standard"],
                    f"{it['title']}: {' '.join(it['body'].split())}"[:300],
                    source=f"maden {session_hash}",
                )
            except (FileNotFoundError, ValueError) as exc:
                dropped.append({"title": it["title"], "reason": f"standard_missing: {exc}"[:200]})
                continue
            candidates.append({"standard": c_res["slug"], "title": it["title"], "path": c_res["trials_path"]})
            continue

        # Evidence joins a note with the same readers: a kept lesson would leak from a shared note, a shared one
        # would stay hidden in a kept note.
        cur = None
        for cand in find_similar_notes(vault_root, it["title"], it["body"], project=item_proj, limit=5):
            note = note_read(vault_root, cand["rel_path"])
            fm = note["frontmatter"]
            open_to_all = not fm.get("project") and not note["path"].startswith("Projeler/")
            if shared == (open_to_all or str(fm.get("scope") or "").strip().lower() == "shared"):
                cur = note
                break
        # The owner's decision goes into another decision note or its own, never into a note of someone else's.
        if cur is not None and (soz != SOZ_DECISION or note_soz(cur["frontmatter"]) == SOZ_DECISION):
            target_rel = cur["path"]
            ek = (
                f"## Ek Kanıt ({date_str})\n\n{it['body']}\n\n"
                f"> Kanıt: {it['evidence']}\n"
                f"- Maden: {miner_author} ({session_hash})\n"
            )
            soz_line = soz_section_line(note_soz(cur["frontmatter"]), soz)
            if soz_line:
                ek += f"{soz_line}\n"
            note_edit(vault_root, target_rel, expected_hash=cur["sha256"], append=ek)
            updated.append(target_rel)
        else:
            w_res = write_learning(
                vault_root,
                it["title"],
                f"{it['body']}\n\n> Kanıt: {it['evidence']}",
                project=item_proj,
                tags=[it["kind"]],
                source="",
                allow_similar=True,
                client=effective_client,
                author=miner_author,
                mined_from=session_hash,
                scope="shared" if shared else "project",
                log_daily=False,
                soz=soz,
            )
            created.append(w_res["path"])

    summary_parts = [f"{len(created)} not", f"{len(updated)} güncelleme"]
    if questions:
        summary_parts.append(f"{len(questions)} soru")
    if candidates:
        summary_parts.append(f"{len(candidates)} aday fark")
    summary_text = f"maden: {', '.join(summary_parts)}"

    with file_lock(q_path):
        jobs_now = _read_queue_unlocked(q_path)
        for j in jobs_now:
            if j.get("job_id") == job_id:
                j["status"] = "done"
                j["applied_at"] = stamp.isoformat(timespec="seconds")
                j["summary"] = summary_text
        _write_queue_unlocked(q_path, jobs_now)
    _drop_extracts(vault_root, {job_id})

    daily_rel = "skipped"
    if created or updated or questions or candidates:
        first_rel = (
            created[0]
            if created
            else (updated[0] if updated else (questions[0].get("path", "") if questions else candidates[0]["path"]))
        )
        try:
            daily_rel = log_daily_activity(
                vault_root,
                rel_path=first_rel,
                summary=summary_text,
                project=job_proj,
                action="maden",
                now=stamp,
            )
        except Exception:
            daily_rel = "skipped"

    return {
        "status": "APPLIED",
        "job_id": job_id,
        "created": created,
        "updated": updated,
        "questions": questions,
        "candidates": candidates,
        "dropped": dropped,
        "soz_lowered": soz_lowered,
        "summary": summary_text,
        "daily_note": daily_rel,
    }


def _parse_fm_json(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


def _parse_note_dt(updated_at: str, abs_path: Path) -> datetime:
    raw = str(updated_at or "").strip()
    if raw:
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if dt.tzinfo is not None:
                dt = dt.astimezone().replace(tzinfo=None)
            return dt
        except ValueError:
            pass
    if abs_path.is_file():
        return datetime.fromtimestamp(abs_path.stat().st_mtime)
    return _local_now()


def _content_backlink_counts(conn: Any) -> dict[str, int]:
    """Count resolved incoming links excluding daily activity logs and archive notes."""
    counts: dict[str, int] = {}
    for lrow in conn.execute(
        "SELECT src_rel, target_rel FROM links WHERE status = 'resolved' AND target_rel IS NOT NULL"
    ).fetchall():
        src_fold = _norm_rel_fold(lrow["src_rel"])
        if src_fold.startswith("günlük/") or src_fold.startswith("arşiv/"):
            continue
        tgt = lrow["target_rel"]
        counts[tgt] = counts.get(tgt, 0) + 1
    return counts


def mine_report(vault: str | Path, *, last: int = 10) -> dict[str, Any]:
    """List recent mined notes for quick owner review."""
    vault_root = validate_vault_root(vault)
    sync_vault(vault_root)
    q_path = _queue_path(vault_root)
    with file_lock(q_path):
        jobs = _read_queue_unlocked(q_path)
    pending_count = len(_live_pending(jobs))

    db_path = index_db_path(vault_root)
    with closing(_connect(db_path)) as conn:
        _ensure_schema(conn, vault_root)
        rows = conn.execute(
            "SELECT rel_path, title, project, frontmatter_json, updated_at FROM notes ORDER BY updated_at DESC, rel_path ASC"
        ).fetchall()
        backlink_counts = _content_backlink_counts(conn)

    mined_notes: list[dict[str, Any]] = []
    for r in rows:
        fm = _parse_fm_json(r["frontmatter_json"])
        author = str(fm.get("author") or "").strip()
        mined_from = str(fm.get("mined_from") or "").strip()
        if not mined_from and not author.startswith("miner:"):
            continue
        rel = r["rel_path"]
        mined_notes.append(
            {
                "rel_path": rel,
                "title": str(r["title"] or ""),
                "project": str(r["project"] or ""),
                "author": author,
                "mined_from": mined_from,
                "updated_at": str(r["updated_at"] or ""),
                "compiled_into": str(fm.get("compiled_into") or "").strip() or None,
                "backlinks_count": int(backlink_counts.get(rel, 0)),
            }
        )
        if len(mined_notes) >= max(1, last):
            break

    return {
        "status": "OK",
        "count": len(mined_notes),
        "pending_jobs_count": pending_count,
        "notes": mined_notes,
    }


def find_stale_mined_notes(
    vault: str | Path,
    *,
    days: int = STALE_MINED_DAYS,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Return mined notes older than ``days`` with 0 incoming backlinks and not compiled."""
    vault_root = validate_vault_root(vault)
    ref_now = now if now is not None else _local_now()
    if ref_now.tzinfo is not None:
        ref_now = ref_now.astimezone().replace(tzinfo=None)

    db_path = index_db_path(vault_root)
    if not db_path.is_file():
        return []
    with closing(_connect(db_path)) as conn:
        _ensure_schema(conn, vault_root)
        rows = conn.execute(
            "SELECT rel_path, title, project, frontmatter_json, updated_at FROM notes ORDER BY rel_path ASC"
        ).fetchall()
        backlink_counts = _content_backlink_counts(conn)

    stale: list[dict[str, Any]] = []
    for r in rows:
        fm = _parse_fm_json(r["frontmatter_json"])
        author = str(fm.get("author") or "").strip()
        mined_from = str(fm.get("mined_from") or "").strip()
        if not mined_from and not author.startswith("miner:"):
            continue
        compiled_into = fm.get("compiled_into")
        if isinstance(compiled_into, list) and any(str(x).strip() for x in compiled_into):
            continue
        if isinstance(compiled_into, str) and compiled_into.strip():
            continue
        rel = r["rel_path"]
        if int(backlink_counts.get(rel, 0)) > 0:
            continue
        dt = _parse_note_dt(str(r["updated_at"] or ""), vault_root / rel)
        age_days = (ref_now - dt).days
        if age_days >= days:
            stale.append(
                {
                    "rel_path": rel,
                    "title": str(r["title"] or ""),
                    "age_days": age_days,
                    "mined_from": mined_from,
                }
            )
    return stale


def session_start_mining_reminder(vault: str | Path, *, now: datetime | None = None) -> str | None:
    """Return once-per-day SessionStart reminder when mined jobs wait in queue."""
    vault_root = validate_vault_root(vault)
    q_path = _queue_path(vault_root)
    if not q_path.is_file():
        return None
    with file_lock(q_path):
        jobs = _read_queue_unlocked(q_path)
    pending = len(_live_pending(jobs))
    if pending <= 0:
        return None

    stamp = now if now is not None else _local_now()
    today = stamp.strftime("%Y-%m-%d")
    rem_path = _reminder_state_path(vault_root)
    with file_lock(rem_path):
        if rem_path.is_file():
            try:
                prev = json.loads(rem_path.read_text(encoding="utf-8-sig"))
                if isinstance(prev, dict) and prev.get("last_date") == today:
                    return None
            except (OSError, json.JSONDecodeError):
                pass
        _atomic_write_text(rem_path, json.dumps({"last_date": today, "pending": pending}) + "\n")
    return f"{pending} oturum madencilik bekliyor: `beyin-maden`"
