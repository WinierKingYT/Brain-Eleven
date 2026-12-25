"""Daily backup of the vault's own git repository (stdlib only).

Limits kept here: nothing is ever written under the vault root (config and state live in
``state_dir_for_vault``); no force push, merge, rebase or pull; a push happens only to a remote
verified as private; the snapshot is staged in a private index, its blobs (and unpushed commits) are
scanned for secrets, and exactly that commit id is pushed. A found value is never written anywhere
(only the note's relative path is reported).
"""

from __future__ import annotations

import argparse
import gzip
import io
import json
import lzma
import os
import re
import shutil
import subprocess
import sys
import unicodedata
import zipfile
import zlib
from collections.abc import Iterator
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from brain_eleven.infrastructure.locking import MemoryStoreLockTimeout, file_lock
from brain_eleven.runtime import capture_safety as _capture
from brain_eleven.runtime.secret_check import KEY_PATTERNS, LABEL_PATTERNS
from brain_eleven.vault.frontmatter import note_readings
from brain_eleven.vault.paths import state_dir_for_vault

# 3 days: one missed daily run plus a weekend-style gap is normal; older means backups silently stopped.
STALE_AFTER_DAYS = 3
LOCK_TIMEOUT_S = 0.5
LOCAL_TIMEOUT_S = 30.0
NETWORK_TIMEOUT_S = 60.0
GH_TIMEOUT_S = 20.0
SLOW_TIMEOUT_S = 600.0  # staging or reading a big vault for the first time takes minutes
MAX_BLOB_BYTES = 100 * 1024 * 1024  # GitHub refuses bigger files anyway
BATCH_BYTES = 32 * 1024 * 1024
MAX_UNPACKED_BYTES = 200 * 1024 * 1024  # of one archive, nested ones included
MAX_UNPACKED_FILES = 10_000
COMMIT_MESSAGE = "Brain-Eleven: otomatik yedek"

# Statuses where the backup stopped and needs the owner (shown by ozet_satirlari, exit code 1 in the CLI).
STOPPED = {
    "git_yok", "git_bulunamadi", "git_hata", "yarim_islem", "remote_yok", "dal_yok", "ozel_dogrulanamadi",
    "gizli_anahtar", "okunamadi", "uzak_ileride", "uzak_dal_yok", "push_hata", "zaman_asimi",
    "push_adresi_farkli",
}

# git's own marks of an unfinished merge, cherry-pick, revert or rebase.
_IN_PROGRESS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer")

# The only GIT_* variables a child may inherit; the rest (GIT_DIR, GIT_INDEX_FILE, ...) can redirect it to another repository.
_KEEP_GIT_ENV = (
    "GIT_AUTHOR_", "GIT_COMMITTER_", "GIT_SSL_", "GIT_HTTP_", "GIT_EXEC_PATH",
    "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM",
)

# In program code only keys known by their own shape and quoted values count: "token=this.x" is an expression there.
_CODE_SUFFIXES = {
    ".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx", ".vue", ".svelte", ".css", ".scss", ".sass", ".less", ".map", ".svg",
}
# A value that only points somewhere: a URL, a Windows path, a lower-case path, a variable, a version, a colour.
_VERSION_OR_COLOUR = r"[\^~]?\d+\.\d+\.\d|#[0-9a-fA-F]{6,8}[\\\"']"
_POINTER = r"(?i:https?://|[a-z]:[\\/]|\$\{|\{\{|<|your[_-])|" + _VERSION_OR_COLOUR
_PATH_REST = r"/[a-z0-9_./@-]{0,200}(?:[\\\"'`\s]|$)"
_NOT_A_VALUE = r"(?!" + _POINTER + r"|(?:~|\.{1,2})?" + _PATH_REST + r")"  # only /x, ./x, ../x and ~/x: a base64 key holds slashes too
_NOT_AN_ENV_VALUE = r"(?!" + _POINTER + r"|(?:[~.]{0,2}|[a-z0-9_.@-]{1,200})" + _PATH_REST + r")"
_MIXED_VALUE = r"""(?=[^\s"'`]{0,200}\d)(?=[^\s"'`]{0,200}[^\W\d_])[^\s"'`]{8,}"""
_PASSWORD_LABEL = r"password|passwd|passphrase|(?:[şs\ufffd]|Å[Ÿž]|\\u015f)ifre|parola"
_SECRET_LABEL = r"api[_ -]?key|access[_ -]?key|private[_ -]?key|token|secret|credentials?|authorization|" + _PASSWORD_LABEL
_JSON_LABEL = r"""\\?["'][^"'\\\n]{0,60}?(?:%s)\\?["']\s{0,20}:\s{0,20}"""
_JSON_PATTERNS = (
    # "apiKey": "value" as in plugin settings.
    re.compile(r"(?i:" + _JSON_LABEL % _SECRET_LABEL + r"""\\?["'](?:(?:bearer|basic|token) )?)""" + _NOT_A_VALUE + _MIXED_VALUE),
    # "password": "word": letters alone count too; a sentence does not.
    re.compile(r"(?i)" + _JSON_LABEL % _PASSWORD_LABEL + r"""(?P<q>\\?["'])(?!https?://|""" + _VERSION_OR_COLOUR + r""")(?:(?!(?P=q))(?:\\\S|[^\s\\])){6,}(?P=q)"""),
)
# ${NAME:-value} and {{ name | default('value') }}: the secret sits in the fallback.
_FALLBACK_SECRET = re.compile(
    r"""(?i:(?:(?:%s)\w{0,40}\\?["'`*_]{0,3}\s{0,5}[:=]\s{0,5}[\\"'`*_]{0,4}(?:\$\{\{?|\{\{)"""
    r"""|(?:\$\{\{?|\{\{)[^{}\n]{0,100}?(?:%s))[^{}\n]{0,200}?(?::[-=]?|["'`]))""" % (_SECRET_LABEL, _SECRET_LABEL)
    + _NOT_A_VALUE + r"""(?=[^\s"'`{}]{0,200}\d)(?=[^\s"'`{}]{0,200}[^\W\d_])[^\s"'`{}]{8,}"""
)
# Values that show what they are, also inside program code and .json, where the wider note patterns would hit expressions.
_VALUE_PATTERNS = (
    _capture._BEARER_TOKEN,
    re.compile(r"""(?i:\bauthorization\\?["'`]?\s{0,20}[:=,]\s{0,20}\\?["'`]?(?:basic|token|apikey)\s{1,5})(?=[\w.~+/=-]{0,200}(?:\d|[a-z][A-Z]))[\w.~+/=-]{8,}"""),
    re.compile(r"""(?i)\bcookie\\?["'`]?\s{0,20}[:=,]\s{0,20}\\?["'`]?(?:(?!\bcookie\s{0,20}[:=,])[^\r\n"'`]){0,4000}?\b(?:session|sid|access_token|auth(?:_token)?)=(?=[^\s;,"'`]{0,200}\d)[^\s;,"'`(){}\[\]]{12,}(?=[\s;,"'`]|$)"""),
    re.compile(r"""(?i)\b[a-z][a-z0-9+.-]{1,20}://[^\s:@/"'`<>]{0,200}:[^\s@/"'`]{4,200}@"""),
)
# const API_KEY = "value"
_CODE_SECRET = re.compile(
    r"""(?i:(?:%s)["']?(?:\s{0,20}:\s{0,20}string)?\s{0,20}[:=]\s{0,20}(?P<q>\\?["'`]))""" % _SECRET_LABEL + _NOT_A_VALUE
    + r"""(?=[^\s"'`]{0,200}\d)(?=[^\s"'`]{0,200}[^\W\d_])[^\s"'`(){}\[\];,<>]{8,}(?P=q)"""  # brackets and commas: a piece of code
)
# DB_SECRET=value as in an .env file.
_ENV_SECRET = re.compile(
    r"""(?<![A-Za-z0-9_])[A-Z0-9_]{0,60}(?:TOKEN|KEY|SECRET|PASSWORD)=["'`]?""" + _NOT_AN_ENV_VALUE + _MIXED_VALUE
)
# DB_PASSWORD=word alone on a line: letters only count too, except the usual sample values.
_ENV_PASSWORD = re.compile(
    r"""(?im)^[ \t]*(?:export[ \t]+)?(?!OLDPWD=)[A-Z0-9_]{0,60}(?:PASSWORD|PASSWD|PWD)=(?P<q>["']?)"""
    r"""(?!(?:postgres|(?:my|your|the)?(?:password|passwd)|kullanici|parolan[ıi]z|[şs]ifreni[zn]|de[ğg]i[şs]tir(?:in(?:iz)?|ilecek)?)\b)[^\W\d_]{8,}(?P=q)[ \t]*\r?$"""
)

# What people write where a secret would stand. Must cover the whole matched value.
_VALUE_START = re.compile(r"(?i)[^:=|]{0,60}(?:\s*[:=|]-?\s*)+(?:(?:bearer|basic)\s+)?[\\'\"`*_]*|bearer\s+")
_STAND_IN = (
    r"(?:your[_-]|example|placeholder|changeme|x{3})[a-z_-]*\d{0,2}|[*•.]{3,}"
    r"|string|password|passwort|contraseña|passwd|passphrase|parola|[şs]ifre|secret|required|optional|undefined|hidden|always|default|prompt|disabled|enabled"
)
# ${TOKEN}, {{token}}: a bare name; a fallback in it must be a stand-in itself.
_VARIABLE = r"\$\{\{?\s*[a-z_][\w.]*(?::[-=?]?(?:" + _STAND_IN + r")?)?\s*\}{0,2}|\{\{\s*[a-z_][\w.]*\s*\}{0,2}"
_PLACEHOLDER = re.compile(
    r"(?i)\[\[[^\]\d]*(?:\]\])?|<[^<>\d]*>?|" + _VARIABLE + "|" + _STAND_IN +  # [[note link]], <token>
    r"|[a-z_]\w*(?:\.\w+)+[(\[][^,;]*"  # os.environ[...], getpass.getpass()
)
# options.identityToken: a known first name or a camelCase part; "correct.horse.battery" is a passphrase.
_DOTTED_NAME = re.compile(
    r"(?=(?:this|self|options|settings|config|process|env|secrets|os|args|params|req|res|ctx)\.|[A-Za-z_.]*[a-z][A-Z])[A-Za-z_]+(?:\.[A-Za-z_]+)+"
)
_WORDS = re.compile(r"[A-Z]?[a-z]{1,20}(?:[-_][A-Z]?[a-z]{1,20})+")
_EXAMPLE_LOGIN = re.compile(r"(?i)\w+(?:\+\w+)?://[^\s:@/]*:(?:pass|password|passwd|pwd|parola|[şs]ifre|secret|x{3,}|\*{3,}|<[^<>\d]*>|" + _VARIABLE + r")@")

_GITHUB_RES = (
    re.compile(r"^https://(?:[^/@]+@)?github\.com/([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", re.I),
    re.compile(r"^(?:ssh://)?git@github\.com[:/]([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", re.I),
)

# The precise patterns of contains_any_secret. Left out: _SESSION_SECRET ("session_id: ..." is an ordinary note line here)
# and _PASSWORD_ASSIGNMENT ("pwd: ..." prose; contains_secret already covers password labels).
_CAPTURE_PATTERNS = (
    _capture._API_KEY, _capture._NAMED_SECRET, _capture._BEARER_TOKEN, _capture._AUTHORIZATION_VALUE,
    _capture._COOKIE_SECRET, _capture._CONNECTION_SECRET,
)

# Pushing such a pointer makes git-lfs upload the real file, which this scan never sees. git-lfs accepts several version addresses.
_LFS_LINES = (re.compile(rb"(?m)^version \S"), re.compile(rb"(?m)^oid sha256:[0-9a-f]{64}\s*$"), re.compile(rb"(?m)^size \d+\s*$"))


# --------------------------------------------------------------------------- state files
def _state_dir(vault: str | Path) -> Path:
    return state_dir_for_vault(vault)


def _state_path(vault: str | Path) -> Path:
    return _state_dir(vault) / "backup.json"


def _read_state(vault: str | Path) -> dict[str, Any]:
    try:
        data = json.loads(_state_path(vault).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_state(vault: str | Path, data: dict[str, Any]) -> None:
    path = _state_path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _now(now: datetime | None) -> datetime:
    value = now or datetime.now(timezone.utc)
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _update_state(vault: str | Path, **changes: Any) -> None:
    """Change only the given fields of the current state, so `kapat` during a running backup is not undone."""
    with file_lock(_state_dir(vault) / "backup-state"):
        _write_state(vault, {**_read_state(vault), **changes})


def _parse(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


# --------------------------------------------------------------------------- public switches
def ac(vault: str | Path) -> dict[str, Any]:
    _update_state(vault, enabled=True)
    return durum(vault)


def kapat(vault: str | Path) -> dict[str, Any]:
    _update_state(vault, enabled=False)
    return durum(vault)


def durum(vault: str | Path) -> dict[str, Any]:
    state = _read_state(vault)
    return {
        "enabled": bool(state.get("enabled")),
        "last_success": state.get("last_success"),
        "last_attempt": state.get("last_attempt"),
        "last_status": state.get("last_status"),
        "reason": state.get("reason"),
        "uyari": state.get("uyari"),
    }


# --------------------------------------------------------------------------- subprocess helper
def _child_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k.startswith(_KEEP_GIT_ENV)}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_ASKPASS"] = ""  # empty: neither core.askPass nor SSH_ASKPASS is tried
    env["SSH_ASKPASS_REQUIRE"] = "never"
    env["GCM_INTERACTIVE"] = "never"
    env["GCM_GUI_PROMPT"] = "0"
    env["GH_PROMPT_DISABLED"] = "1"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_LFS_SKIP_PUSH"] = "1"  # a pre-push hook must not upload files this scan has not seen
    env["GIT_NO_REPLACE_OBJECTS"] = "1"  # push sends the real objects, so the scan must read those too
    env["LC_ALL"] = "C"  # the few git messages read here are matched in English
    return env


def _run(
    argv: list[str], cwd: Path | None, timeout: float, *, capture: bool = True, data: bytes | None = None,
    index: Path | None = None, merge_err: bool = False,
) -> tuple[int, bytes]:
    """Run one git/gh command without a shell. Returns (code, stdout); -1 timeout, -2 not runnable.

    ``capture=False`` (network commands) sends stdout to DEVNULL so a lingering child cannot hold a pipe open.
    """
    kwargs: dict[str, Any] = {
        "cwd": str(cwd) if cwd else None,
        "env": {**_child_env(), **({"GIT_INDEX_FILE": str(index)} if index else {})},
        "stdout": subprocess.PIPE if capture else subprocess.DEVNULL,
        "stderr": subprocess.STDOUT if merge_err else subprocess.DEVNULL,
        "timeout": timeout,
        "shell": False,
    }
    if data is None:
        kwargs["stdin"] = subprocess.DEVNULL
    else:
        kwargs["input"] = data
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        proc = subprocess.run(argv, **kwargs)  # noqa: S603 - fixed argv, no shell
    except subprocess.TimeoutExpired:
        return -1, b""
    except OSError:
        return -2, b""
    return proc.returncode, proc.stdout or b""


def _git(vault: Path, *args: str, timeout: float = LOCAL_TIMEOUT_S, **kwargs: Any) -> tuple[int, str]:
    code, out = _run(["git", *args], vault, timeout, **kwargs)
    return code, out.decode("utf-8", errors="replace")


def _net(vault: Path, *args: str, timeout: float = NETWORK_TIMEOUT_S) -> int:
    """Run a git command that talks to the remote, without any way to open a credential window."""
    ssh = os.environ.get("GIT_SSH_COMMAND") or _git(vault, "config", "core.sshCommand")[1].strip()
    if not ssh:
        program = os.environ.get("GIT_SSH")
        ssh = f'"{Path(program).as_posix()}"' if program else "ssh"
    ssh += " -batch" if "plink" in ssh.lower() else " -o BatchMode=yes"
    config = ["-c", "credential.interactive=false", "-c", f"core.sshCommand={ssh}"]
    return _run(["git", *config, *args], vault, timeout, capture=False)[0]


def _gh_repo_private(slug: str) -> bool | None:
    """The only gh call: True only when GitHub says the repository is private, None when gh got no answer."""
    code, out = _run(["gh", "repo", "view", f"github.com/{slug}", "--json", "visibility"], None, GH_TIMEOUT_S)
    if code != 0:
        return False if code == -2 else None
    try:
        return json.loads(out.decode("utf-8", errors="replace")).get("visibility") == "PRIVATE"  # INTERNAL is open to a whole company
    except (ValueError, AttributeError):
        return False


def _is_private(vault: Path, url: str) -> bool | None:
    for pattern in _GITHUB_RES:
        match = pattern.match(url.strip())
        if match:
            return _gh_repo_private(f"{match.group(1)}/{match.group(2)}")
    path = _local_path(vault, url)
    # An existing local bare repository is private by definition.
    return path is not None and (path / "objects").is_dir() and (path / "refs").is_dir() and (path / "HEAD").is_file()


def _local_path(vault: Path, url: str) -> Path | None:
    """The folder *url* names on this computer, resolved; None for any other address."""
    raw = url.strip()
    if raw.lower().startswith("file://"):
        raw = raw[7:]
        if not raw.startswith("/"):
            return None  # file://server/share
        if re.match(r"^/[A-Za-z]:", raw):
            raw = raw[1:]
    if "://" in raw or re.match(r"^[^/\\]+@[^/\\]+:", raw):
        return None
    path = vault / raw
    # A network share is someone else's disk, also behind a mapped drive letter or a link. Checked before touching it.
    if any(str(p).replace("\\", "/").startswith("//") for p in (raw, path)):
        return None
    real = os.path.realpath(path)
    return None if real.replace("\\", "/").startswith("//") else Path(real)


def _same_repo(vault: Path, one: str, other: str) -> bool:
    """The same address, two spellings of one local folder, or the https and ssh form of one GitHub repository."""
    if one == other:
        return True
    slugs = [next((tuple(x.lower() for x in m.groups()) for p in _GITHUB_RES if (m := p.match(url))), None) for url in (one, other)]
    if any(slugs):
        return slugs[0] == slugs[1]
    paths = [_local_path(vault, url) for url in (one, other)]
    return paths[0] is not None and paths[0] == paths[1]


# --------------------------------------------------------------------------- secret scan
def _is_placeholder(match: re.Match[str]) -> bool:
    text = match.group(0)
    if _EXAMPLE_LOGIN.fullmatch(text):
        return True
    start = _VALUE_START.match(text)
    value = text[start.end() if start else 0 :].rstrip("'\"`*.,;)")
    worded = text[:3].lower() == "sk-" or "bearer" in text[: start.end() if start else 0].lower()
    quoted = start is not None and start.group(0)[-1:] in ("'", '"')
    if not value or _PLACEHOLDER.fullmatch(value):
        return True
    return bool(_WORDS.fullmatch(value) if worded else not quoted and _DOTTED_NAME.fullmatch(value))


# Bytes that text holds in no encoding searched here (0x01, 0x1E and 0x1F are halves of UTF-16 Turkish letters).
_CONTROL_BYTES = bytes([*range(2, 9), *range(14, 30)])
_READABLE = re.compile(rb"(?:[\t\r\n\x20-\x7e]|[\xc3-\xc5][\x80-\xbf]){12,}")  # text runs in a binary file, Turkish letters included


def _texts(data: bytes) -> list[str]:
    """The readings of *data* to search: one, or more when it may hold ANSI or UTF-16."""
    bom = data[:2] in (b"\xff\xfe", b"\xfe\xff")
    if not bom and b"\0" in data:
        control = len(data) - len(data.translate(None, _CONTROL_BYTES))
        if max(control, 4 * data.count(b"\0" * 4)) > len(data) / 20:  # image, video, archive, database
            data = re.sub(rb"(?:[\x20-\x7e]\0){4,}", lambda m: m.group(0)[::2], data)  # UTF-16 strings inside
            return [b"\0".join(_READABLE.findall(data)).decode("utf-8", errors="replace")]
    texts = note_readings(data)
    if bom or b"\0" in data:
        # UTF-16: by BOM, else by which half of the pairs is zero. NULs dropped as well, for files that mix encodings.
        big = data[:2] == b"\xfe\xff" or (data[:2] != b"\xff\xfe" and data[:4096:2].count(0) > data[1:4096:2].count(0))
        texts += [data.decode("utf-16-be" if big else "utf-16-le", errors="replace"), data.replace(b"\0", b"").decode("utf-8", errors="replace")]
    return [unicodedata.normalize("NFC", text) for text in texts]


def _has_secret(data: bytes, paths: set[str]) -> bool:
    """Search *data* by the strictest rule among its *paths*: note text, then .json, then program code."""
    patterns = (*KEY_PATTERNS, *_VALUE_PATTERNS)
    suffixes = {Path(rel).suffix.lower() for rel in paths}
    if suffixes - _CODE_SUFFIXES - {".json"}:
        patterns += (*LABEL_PATTERNS, *_CAPTURE_PATTERNS, *_JSON_PATTERNS, _FALLBACK_SECRET, _ENV_SECRET, _ENV_PASSWORD)
    elif ".json" in suffixes:
        patterns += (*_JSON_PATTERNS, _FALLBACK_SECRET)
    if suffixes & _CODE_SUFFIXES:
        patterns += (_CODE_SECRET,)
    return any(not _is_placeholder(m) for text in _texts(data) for pattern in patterns for m in pattern.finditer(text))


def _unpacked(data: bytes, budget: list[int] | None = None) -> Iterator[tuple[str, bytes]]:
    """Files inside a zip (docx, xlsx, epub too) or gzip, archives in archives included. ValueError: cannot be read.

    shortcut: other packed formats (pdf streams, 7z, rar) are only searched as raw bytes; add one when the vault holds it.
    """
    budget = budget if budget is not None else [MAX_UNPACKED_BYTES, MAX_UNPACKED_FILES]

    def read(stream: Any) -> bytes:
        inner = stream.read(budget[0] + 1)
        budget[0] -= len(inner)
        budget[1] -= 1
        if min(budget) < 0:
            raise ValueError("too big")
        return inner

    try:
        if data[:3] == b"\x1f\x8b\x08":
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
                files = [("icerik.txt", read(stream))]
        elif data[:4] == b"PK\x03\x04" or zipfile.is_zipfile(io.BytesIO(data)):  # also with bytes before the archive
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                files = []
                unlisted, end = [], 0
                for info in sorted(archive.infolist(), key=lambda i: i.header_offset):
                    # zipfile unpacks bz2 and lzma in one go, whatever the read limit: a small file could fill the memory.
                    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                        raise ValueError("unreadable archive")
                    start = info.header_offset
                    unlisted.append(data[end:start])
                    names = data[start + 26 : start + 30]
                    end = max(end, start + 30 + int.from_bytes(names[:2], "little") + int.from_bytes(names[2:], "little") + info.compress_size)
                    with archive.open(info) as stream:
                        files.append((info.filename, read(stream)))
                # A member the index does not list stays packed and unseen here, but other unzip tools can read it.
                if any(b"PK\x03\x04" in gap for gap in [*unlisted, data[end:]]):
                    raise ValueError("unreadable archive")
        else:
            return
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, OSError, EOFError, zlib.error, lzma.LZMAError) as exc:
        raise ValueError("unreadable archive") from exc
    for name, inner in files:
        yield name, inner
        yield from _unpacked(inner, budget)


def _read_or_stop(vault: Path, *args: str) -> str:
    code, out = _git(vault, *args, timeout=SLOW_TIMEOUT_S)
    if code != 0:
        raise RuntimeError("scan")  # cannot scan -> stop; caller reports git_hata
    return out


def _scan_unpushed(vault: Path, ref: str | None, head: str = "HEAD", tree: str = "HEAD^{tree}") -> dict[str, Any] | None:
    """Scan every commit and blob that a push of *tree* on top of *head* would send (also blobs a later commit removed).

    Returns None when clean, else the result that stops the backup.
    """
    heads = [head] if head else []
    out = _read_or_stop(vault, "rev-list", "--objects", *heads, tree, *(["--not", ref, f"{ref}^{{tree}}"] if ref else []))
    # rev-list names a blob once; the same content may also sit under a path with a stricter rule.
    in_tree = _read_or_stop(vault, "ls-tree", "-r", "-z", tree)
    in_history = ""
    if head:
        history = ("log", "--format=", "--raw", "--no-abbrev", "--no-renames", "--no-color", "-m", "--root", "-z", head)
        in_history = _read_or_stop(vault, *history, *(["--not", ref] if ref else []))
    paths: dict[str, set[str]] = {}
    for sha, rel in re.findall(r"([0-9a-f]{40,64})(?:\t| [A-Z]\d*\0)([^\0]*)\0", f"{in_tree}\0{in_history}"):
        paths.setdefault(sha, set()).add(rel)
    names: dict[str, str] = {}
    for line in out.split("\n"):  # not splitlines(): a file name may hold U+2028 or U+0085
        sha, _, rel = line.partition(" ")
        if sha:
            names.setdefault(sha, rel)
    code, kinds = _run(["git", "cat-file", "--batch-check"], vault, SLOW_TIMEOUT_S, data="".join(f"{s}\n" for s in names).encode())
    if code != 0:
        raise RuntimeError("scan")
    batch: list[str] = []
    batch_bytes = 0
    batches = [batch]
    for line in kinds.decode("ascii", errors="replace").splitlines():
        sha, kind, *size = line.split()
        if kind == "tree":
            continue
        if kind not in ("blob", "commit"):
            raise RuntimeError("scan")
        if int(size[0]) > MAX_BLOB_BYTES:
            return _hit("okunamadi", "Dosya taranamayacak kadar büyük, yedek alınmadı", names[sha])
        if batch and batch_bytes + int(size[0]) > BATCH_BYTES:
            batch, batch_bytes = [], 0
            batches.append(batch)
        batch.append(sha)
        batch_bytes += int(size[0])
    for batch in filter(None, batches):
        code, data = _run(["git", "cat-file", "--batch"], vault, SLOW_TIMEOUT_S, data="".join(f"{s}\n" for s in batch).encode())
        if code != 0:
            raise RuntimeError("scan")
        pos = 0
        for sha in batch:
            end = data.index(b"\n", pos)
            got, _, size_text = data[pos:end].split()
            start, pos = end + 1, end + 2 + int(size_text)
            if got.decode() != sha or pos > len(data):
                raise RuntimeError("scan")
            content = data[start : pos - 1]
            if len(content) < 4096 and all(p.search(content) for p in _LFS_LINES):
                return _hit("okunamadi", "Git LFS dosyasının asıl içeriği taranamıyor, yedek alınmadı", names[sha])
            try:
                inside = any(_has_secret(inner, {name}) for name, inner in _unpacked(content))
            except ValueError:
                return _hit("okunamadi", "Sıkıştırılmış dosyanın içi taranamıyor, yedek alınmadı (yedekte gerekmiyorsa .gitignore'a ekle)", names[sha])
            if inside or _has_secret(content, paths.get(sha, set()) | {names[sha]}):
                rel = names[sha] or f"commit {sha[:10]}"
                advice = _secret_advice(vault, ref, head, rel, not names[sha] or sha in in_history)
                return _result("gizli_anahtar", f"Gizli anahtar benzeri içerik bulundu: {_shown(rel)}. {advice}", **{"not": rel})
    return None


def _shown(rel: str) -> str:
    """A file name for a one-line message: control characters and newlines escaped."""
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode() for c in rel)


def _secret_advice(vault: Path, ref: str | None, head: str, rel: str, committed: bool) -> str:
    """What the owner can do about a found secret."""
    if committed:
        if ref:
            undo = f" 'git reset --soft {ref}' ile o commit'leri geri al (dosyalar değişmez),"
        else:
            undo = " 'git update-ref -d HEAD' çalıştır (bu dalın yerel commit geçmişini sıfırlar; dosyalar olduğu gibi kalır),"
        return f"Henüz gönderilmemiş eski bir yerel commit'te duruyor, notu düzeltmek tek başına yetmez.{undo} sonra değeri çıkar."
    tracked = head and _git(vault, "cat-file", "-e", f"{head}:{rel}")[0] == 0
    if not re.fullmatch(r"[\w ./()\[\]-]+", rel):  # a shell could run part of such a name: no command to copy
        untrack = " ve git'in izlediği dosyalardan çıkar" if tracked else ""
        return f"Değeri o dosyadan çıkar; dosya yedekte gerekmiyorsa .gitignore'a ekle{untrack}."
    pattern = re.sub(r"([\[\]]| $)", r"\\\1", rel)  # as .gitignore reads it
    special = pattern != rel
    ignore = f"şu satırı ekle: {pattern}" if special else "ekle"
    untrack = f" ve 'git {'--literal-pathspecs ' if special else ''}rm --cached -- \"{rel}\"' çalıştır" if tracked else ""
    return f"Değeri o dosyadan çıkar; dosya yedekte gerekmiyorsa .gitignore'a {ignore}{untrack}."


# --------------------------------------------------------------------------- core
def _result(status: str, reason: str = "", **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"status": status}
    if reason:
        out["reason"] = reason
    out.update(extra)
    return out


def _hit(status: str, why: str, rel: str) -> dict[str, Any]:
    return _result(status, f"{why}: {_shown(rel)}", **{"not": rel})


def _timed_out(command: str) -> dict[str, Any]:
    minutes = round(SLOW_TIMEOUT_S / 60)
    return _result("zaman_asimi", f"git {command.split()[0]} {minutes} dakikada bitmedi; remote'a ulaşılıyor ama aktarım yavaş ya da çok büyük. Kasa klasöründe bir kez elle 'git {command}' çalıştır.")


def _count(vault: Path, *args: str) -> int:
    code, out = _git(vault, "rev-list", "--count", *args)
    if code != 0:
        raise RuntimeError("count")  # never read a failure as "nothing to push"
    return int(out)


def _drop_index(index: Path) -> None:
    for leftover in (index, index.with_name(index.name + ".lock")):
        with suppress(OSError):
            leftover.unlink(missing_ok=True)


def _stage(vault: Path, index: Path) -> tuple[str, dict[str, Any]]:
    """Stage the whole vault in the private *index*. Returns (tree id, {}) or ("", result)."""
    code, out = _git(vault, "-c", "core.safecrlf=false", "add", "-A", timeout=SLOW_TIMEOUT_S, index=index, merge_err=True)
    # A folder git cannot open is only a warning to git, but its notes would be missing from the backup.
    trouble = [ln for ln in out.split("\n") if ln.startswith(("error:", "fatal:", "warning: could not open"))]
    if code != 0 or trouble:
        named = re.search(r"'([^'\n]+)'|\"([^\"\n]+)\"", "\n".join(trouble))
        if named:
            rel = named.group(1) or named.group(2)
            return "", _hit("okunamadi", "Okunamayan dosya ya da klasör var, yedek alınmadı", rel)
        return "", _result("git_hata", "git add zaman aşımına uğradı." if code == -1 else "git add çalışmadı.")
    code, tree = _git(vault, "write-tree", timeout=SLOW_TIMEOUT_S, index=index)
    return (tree.strip(), {}) if code == 0 else ("", _result("git_hata", "git write-tree çalışmadı."))


def _commit(vault: Path, branch: str, head: str, tree: str) -> str:
    """Commit *tree* on *branch* if it still points at *head*, then bring the user's index along. Returns "" on failure."""
    ident: list[str] = []
    for key, value in (("user.name", "Brain-Eleven"), ("user.email", "brain-eleven@localhost")):
        if not _git(vault, "config", key)[1].strip():
            ident += ["-c", f"{key}={value}"]
    code, out = _git(vault, *ident, "commit-tree", *(["-p", head] if head else []), "-m", COMMIT_MESSAGE, tree)
    new = out.strip()
    branch_ref = f"refs/heads/{branch}"
    _update_state(vault, index_bekliyor=new)  # if this process dies before the reset, the next run finishes it
    if code != 0 or _git(vault, "update-ref", "-m", COMMIT_MESSAGE, branch_ref, new, head or "0" * len(new))[0] != 0:
        return ""
    if _git(vault, "reset", "--quiet", timeout=SLOW_TIMEOUT_S)[0] != 0:  # index only, files are not touched
        _git(vault, "update-ref", *([branch_ref, head, new] if head else ["-d", branch_ref, new]))
        return ""
    _update_state(vault, index_bekliyor=None)
    return new


def _attempt(vault: Path) -> dict[str, Any]:
    if not (vault / ".git").exists():
        return _result("git_yok", "Kasa bir git deposu değil; yedek için kasa klasöründe 'git init' gerekir.")
    code, out = _git(vault, "rev-parse", "--absolute-git-dir", "--show-toplevel")
    if code == -2:
        return _result("git_bulunamadi", "git programı bulunamadı; kurulu ve PATH'te olmalı.")
    places = out.rstrip("\n").split("\n")
    # A broken .git makes git use a repository in a parent folder; that one is not ours to back up.
    if code != 0 or len(places) != 2 or not os.path.samefile(places[1], vault):
        return _result("git_hata", "git kasanın deposunu açamadı (bozuk olabilir ya da başka bir kullanıcıya ait).")
    git_dir = Path(places[0])
    if any((git_dir / name).exists() for name in _IN_PROGRESS) or _git(vault, "ls-files", "-u")[1].strip():
        return _result("yarim_islem", "Kasada yarım kalmış bir git işlemi var (merge, rebase, cherry-pick, revert ya da çakışma); önce onu bitir.")
    lock = git_dir / "index.lock"
    if lock.exists():
        return _result("git_hata", f"Git kilidi duruyor: {lock}. Çalışan bir git yoksa bu dosyayı elle sil.")
    code, out = _git(vault, "remote")
    remotes = out.split() if code == 0 else []
    if not remotes:
        return _result("remote_yok", "Kasanın git deposunda remote yok; yedek için 'git remote add origin <adres>' gerekir.")
    remote = "origin" if "origin" in remotes else remotes[0]
    code, branch = _git(vault, "symbolic-ref", "--short", "-q", "HEAD")
    branch = branch.strip()
    if code != 0 or not branch:
        return _result("dal_yok", "Kasa bir dalın üzerinde değil (detached HEAD).")
    # Check the addresses a push really goes to (pushurl and insteadOf/pushInsteadOf already applied); all must be private.
    code, urls_text = _git(vault, "remote", "get-url", "--push", "--all", remote)
    urls = [u.strip() for u in urls_text.split("\n") if u.strip()]
    private = [_is_private(vault, u) for u in urls]
    remote_branch = ("ls-remote", "--exit-code", "--heads", remote, f"refs/heads/{branch}")
    offline = _result("ertelendi", "Remote'a ulaşılamadı; sonraki güne kaldı.")
    if code != 0 or not private or not all(private):
        # gh gave no answer: being offline is not a privacy problem. Either way nothing is pushed.
        if False not in private and None in private and _net(vault, *remote_branch) not in (0, 2):
            return offline
        return _result("ozel_dogrulanamadi", "Remote'un özel olduğu doğrulanamadı; push yapılmadı.")
    # What was fetched is the baseline of the scan, so it must come from the place the push goes to.
    code, source = _git(vault, "remote", "get-url", remote)
    if code != 0 or not all(_same_repo(vault, source.strip(), u) for u in urls):
        return _result(
            "push_adresi_farkli",
            f"'{remote}' remote'unun gönderme adresi alma adresinden farklı (pushurl, pushInsteadOf ya da ikinci bir url); "
            "ne gönderileceği güvenle hesaplanamadı, push yapılmadı. İkisini aynı adres yap.",
        )

    on_remote = _net(vault, *remote_branch)  # 0 there, 2 no such branch
    if on_remote not in (0, 2):
        return offline
    ref = f"refs/remotes/{remote}/{branch}"
    fetched = 0
    if on_remote == 0:  # explicit refspec: the repository may have no remote.<name>.fetch, or another one
        fetched = _net(vault, "fetch", "--quiet", remote, f"+refs/heads/{branch}:{ref}", timeout=SLOW_TIMEOUT_S)
    if fetched != 0:
        return _timed_out(f"fetch {remote}") if fetched == -1 else offline
    has_ref = _git(vault, "rev-parse", "--verify", "-q", ref)[0] == 0
    if has_ref and on_remote == 2:
        return _result(
            "uzak_dal_yok",
            f"Uzaktaki '{branch}' dalı artık yok; yedek gönderilmedi. Bilerek silindiyse 'git push {remote} {branch}' ile yeniden aç.",
        )
    head = _git(vault, "rev-parse", "--verify", "-q", "HEAD")[1].strip()
    if has_ref and (not head or _count(vault, f"{head}..{ref}") > 0):
        return _result("uzak_ileride", "Uzak dalda yerelde olmayan commit var; birleştirme yapılmadı, push edilmedi.")

    # The snapshot is built in an index of our own: until it is scanned clean, the user's index and branch stay as they are.
    index = _state_dir(vault) / "backup-index"
    _drop_index(index)  # left by a killed run; ours alone, and we hold the backup lock
    try:
        if (git_dir / "index").is_file():
            shutil.copy2(git_dir / "index", index)  # keeps git's stat cache, so only changed files are read
        tree, failed = _stage(vault, index)
    finally:
        _drop_index(index)
    if not tree:
        return failed
    try:
        hit = _scan_unpushed(vault, ref if has_ref else None, head, tree)
    except (RuntimeError, ValueError):
        return _result("git_hata", "Gönderilecek içerik git'ten okunup taranamadı; push yapılmadı.")
    if hit:
        return hit

    warning: dict[str, Any] = {}
    code, entries = _git(vault, "ls-tree", "-r", "-z", tree)
    if code != 0:
        return _result("git_hata", "git ls-tree çalışmadı.")
    nested = [e.split("\t", 1)[1] for e in entries.split("\0") if e.startswith("160000 ")]
    if nested:
        warning["uyari"] = f"Kasanın içindeki ayrı git deposu yedeklenmiyor, notları yedekte yok: {', '.join(map(_shown, nested))}"
    if not _read_state(vault).get("enabled"):
        return _result("kapali", "Yedek çalışırken kapatıldı; push yapılmadı.")
    if not head and not entries:
        return _result("degisiklik_yok", "Kasada yedeklenecek dosya yok.")
    if not head or _git(vault, "rev-parse", f"{head}^{{tree}}")[1].strip() != tree:
        head = _commit(vault, branch, head, tree)
        if not head:
            return _result("git_hata", "git commit tamamlanamadı; kasa bu sırada başka bir git işlemiyle değişmiş olabilir.")
    else:
        if _read_state(vault).get("index_bekliyor") == head and _git(vault, "reset", "--quiet", timeout=SLOW_TIMEOUT_S)[0] == 0:
            _update_state(vault, index_bekliyor=None)
        if has_ref and _count(vault, f"{ref}..{head}") == 0:
            return _result("degisiklik_yok", "Yedeklenecek değişiklik yok.", **warning)
    # Exactly the scanned commit; repository settings must not add tags or submodules to it.
    code = _net(vault, "push", "--quiet", "--no-follow-tags", "--no-recurse-submodules", remote, f"{head}:refs/heads/{branch}", timeout=SLOW_TIMEOUT_S)
    if code == -1:
        return _timed_out(f"push {remote} {branch}")
    if code == -2 or (code != 0 and _net(vault, *remote_branch) not in (0, 2)):
        return _result("ertelendi", "Push tamamlanamadı; sonraki güne kaldı.")
    if code != 0:
        return _result("push_hata", "Push reddedildi ya da başarısız oldu; zorla push yapılmaz.")
    return _result("tamam", "Yedek push edildi.", **warning)


def _same_day(one: datetime, other: datetime) -> bool:
    return one.astimezone().date() == other.astimezone().date()  # the user's calendar day, not UTC's


def _run_backup(vault: str | Path, now: datetime | None, daily: bool) -> dict[str, Any]:
    when = _now(now)
    if not _read_state(vault).get("enabled"):
        return {"status": "kapali"}
    root = Path(vault)
    try:
        with file_lock(_state_dir(vault) / "backup", timeout=LOCK_TIMEOUT_S):
            state = _read_state(vault)
            if not state.get("enabled"):
                return {"status": "kapali"}
            if daily:
                last = _parse(state.get("last_attempt"))
                if last is not None and _same_day(last, when):
                    return {"status": "bugun_denendi"}
            try:
                result = _attempt(root)
            except Exception as exc:  # fail closed: report the type only, never a message that could hold a value
                result = _result("git_hata", f"Beklenmeyen hata: {type(exc).__name__}")
            if result["status"] == "kapali":
                return result  # switched off meanwhile: the day is not used up
            changes = {
                "last_attempt": when.isoformat(),
                "last_status": result["status"],
                "reason": result.get("reason", ""),
                "uyari": result.get("uyari"),
            }
            if result["status"] in ("tamam", "degisiklik_yok"):
                changes["last_success"] = when.isoformat()
            _update_state(vault, **changes)
            return result
    except MemoryStoreLockTimeout:
        return {"status": "mesgul"}


def simdi(vault: str | Path, now: datetime | None = None) -> dict[str, Any]:
    return _run_backup(vault, now, daily=False)


def gunluk(vault: str | Path, now: datetime | None = None) -> dict[str, Any]:
    return _run_backup(vault, now, daily=True)


def baslat_arka_planda(vault: str | Path) -> dict[str, Any]:
    """Start a detached ``backup --vault`` process without waiting; never raises."""
    try:
        state = _read_state(vault)
        if not state.get("enabled"):
            return {"started": False, "reason": "kapali"}
        last = _parse(state.get("last_attempt"))
        if last is not None and _same_day(last, _now(None)):
            return {"started": False, "reason": "bugun_denendi"}
        # -P, our own cwd and no inherited PYTHONPATH: the hook runs in a project folder whose modules must not be imported.
        cmd = [sys.executable, "-P", "-m", "brain_eleven.runtime.backup", "--vault", str(Path(vault).resolve())]
        pkg_root = str(Path(__file__).resolve().parents[2])
        kwargs: dict[str, Any] = {
            "cwd": pkg_root,
            "env": {**os.environ, "PYTHONPATH": pkg_root},
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "close_fds": True,
        }
        if os.name == "nt":
            kwargs["creationflags"] = (
                getattr(subprocess, "DETACHED_PROCESS", 0x8)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            )
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen(cmd, **kwargs)  # noqa: S603 - fixed argv, no shell
        return {"started": True}
    except Exception as exc:
        return {"started": False, "reason": f"error:{type(exc).__name__}"}


def ozet_satirlari(vault: str | Path, now: datetime | None = None) -> list[str]:
    info = durum(vault)
    if not info["enabled"]:
        return ["Yedek: kapalı"]
    when = _now(now)
    success = _parse(info["last_success"])
    lines = [f"Yedek: son başarılı {success.astimezone().date().isoformat()}" if success else "Yedek: henüz başarılı yedek yok"]
    if info["last_status"] in STOPPED:
        lines.append(f"Uyarı: son yedek denemesi durdu ({info['last_status']}): {info['reason'] or 'neden kayıtlı değil'}")
    if success is None or when - success > timedelta(days=STALE_AFTER_DAYS):
        why = "hiç başarılı yedek yok" if success is None else f"son başarılı yedek {STALE_AFTER_DAYS} günden eski"
        if info["last_status"] == "ertelendi" and info["reason"]:
            why += f" (son deneme: {info['reason']})"
        lines.append(f"Uyarı: {why}")
    if info["uyari"]:
        lines.append(f"Uyarı: {info['uyari']}")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m brain_eleven.runtime.backup")
    parser.add_argument("--vault", required=True)
    args = parser.parse_args(argv)
    result = gunluk(args.vault)
    print(result["status"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
