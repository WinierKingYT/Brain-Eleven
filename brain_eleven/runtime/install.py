"""Additive, reversible Claude Code hook & skill installer for Brain-Eleven v2."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
from typing import Any

from brain_eleven.infrastructure.locking import file_lock
from brain_eleven.vault.init_vault import init_vault
from brain_eleven.vault.paths import set_default_vault, state_dir_for_vault, validate_vault_root

EVENTS: tuple[str, ...] = (
    "SessionStart",
    "UserPromptSubmit",
    "PreCompact",
    "Stop",
    "SessionEnd",
    "SubagentStart",
    "PostToolUse",
    "UserPromptExpansion",
)
CLIENT_EVENTS: dict[str, tuple[str, ...]] = {"claude": EVENTS}
SKILLS: tuple[str, ...] = ("beyin", "beyin-doktor", "beyin-guncelle", "beyin-yakala")
SKILL_TEMPLATES = Path(__file__).resolve().parents[2] / "templates" / "claude" / "skills"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_json(path: Path, default: Any = None) -> Any:
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix="." + path.name, dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        Path(tmp_name).replace(path)
    finally:
        tmp = Path(tmp_name)
        if tmp.exists():
            tmp.unlink()


def hook_python() -> str:
    executable = Path(sys.executable).resolve()
    if os.name == "nt":
        win_exe = executable.with_name("pythonw.exe")
        if win_exe.is_file():
            return str(win_exe)
    return str(executable)


def hook_command(vault: str | Path, client: str, event: str) -> str:
    launcher = Path(__file__).with_name("launcher.py").resolve()
    args = [hook_python(), str(launcher), "--vault", str(Path(vault).resolve()), "--client", client, "--event", event]
    if os.name == "nt":
        return subprocess.list2cmdline(args)
    return shlex.join(args)


def render_skill(name: str, vault: str | Path) -> str:
    text = (SKILL_TEMPLATES / name / "SKILL.md").read_text(encoding="utf-8")
    repo_root = Path(__file__).resolve().parents[2].as_posix()
    return (
        text.replace("{{PYTHON}}", Path(sys.executable).as_posix())
        .replace("{{VAULT_PATH}}", str(Path(vault).resolve()))
        .replace("{{REPO_PATH}}", repo_root)
    )


def _write_owned(targets: dict[str, tuple[Path, str]], previous: dict[str, tuple[str | None, ...]]) -> tuple[dict[str, Any], list[str]]:
    written: dict[str, Any] = {}
    skipped: list[str] = []
    for name, (path, text) in targets.items():
        if path.exists():
            if path.is_dir():
                skipped.append(name)
                continue
            try:
                current = _sha(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                skipped.append(name)
                continue
            if current not in previous.get(name, ()) and current != _sha(text):
                skipped.append(name)
                continue
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
        written[name] = {"path": str(path), "sha256": _sha(text)}
    return written, skipped


def install_skills(vault: str | Path, home: str | Path | None, previous: dict[str, str | None]) -> tuple[dict[str, Any], list[str]]:
    root = (Path(home) if home else Path.home()) / ".claude" / "skills"
    return _write_owned(
        {name: (root / name / "SKILL.md", render_skill(name, vault)) for name in SKILLS},
        {name: (value,) for name, value in previous.items()},
    )


def uninstall_skills(recorded: dict[str, Any]) -> list[str]:
    removed: list[str] = []
    for name, item in (recorded or {}).items():
        path = Path(item["path"])
        try:
            if path.is_file() and _sha(path.read_text(encoding="utf-8")) == item["sha256"]:
                path.unlink()
                removed.append(name)
                try:
                    path.parent.rmdir()
                except OSError:
                    pass
        except OSError:
            continue
    return removed


def merge_hooks(document: dict[str, Any], additions: dict[str, Any], previous: dict[str, Any] | None = None) -> dict[str, Any]:
    value = deepcopy(document)
    hooks = value.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("Client hooks must be an object")
    for event in EVENTS:
        entries = hooks.setdefault(event, [])
        if not isinstance(entries, list):
            raise ValueError("Client hook event must be a list")
        old = (previous or {}).get(event)
        if old:
            entries[:] = [entry for entry in entries if entry != old]
        addition = additions.get(event)
        if addition and addition not in entries:
            entries.append(deepcopy(addition))
        if not entries:
            hooks.pop(event, None)
    return value


def client_paths(home: str | Path | None = None) -> dict[str, Path]:
    home_root = Path(home) if home else Path.home()
    return {"claude": home_root / ".claude" / "settings.json"}


def owned_entries(item: dict[str, Any]) -> list[dict[str, Any]]:
    history = list(item.get("owned_entries", []))
    if item.get("entries") and item["entries"] not in history:
        history.append(item["entries"])
    return history


def remove_owned(document: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    for entries in owned_entries(item):
        document = merge_hooks(document, {}, entries)
    return document


def client_file_state(path: str | Path) -> str:
    target = Path(path)
    if not target.exists():
        return "MISSING"
    try:
        raw = target.read_bytes()
    except OSError:
        return "INVALID_JSON"
    if raw.startswith(b"\xef\xbb\xbf"):
        return "BOM"
    try:
        json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return "INVALID_JSON"
    return "OK"


def install(
    vault: str | Path,
    *,
    home: str | Path | None = None,
    clients: tuple[str, ...] = ("claude",),
    set_default: bool = True,
) -> dict[str, Any]:
    """Initialize v2 vault & out-of-vault state, then install Claude Code hooks and v2 skills."""
    vault_root = validate_vault_root(vault)
    for client in clients:
        if client not in CLIENT_EVENTS:
            raise ValueError(f"Unsupported client for v2 (Codex deferred to v2.x): {client}")

    paths = client_paths(home)
    before_docs: dict[str, dict[str, Any]] = {}
    for client in clients:
        before = _read_json(paths[client], {})
        if not isinstance(before, dict):
            raise ValueError("Invalid client configuration")
        before_docs[client] = before

    init_vault(vault_root)
    if set_default:
        set_default_vault(vault_root)

    state_dir = state_dir_for_vault(vault_root)
    state_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = state_dir / "installation.json"

    with file_lock(state_dir / "install"):
        manifest = _read_json(manifest_path, {"clients": {}, "skills": {}})
        if not isinstance(manifest, dict):
            manifest = {"clients": {}, "skills": {}}
        manifest.setdefault("clients", {})
        manifest.setdefault("skills", {})

        plans = []
        launcher_path = str(Path(__file__).with_name("launcher.py").resolve())
        for client in clients:
            path = paths[client]
            before = before_docs[client]
            if path.is_file():
                before = _read_json(path, {})
                if not isinstance(before, dict):
                    raise ValueError("Invalid client configuration")
            additions: dict[str, Any] = {}
            for event in CLIENT_EVENTS[client]:
                additions[event] = {
                    "hooks": [
                        {
                            "type": "command",
                            "command": hook_python(),
                            "args": [launcher_path, "--vault", str(vault_root), "--client", client, "--event", event],
                            "timeout": 3,
                        }
                    ]
                }
            additions["PostToolUse"]["matcher"] = "Skill"
            old = manifest["clients"].get(client, {})
            cleaned = remove_owned(before, old)
            plans.append((client, path, before, additions, merge_hooks(cleaned, additions)))

        for client, path, before, entries, after in plans:
            prior = manifest["clients"].get(client, {})
            history = owned_entries(prior)
            if entries not in history:
                history.append(entries)
            manifest["clients"][client] = {
                "path": str(path),
                "entries": entries,
                "owned_entries": history,
                "original": prior.get("original", before),
                "installed_at": _utc_now(),
            }
            _write_json(manifest_path, manifest)
            with file_lock(path):
                current = _read_json(path, {})
                if current != before:
                    raise ValueError("Client settings changed during installation; retry")
                _write_json(path, after)
            manifest["clients"][client]["owned_entries"] = [entries]
            _write_json(manifest_path, manifest)

        skills: dict[str, Any] = {}
        skipped: list[str] = []
        if "claude" in clients:
            previous = {name: item.get("sha256") for name, item in (manifest.get("skills") or {}).items() if isinstance(item, dict)}
            skills, skipped = install_skills(vault_root, home, previous)
            manifest["skills"] = {**(manifest.get("skills") or {}), **skills}
            _write_json(manifest_path, manifest)

    return {
        "status": "INSTALLED",
        "version": "2.0.0-dev",
        "vault": str(vault_root),
        "state_dir": str(state_dir),
        "clients": list(clients),
        "hook_trust": "CLIENT_REVIEW_REQUIRED",
        "skills": sorted(skills),
        "skills_skipped_modified": skipped,
    }


def uninstall(vault: str | Path, *, home: str | Path | None = None) -> dict[str, Any]:
    """Remove only Brain-Eleven-owned hooks and unmodified skills; preserve vault notes."""
    vault_root = validate_vault_root(vault)
    state_dir = state_dir_for_vault(vault_root)
    manifest_path = state_dir / "installation.json"
    if not state_dir.is_dir() or not manifest_path.is_file():
        return {"status": "UNINSTALLED", "vault_notes": "PRESERVED"}

    with file_lock(state_dir / "install"):
        manifest = _read_json(manifest_path, {"clients": {}, "skills": {}})
        for client, item in (manifest.get("clients") or {}).items():
            target_path = Path(item["path"]) if isinstance(item, dict) and item.get("path") else client_paths(home).get(client)
            if not target_path or not target_path.is_file():
                continue
            with file_lock(target_path):
                current = _read_json(target_path, {})
                restored = remove_owned(current, item)
                _write_json(target_path, restored)
        uninstall_skills(manifest.get("skills") or {})
        _write_json(manifest_path, {"clients": {}, "skills": {}, "uninstalled_at": _utc_now()})

    return {"status": "UNINSTALLED", "vault_notes": "PRESERVED"}


def doctor(vault: str | Path, *, home: str | Path | None = None) -> dict[str, Any]:
    """Run v2 vault, index, quality, and Claude Code installation diagnostics."""
    from brain_eleven.vault.doctor import doctor as vault_doctor

    return vault_doctor(vault, home=home)
