"""Additive, reversible Claude Code hook & skill installer for Brain-Eleven v2."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from typing import Any

from brain_eleven import __version__
from brain_eleven.infrastructure.locking import file_lock
from brain_eleven.vault.init_vault import init_vault
from brain_eleven.vault.paths import (
    get_default_vault,
    is_v2_vault,
    set_default_vault,
    state_dir_for_vault,
    validate_vault_root,
)

EVENTS: tuple[str, ...] = (
    "SessionStart",
    "UserPromptSubmit",
    "PreCompact",
    "Stop",
    "SessionEnd",
    "SubagentStart",
    "PostToolUse",
    "UserPromptExpansion",
    "InstructionsLoaded",
)
# B2: events that only count usage; they run async so they never delay the client.
ASYNC_EVENTS: frozenset[str] = frozenset({"InstructionsLoaded"})
# B12: Codex hook events (developers.openai.com/codex/hooks). No Skill/InstructionsLoaded events there.
CODEX_EVENTS: tuple[str, ...] = (
    "SessionStart",
    "UserPromptSubmit",
    "SubagentStart",
    "PreCompact",
    "Stop",
    "SessionEnd",
)
CLIENT_EVENTS: dict[str, tuple[str, ...]] = {"claude": EVENTS, "codex": CODEX_EVENTS}
HOOK_TIMEOUT_S = 3  # Codex caps SessionEnd at 3 s; same value everywhere keeps entries uniform.
SKILLS: tuple[str, ...] = (
    "beyin",
    "beyin-derle",
    "beyin-doktor",
    "beyin-guncelle",
    "beyin-maden",
    "beyin-toparla",
    "beyin-yakala",
    # Short commands the owner types himself; hidden from the model (disable-model-invocation).
    "birlestir",
    "devam",
    "durum",
    "konus",
)
SHORT_COMMANDS: tuple[str, ...] = ("birlestir", "devam", "durum", "konus")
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


def hook_command(vault: str | Path, client: str, event: str, python: str | None = None) -> str:
    launcher = Path(__file__).with_name("launcher.py").resolve()
    args = [python or hook_python(), str(launcher), "--vault", str(Path(vault).resolve()), "--client", client, "--event", event]
    if os.name == "nt":
        # list2cmdline quotes only for spaces; cmd.exe also splits on & and friends.
        return " ".join(f'"{a}"' if re.search(r"[&|<>()^%!,;=']", a) and " " not in a else subprocess.list2cmdline([a]) for a in args)
    return shlex.join(args)


def render_skill(name: str, vault: str | Path) -> str:
    text = (SKILL_TEMPLATES / name / "SKILL.md").read_text(encoding="utf-8")
    repo_root = Path(__file__).resolve().parents[2].as_posix()
    return (
        text.replace("{{PYTHON}}", Path(sys.executable).as_posix())
        .replace("{{VAULT_PATH}}", str(Path(vault).resolve()))
        .replace("{{REPO_PATH}}", repo_root)
    )


def codex_skill_files(home: str | Path | None, vault: str | Path) -> dict[str, tuple[Path, str]]:
    """The same skills for Codex: read from ``~/.agents/skills``, typed as ``$name``, hidden by ``openai.yaml``, no ``$ARGUMENTS``."""
    root = (Path(home) if home else Path.home()) / ".agents" / "skills"
    targets: dict[str, tuple[Path, str]] = {}
    for name in SKILLS:
        text = render_skill(name, vault).replace("$ARGUMENTS", "(mesajın geri kalanı)")
        text = re.sub(r"^(?:disable-model-invocation|disallowed-tools): .*\n", "", text, flags=re.MULTILINE)
        text = re.sub(rf"(?<![\w/.~-])/(?={'|'.join(SHORT_COMMANDS)}\b)", "$", text)
        # Codex's sandbox may refuse to start Python; its MCP server runs outside the sandbox.
        text = text.rstrip("\n") + (
            "\n\n## Codex notu\n\n`brain_eleven` komutu çalışmazsa (`Erişim engellendi`) aynı işi `brain_eleven` MCP araçlarıyla yap: "
            "`brain_context`, `brain_ask`, `brain_note_read`, `brain_note_edit`, `brain_learn`, `brain_receipt`, `brain_standard_list`, "
            "`brain_standard_load`. `recap` için projenin `NEXT.md` ve `Last-Session.md` dosyalarını oku. Karşılığı olmayan yazma komutunda dur, kullanıcıya söyle.\n"
        )
        if name in SHORT_COMMANDS:
            targets[f"codex/{name}/openai.yaml"] = (
                root / name / "agents" / "openai.yaml",
                "policy:\n  allow_implicit_invocation: false\n",
            )
        targets[f"codex/{name}"] = (root / name / "SKILL.md", text)
    return targets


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


def install_skills(
    vault: str | Path,
    home: str | Path | None,
    previous: dict[str, str | tuple[str | None, ...] | None],
) -> tuple[dict[str, Any], list[str]]:
    root = (Path(home) if home else Path.home()) / ".claude" / "skills"
    normalized = {name: (value if isinstance(value, tuple) else (value,)) for name, value in previous.items()}
    return _write_owned(
        {name: (root / name / "SKILL.md", render_skill(name, vault)) for name in SKILLS},
        normalized,
    )


def _load_legacy_v15_manifest(
    home: str | Path | None,
    legacy_manifest: str | Path | None = None,
) -> dict[str, Any]:
    """Load recorded hashes/entries from the previous v1.5 installation if present."""
    if legacy_manifest is not None:
        path = Path(legacy_manifest)
    elif home is None:
        path = Path(__file__).resolve().parents[2] / ".brain-eleven" / "runtime" / "installation.json"
    else:
        return {}
    try:
        data = _read_json(path, {})
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def uninstall_skills(recorded: dict[str, Any]) -> list[str]:
    removed: list[str] = []
    for name, item in (recorded or {}).items():
        path = Path(item["path"])
        try:
            owner = recorded.get(name.rpartition("/")[0]) if name.endswith("/openai.yaml") else None
            if owner and Path(owner["path"]).is_file() and _sha(Path(owner["path"]).read_text(encoding="utf-8")) != owner["sha256"]:
                continue  # that skill stays (another vault's or the owner's edit), so its setting stays too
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


def codex_home(home: str | Path | None = None) -> Path:
    """Codex config dir: ``<home>/.codex`` when *home* is given (tests), else ``$CODEX_HOME`` or ``~/.codex``."""
    if home:
        return Path(home) / ".codex"
    env = os.environ.get("CODEX_HOME", "").strip()
    return Path(env) if env else Path.home() / ".codex"


def client_paths(home: str | Path | None = None) -> dict[str, Path]:
    home_root = Path(home) if home else Path.home()
    return {"claude": home_root / ".claude" / "settings.json", "codex": codex_home(home) / "hooks.json"}


def _hook_entry(vault_root: Path, client: str, event: str, launcher_path: str) -> dict[str, Any]:
    if client == "codex":
        # Codex documents only `command` (+ Windows override), not `args`.
        handler: dict[str, Any] = {"type": "command", "command": hook_command(vault_root, client, event)}
        if os.name == "nt":
            handler["commandWindows"] = handler["command"]
        handler["timeout"] = HOOK_TIMEOUT_S
        return {"hooks": [handler]}
    return {
        "hooks": [
            {
                "type": "command",
                "command": hook_python(),
                "args": [launcher_path, "--vault", str(vault_root), "--client", client, "--event", event],
                "timeout": HOOK_TIMEOUT_S,
            }
        ]
    }


def owned_entries(item: dict[str, Any]) -> list[dict[str, Any]]:
    history = list(item.get("owned_entries", []))
    if item.get("entries") and item["entries"] not in history:
        history.append(item["entries"])
    return history


def remove_owned(document: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    for entries in owned_entries(item):
        document = merge_hooks(document, {}, entries)
    return document


def _own_hook_argv(handler: Any) -> list[str] | None:
    """``[python, launcher.py, vault, client]`` of a hook command written by :func:`_hook_entry`, else None."""
    command = handler.get("command") if isinstance(handler, dict) else None
    if not isinstance(command, str):
        return None
    if isinstance(handler.get("args"), list):
        argv = [command, *map(str, handler["args"])]
    elif os.name == "nt":
        # Older versions wrote PowerShell's form: & 'python' 'launcher.py' '--vault' ...
        parts = re.findall(r""""([^"]*)"|'((?:[^']|'')*)'|(\S+)""", command.removeprefix("& "))
        argv = [double or single.replace("''", "'") or plain for double, single, plain in parts]
    else:
        try:
            argv = shlex.split(command)
        except ValueError:
            return None
    if len(argv) < 6 or argv[2] != "--vault" or argv[4] != "--client":
        return None
    if Path(argv[1]).parts[-3:] != ("brain_eleven", "runtime", "launcher.py"):
        return None
    return [argv[0], argv[1], argv[3], argv[5]]


def _is_own_hook(handler: Any, vault: str | Path, client: str) -> bool:
    argv = _own_hook_argv(handler)
    return (
        argv is not None
        and argv[3] == client
        and os.path.normcase(str(Path(argv[2]).resolve())) == os.path.normcase(str(Path(vault).resolve()))
    )


def hook_can_run(entries: Any, vault: str | Path, client: str) -> bool:
    """True when an event's *entries* hold our hook for *vault* and its Python and launcher are still on disk."""
    return any(
        _is_own_hook(handler, vault, client) and all(shutil.which(p) or Path(p).is_file() for p in (_own_hook_argv(handler) or [])[:2])
        for entry in (entries if isinstance(entries, list) else [])
        if isinstance(entry, dict) and isinstance(entry.get("hooks"), list)
        for handler in entry["hooks"]
    )


def _drop_own_hooks(document: dict[str, Any], vault: str | Path, client: str) -> dict[str, Any]:
    """Remove this vault's hooks even when a field (``timeout``) was changed by hand; other hooks stay as they are."""
    value = deepcopy(document)
    hooks = value.get("hooks")
    for event, entries in list(hooks.items()) if isinstance(hooks, dict) else []:
        if not isinstance(entries, list):
            continue
        kept = []
        for entry in entries:
            handlers = entry.get("hooks") if isinstance(entry, dict) else None
            if isinstance(handlers, list) and any(_is_own_hook(h, vault, client) for h in handlers):
                entry["hooks"] = [h for h in handlers if not _is_own_hook(h, vault, client)]
                if not entry["hooks"]:
                    continue
            kept.append(entry)
        if kept:
            hooks[event] = kept
        elif entries:
            hooks.pop(event)
    return value


def _read_manifest(path: Path) -> tuple[dict[str, Any], bool]:
    """``(manifest, readable)``; damaged JSON counts as an empty manifest, a file that cannot be opened still raises."""
    try:
        manifest = _read_json(path, {})
    except ValueError:
        manifest = None
    readable = isinstance(manifest, dict)
    manifest = manifest if isinstance(manifest, dict) else {}
    for key in ("clients", "skills"):
        if not isinstance(manifest.get(key), dict):
            manifest[key] = {}
    return manifest, readable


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
    legacy_manifest: str | Path | None = None,
) -> dict[str, Any]:
    """Initialize v2 vault & out-of-vault state, then install Claude Code hooks and v2 skills."""
    vault_root = validate_vault_root(vault)
    want_antigravity = "antigravity" in clients
    clients = tuple(c for c in clients if c != "antigravity")
    for client in clients:
        if client not in CLIENT_EVENTS:
            raise ValueError(f"Unsupported client for v2: {client}")

    paths = client_paths(home)
    before_docs: dict[str, dict[str, Any]] = {}
    for client in clients:
        before = _read_json(paths[client], {})
        if not isinstance(before, dict):
            raise ValueError("Invalid client configuration")
        before_docs[client] = before

    if want_antigravity:
        from brain_eleven.runtime import antigravity_hook

        antigravity_hook.load_hooks(home)  # an unreadable file must stop the install before anything is written

    legacy = _load_legacy_v15_manifest(home, legacy_manifest)
    legacy_clients = legacy.get("clients") if isinstance(legacy.get("clients"), dict) else {}

    previous_vault, previous_manifest = _previous_install(vault_root) if set_default else (None, {})
    previous_clients = previous_manifest.get("clients") if isinstance(previous_manifest.get("clients"), dict) else {}

    init_vault(vault_root)
    state_dir = state_dir_for_vault(vault_root)
    state_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = state_dir / "installation.json"
    # Carry before the new default is written: if this is interrupted, the next install finds the old vault again.
    projects_carried = _carry_project_registry(previous_vault, state_dir) if previous_vault is not None else False
    history_carried = _carry_note_history(previous_vault, state_dir) if previous_vault is not None else False
    if set_default:
        set_default_vault(vault_root)

    # B16: vectors turn themselves on when local Ollama has the model; an earlier choice is kept.
    from brain_eleven.vault.embeddings import ensure_auto_embed_config

    embed_setup = ensure_auto_embed_config(vault_root)

    with file_lock(state_dir / "install"):
        manifest, _ = _read_manifest(manifest_path)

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
                additions[event] = _hook_entry(vault_root, client, event, launcher_path)
            if "PostToolUse" in additions:
                additions["PostToolUse"]["matcher"] = "Skill"
            for event in ASYNC_EVENTS:
                if event in additions:
                    additions[event]["hooks"][0]["async"] = True
            old = manifest["clients"].get(client, {})
            cleaned = _drop_own_hooks(remove_owned(before, old), vault_root, client)
            # B53: the hooks of the vault installed before this one (now moved or replaced) go, not stay twice.
            previous_client = previous_clients.get(client)
            if isinstance(previous_client, dict):
                cleaned = remove_owned(cleaned, previous_client)
            legacy_client = legacy_clients.get(client)
            if isinstance(legacy_client, dict):
                cleaned = remove_owned(cleaned, legacy_client)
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
                # B12: a repeat install with nothing new leaves the client file untouched.
                # A BOM is rewritten away: doctor counts such a file as not configured.
                if after != current or client_file_state(path) != "OK":
                    _write_json(path, after)
            manifest["clients"][client]["owned_entries"] = [entries]
            _write_json(manifest_path, manifest)

        legacy_codex = legacy_clients.get("codex")
        # When Codex is installed now, its plan above already removed the v1.5 entries.
        if isinstance(legacy_codex, dict) and "codex" not in clients:
            codex_path = (
                (Path(home) / ".codex" / "hooks.json")
                if home is not None
                else (Path(legacy_codex["path"]) if isinstance(legacy_codex.get("path"), str) and legacy_codex["path"] else None)
            )
            if codex_path and codex_path.is_file():
                with file_lock(codex_path):
                    try:
                        cur_codex = _read_json(codex_path, {})
                    except (OSError, ValueError):
                        cur_codex = {}
                    if isinstance(cur_codex, dict):
                        cleaned_codex = remove_owned(cur_codex, legacy_codex)
                        if cleaned_codex != cur_codex:
                            _write_json(codex_path, cleaned_codex)

        skills: dict[str, Any] = {}
        skipped: list[str] = []
        removed_cmds: list[str] = []
        codex_targets = codex_skill_files(home, vault_root)
        # An update without `--client codex` still refreshes the Codex skills an earlier install wrote.
        if "codex" in clients or any(key in manifest["skills"] for key in codex_targets):
            known: dict[str, tuple[str | None, ...]] = {
                key: tuple(
                    item["sha256"]
                    for item in (manifest["skills"].get(key), (previous_manifest.get("skills") or {}).get(key))
                    if isinstance(item, dict) and isinstance(item.get("sha256"), str)
                )
                for key in codex_targets
            }
            codex_skills, codex_skipped = _write_owned({k: v for k, v in codex_targets.items() if k.count("/") == 1}, known)
            # The owner's own skill of the same name must not be hidden by our openai.yaml.
            policies = {k: v for k, v in codex_targets.items() if k.count("/") == 2 and k.rpartition("/")[0] not in codex_skipped}
            policy_files, policy_skipped = _write_owned(policies, known)
            # Listed first: uninstall then finds the skill folder empty after SKILL.md.
            codex_skills, codex_skipped = {**policy_files, **codex_skills}, codex_skipped + policy_skipped
            manifest["skills"].update(codex_skills)
            _write_json(manifest_path, manifest)
        else:
            codex_skills, codex_skipped = {}, []

        if "claude" in clients:
            legacy_skills = legacy.get("skills") if isinstance(legacy.get("skills"), dict) else {}
            previous: dict[str, tuple[str | None, ...]] = {}
            for name in SKILLS:
                hashes: list[str] = []
                cur_item = (manifest.get("skills") or {}).get(name)
                if isinstance(cur_item, dict) and isinstance(cur_item.get("sha256"), str):
                    hashes.append(cur_item["sha256"])
                prev_item = (previous_manifest.get("skills") or {}).get(name)
                if isinstance(prev_item, dict) and isinstance(prev_item.get("sha256"), str):
                    hashes.append(prev_item["sha256"])
                leg_item = legacy_skills.get(name)
                if isinstance(leg_item, dict) and isinstance(leg_item.get("sha256"), str):
                    hashes.append(leg_item["sha256"])
                if hashes:
                    previous[name] = tuple(hashes)
            skills, skipped = install_skills(vault_root, home, previous)
            manifest["skills"] = {**(manifest.get("skills") or {}), **skills}
            _write_json(manifest_path, manifest)

            legacy_cmds = legacy.get("commands") if isinstance(legacy.get("commands"), dict) else {}
            for cmd_name, cmd_item in legacy_cmds.items():
                if not isinstance(cmd_item, dict):
                    continue
                raw_cmd_path = cmd_item.get("path")
                expected_sha = cmd_item.get("sha256")
                if not isinstance(raw_cmd_path, str) or not isinstance(expected_sha, str) or not raw_cmd_path:
                    continue
                cmd_path = (
                    (Path(home) / ".claude" / "commands" / Path(raw_cmd_path).name)
                    if home is not None
                    else Path(raw_cmd_path)
                )
                try:
                    if cmd_path.is_file() and _sha(cmd_path.read_text(encoding="utf-8")) == expected_sha:
                        cmd_path.unlink()
                        removed_cmds.append(str(cmd_name))
                except (OSError, UnicodeDecodeError):
                    continue

    antigravity: dict[str, Any] = {}
    if want_antigravity:
        antigravity = antigravity_hook.install_hooks(vault_root, home=home)

    return {
        "status": "INSTALLED",
        "version": __version__,
        "vault": str(vault_root),
        "state_dir": str(state_dir),
        "clients": [*clients, *(["antigravity"] if want_antigravity else [])],
        **({"antigravity": antigravity} if want_antigravity else {}),
        "hook_trust": "CLIENT_REVIEW_REQUIRED",
        **({"codex_trust": "Codex'te `/hooks` ekranında Brain hook'larını güvenilir işaretle."} if "codex" in clients else {}),
        "skills": sorted(skills),
        "skills_skipped_modified": [*skipped, *codex_skipped],
        **({"codex_skills": sorted(k.split("/")[1] for k in codex_skills if k.count("/") == 1)} if codex_skills else {}),
        "legacy_v15_commands_removed": sorted(removed_cmds),
        "embeddings": embed_setup,
        **(
            {"previous_vault": {
                "path": str(previous_vault),
                "projects_carried": projects_carried,
                **({"history_carried": True} if history_carried else {}),
            }}
            if previous_vault is not None
            else {}
        ),
    }


def _previous_install(vault_root: Path) -> tuple[Path | None, dict[str, Any]]:
    """B53: the default vault installed before this one, with its manifest, when it is another folder."""
    raw = get_default_vault()
    if not raw:
        return None, {}
    try:
        prev = validate_vault_root(raw)
    except ValueError:
        return None, {}
    same = os.path.normcase(str(prev.resolve(strict=False))) == os.path.normcase(str(vault_root.resolve(strict=False)))
    if same:
        return None, {}
    try:
        manifest = _read_json(state_dir_for_vault(prev) / "installation.json", {})
    except (OSError, ValueError):
        return None, {}
    if not isinstance(manifest, dict) or not (manifest.get("clients") or manifest.get("skills")):
        return None, {}
    return prev, manifest


def _carry_note_history(previous_vault: Path, state_dir: Path) -> bool:
    """A moved vault keeps its saved note versions; the old copies stay where they are."""
    if is_v2_vault(previous_vault):
        return False
    source = state_dir_for_vault(previous_vault) / "history"
    if not source.is_dir():
        return False
    from brain_eleven.vault.history import merge_history

    return merge_history(source, state_dir / "history")


def _carry_project_registry(previous_vault: Path, state_dir: Path) -> bool:
    """B53: a moved vault keeps its enrolled projects; a second vault that still exists does not inherit them."""
    if is_v2_vault(previous_vault):
        return False
    source = state_dir_for_vault(previous_vault) / "project-registry.json"
    target = state_dir / "project-registry.json"
    if not source.is_file() or target.exists():
        return False
    try:
        data = _read_json(source, {})
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict) or not data.get("projects"):
        return False
    _write_json(target, data)
    return True


def uninstall(vault: str | Path, *, home: str | Path | None = None) -> dict[str, Any]:
    """Remove only Brain-Eleven-owned hooks and unmodified skills; preserve vault notes."""
    result = _uninstall_core(vault, home=home)
    try:
        from brain_eleven.runtime import antigravity_hook

        ag = antigravity_hook.uninstall_hooks(vault, home=home)
        if ag.get("status") != "ABSENT":
            result["antigravity"] = ag
    except (OSError, ValueError) as exc:
        result["antigravity"] = {"status": "ERROR", "error": type(exc).__name__}
    return result


def _uninstall_core(vault: str | Path, *, home: str | Path | None = None) -> dict[str, Any]:
    """Claude/Codex part of uninstall."""
    vault_root = validate_vault_root(vault)
    state_dir = state_dir_for_vault(vault_root)
    manifest_path = state_dir / "installation.json"
    if not state_dir.is_dir() or not manifest_path.is_file():
        return {"status": "UNINSTALLED", "vault_notes": "PRESERVED"}

    with file_lock(state_dir / "install"):
        manifest, readable = _read_manifest(manifest_path)
        # With a damaged manifest our hooks are found by their command, our skills by their text.
        clients = manifest["clients"] if readable else dict.fromkeys(CLIENT_EVENTS, {})
        skills = manifest["skills"]
        if not readable:
            root = (Path(home) if home else Path.home()) / ".claude" / "skills"
            skills = {n: {"path": str(root / n / "SKILL.md"), "sha256": _sha(render_skill(n, vault_root))} for n in SKILLS}
            skills.update({k: {"path": str(p), "sha256": _sha(t)} for k, (p, t) in codex_skill_files(home, vault_root).items()})
        for client, item in clients.items():
            target_path = Path(item["path"]) if isinstance(item, dict) and item.get("path") else client_paths(home).get(client)
            if not target_path or not target_path.is_file():
                continue
            with file_lock(target_path):
                current = _read_json(target_path, {})
                restored = _drop_own_hooks(remove_owned(current, item), vault_root, client)
                if readable or restored != current:
                    _write_json(target_path, restored)
        uninstall_skills(skills)
        _write_json(manifest_path, {"clients": {}, "skills": {}, "uninstalled_at": _utc_now()})

    return {"status": "UNINSTALLED", "vault_notes": "PRESERVED"}


def doctor(vault: str | Path, *, home: str | Path | None = None) -> dict[str, Any]:
    """Run v2 vault, index, quality, and Claude Code installation diagnostics."""
    from brain_eleven.vault.doctor import doctor as vault_doctor

    return vault_doctor(vault, home=home)
