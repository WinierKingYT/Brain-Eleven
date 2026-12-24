"""Antigravity hook adapter: maps Antigravity hook input to the existing Brain-Eleven hooks (stdlib only)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from brain_eleven.vault import hooks as _hooks
from brain_eleven.vault.paths import is_v2_vault

CLIENT = "antigravity"
RECEIPT_LINE = "Bu oturum Antigravity'de: iş sonucunu `receipt ... --client antigravity` ile yaz."


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _base_payload(payload: dict) -> dict[str, Any]:
    cwd = _text(payload.get("cwd"))
    if not cwd:
        paths = payload.get("workspacePaths")
        if isinstance(paths, list) and paths and isinstance(paths[0], str):
            cwd = paths[0].strip()
    # transcript_path is deliberately not passed: the format differs from Claude's.
    return {"session_id": _text(payload.get("conversationId")), "cwd": cwd}


def _wrap(text: str) -> dict:
    if not text:
        return {}
    return {"injectSteps": [{"systemMessage": {"systemMessage": text}}]}


def _context_of(result: Any) -> str:
    if not isinstance(result, dict):
        return ""
    out = result.get("hookSpecificOutput")
    if isinstance(out, dict):
        ctx = out.get("additionalContext")
        if isinstance(ctx, str):
            return ctx
    return ""


def run(vault: str | Path, event: str, payload: Any) -> dict:
    """Translate one Antigravity hook call; never raises, returns {} when there is nothing to say."""
    try:
        if not isinstance(payload, dict):
            return {}
        if event == "Stop":
            return {"decision": "stop"}
        if event == "SessionStart":
            data = _base_payload(payload)
            data["source"] = "startup"
            ctx = _context_of(_hooks.dispatch_hook(vault, CLIENT, "SessionStart", data))
            if not ctx and not is_v2_vault(vault):
                return {}
            return _wrap((ctx.rstrip() + "\n" if ctx else "") + RECEIPT_LINE)
        if event == "PreInvocation":
            num = payload.get("invocationNum")
            if isinstance(num, bool) or not isinstance(num, int) or num != 0:
                return {}
            data = _base_payload(payload)
            data["prompt"] = payload.get("lastUserInput") if isinstance(payload.get("lastUserInput"), str) else ""
            return _wrap(_context_of(_hooks.dispatch_hook(vault, CLIENT, "UserPromptSubmit", data)))
    except Exception:
        return {}
    return {}


# --- install / uninstall of ~/.gemini/config/hooks.json (only our own "brain-eleven" entry) ---

ENTRY_NAME = "brain-eleven"
HOOK_EVENTS = ("SessionStart", "PreInvocation", "Stop")
HOOK_TIMEOUT_S = 10


def hooks_path(home: str | Path | None = None) -> Path:
    return (Path(home) if home else Path.home()) / ".gemini" / "config" / "hooks.json"


def _command(vault: str | Path, event: str, python: str | None = None) -> str:
    import os

    from brain_eleven.runtime.install import hook_command

    cmd = hook_command(vault, CLIENT, event, python)
    if os.name != "nt":
        return cmd
    # cmd.exe /c drops the first and last quote of a line that starts with a quote; a harmless prefix prevents that.
    return f"cmd.exe /c if 1==1 {cmd}" if cmd.startswith('"') else f"cmd.exe /c {cmd}"


def _vault_of(hook: Any) -> str | None:
    """The vault a hook command of ours points to, None for any other hook."""
    import os
    import re
    import shlex

    command = hook.get("command") if isinstance(hook, dict) else None
    if not isinstance(command, str) or "launcher.py" not in command:
        return None
    if os.name == "nt":
        match = re.search(rf'--vault (.+?) --client {CLIENT} --event ', command.replace('"', ""))
        return match.group(1) if match else None
    try:
        args = shlex.split(command)
        return args[args.index("--vault") + 1] if CLIENT in args else None
    except (ValueError, IndexError):
        return None


def _works(command: Any, vault: str | Path, event: str) -> bool:
    """True when *command* is what install would write, whichever existing Python it names."""
    import os
    import shlex

    if not isinstance(command, str):
        return False
    if os.name == "nt":
        launcher = Path(__file__).resolve().with_name("launcher.py")
        head = command.replace('"', "").partition(f" {launcher} ")[0]
        python = head.removeprefix("cmd.exe /c ").removeprefix("if 1==1 ")
    else:
        try:
            python = shlex.split(command)[0]
        except (ValueError, IndexError):
            return False
    return Path(python).is_file() and command == _command(vault, event, python)


def _merged_entry(old: Any, vault: str | Path) -> dict[str, Any]:
    """Our entry with fresh commands; fields and hooks the user added to it (``enabled: false``) stay."""
    entry = dict(old) if isinstance(old, dict) else {}
    for event in HOOK_EVENTS:
        hooks = entry.get(event) if isinstance(entry.get(event), list) else []
        ours = next((h for h in hooks if _vault_of(h) is not None), {})
        fresh = {**ours, "type": "command", "command": _command(vault, event), "timeout": HOOK_TIMEOUT_S}
        entry[event] = [fresh, *(h for h in hooks if _vault_of(h) is None)]
    return entry


def _vaults_of(entry: Any) -> set[str]:
    import os

    lists = [hooks for hooks in entry.values() if isinstance(hooks, list)] if isinstance(entry, dict) else []
    return {os.path.normcase(v) for hooks in lists for v in map(_vault_of, hooks) if v is not None}


def _belongs_to(entry: Any, vault: str | Path) -> bool:
    import os

    return os.path.normcase(str(Path(vault).resolve())) in _vaults_of(entry)


def entry_state(vault: str | Path, *, home: str | Path | None = None) -> str:
    """eksik | kurulu | kapali (user set ``enabled: false``) | baska_kasa | bozuk | dosya_bozuk (file unreadable)."""
    try:
        doc = load_hooks(home)
    except (OSError, ValueError):
        return "dosya_bozuk"
    if ENTRY_NAME not in doc:
        return "eksik"
    entry = doc[ENTRY_NAME]
    if _vaults_of(entry) and not _belongs_to(entry, vault):
        return "baska_kasa"
    if isinstance(entry, dict) and entry.get("enabled") is False:
        return "kapali"
    for event in HOOK_EVENTS:
        hooks = entry.get(event) if isinstance(entry, dict) else None
        commands = [h.get("command") for h in hooks if isinstance(h, dict)] if isinstance(hooks, list) else []
        if not any(_works(c, vault, event) for c in commands):
            return "bozuk"
    return "kurulu"


def in_use(home: str | Path | None = None) -> bool:
    """Antigravity keeps ``antigravity*`` folders in ~/.gemini; the folder itself also belongs to the Gemini CLI."""
    return any(p.is_dir() for p in hooks_path(home).parent.parent.glob("antigravity*"))


def _load(path: Path) -> dict[str, Any]:
    import json

    if not path.is_file():
        return {}
    doc = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(doc, dict):
        raise ValueError("Invalid Antigravity hooks configuration")
    return doc


def load_hooks(home: str | Path | None = None) -> dict[str, Any]:
    """Read the client's hooks file; raises ValueError when it is empty or not a JSON object."""
    return _load(hooks_path(home))


def _save(path: Path, doc: dict[str, Any]) -> str | None:
    """Back up the existing file, then write atomically. Returns the backup path (None for a new file)."""
    import json
    import os
    import shutil
    import tempfile
    from datetime import datetime, timezone

    path.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if path.is_file():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup = path.with_name(f"{path.name}.brain-eleven-{stamp}.bak")
        shutil.copy2(path, backup)
    fd, tmp_name = tempfile.mkstemp(prefix="." + path.name, dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(doc, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        Path(tmp_name).replace(path)
    finally:
        if Path(tmp_name).exists():
            Path(tmp_name).unlink()
    return str(backup) if backup else None


def install_hooks(vault: str | Path, *, home: str | Path | None = None) -> dict[str, Any]:
    path = hooks_path(home)
    doc = _load(path)
    new = {**doc, ENTRY_NAME: _merged_entry(doc.get(ENTRY_NAME), vault)}
    disabled = new[ENTRY_NAME].get("enabled") is False
    note = {"uyari": "Girdi hâlâ kapalı (enabled: false), hook çalışmaz; açmak için o alanı true yap."} if disabled else {}
    if new == doc:
        return {"client": CLIENT, "path": str(path), "status": "UNCHANGED", **note}
    backup = _save(path, new)
    return {"client": CLIENT, "path": str(path), "status": "INSTALLED", "backup": backup, **note}


def uninstall_hooks(vault: str | Path | None = None, *, home: str | Path | None = None) -> dict[str, Any]:
    """Remove our entry when it belongs to *vault* (any vault when None)."""
    path = hooks_path(home)
    doc = _load(path)
    if ENTRY_NAME not in doc:
        return {"client": CLIENT, "path": str(path), "status": "ABSENT"}
    if vault is not None and not _belongs_to(doc[ENTRY_NAME], vault):
        return {"client": CLIENT, "path": str(path), "status": "OTHER_VAULT"}
    backup = _save(path, {k: v for k, v in doc.items() if k != ENTRY_NAME})
    return {"client": CLIENT, "path": str(path), "status": "REMOVED", "backup": backup}
