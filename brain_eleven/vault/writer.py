"""Safe locked Markdown writer with hash verification and write-ahead intent recovery.

Adapted from avenoxai/avenoxbeyin (MIT License, Copyright (c) 2026 Avenox):
per-note hash-checked edits, cross-platform file locking, and intent-logged
atomic writes, with locks/intents kept outside the vault.
"""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import threading
import time
from typing import Any, Callable, Iterator
import unicodedata
import uuid

from brain_eleven.runtime.capture_safety import contains_any_secret
from brain_eleven.runtime.path_safety import is_reparse_or_symlink, replace_with_retry
from brain_eleven.runtime.secret_check import contains_secret

from .frontmatter import SOZ_DECISION, UNTRUSTED_LABEL, FrontmatterEditError, decode_note_bytes, extract_title, is_untrusted, label_untrusted, note_soz, parse_note, render_note, split_note, update_frontmatter, validate_description, validate_soz, validate_trace_id
from .index import _is_similarity_eligible, _norm_rel_fold, find_similar_notes, protected_decisions, update_note_in_index
from .paths import is_safe_vault_file, resolve_vault_note, state_dir_for_vault, validate_vault_root

_PROCESS_LOCKS: dict[str, threading.Lock] = {}
_PROCESS_LOCKS_GUARD = threading.Lock()
_ORPHAN_TEMP_MAX_AGE_SECONDS = 3600
_LOCK_RETRY_ERRNOS = {
    errno.EACCES,
    errno.EAGAIN,
    getattr(errno, "EWOULDBLOCK", errno.EACCES),
    getattr(errno, "EDEADLK", errno.EACCES),
}
_INTENT_PREFIX_RE = re.compile(r"^([0-9a-f]{24})--")


class NoteConflictError(ValueError):
    """Raised when a note changed on disk since it was read."""

    def __init__(self, expected_hash: str, actual_hash: str, rel_path: str):
        self.expected_hash = expected_hash
        self.actual_hash = actual_hash
        self.rel_path = rel_path
        super().__init__(
            f"Note conflict on {rel_path}: expected sha256 {expected_hash[:12]}, got {actual_hash[:12]}"
        )


class NoteExistsError(FileExistsError):
    """Raised when note_create targets an already-existing note."""


class NoteNotFoundError(FileNotFoundError):
    """Raised when note_read or note_edit targets a missing note."""


class VaultSafetyError(ValueError):
    """Raised when note content contains a secret or credential."""


class VaultLockTimeout(TimeoutError):
    """Raised when a note lock cannot be acquired in time."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def has_secret(text: str) -> bool:
    return contains_secret(text) or contains_any_secret(text)


def validate_note_content_safe(text: str) -> None:
    """Reject secrets and credentials before writing to any vault note."""
    if has_secret(text):
        raise VaultSafetyError("Secret or credential detected; write rejected")


def _canonical_lock_rel(rel_path: str) -> str:
    normalized = unicodedata.normalize("NFC", rel_path.replace("\\", "/")).strip()
    return normalized.casefold()


def _lock_digest(clean_rel: str) -> str:
    return hashlib.sha256(_canonical_lock_rel(clean_rel).encode("utf-8")).hexdigest()[:24]


def _intents_dir(vault: str | Path) -> Path:
    return state_dir_for_vault(vault) / "intents"


@contextmanager
def _lock_by_digest(
    vault: str | Path,
    digest: str,
    *,
    label: str = "",
    timeout: float = 10.0,
    poll_interval: float = 0.015,
) -> Iterator[None]:
    lock_path = state_dir_for_vault(vault) / "locks" / f"{digest}.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    key = os.path.normcase(os.path.normpath(str(lock_path.absolute())))
    with _PROCESS_LOCKS_GUARD:
        tlock = _PROCESS_LOCKS.setdefault(key, threading.Lock())

    deadline = time.monotonic() + timeout
    remaining = max(0.0, deadline - time.monotonic())
    if not tlock.acquire(timeout=remaining):
        raise VaultLockTimeout(f"Timed out acquiring thread lock for {label or digest}")

    wait_path = lock_path.with_suffix(".wait")
    fd: int | None = None
    acquired = False
    waited_since: float | None = None
    marked_at = 0.0
    gave_way = False
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        while not acquired:
            if _try_os_lock(fd):
                acquired = True
                if waited_since is not None:
                    _clear_wait_marker(wait_path)
                elif not gave_way and _other_waiter_is_fresh(wait_path):
                    # Another process has been waiting; the OS lock is not fair, so step aside once.
                    _os_unlock(fd)
                    acquired = False
                    gave_way = True
                    time.sleep(_GIVE_WAY_SECONDS)
                    continue
                break
            now = time.monotonic()
            if waited_since is None:
                waited_since = now
            elif now - waited_since >= _WAIT_MARK_AFTER_SECONDS and now - marked_at >= _WAIT_MARK_AFTER_SECONDS:
                _touch_wait_marker(wait_path)
                marked_at = now
            left = deadline - now
            if left <= 0:
                if marked_at:
                    _clear_wait_marker(wait_path)
                raise VaultLockTimeout(f"Timed out acquiring file lock for {label or digest}")
            time.sleep(min(poll_interval, left))
        yield
    finally:
        try:
            if fd is not None:
                if acquired:
                    _os_unlock(fd)
                try:
                    os.close(fd)
                except OSError:
                    pass
        finally:
            tlock.release()


# Lock fairness across processes: a process that has waited this long leaves a marker with
# its pid; a process that gets the lock at once while a fresh marker of someone else stands
# releases it once and waits a moment, so a tight read/edit loop cannot starve the waiter.
_WAIT_MARK_AFTER_SECONDS = 0.1
_WAIT_MARK_FRESH_SECONDS = 0.5
_GIVE_WAY_SECONDS = 0.05


def _try_os_lock(fd: int) -> bool:
    try:
        if os.name == "nt":
            import msvcrt

            if os.fstat(fd).st_size == 0:
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, b" ")
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False
    except OSError as exc:
        win_err = getattr(exc, "winerror", None)
        if exc.errno not in _LOCK_RETRY_ERRNOS and win_err not in (32, 33, 36):
            raise
        return False


def _os_unlock(fd: int) -> None:
    try:
        if os.name == "nt":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


def _touch_wait_marker(wait_path: Path) -> None:
    try:
        wait_path.write_text(str(os.getpid()), encoding="ascii")
    except OSError:
        pass


def _clear_wait_marker(wait_path: Path) -> None:
    try:
        if wait_path.read_text(encoding="ascii").strip() == str(os.getpid()):
            wait_path.unlink(missing_ok=True)
    except (OSError, ValueError):
        pass


def _other_waiter_is_fresh(wait_path: Path) -> bool:
    try:
        st = wait_path.stat()
    except OSError:
        return False
    if time.time() - st.st_mtime > _WAIT_MARK_FRESH_SECONDS:
        return False
    try:
        return wait_path.read_text(encoding="ascii").strip() != str(os.getpid())
    except (OSError, ValueError):
        return False


@contextmanager
def note_lock(
    vault: str | Path,
    clean_rel: str,
    *,
    timeout: float = 10.0,
    poll_interval: float = 0.015,
) -> Iterator[None]:
    """Acquire process + OS file lock outside the vault for *clean_rel*."""
    with _lock_by_digest(vault, _lock_digest(clean_rel), label=clean_rel, timeout=timeout, poll_interval=poll_interval):
        yield


def _write_temp_for_target(target_path: Path, payload_bytes: bytes) -> Path:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".b11tmp-", suffix=".md", dir=target_path.parent)
    try:
        view = memoryview(payload_bytes)
        written = 0
        while written < len(view):
            written += os.write(fd, view[written:])
        os.fsync(fd)
    except Exception:
        os.close(fd)
        Path(tmp_name).unlink(missing_ok=True)
        raise
    os.close(fd)
    return Path(tmp_name)


def _write_intent(
    vault: str | Path,
    clean_rel: str,
    target_path: Path,
    temp_path: Path,
    expected_sha256: str | None,
    new_sha256: str,
) -> Path:
    intents_dir = _intents_dir(vault)
    intents_dir.mkdir(parents=True, exist_ok=True)
    digest = _lock_digest(clean_rel)
    intent_name = f"{digest}--{time.time_ns()}-{os.getpid()}-{uuid.uuid4().hex[:8]}.json"
    intent_path = intents_dir / intent_name
    tmp_intent = intents_dir / f".{intent_name}.tmp"
    payload = {
        "rel_path": clean_rel,
        "target_path": str(target_path),
        "temp_path": str(temp_path),
        "expected_sha256": expected_sha256,
        "new_sha256": new_sha256,
        "created_at": _utc_now(),
    }
    try:
        tmp_intent.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        replace_with_retry(tmp_intent, intent_path)
    except Exception:
        tmp_intent.unlink(missing_ok=True)
        raise
    return intent_path


def _mark_index_stale(vault_root: Path) -> None:
    try:
        sd = state_dir_for_vault(vault_root)
        sd.mkdir(parents=True, exist_ok=True)
        (sd / "index-stale.marker").write_text(_utc_now(), encoding="utf-8")
    except OSError:
        pass


def check_unchanged(target_path: Path, expected_sha256: str | None, clean_rel: str) -> None:
    """Raise when the note on disk is not the version this write was made for (saved meanwhile in Obsidian)."""
    try:
        actual = sha256_bytes(target_path.read_bytes())
    except FileNotFoundError:
        if expected_sha256 is None:
            return
        raise NoteConflictError(expected_sha256, "(missing)", clean_rel) from None
    if expected_sha256 is None:
        raise NoteExistsError(f"Note already exists: {clean_rel}")
    if actual != expected_sha256:
        raise NoteConflictError(expected_sha256, actual, clean_rel)


def _publish_atomic(
    vault_root: Path,
    clean_rel: str,
    target_path: Path,
    payload_bytes: bytes,
    expected_sha256: str | None,
    new_hash: str,
) -> bool:
    temp_path = _write_temp_for_target(target_path, payload_bytes)
    intent_path: Path | None = None
    try:
        intent_path = _write_intent(vault_root, clean_rel, target_path, temp_path, expected_sha256, new_hash)
        replace_with_retry(temp_path, target_path, before=lambda: check_unchanged(target_path, expected_sha256, clean_rel))
        intent_path.unlink(missing_ok=True)
        intent_path = None
    except Exception:
        if intent_path is not None:
            intent_path.unlink(missing_ok=True)
        temp_path.unlink(missing_ok=True)
        raise
    try:
        update_note_in_index(vault_root, target_path, clean_rel, payload_bytes)
        return False
    except (sqlite3.Error, OSError):
        _mark_index_stale(vault_root)
        return True


def _process_intent_under_lock(vault_root: Path, intent_path: Path) -> tuple[int, int]:
    """Process one intent file while its note lock is already held."""
    if not intent_path.exists():
        return 0, 0
    try:
        data = json.loads(intent_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        intent_path.unlink(missing_ok=True)
        return 0, 1

    rel_path = data.get("rel_path") if isinstance(data, dict) else None
    temp_raw = data.get("temp_path") if isinstance(data, dict) else None
    expected_sha = data.get("expected_sha256") if isinstance(data, dict) else None
    new_sha = data.get("new_sha256") if isinstance(data, dict) else None
    if not isinstance(rel_path, str) or not isinstance(temp_raw, str) or not isinstance(new_sha, str):
        intent_path.unlink(missing_ok=True)
        return 0, 1

    try:
        target_path, clean_rel = resolve_vault_note(vault_root, rel_path)
        temp_path = Path(temp_raw)
        if (
            not temp_path.name.startswith(".b11tmp-")
            or temp_path.resolve(strict=False) == target_path.resolve(strict=False)
            or temp_path.parent.resolve(strict=False) != target_path.parent.resolve(strict=False)
            or not is_safe_vault_file(vault_root, temp_path)
            or not is_safe_vault_file(vault_root, target_path)
        ):
            raise ValueError("Unsafe path in intent")
    except ValueError:
        intent_path.unlink(missing_ok=True)
        return 0, 1

    temp_ok = False
    temp_bytes = b""
    try:
        if temp_path.is_file() and not is_reparse_or_symlink(temp_path):
            temp_bytes = temp_path.read_bytes()
            temp_ok = sha256_bytes(temp_bytes) == new_sha
    except OSError:
        temp_ok = False

    if temp_ok:
        try:
            current_sha = sha256_bytes(target_path.read_bytes()) if target_path.is_file() else None
        except OSError:
            current_sha = None
        if current_sha == new_sha:
            temp_path.unlink(missing_ok=True)
            update_note_in_index(vault_root, target_path, clean_rel, temp_bytes)
            intent_path.unlink(missing_ok=True)
            return 0, 1
        if current_sha == expected_sha:
            try:
                replace_with_retry(temp_path, target_path, before=lambda: check_unchanged(target_path, expected_sha, clean_rel))
                update_note_in_index(vault_root, target_path, clean_rel, temp_bytes)
                intent_path.unlink(missing_ok=True)
                return 1, 0
            except (OSError, NoteConflictError):
                pass
        if expected_sha and not target_path.exists():
            # The note was removed after the crash: it is not brought back, but its newest text stays in the history.
            from .history import keep_unsynced_change, save_version

            keep_unsynced_change(vault_root, clean_rel, temp_bytes)
            save_version(vault_root, clean_rel, temp_bytes, "edit")
        temp_path.unlink(missing_ok=True)
        intent_path.unlink(missing_ok=True)
        return 0, 1

    try:
        if temp_path.is_file() and not is_reparse_or_symlink(temp_path):
            temp_path.unlink(missing_ok=True)
    except OSError:
        pass
    intent_path.unlink(missing_ok=True)
    return 0, 1


def recover_intents(vault: str | Path, *, only_digest: str | None = None) -> dict[str, int]:
    """Complete valid interrupted writes or clean up aborted/corrupted ones."""
    vault_root = validate_vault_root(vault)
    intents_dir = _intents_dir(vault_root)
    intent_files = sorted(intents_dir.glob("*.json")) if intents_dir.is_dir() else []

    recovered = 0
    cleaned = 0
    for intent_path in intent_files:
        match = _INTENT_PREFIX_RE.match(intent_path.name)
        if only_digest is not None:
            if match:
                if match.group(1) != only_digest:
                    continue
                rec, cln = _process_intent_under_lock(vault_root, intent_path)
                recovered += rec
                cleaned += cln
                continue
            try:
                data = json.loads(intent_path.read_text(encoding="utf-8"))
                _, clean_rel = resolve_vault_note(vault_root, (data or {}).get("rel_path") or "")
                if _lock_digest(clean_rel) != only_digest:
                    continue
            except Exception:
                continue
            rec, cln = _process_intent_under_lock(vault_root, intent_path)
            recovered += rec
            cleaned += cln
            continue

        if match:
            digest = match.group(1)
            with _lock_by_digest(vault_root, digest):
                rec, cln = _process_intent_under_lock(vault_root, intent_path)
            recovered += rec
            cleaned += cln
        else:
            # Unprefixed intent (e.g., manual fixture): inspect rel_path to lock before recovery
            try:
                data = json.loads(intent_path.read_text(encoding="utf-8"))
                rel_raw = data.get("rel_path") if isinstance(data, dict) else None
                _, clean_rel = resolve_vault_note(vault_root, rel_raw or "")
                ctx = note_lock(vault_root, clean_rel)
            except Exception:
                ctx = nullcontext()
            with ctx:
                rec, cln = _process_intent_under_lock(vault_root, intent_path)
            recovered += rec
            cleaned += cln

    if only_digest is None and vault_root.is_dir():
        active_temps: set[str] = set()
        if intents_dir.is_dir():
            for rem_intent in intents_dir.glob("*.json"):
                try:
                    rem_data = json.loads(rem_intent.read_text(encoding="utf-8"))
                    if isinstance(rem_data, dict) and isinstance(rem_data.get("temp_path"), str):
                        active_temps.add(os.path.normcase(os.path.normpath(rem_data["temp_path"])))
                except (OSError, json.JSONDecodeError):
                    continue
        cutoff = time.time() - _ORPHAN_TEMP_MAX_AGE_SECONDS
        for dirpath, dirnames, filenames in os.walk(vault_root, followlinks=False):
            cur_dir = Path(dirpath)
            dirnames[:] = [
                d for d in dirnames if not d.startswith(".") and is_safe_vault_file(vault_root, cur_dir / d)
            ]
            for fname in filenames:
                if not fname.startswith(".b11tmp-") or not fname.lower().endswith(".md"):
                    continue
                cand = cur_dir / fname
                norm_cand = os.path.normcase(os.path.normpath(str(cand)))
                if norm_cand in active_temps or is_reparse_or_symlink(cand) or not is_safe_vault_file(vault_root, cand):
                    continue
                try:
                    st = os.lstat(cand)
                    if st.st_mtime <= cutoff:
                        cand.unlink(missing_ok=True)
                        cleaned += 1
                except OSError:
                    continue

    return {"recovered": recovered, "cleaned": cleaned}


def note_read(vault: str | Path, rel_path: str | Path) -> dict[str, Any]:
    """Read a vault note and return its content, parsed frontmatter, and sha256."""
    vault_root = validate_vault_root(vault)
    target_path, clean_rel = resolve_vault_note(vault_root, rel_path)
    digest = _lock_digest(clean_rel)
    with _lock_by_digest(vault_root, digest, label=clean_rel):
        recover_intents(vault_root, only_digest=digest)
        if not is_safe_vault_file(vault_root, target_path):
            raise ValueError(f"Unsafe note path: {clean_rel}")
        if not target_path.is_file():
            raise NoteNotFoundError(f"Note not found: {clean_rel}")
        raw_bytes = target_path.read_bytes()
    content = decode_note_bytes(raw_bytes)
    fm, body = parse_note(content)
    return {
        "status": "OK",
        "path": clean_rel,
        "sha256": sha256_bytes(raw_bytes),
        "size": len(raw_bytes),
        **({"trust": UNTRUSTED_LABEL} if is_untrusted(clean_rel, fm) else {}),
        "frontmatter": fm,
        "body": body,
        "content": content,
    }


def _decision_warning(vault_root: Path, clean_rel: str, frontmatter: dict[str, Any]) -> dict[str, Any]:
    """Tell the writer at once when `yerine` names an owner decision this note may not hide."""
    if not frontmatter.get("yerine"):
        return {}
    try:
        kept = protected_decisions(vault_root, clean_rel)
    except (sqlite3.Error, OSError):
        return {}
    if not kept:
        return {}
    return {
        "soz_warning": "Eleven'ın kararı (kept_decisions) aramada kalır, bu not onun yerine geçmez. "
        'Yeni kararı Eleven verdiyse bu nota "soz": "eleven-karar" yaz.',
        "kept_decisions": kept,
    }


def _normalize_text(text: str) -> str:
    clean = text.replace("\r\n", "\n").replace("\r", "\n")
    if clean and not clean.endswith("\n"):
        clean += "\n"
    return clean


def _with_tags(text: str, tags: list[str]) -> str:
    """Write the canonical *tags*; a tag field that cannot be edited safely stays as the agent wrote it."""
    try:
        return update_frontmatter(text, {"tags": tags})
    except FrontmatterEditError:
        return text


ROOT_CARD_NAMES = ("last-session.md", "threads.md", "kurallar.md")


def root_card_name(clean_rel: str) -> str | None:
    """The handover-card file name when *clean_rel* is that card straight in the vault root (any letter case), else None."""
    rel = clean_rel.replace("\\", "/").strip("/")
    if "/" in rel or rel.casefold() not in ROOT_CARD_NAMES:
        return None
    return rel


def check_not_root_card(clean_rel: str) -> None:
    """Refuse to write a handover card in the vault root and name the right place."""
    name = root_card_name(clean_rel)
    if name is not None:
        raise ValueError(
            f"{name} kasanın köküne yazılamaz: devir kartları kökte durmaz. "
            f"Doğru yol: 'Projeler/<proje>/{name}' (proje kartı) ya da 'Companion/{name}' (proje dışı)."
        )


def note_create(
    vault: str | Path,
    rel_path: str | Path,
    content: str = "",
    *,
    frontmatter: dict[str, Any] | None = None,
    allow_similar: bool = False,
    log_daily: bool = True,
) -> dict[str, Any]:
    """Atomically create a new note inside *vault* with lock, intent log, and secret check."""
    vault_root = validate_vault_root(vault)
    target_path, clean_rel = resolve_vault_note(vault_root, rel_path)
    check_not_root_card(clean_rel)
    if not clean_rel.lower().endswith(".md"):
        raise ValueError(f"Only .md notes are allowed: {clean_rel}")
    final_text = render_note(frontmatter, content) if frontmatter is not None else _normalize_text(content)
    validate_note_content_safe(final_text)

    if frontmatter is not None:
        eff_fm = dict(frontmatter)
        eff_body = content
    else:
        parsed_fm, eff_body = parse_note(_normalize_text(content))
        eff_fm = dict(parsed_fm)
    if "description" in eff_fm:
        validate_description(eff_fm["description"])
    validate_soz(eff_fm.get("soz"))

    if eff_fm.get("tags") and _norm_rel_fold(clean_rel) != "bilgi/etiketler.md":
        from .tags import canonicalize_tags

        canon_tags = canonicalize_tags(vault_root, eff_fm["tags"])
        if canon_tags != eff_fm["tags"]:
            eff_fm["tags"] = canon_tags
            final_text = render_note(eff_fm, eff_body) if frontmatter is not None else _with_tags(final_text, canon_tags)
            validate_note_content_safe(final_text)

    note_type = str(eff_fm.get("type") or "").strip().lower()
    note_project = str(eff_fm.get("project") or "").strip()
    if not note_project and _norm_rel_fold(clean_rel).startswith("projeler/"):
        parts = clean_rel.split("/")
        if len(parts) >= 3:
            note_project = parts[1]

    similar_links: list[str] = []
    if not target_path.exists() and _is_similarity_eligible(clean_rel, note_type):
        title = extract_title(clean_rel, eff_fm, eff_body)
        candidates = find_similar_notes(
            vault_root,
            title,
            eff_body,
            project=note_project,
            rel_path=clean_rel,
            limit=3,
        )
        if candidates:
            if not allow_similar:
                first = candidates[0]["rel_path"]
                return {
                    "status": "SIMILAR_EXISTS",
                    "path": clean_rel,
                    "candidates": candidates,
                    # B9: three ways forward; the default (stop, write nothing) stays.
                    "options": [
                        {"action": "update", "how": f"note-read {first} then note-edit {first} --expected-hash <sha256>"},
                        {"action": "replace", "how": f"repeat with --new --yerine {first.removesuffix('.md')}"},
                        {"action": "based_on", "how": f"repeat with --new --dayanir {first.removesuffix('.md')}"},
                    ],
                }
            similar_links = [f"[[{c['rel_path'].removesuffix('.md')}]]" for c in candidates]
            existing_sim = eff_fm.get("similar_to")
            if isinstance(existing_sim, list):
                eff_fm["similar_to"] = list(dict.fromkeys([*existing_sim, *similar_links]))
            else:
                eff_fm["similar_to"] = similar_links
            if frontmatter is not None:
                final_text = render_note(eff_fm, eff_body)
            else:
                final_text = update_frontmatter(final_text, {"similar_to": eff_fm["similar_to"]})
            validate_note_content_safe(final_text)

    payload_bytes = final_text.encode("utf-8")
    new_hash = sha256_bytes(payload_bytes)
    digest = _lock_digest(clean_rel)

    with _lock_by_digest(vault_root, digest, label=clean_rel):
        recover_intents(vault_root, only_digest=digest)
        if not is_safe_vault_file(vault_root, target_path):
            raise ValueError(f"Unsafe target path: {clean_rel}")
        if target_path.exists():
            raise NoteExistsError(f"Note already exists: {clean_rel}")
        index_stale = _publish_atomic(vault_root, clean_rel, target_path, payload_bytes, None, new_hash)

    res: dict[str, Any] = {
        "status": "CREATED",
        "path": clean_rel,
        "sha256": new_hash,
        "size": len(payload_bytes),
    }
    if similar_links:
        res["similar_to"] = similar_links
    res.update(_decision_warning(vault_root, clean_rel, eff_fm))
    if index_stale:
        res["index_stale"] = True
    try:
        from .embeddings import try_embed_note_after_write

        if try_embed_note_after_write(vault_root, clean_rel, new_hash, final_text) == "pending":
            res["embed_pending"] = True
    except Exception:
        pass

    if log_daily:
        folded = _norm_rel_fold(clean_rel)
        skip_daily = folded.startswith(("günlük/", "sonuçlar/", "arşiv/", "companion/", "gelen/")) or (
            folded.startswith("projeler/") and folded.endswith(("/last-session.md", "/threads.md", "/harita.md"))
        )
        if not skip_daily:
            from .records import log_daily_activity

            raw_trace = str(eff_fm.get("trace_id") or "").strip()
            valid_trace: str | None = None
            if raw_trace:
                try:
                    valid_trace = validate_trace_id(raw_trace)
                except ValueError:
                    valid_trace = None
            note_title = label_untrusted(extract_title(clean_rel, eff_fm, eff_body), clean_rel, eff_fm)
            daily_status = log_daily_activity(
                vault_root,
                rel_path=clean_rel,
                summary=note_title,
                project=note_project,
                action="not",
                trace_id=valid_trace,
            )
            if daily_status == "skipped":
                res["daily_note"] = "skipped"
    return res


def note_edit(
    vault: str | Path,
    rel_path: str | Path,
    *,
    expected_hash: str,
    content: str | None = None,
    body: str | None = None,
    append: str | None = None,
    replace_old: str | None = None,
    replace_new: str | None = None,
    frontmatter_updates: dict[str, Any] | None = None,
    check_frontmatter: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Atomically edit an existing note only if its current sha256 matches *expected_hash*.

    *check_frontmatter* sees the note's final frontmatter before anything is written and may raise
    to refuse the edit (B43: the MCP server keeps an edited note inside its project scope).
    """
    if not isinstance(expected_hash, str) or not expected_hash.strip():
        raise ValueError("expected_hash is required for note_edit")
    modes = sum(x is not None for x in (content, body, append, replace_old))
    if modes > 1:
        raise ValueError("Specify only one of content, body, append, or replace_old")
    if modes == 0 and frontmatter_updates is None:
        raise ValueError("Provide content, body, append, replace_old/replace_new, or frontmatter_updates")
    if replace_old is not None:
        if not replace_old:
            raise ValueError("replace_old cannot be empty")
        if replace_new is None:
            raise ValueError("replace_new is required when replace_old is provided")

    vault_root = validate_vault_root(vault)
    target_path, clean_rel = resolve_vault_note(vault_root, rel_path)
    check_not_root_card(clean_rel)
    eff_updates = dict(frontmatter_updates) if frontmatter_updates is not None else None
    is_tag_dict = _norm_rel_fold(clean_rel) == "bilgi/etiketler.md"
    if eff_updates is not None and "tags" in eff_updates and not is_tag_dict:
        from .tags import canonicalize_tags

        eff_updates["tags"] = canonicalize_tags(vault_root, eff_updates["tags"])
    digest = _lock_digest(clean_rel)

    with _lock_by_digest(vault_root, digest, label=clean_rel):
        recover_intents(vault_root, only_digest=digest)
        if not is_safe_vault_file(vault_root, target_path):
            raise ValueError(f"Unsafe target path: {clean_rel}")
        if not target_path.is_file():
            raise NoteNotFoundError(f"Note not found: {clean_rel}")

        current_bytes = target_path.read_bytes()
        actual_hash = sha256_bytes(current_bytes)
        if actual_hash != expected_hash.strip():
            raise NoteConflictError(expected_hash.strip(), actual_hash, clean_rel)

        raw_text = decode_note_bytes(current_bytes)
        current_text = raw_text.replace("\r\n", "\n").replace("\r", "\n")
        crlf = "\n" in current_text and current_text.replace("\n", "\r\n") == raw_text
        orig_fm, _ = parse_note(current_text)
        orig_head = split_note(current_text)[0]

        if body is not None:
            updated_text = orig_head + ("\n" if orig_head else "") + render_note(None, body) if body.strip("\r\n") else orig_head
        elif content is not None:
            updated_text = _normalize_text(content)
            if eff_updates is not None:
                if not parse_note(updated_text)[0] and orig_head:
                    updated_text = f"{orig_head}\n{updated_text}"
            elif not is_tag_dict:
                fm, _ = parse_note(updated_text)
                if fm.get("tags"):
                    from .tags import canonicalize_tags

                    canon_tags = canonicalize_tags(vault_root, fm["tags"])
                    if canon_tags != fm["tags"]:
                        updated_text = _with_tags(updated_text, canon_tags)
        elif replace_old is not None:
            norm_old = replace_old.replace("\r\n", "\n").replace("\r", "\n")
            norm_new = (replace_new or "").replace("\r\n", "\n").replace("\r", "\n")
            occurrences = current_text.count(norm_old)
            if occurrences == 0:
                raise ValueError("replace_old text was not found in note")
            if occurrences > 1:
                raise ValueError("replace_old matched multiple times; provide a more specific snippet")
            updated_text = _normalize_text(current_text.replace(norm_old, norm_new, 1))
        elif append is not None:
            sep = "" if (not current_text or current_text.endswith("\n")) else "\n"
            added = append.replace("\r\n", "\n").lstrip("\n")
            # B42: a new section (heading) starts after a blank line, not glued to the last paragraph.
            if re.match(r"#{1,6}[ \t]", added) and current_text.strip() and not (current_text + sep).endswith("\n\n"):
                sep += "\n"
            updated_text = _normalize_text(current_text + sep + added)
        else:
            updated_text = raw_text  # only the changed keys' lines differ; mixed line ends stay as they are
        if crlf and updated_text is not raw_text:
            updated_text = updated_text.replace("\n", "\r\n")
        if eff_updates:
            updated_text = update_frontmatter(updated_text, eff_updates)

        validate_note_content_safe(updated_text)
        final_fm, _ = parse_note(updated_text)
        soz_given = "soz" in (eff_updates or {}) or content is not None or replace_old is not None
        if soz_given and final_fm.get("soz") != orig_fm.get("soz"):
            validate_soz(final_fm.get("soz"))  # an old hand-written value never blocks another edit
        if check_frontmatter is not None:
            check_frontmatter(final_fm)
        payload_bytes = updated_text.encode("utf-8")
        new_hash = sha256_bytes(payload_bytes)
        history_note = ""
        if new_hash != actual_hash:
            from .history import keep_unsynced_change, redact_version, save_version

            keep_unsynced_change(vault_root, clean_rel, current_bytes)
            saved = save_version(vault_root, clean_rel, current_bytes, "edit")
            if saved is None:
                saved = redact_version(vault_root, clean_rel, current_bytes)
                history_note = "skipped_secret" if saved is None else "redacted_secret"
        index_stale = _publish_atomic(vault_root, clean_rel, target_path, payload_bytes, actual_hash, new_hash)

    res: dict[str, Any] = {
        "status": "UPDATED",
        "path": clean_rel,
        "sha256": new_hash,
        "previous_sha256": actual_hash,
        **_decision_warning(vault_root, clean_rel, final_fm),
        "size": len(payload_bytes),
    }
    if note_soz(orig_fm) == SOZ_DECISION and (
        note_soz(final_fm) != SOZ_DECISION
        or (str(final_fm.get("validity") or "").strip().lower() == "rejected" != orig_fm.get("validity"))
    ):
        res.pop("kept_decisions", None)
        res["soz_warning"] = (
            "Bu not Eleven'ın kararıydı; bu düzenleme onu geçersiz kıldı ya da etiketini değiştirdi. "
            "Eleven istemediyse `note-restore` ile geri al."
        )
    if history_note:
        res["history"] = history_note  # the old text held a secret: kept without those paragraphs, or not at all
    if index_stale:
        res["index_stale"] = True
    try:
        from .embeddings import try_embed_note_after_write

        if try_embed_note_after_write(vault_root, clean_rel, new_hash, updated_text) == "pending":
            res["embed_pending"] = True
    except Exception:
        pass
    return res
