"""Vault layout, out-of-vault state paths, and fail-closed note containment."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from brain_eleven.runtime.path_safety import is_reparse_or_symlink

VAULT_DIRS: tuple[str, ...] = (
    "Companion",
    "Projeler",
    "Bilgi",
    "Bilgi/Kavramlar",
    "Bilgi/Bağlantılar",
    "Bilgi/Standartlar",
    "Görevler",
    "Sonuçlar",
    "Günlük",
    "Gelen",
    "Gelen/Ekler",
    "Arşiv",
)


class VaultPathError(ValueError):
    """Raised when a note path escapes the vault or crosses a link/reparse point."""


def _is_redirect_if_present(path: Path) -> bool:
    """Inspect once without following links. Only a missing component is optional."""
    try:
        return is_reparse_or_symlink(path)
    except FileNotFoundError:
        return False


def is_v2_vault(vault: str | Path) -> bool:
    """Return True when *vault* uses the v2 numberless Turkish folder layout."""
    try:
        raw = os.fspath(vault)
        if not str(raw).strip():
            return False
        root = Path(raw).expanduser()
        return (root / "Companion").is_dir()
    except OSError:
        return False


def _state_base_dir() -> Path:
    override = os.environ.get("BRAIN_ELEVEN_STATE_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".brain-eleven" / "state"


def state_dir_for_vault(vault: str | Path) -> Path:
    """Return the out-of-vault runtime/index state directory for *vault*."""
    validated = validate_vault_root(vault)
    resolved = validated.resolve(strict=False)
    normalized = os.path.normcase(os.path.normpath(str(resolved)))
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]
    return _state_base_dir() / digest


def default_vault_config_path() -> Path:
    """Return the out-of-vault pointer file storing the default vault path."""
    override = os.environ.get("BRAIN_ELEVEN_STATE_DIR", "").strip()
    if override:
        return Path(override).expanduser() / "vault.json"
    return Path.home() / ".brain-eleven" / "vault.json"


def get_default_vault() -> str | None:
    """Return configured default vault path, or None if unset."""
    env_vault = os.environ.get("BRAIN_ELEVEN_DEFAULT_VAULT", "").strip()
    if env_vault:
        return env_vault
    cfg_path = default_vault_config_path()
    if not cfg_path.is_file():
        return None
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    vault = data.get("vault") if isinstance(data, dict) else None
    return str(vault).strip() if isinstance(vault, str) and vault.strip() else None


def set_default_vault(vault: str | Path) -> Path:
    """Persist default vault path outside both the repo and the vault."""
    resolved = str(validate_vault_root(vault).resolve(strict=False))
    cfg_path = default_vault_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cfg_path.with_name(cfg_path.name + ".tmp")
    tmp.write_text(json.dumps({"vault": resolved}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(cfg_path)
    return cfg_path


def validate_vault_root(vault: str | Path) -> Path:
    """Validate that *vault* is non-empty and crosses no symlink/reparse point."""
    raw = os.fspath(vault)
    if not str(raw).strip() or "\x00" in str(raw):
        raise VaultPathError("Vault path cannot be empty")
    root = Path(raw).expanduser().absolute()
    current = root
    while True:
        try:
            if _is_redirect_if_present(current):
                raise VaultPathError(f"Vault path crosses symlink or reparse point: {current}")
        except OSError as exc:
            raise VaultPathError(f"Cannot inspect vault path {current}: {exc}") from exc
        parent = current.parent
        if parent == current:
            break
        current = parent
    return root


def is_safe_vault_file(vault_root: Path, candidate: Path) -> bool:
    """Return True if *candidate* stays inside *vault_root* with no link/reparse points."""
    try:
        rel = candidate.relative_to(vault_root)
    except ValueError:
        return False
    try:
        current = vault_root
        if _is_redirect_if_present(current):
            return False
        for part in rel.parts:
            current = current / part
            if _is_redirect_if_present(current):
                return False
        candidate.resolve(strict=False).relative_to(vault_root.resolve(strict=False))
    except (OSError, RuntimeError, ValueError):
        return False
    return True


_ILLEGAL_SEGMENT_CHARS = set('<>:"|?*')
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def resolve_vault_note(vault: str | Path, rel_path: str | Path) -> tuple[Path, str]:
    """Resolve a vault-relative note path with fail-closed containment checks."""
    raw = os.fspath(rel_path)
    if not raw or not str(raw).strip() or "\x00" in raw:
        raise VaultPathError("Note path cannot be empty")
    posix_raw = raw.replace("\\", "/").strip()
    if posix_raw.startswith("/") or ":" in posix_raw:
        raise VaultPathError(f"Note path must be relative to vault and free of drive/stream colons: {rel_path}")
    parts = [part for part in posix_raw.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise VaultPathError(f"Note path escapes vault: {rel_path}")
    for part in parts:
        if any(ord(ch) < 32 or ch in _ILLEGAL_SEGMENT_CHARS for ch in part):
            raise VaultPathError(f"Note path contains illegal character: {part}")
        if part.endswith((" ", ".")):
            raise VaultPathError(f"Note path segment cannot end with space or dot: {part}")
        stem = part.split(".", 1)[0].upper()
        if stem in _WINDOWS_RESERVED:
            raise VaultPathError(f"Note path uses reserved device name: {part}")

    vault_root = validate_vault_root(vault)
    target = vault_root.joinpath(*parts)
    if not is_safe_vault_file(vault_root, target):
        raise VaultPathError(f"Note path escapes vault or hits link: {rel_path}")
    return target, "/".join(parts)
