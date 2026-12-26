"""Note history and reversible delete (AMAC.md: agents edit freely, every change can be undone).

Before a note is edited, deleted or restored, its exact bytes are copied to
``<state>/history/<note digest>/<version>.md``, outside the vault. ``meta.json`` in the same folder
holds the note path and the delete reasons. Changes made by hand in Obsidian are not seen as they
happen; the index holds each note as last seen, and the next sync saves that text when the file differs
or is gone. Steps between two syncs are not seen.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Callable
import uuid

from brain_eleven.runtime.path_safety import replace_with_retry

from .frontmatter import UNTRUSTED_LABEL, decode_note_bytes, extract_title, is_private, is_untrusted, parse_note
from .index import _norm_rel_fold, get_note_links, last_seen, sync_vault
from .paths import is_safe_vault_file, resolve_vault_note, state_dir_for_vault, validate_vault_root
from .writer import (
    NoteConflictError,
    NoteNotFoundError,
    VaultSafetyError,
    _lock_by_digest,
    _lock_digest,
    _mark_index_stale,
    _publish_atomic,
    check_unchanged,
    has_secret,
    recover_intents,
    sha256_bytes,
    validate_note_content_safe,
)

# Estimates: the newest versions all stay; older ones thin out to the first of each day, then expire.
KEEP_RECENT = 20
KEEP_DAYS = 180
_STALE_TMP_SECONDS = 3600
REDACTED_LINE = "[gizli bilgi içeren bölüm saklanmadı]"
_PRIVATE_KEY_BLOCK = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.DOTALL)
_VERSION_RE = re.compile(r"^(\d{20})-(edit|delete|restore)-([0-9a-f]{12})$")
# Files the hooks, search and tidy-up expect to exist.
_PROTECTED = {_norm_rel_fold(p) for p in ("Bilgi/index.md", "Bilgi/Etiketler.md", "Bilgi/Eşanlamlılar.md")}


def _history_dir(vault_root: Path, clean_rel: str) -> Path:
    return state_dir_for_vault(vault_root) / "history" / _lock_digest(clean_rel)


def _read_meta(folder: Path) -> dict[str, Any]:
    try:
        data = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_file(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}-{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        replace_with_retry(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _versions(folder: Path) -> list[tuple[int, str, str, Path]]:
    """Return ``(time_ns, action, sha12, path)``, oldest first."""
    out = []
    if folder.is_dir():
        for path in folder.glob("*.md"):
            match = _VERSION_RE.match(path.stem)
            if match:
                out.append((int(match.group(1)), match.group(2), match.group(3), path))
    return sorted(out)


def _utc(ns: int) -> datetime:
    return datetime.fromtimestamp(ns / 1_000_000_000, tz=timezone.utc)


def _prune(folder: Path) -> None:
    for tmp in folder.glob(".*.tmp"):  # left by a killed process
        try:
            if time.time() - tmp.stat().st_mtime > _STALE_TMP_SECONDS:
                tmp.unlink(missing_ok=True)
        except OSError:
            pass
    versions = _versions(folder)
    oldest_kept = datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)
    days: set[str] = set()
    for ns, action, _sha, path in versions[:-KEEP_RECENT]:
        if action == "delete":
            continue
        at = _utc(ns)
        day = at.strftime("%Y-%m-%d")
        if at >= oldest_kept and day not in days:
            days.add(day)
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def _redact(data: bytes) -> bytes | None:
    """Return the text without the paragraphs that hold a secret, or None when that is not safe.

    The whole paragraph goes, because a wrapped key continues on the next line. The frontmatter must
    come through unchanged: it says whether the note is private.
    """
    original = decode_note_bytes(data).replace("\r\n", "\n").replace("\r", "\n")
    text = _PRIVATE_KEY_BLOCK.sub(REDACTED_LINE, original)
    parts = re.split(r"(\n[ \t]*\n)", text)
    text = "".join(REDACTED_LINE if has_secret(part) else part for part in parts)
    if has_secret(text) or parse_note(text)[0] != parse_note(original)[0]:
        return None
    return text.encode("utf-8")


def merge_history(source: Path, target_root: Path) -> bool:
    """Copy saved versions from another state folder; whole files only, safe to repeat after an interruption."""
    carried = False
    for folder in source.iterdir():
        if not folder.is_dir():
            continue
        target = target_root / folder.name
        target.mkdir(parents=True, exist_ok=True)
        for _ns, _action, _sha, path in _versions(folder):
            if not (target / path.name).exists():
                _write_file(target / path.name, path.read_bytes())
                carried = True
        old, new = _read_meta(folder), _read_meta(target)
        merged = {**old, **new, "reasons": {**(old.get("reasons") or {}), **(new.get("reasons") or {})}}
        if merged != new and merged.get("path"):
            _write_file(target / "meta.json", (json.dumps(merged, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    return carried


def save_version(vault_root: Path, clean_rel: str, data: bytes, action: str, *, reason: str = "", at_ns: int | None = None) -> str | None:
    """Keep *data* as an old version; the caller holds the note's lock. Return its id.

    Returns ``None`` when the text holds a secret: keeping it would undo the edit that removes it.
    An edit may keep a copy without the secret paragraphs instead (``redact_version``).
    An OSError reaches the caller, so a note is never changed without its old version being safe.
    """
    if has_secret(decode_note_bytes(data)):
        return None
    folder = _history_dir(vault_root, clean_rel)
    folder.mkdir(parents=True, exist_ok=True)
    versions = _versions(folder)
    sha12 = sha256_bytes(data)[:12]
    if at_ns is None and versions and action == "edit" and versions[-1][1:3] == ("edit", sha12):
        return versions[-1][3].stem  # the edit after this copy was interrupted; the copy is still right
    ns = at_ns if at_ns is not None else max(time.time_ns(), versions[-1][0] + 1 if versions else 0)
    version = f"{ns:020d}-{action}-{sha12}"
    meta = _read_meta(folder)
    if meta.get("path") != clean_rel or reason:
        meta["path"] = clean_rel
        if reason:
            meta.setdefault("reasons", {})[version] = reason
        _write_file(folder / "meta.json", (json.dumps(meta, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    _write_file(folder / f"{version}.md", data)
    _prune(folder)
    return version


def newest_version_ns(vault_root: Path, clean_rel: str) -> int:
    versions = _versions(_history_dir(vault_root, clean_rel))
    return versions[-1][0] if versions else 0


def keep_outside_change(vault_root: Path, clean_rel: str, data: bytes, seen_ns: int, *, deleted: bool = False) -> None:
    """Save the text a note had at *seen_ns*, before it was changed or deleted outside Brain-Eleven.

    A version of that text saved since then means a writer of ours did it. The copy goes before the versions
    saved since, so the newest version stays the text before the last change.
    """
    kept: bytes | None = _redact(data) if has_secret(decode_note_bytes(data)) else data
    if kept is None:
        return
    since = [v for v in _versions(_history_dir(vault_root, clean_rel)) if v[0] >= seen_ns]
    if {sha256_bytes(data)[:12], sha256_bytes(kept)[:12]} & {v[2] for v in since}:
        return
    action, what = ("delete", "silindi") if deleted else ("edit", "değişti")
    reason = f"Brain-Eleven dışında {what} (Obsidian ya da başka program)"
    save_version(vault_root, clean_rel, kept, action, reason=reason, at_ns=since[0][0] - 1 if since else None)


def keep_unsynced_change(vault_root: Path, clean_rel: str, current: bytes) -> None:
    """Before our own change: the text from before a hand change that no sync has seen yet."""
    seen = last_seen(vault_root, clean_rel)
    if seen is not None and seen[0] != current:
        keep_outside_change(vault_root, clean_rel, *seen)


def redact_version(vault_root: Path, clean_rel: str, data: bytes) -> str | None:
    """Save the old text of an edit without its secret paragraphs, so a false alarm does not lose the whole note."""
    cleaned = _redact(data)
    return save_version(vault_root, clean_rel, cleaned, "edit") if cleaned is not None else None


def _load(item: tuple[int, str, str, Path]) -> bytes:
    data = item[3].read_bytes()
    if sha256_bytes(data)[:12] != item[2]:
        raise ValueError(f"Saved version is damaged and was not used: {item[3].stem}")
    return data


def _entry(item: tuple[int, str, str, Path], meta: dict[str, Any]) -> dict[str, Any]:
    ns, action, _sha, path = item
    entry: dict[str, Any] = {"version": path.stem, "saved_at": _utc(ns).isoformat(), "before": action, "size": path.stat().st_size}
    reason = (meta.get("reasons") or {}).get(path.stem)
    if reason:
        entry["reason"] = reason
    return entry


def _pick(folder: Path, clean_rel: str, version: str | None) -> tuple[int, str, str, Path]:
    versions = _versions(folder)
    if not versions:
        raise NoteNotFoundError(f"No saved version of {clean_rel}")
    if version is None:
        return versions[-1]
    for item in versions:
        if item[3].stem == version:
            return item
    raise ValueError(f"Unknown version for {clean_rel}: {version}")


def note_history(vault: str | Path, rel_path: str | Path, *, sync: bool = True) -> dict[str, Any]:
    """List the saved versions of one note, newest first; ``sync=False`` when the caller has just synced."""
    vault_root = validate_vault_root(vault)
    target_path, clean_rel = resolve_vault_note(vault_root, rel_path)
    if sync:
        _resync(vault_root)
    folder = _history_dir(vault_root, clean_rel)
    meta = _read_meta(folder)
    return {
        "status": "OK",
        "path": clean_rel,
        "exists": target_path.is_file(),
        "versions": [_entry(item, meta) for item in reversed(_versions(folder))],
    }


def note_version_read(vault: str | Path, rel_path: str | Path, version: str | None = None) -> dict[str, Any]:
    """Return the content of one saved version (default: the newest)."""
    vault_root = validate_vault_root(vault)
    _, clean_rel = resolve_vault_note(vault_root, rel_path)
    folder = _history_dir(vault_root, clean_rel)
    item = _pick(folder, clean_rel, version)
    data = _load(item)
    content = decode_note_bytes(data)
    frontmatter, _ = parse_note(content)
    return {
        "status": "OK",
        "path": clean_rel,
        **_entry(item, _read_meta(folder)),
        "sha256": sha256_bytes(data),
        **({"trust": UNTRUSTED_LABEL} if is_untrusted(clean_rel, frontmatter) else {}),
        "frontmatter": frontmatter if isinstance(frontmatter, dict) else {},
        "content": content,
    }


def deleted_notes(vault: str | Path) -> dict[str, Any]:
    """List notes that are gone from the vault but can be restored, last removed first."""
    vault_root = validate_vault_root(vault)
    _resync(vault_root)
    root = state_dir_for_vault(vault_root) / "history"
    found = []
    for folder in root.iterdir() if root.is_dir() else ():
        meta = _read_meta(folder)
        versions = _versions(folder)
        if not versions or not isinstance(meta.get("path"), str):
            continue
        try:
            target_path, clean_rel = resolve_vault_note(vault_root, meta["path"])
        except ValueError:
            continue
        if not target_path.exists():
            found.append((versions[-1][0], {"path": clean_rel, **_entry(versions[-1], meta)}))
    return {"status": "OK", "deleted": [entry for _, entry in sorted(found, key=lambda f: f[0], reverse=True)]}


def note_delete(vault: str | Path, rel_path: str | Path, *, expected_hash: str, reason: str) -> dict[str, Any]:
    """Remove a note if its sha256 matches *expected_hash*; ``note_restore`` brings it back."""
    clean_reason = " ".join(str(reason or "").split())[:300]
    if not clean_reason:
        raise ValueError("reason is required for note_delete")
    if not isinstance(expected_hash, str) or not expected_hash.strip():
        raise ValueError("expected_hash is required for note_delete")
    validate_note_content_safe(clean_reason)
    vault_root = validate_vault_root(vault)
    target_path, clean_rel = resolve_vault_note(vault_root, rel_path)
    folded = _norm_rel_fold(clean_rel)
    if not folded.endswith(".md"):
        raise ValueError(f"Only .md notes can be deleted: {clean_rel}")
    if folded.startswith("companion/") or folded in _PROTECTED:
        raise ValueError(f"This note is part of the vault layout and cannot be deleted; edit it instead: {clean_rel}")
    try:
        links = get_note_links(vault_root, clean_rel)
        # Daily log lines keep mentioning a removed note; that is history, not a link to repair.
        sources = {str(b["src_rel"]) for b in links["backlinks"]}
        backlinks = sorted(s for s in sources if not _norm_rel_fold(s).startswith(("günlük/", "arşiv/")))
    except Exception:
        backlinks = []

    digest = _lock_digest(clean_rel)
    with _lock_by_digest(vault_root, digest, label=clean_rel):
        recover_intents(vault_root, only_digest=digest)
        if not is_safe_vault_file(vault_root, target_path):
            raise ValueError(f"Unsafe target path: {clean_rel}")
        if not target_path.is_file():
            raise NoteNotFoundError(f"Note not found: {clean_rel}")
        data = target_path.read_bytes()
        actual = sha256_bytes(data)
        if actual != expected_hash.strip():
            raise NoteConflictError(expected_hash.strip(), actual, clean_rel)
        keep_unsynced_change(vault_root, clean_rel, data)
        version = save_version(vault_root, clean_rel, data, "delete", reason=clean_reason)
        if version is None:
            raise VaultSafetyError("Note holds a secret, so no copy can be kept; remove the secret first, then delete")
        try:
            _unlink_with_retry(target_path, lambda: check_unchanged(target_path, actual, clean_rel))
        except (NoteConflictError, OSError):
            # Still there: nothing was deleted, so drop the "delete" copy. Gone (removed by Obsidian or
            # a sync tool meanwhile): this copy may be the only one left, so keep it.
            if target_path.exists():
                (_history_dir(vault_root, clean_rel) / f"{version}.md").unlink(missing_ok=True)
                raise

    res: dict[str, Any] = {"status": "DELETED", "path": clean_rel, "version": version, "reason": clean_reason}
    if backlinks:
        res["backlinks"] = backlinks  # these notes now point to a missing note
    if not _resync(vault_root):
        res["index_stale"] = True
    _log(vault_root, clean_rel, data, "silindi", clean_reason)
    return res


def note_restore(vault: str | Path, rel_path: str | Path, version: str | None = None) -> dict[str, Any]:
    """Bring back a saved version (default: the newest). The current text is saved first, so this can be undone too."""
    vault_root = validate_vault_root(vault)
    target_path, clean_rel = resolve_vault_note(vault_root, rel_path)
    _resync(vault_root)  # a hand change since the last sync is what the owner wants undone
    folder = _history_dir(vault_root, clean_rel)
    digest = _lock_digest(clean_rel)
    with _lock_by_digest(vault_root, digest, label=clean_rel):
        recover_intents(vault_root, only_digest=digest)
        if not is_safe_vault_file(vault_root, target_path):
            raise ValueError(f"Unsafe target path: {clean_rel}")
        current = target_path.read_bytes() if target_path.is_file() else None
        if current is not None:
            keep_unsynced_change(vault_root, clean_rel, current)
        item = _pick(folder, clean_rel, version)
        if version is None and current is not None:
            # A note that vanished for a while (moved folder, sync tool) has its present text as the newest version.
            now12 = sha256_bytes(current)[:12]
            item = next((v for v in reversed(_versions(folder)) if v[2] != now12), item)
        data = _load(item)
        validate_note_content_safe(decode_note_bytes(data))
        new_hash = sha256_bytes(data)
        res: dict[str, Any] = {"status": "RESTORED", "path": clean_rel, "version": item[3].stem, "sha256": new_hash}
        if current == data:
            return {**res, "status": "UNCHANGED"}
        old_hash = None
        if current is not None:
            old_hash = sha256_bytes(current)
            res["previous_sha256"] = old_hash
            saved = save_version(vault_root, clean_rel, current, "restore")
            if saved is None:
                raise VaultSafetyError("The current text holds a secret, so no copy can be kept; remove the secret first")
            res["undo_version"] = saved
        stale = _publish_atomic(vault_root, clean_rel, target_path, data, old_hash, new_hash)
    if stale:
        res["index_stale"] = True
    try:
        from .embeddings import try_embed_note_after_write

        try_embed_note_after_write(vault_root, clean_rel, new_hash, decode_note_bytes(data))
    except Exception:
        pass
    _log(vault_root, clean_rel, data, "geri alındı", "")
    return res


def _unlink_with_retry(path: Path, before: Callable[[], None], timeout: float = 2.0) -> None:
    """Delete *path*, waiting out a short Windows sharing violation (antivirus, Obsidian); *before* runs ahead of every try."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            before()
            path.unlink()
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


def _resync(vault_root: Path) -> bool:
    try:
        sync_vault(vault_root)
        return True
    except Exception:
        _mark_index_stale(vault_root)
        return False


def _log(vault_root: Path, clean_rel: str, data: bytes, action: str, reason: str) -> None:
    """Add a Günlük line so the owner can see what was removed or brought back (not for private notes)."""
    try:
        from .records import log_daily_activity

        frontmatter, body = parse_note(decode_note_bytes(data))
        if is_private(frontmatter.get("visibility")):
            return
        title = extract_title(clean_rel, frontmatter, body)
        log_daily_activity(
            vault_root,
            rel_path=clean_rel,
            summary=f"{title}: {reason}" if reason else title,
            project=str(frontmatter.get("project") or ""),
            action=action,
        )
    except Exception:
        pass
