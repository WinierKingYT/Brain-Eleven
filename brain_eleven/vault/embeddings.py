"""G30 Optional local Ollama vector search, chunking, fail-open storage, and RRF fusion."""

from __future__ import annotations

from array import array
from collections import Counter
from collections.abc import Iterator
from contextlib import closing
from datetime import datetime, timezone
import json
import time
import math
import operator
import os
from pathlib import Path
import re
import socket
import sqlite3
from typing import Any, Callable
import unicodedata
import urllib.parse

from brain_eleven.runtime.capture_safety import has_secret, scrub_lines
from brain_eleven.runtime.path_safety import replace_with_retry

from .frontmatter import extract_title, is_private, parse_note
from .paths import state_dir_for_vault, validate_vault_root

DEFAULT_EMBED_URL = "http://127.0.0.1:11434"
DEFAULT_EMBED_MODEL = "bge-m3"
DEFAULT_EMBED_DIMS: int | None = None
EMBED_SYNC_TIMEOUT_S = 2.0
EMBED_CONTEXT_TIMEOUT_S = 2.0
EMBED_HOOK_TIMEOUT_S = 0.8
EMBED_WARM_CONNECT_TIMEOUT_S = 0.2
EMBED_WARM_TIMEOUT_S = 1.8
EMBED_LOAD_TIMEOUT_S = 120.0
EMBED_KEEP_ALIVE = "30m"
EMBED_WARM_TEXT = "warm"
EMBED_MAX_CHUNK_CHARS = 800
EMBED_MAX_BODY_CHUNKS = 3
RRF_K = 60
RRF_SCALE = 100.0
VECTOR_TOP_K = 24
HOOK_VECTOR_MIN_SIM = 0.48
# A hook hit at or over this similarity needs no shared words; from the floor above up to it, some must agree (measured with bge-m3).
HOOK_VECTOR_ALONE_SIM = 0.54
CONTEXT_VECTOR_MIN_SIM = 0.50
DEFAULT_SYNC_BATCH_SIZE = 4
EMBED_CONFIG_FILENAME = "embedding.json"

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
_SENTINEL = object()

EmbedFn = Callable[[list[str], str, int | None, float], list[list[float]]]
_EMBED_FN_OVERRIDE: EmbedFn | None = None

_DOT_FN = getattr(math, "sumprod", None) or (lambda a, b: sum(map(operator.mul, a, b)))


class EmbedError(RuntimeError):
    """Raised when local embedding config, transport, or model response fails."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def set_embed_fn_override(fn: EmbedFn | None) -> None:
    """Install or clear a deterministic in-process embedding function (for tests)."""
    global _EMBED_FN_OVERRIDE
    _EMBED_FN_OVERRIDE = fn


def validate_embed_url(url: str) -> str:
    """Validate that *url* targets an HTTP(S) loopback endpoint; refuse all remote/LAN hosts."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("Embedding URL cannot be empty")
    raw = url.strip().rstrip("/")
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError(f"Embedding URL must use http or https (got {parsed.scheme!r})")
    if parsed.username or parsed.password:
        raise ValueError("Embedding URL cannot include user credentials")
    host = (parsed.hostname or "").strip().lower()
    if host not in _LOOPBACK_HOSTS:
        raise ValueError(
            f"Refusing non-loopback embedding host {host!r}; only 127.0.0.1, ::1, and localhost are allowed"
        )
    if not parsed.netloc:
        raise ValueError("Embedding URL missing host")
    return raw


def embed_config_path(vault: str | Path) -> Path:
    """Return path to out-of-vault ``embedding.json`` config."""
    return state_dir_for_vault(vault) / EMBED_CONFIG_FILENAME


def _default_config() -> dict[str, Any]:
    return {
        "enabled": False,
        "url": DEFAULT_EMBED_URL,
        "model": DEFAULT_EMBED_MODEL,
        "dims": DEFAULT_EMBED_DIMS,
    }


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    replace_with_retry(tmp, path)


def load_embed_config(vault: str | Path) -> dict[str, Any]:
    """Load out-of-vault embedding settings, defaulting to ``enabled: False``."""
    cfg = _default_config()
    cfg_path = embed_config_path(vault)
    if not cfg_path.is_file():
        return cfg
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        cfg["config_error"] = f"corrupt_config:{type(exc).__name__}"
        return cfg
    if not isinstance(raw, dict):
        cfg["config_error"] = "invalid_config_type"
        return cfg

    enabled = bool(raw.get("enabled", False))
    raw_url = str(raw.get("url") or DEFAULT_EMBED_URL).strip()
    try:
        clean_url = validate_embed_url(raw_url)
    except ValueError as exc:
        cfg["enabled"] = False
        cfg["url"] = raw_url
        cfg["config_error"] = f"non_loopback_url:{exc}"
        return cfg

    model = str(raw.get("model") or DEFAULT_EMBED_MODEL).strip() or DEFAULT_EMBED_MODEL
    dims_raw = raw.get("dims", DEFAULT_EMBED_DIMS)
    if dims_raw is None:
        dims: int | None = None
    elif isinstance(dims_raw, int) and not isinstance(dims_raw, bool) and dims_raw > 0:
        dims = dims_raw
    else:
        dims = DEFAULT_EMBED_DIMS
    return {"enabled": enabled, "url": clean_url, "model": model, "dims": dims, "auto": bool(raw.get("auto", False))}


def save_embed_config(
    vault: str | Path,
    *,
    enabled: bool,
    url: str | None = None,
    model: str | None = None,
    dims: Any = _SENTINEL,
    auto: bool | None = None,
) -> dict[str, Any]:
    """Validate and atomically persist ``embedding.json`` in state_dir."""
    cur = load_embed_config(vault)
    clean_url = validate_embed_url(url if url is not None else str(cur.get("url") or DEFAULT_EMBED_URL))
    clean_model = (model if model is not None else str(cur.get("model") or DEFAULT_EMBED_MODEL)).strip()
    if not clean_model:
        raise ValueError("Embedding model cannot be empty")
    if dims is _SENTINEL:
        clean_dims = cur.get("dims", DEFAULT_EMBED_DIMS)
    elif dims is None:
        clean_dims = None
    elif isinstance(dims, int) and not isinstance(dims, bool) and dims > 0:
        clean_dims = dims
    else:
        raise ValueError("dims must be a positive integer or None")

    payload: dict[str, Any] = {
        "enabled": bool(enabled),
        "url": clean_url,
        "model": clean_model,
        "dims": clean_dims,
        "auto": bool(cur.get("auto", False)) if auto is None else bool(auto),
    }
    _atomic_write_json(embed_config_path(vault), payload)
    _clear_auto_probe(vault)
    return payload


def enable_embeddings(
    vault: str | Path,
    *,
    model: str | None = None,
    dims: Any = _SENTINEL,
    url: str | None = None,
    auto: bool = False,
) -> dict[str, Any]:
    """Enable local embeddings in out-of-vault config and return new status.

    ``auto=True`` (B6): vectors are used only while local Ollama answers and the model is installed;
    otherwise search silently stays keyword-only. The check is cached for ``AUTO_PROBE_TTL_S``.
    """
    resolved_model = model.strip() if isinstance(model, str) and model.strip() else None
    resolved_dims = dims
    if resolved_dims is _SENTINEL and resolved_model is not None:
        # bge-m3 and non-Qwen models default to their native dimensions unless caller sets --dims
        resolved_dims = DEFAULT_EMBED_DIMS if "qwen3-embedding" in resolved_model.lower() else None
    cfg = save_embed_config(vault, enabled=True, url=url, model=resolved_model, dims=resolved_dims, auto=auto)
    return {"status": "ENABLED", **cfg, "config_path": str(embed_config_path(vault))}


def disable_embeddings(vault: str | Path) -> dict[str, Any]:
    """Disable local embeddings without deleting cached vectors."""
    cur = load_embed_config(vault)
    url = str(cur.get("url") or DEFAULT_EMBED_URL)
    try:
        validate_embed_url(url)
    except ValueError:
        url = DEFAULT_EMBED_URL
    cfg = save_embed_config(vault, enabled=False, url=url, model=cur.get("model"), dims=cur.get("dims"), auto=False)
    return {"status": "DISABLED", **cfg, "config_path": str(embed_config_path(vault))}


def call_ollama_embed(
    texts: list[str],
    *,
    url: str = DEFAULT_EMBED_URL,
    model: str = DEFAULT_EMBED_MODEL,
    dims: int | None = DEFAULT_EMBED_DIMS,
    timeout: float = EMBED_SYNC_TIMEOUT_S,
    keep_alive: str | int | None = EMBED_KEEP_ALIVE,
) -> list[list[float]]:
    """Request batch embeddings from local Ollama ``/api/embed`` (loopback only)."""
    clean_url = validate_embed_url(url)
    if not texts:
        return []
    if _EMBED_FN_OVERRIDE is not None:
        vecs = _EMBED_FN_OVERRIDE(list(texts), model, dims, timeout)
    else:
        body: dict[str, Any] = {"model": model, "input": list(texts), "truncate": True}
        if dims is not None and dims > 0:
            body["dimensions"] = dims
        if keep_alive is not None:
            body["keep_alive"] = keep_alive
        import urllib.error  # loaded only when Ollama is called (keeps hook start fast)
        import urllib.request

        req = urllib.request.Request(
            f"{clean_url}/api/embed",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=timeout) as resp:
                raw_resp = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")
            except OSError:
                pass
            if exc.code == 404 or "not found" in err_body.lower():
                raise EmbedError("model_missing", f"Ollama model missing ({model}): {err_body or exc.reason}") from exc
            raise EmbedError("http_error", f"Ollama HTTP {exc.code}: {err_body or exc.reason}") from exc
        except (TimeoutError, urllib.error.URLError) as exc:
            reason_obj = getattr(exc, "reason", exc)
            if isinstance(reason_obj, TimeoutError) or "timed out" in str(reason_obj).lower():
                raise EmbedError("timeout", f"Ollama embed timed out after {timeout:.2f}s") from exc
            raise EmbedError("unreachable", f"Ollama unreachable at {clean_url}: {reason_obj}") from exc
        except OSError as exc:
            raise EmbedError("io_error", f"Ollama socket error: {exc}") from exc

        try:
            data = json.loads(raw_resp)
        except json.JSONDecodeError as exc:
            raise EmbedError("bad_response", f"Invalid Ollama JSON response: {exc}") from exc
        vecs = data.get("embeddings") if isinstance(data, dict) else None

    if not isinstance(vecs, list) or len(vecs) != len(texts):
        raise EmbedError("bad_response", f"Expected {len(texts)} embeddings, got {type(vecs).__name__}")

    out: list[list[float]] = []
    for vec in vecs:
        if not isinstance(vec, list) or not vec:
            raise EmbedError("bad_response", "Empty embedding vector returned")
        floats = [float(x) for x in vec]
        if dims is not None and dims > 0 and len(floats) > dims:
            floats = floats[:dims]
        out.append(floats)
    return out


def _scrub_body_keep_paragraphs(text: str) -> str:
    return "\n".join(line.strip() for line in scrub_lines(text) if line is not None)


def _trim_chunk(text: str, max_chars: int = EMBED_MAX_CHUNK_CHARS) -> str:
    clean = text.strip()
    if len(clean) <= max_chars:
        return clean
    cut = clean[:max_chars].rsplit(" ", 1)[0].strip()
    return cut if len(cut) >= max_chars // 2 else clean[:max_chars].strip()


def _split_long_paragraph(para: str, max_chars: int = EMBED_MAX_CHUNK_CHARS) -> list[str]:
    clean = para.strip()
    if len(clean) <= max_chars:
        return [clean] if clean else []
    pieces: list[str] = []
    remaining = clean
    while remaining:
        if len(remaining) <= max_chars:
            pieces.append(remaining)
            break
        slice_part = remaining[:max_chars]
        split_at = slice_part.rfind(" ")
        if split_at < max_chars // 2:
            split_at = max_chars
        pieces.append(remaining[:split_at].strip())
        remaining = remaining[split_at:].strip()
    return [p for p in pieces if p]


def chunk_note_for_embedding(title: str, body: str) -> list[str]:
    """Return 1 title+first-paragraph chunk plus up to 3 body chunks (<= 800 chars each)."""
    safe_title = "" if has_secret(title or "") else (title or "").strip()
    scrubbed = _scrub_body_keep_paragraphs(body)
    raw_paras = [p.strip() for p in re.split(r"\n\s*\n+", scrubbed) if p.strip()]
    # Skip duplicating leading `# Title` paragraph if it only repeats safe_title
    if raw_paras and safe_title and raw_paras[0].lstrip("#").strip() == safe_title:
        raw_paras = raw_paras[1:]

    chunks: list[str] = []
    if raw_paras:
        lead = f"{safe_title}\n\n{raw_paras[0]}" if safe_title else raw_paras[0]
        chunks.append(_trim_chunk(lead, EMBED_MAX_CHUNK_CHARS))
        rest_paras = raw_paras[1:]
    else:
        chunks.append(_trim_chunk(safe_title or "Not", EMBED_MAX_CHUNK_CHARS))
        rest_paras = []

    expanded_paras: list[str] = []
    for para in rest_paras:
        expanded_paras.extend(_split_long_paragraph(para, EMBED_MAX_CHUNK_CHARS))

    current = ""
    body_chunks: list[str] = []
    for piece in expanded_paras:
        candidate = f"{current}\n\n{piece}" if current else piece
        if len(candidate) <= EMBED_MAX_CHUNK_CHARS:
            current = candidate
        else:
            if current:
                body_chunks.append(current)
                if len(body_chunks) >= EMBED_MAX_BODY_CHUNKS:
                    current = ""
                    break
            current = _trim_chunk(piece, EMBED_MAX_CHUNK_CHARS)
    if current and len(body_chunks) < EMBED_MAX_BODY_CHUNKS:
        body_chunks.append(current)

    chunks.extend(body_chunks[:EMBED_MAX_BODY_CHUNKS])
    return [c for c in chunks if c]


def pack_vector(vec: list[float]) -> tuple[bytes, float, int]:
    """Pack float list to ``array('f')`` bytes and compute L2 norm."""
    arr = array("f", (float(x) for x in vec))
    norm = math.sqrt(_DOT_FN(arr, arr))
    return arr.tobytes(), norm, len(arr)


def is_note_embeddable(rel_path: str, note_type: str, visibility: str, validity: str) -> bool:
    """Return True when a note participates in semantic embedding storage and search."""
    if is_private(visibility):
        return False
    if str(validity or "").strip().lower() == "rejected":
        return False
    nt = str(note_type or "").strip().lower()
    if nt == "synonyms":
        return False
    folded = unicodedata.normalize("NFC", rel_path.replace("\\", "/")).casefold()
    if folded == "bilgi/eşanlamlılar.md" or folded.startswith(("arşiv/", "günlük/")):
        return False
    return True


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _upsert_pending(conn: sqlite3.Connection, rel_path: str, sha256: str, reason: str) -> None:
    conn.execute(
        """
        INSERT INTO vector_pending(rel_path, sha256, reason, updated_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(rel_path) DO UPDATE SET
            sha256 = excluded.sha256,
            reason = excluded.reason,
            updated_at = excluded.updated_at
        """,
        (rel_path, sha256, reason[:240], _utc_now()),
    )


def _store_note_vectors(
    conn: sqlite3.Connection,
    rel_path: str,
    sha256: str,
    model: str,
    vecs: list[list[float]],
) -> int:
    conn.execute("DELETE FROM vectors WHERE rel_path = ?", (rel_path,))
    rows: list[tuple[Any, ...]] = []
    for idx, vec in enumerate(vecs):
        blob, norm, dims = pack_vector(vec)
        if norm <= 0.0:
            continue
        rows.append((rel_path, sha256, idx, model, dims, norm, blob))
    if rows:
        conn.executemany(
            """
            INSERT INTO vectors(rel_path, sha256, chunk, model, dims, norm, vec)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
    conn.execute("DELETE FROM vector_pending WHERE rel_path = ?", (rel_path,))
    return len(rows)


def try_embed_note_after_write(vault: str | Path, rel_path: str, sha256: str, raw_text: str) -> str:
    """Best-effort post-write embedding (2s timeout); marks note ``pending`` on failure."""
    vault_root = validate_vault_root(vault)
    cfg = load_embed_config(vault_root)
    if not cfg.get("enabled"):
        return "disabled"
    if cfg.get("auto") and not auto_vector_state(vault_root, cfg)["active"]:
        return "auto_off"

    fm, body = parse_note(raw_text)
    note_type = str(fm.get("type") or "").strip().lower()
    visibility = str(fm.get("visibility") or "public").strip().lower()
    validity = str(fm.get("validity") or "valid").strip().lower()
    clean_rel = rel_path.replace("\\", "/")
    if not is_note_embeddable(clean_rel, note_type, visibility, validity):
        return "skipped"

    from .index import _connect, _ensure_schema, index_db_path

    db_path = index_db_path(vault_root)
    title = extract_title(clean_rel, fm, body)
    chunks = chunk_note_for_embedding(title, body)
    if not chunks:
        return "skipped"

    model = str(cfg["model"])
    dims = cfg["dims"]
    try:
        with closing(_connect(db_path)) as conn:
            _ensure_schema(conn, vault_root)
            existing = conn.execute(
                "SELECT sha256, model, dims FROM vectors WHERE rel_path = ? ORDER BY chunk",
                (clean_rel,),
            ).fetchall()
            if existing and all(
                r["sha256"] == sha256 and r["model"] == model and (dims is None or r["dims"] == dims)
                for r in existing
            ):
                conn.execute("DELETE FROM vector_pending WHERE rel_path = ?", (clean_rel,))
                return "unchanged"

        vecs = call_ollama_embed(
            chunks,
            url=str(cfg["url"]),
            model=model,
            dims=dims,
            timeout=EMBED_SYNC_TIMEOUT_S,
        )
        with closing(_connect(db_path)) as conn:
            _ensure_schema(conn, vault_root)
            conn.execute("BEGIN")
            _store_note_vectors(conn, clean_rel, sha256, model, vecs)
            conn.execute("COMMIT")
        return "embedded"
    except Exception as exc:
        reason = exc.reason if isinstance(exc, EmbedError) else type(exc).__name__
        try:
            with closing(_connect(db_path)) as conn:
                _ensure_schema(conn, vault_root)
                conn.execute("BEGIN")
                _upsert_pending(conn, clean_rel, sha256, reason)
                conn.execute("COMMIT")
        except Exception:
            pass
        return "pending"


def sync_embeddings(
    vault: str | Path,
    *,
    batch_size: int = DEFAULT_SYNC_BATCH_SIZE,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Synchronize note vectors for changed/pending notes in batches; never re-embeds same sha256."""
    if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1:
        raise ValueError("batch_size must be a positive integer")
    vault_root = validate_vault_root(vault)
    cfg = load_embed_config(vault_root)
    if not cfg.get("enabled"):
        return {
            "status": "DISABLED",
            "error": cfg.get("config_error") or "Embeddings are disabled; run `embed enable` first.",
            **cfg,
        }
    clean_url = validate_embed_url(str(cfg["url"]))
    model = str(cfg["model"])
    dims = cfg["dims"]

    from .index import _connect, _ensure_schema, index_db_path, sync_vault

    sync_vault(vault_root)
    db_path = index_db_path(vault_root)
    with closing(_connect(db_path)) as conn:
        _ensure_schema(conn, vault_root)
        note_rows = conn.execute(
            "SELECT rel_path, sha256, title, note_type, visibility, validity, body FROM notes ORDER BY rel_path"
        ).fetchall()
        vec_rows = conn.execute("SELECT rel_path, sha256, model, dims FROM vectors ORDER BY rel_path, chunk").fetchall()

        vec_meta: dict[str, tuple[str, str, set[int]]] = {}
        for vr in vec_rows:
            rp = vr["rel_path"]
            if rp not in vec_meta:
                vec_meta[rp] = (vr["sha256"], vr["model"], {int(vr["dims"])})
            else:
                vec_meta[rp][2].add(int(vr["dims"]))

        allowed_set: set[str] = set()
        todo: list[tuple[str, str, list[str]]] = []
        skipped_unchanged = 0
        for row in note_rows:
            rp = row["rel_path"]
            if not is_note_embeddable(rp, row["note_type"], row["visibility"], row["validity"]):
                continue
            allowed_set.add(rp)
            existing = vec_meta.get(rp)
            if (
                existing is not None
                and existing[0] == row["sha256"]
                and existing[1] == model
                and (dims is None or existing[2] == {dims})
            ):
                skipped_unchanged += 1
                continue
            chunks = chunk_note_for_embedding(row["title"], row["body"])
            if chunks:
                todo.append((rp, row["sha256"], chunks))

        stale_vecs = [rp for rp in vec_meta if rp not in allowed_set]
        conn.execute("BEGIN")
        if stale_vecs:
            conn.executemany("DELETE FROM vectors WHERE rel_path = ?", [(p,) for p in stale_vecs])
            conn.executemany("DELETE FROM vector_pending WHERE rel_path = ?", [(p,) for p in stale_vecs])
        # Clear pending for already up-to-date notes
        up_to_date = [p for p in allowed_set if p not in {t[0] for t in todo}]
        if up_to_date:
            conn.executemany("DELETE FROM vector_pending WHERE rel_path = ?", [(p,) for p in up_to_date])
        conn.execute("COMMIT")

    embedded_notes = 0
    failed_notes: list[dict[str, str]] = []
    total_todo = len(todo)

    pending_batches: list[list[tuple[str, str, list[str]]]] = []
    idx = 0
    while idx < total_todo:
        batch_notes: list[tuple[str, str, list[str]]] = []
        chunk_sum = 0
        while idx < total_todo:
            rp, sha, chunks = todo[idx]
            if batch_notes and chunk_sum + len(chunks) > batch_size:
                break
            batch_notes.append((rp, sha, chunks))
            chunk_sum += len(chunks)
            idx += 1
        pending_batches.append(batch_notes)

    call_timeout = EMBED_LOAD_TIMEOUT_S  # the first request may have to load the model
    for batch_notes in pending_batches:
        sub_queue = [batch_notes]
        while sub_queue:
            sub = sub_queue.pop(0)
            this_timeout, call_timeout = call_timeout, EMBED_SYNC_TIMEOUT_S
            flat_texts = [c for _, _, chunks in sub for c in chunks]
            try:
                all_vecs = call_ollama_embed(
                    flat_texts,
                    url=clean_url,
                    model=model,
                    dims=dims,
                    timeout=this_timeout,
                )
                with closing(_connect(db_path)) as conn:
                    _ensure_schema(conn, vault_root)
                    conn.execute("BEGIN")
                    cursor = 0
                    for rp, sha, chunks in sub:
                        n_chunks = len(chunks)
                        note_vecs = all_vecs[cursor : cursor + n_chunks]
                        cursor += n_chunks
                        _store_note_vectors(conn, rp, sha, model, note_vecs)
                        embedded_notes += 1
                        if progress_cb is not None:
                            progress_cb(embedded_notes, total_todo, rp)
                    conn.execute("COMMIT")
            except Exception as exc:
                reason = exc.reason if isinstance(exc, EmbedError) else type(exc).__name__
                if reason == "timeout" and len(sub) > 1:
                    mid = len(sub) // 2
                    sub_queue.insert(0, sub[mid:])
                    sub_queue.insert(0, sub[:mid])
                    continue
                with closing(_connect(db_path)) as conn:
                    _ensure_schema(conn, vault_root)
                    conn.execute("BEGIN")
                    for rp, sha, _ in sub:
                        _upsert_pending(conn, rp, sha, reason)
                        failed_notes.append({"rel_path": rp, "reason": reason})
                    conn.execute("COMMIT")

    with closing(_connect(db_path)) as conn:
        _ensure_schema(conn, vault_root)
        pending_remaining = int(conn.execute("SELECT COUNT(*) FROM vector_pending").fetchone()[0])
        total_vector_rows = int(conn.execute("SELECT COUNT(*) FROM vectors").fetchone()[0])

    return {
        "status": "PARTIAL" if failed_notes else "SYNCED",
        "model": model,
        "dims": dims,
        "url": clean_url,
        "embedded_notes": embedded_notes,
        "skipped_unchanged": skipped_unchanged,
        "pending_remaining": pending_remaining,
        "failed_notes": failed_notes,
        "total_vector_rows": total_vector_rows,
    }


def _check_ollama_reachable(url: str, timeout: float = 0.8) -> tuple[bool, list[str]]:
    try:
        clean_url = validate_embed_url(url)
    except ValueError:
        return False, []
    import urllib.request

    req = urllib.request.Request(f"{clean_url}/api/tags", method="GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        models = [str(m.get("name") or "") for m in (data.get("models") or []) if isinstance(m, dict)]
        return True, [m for m in models if m]
    except Exception:
        return False, []


AUTO_PROBE_FILENAME = "embed-auto-probe.json"
AUTO_PROBE_TTL_S = 600.0
AUTO_PROBE_TIMEOUT_S = 0.3


def _auto_probe_path(vault: str | Path) -> Path:
    return state_dir_for_vault(vault) / AUTO_PROBE_FILENAME


def _clear_auto_probe(vault: str | Path) -> None:
    try:
        _auto_probe_path(vault).unlink(missing_ok=True)
    except OSError:
        pass


def _model_present(model: str, models: list[str]) -> bool:
    return model in models or f"{model}:latest" in models


def auto_vector_state(vault: str | Path, cfg: dict[str, Any] | None = None, *, refresh: bool = False) -> dict[str, Any]:
    """Whether vectors are usable right now. Manual mode: as configured. Auto mode: Ollama + model, cached."""
    conf = cfg if cfg is not None else load_embed_config(vault)
    if not conf.get("enabled"):
        return {"mode": "off", "active": False, "reason": conf.get("config_error") or "disabled"}
    if not conf.get("auto"):
        return {"mode": "manual", "active": True, "reason": "enabled"}
    path = _auto_probe_path(vault)
    now = time.time()
    if not refresh:
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            if (
                isinstance(cached, dict)
                and cached.get("url") == conf.get("url")
                and cached.get("model") == conf.get("model")
                and 0 <= now - float(cached.get("checked_at", 0)) < AUTO_PROBE_TTL_S
            ):
                return {"mode": "auto", "active": bool(cached.get("active")), "reason": str(cached.get("reason") or "")}
        except (OSError, ValueError, TypeError):
            pass
    if _EMBED_FN_OVERRIDE is not None:
        active, reason = True, "test_override"
    else:
        reachable, models = _check_ollama_reachable(str(conf.get("url") or DEFAULT_EMBED_URL), timeout=AUTO_PROBE_TIMEOUT_S)
        if not reachable:
            active, reason = False, "ollama_unreachable"
        elif not _model_present(str(conf.get("model") or ""), models):
            active, reason = False, "model_missing"
        else:
            active, reason = True, "ollama_ready"
    try:
        _atomic_write_json(
            path,
            {"checked_at": now, "active": active, "reason": reason, "url": conf.get("url"), "model": conf.get("model")},
        )
    except OSError:
        pass
    return {"mode": "auto", "active": active, "reason": reason}


# B16: keep vectors current without an owner step. SessionStart starts a detached `embed sync`
# when vectors are active and some note changed outside Brain (Obsidian edits, git pulls).
BACKGROUND_SYNC = True
BG_SYNC_STATE_FILENAME = "embed-bg-sync.json"
BG_SYNC_MIN_INTERVAL_S = 600.0
BG_SYNC_RETRY_SAME_BACKLOG_S = 6 * 3600.0
_BG_SPAWN_OVERRIDE: Callable[[Path], None] | None = None


def set_bg_spawn_override(fn: Callable[[Path], None] | None) -> None:
    """Test hook: replace the detached ``embed sync`` process with an in-process callable."""
    global _BG_SPAWN_OVERRIDE
    _BG_SPAWN_OVERRIDE = fn


def embed_backlog(vault: str | Path, cfg: dict[str, Any] | None = None) -> tuple[str, list[str]]:
    """Embeddable notes whose vectors are missing, stale, from another model, or pending (index read only).

    Returns ``(digest, rel_paths)``; the digest changes whenever the set of (path, sha256) changes.
    """
    import hashlib

    from .index import index_db_path

    vault_root = Path(vault)
    conf = cfg if cfg is not None else load_embed_config(vault_root)
    db = index_db_path(vault_root)
    if not db.is_file():
        return "", []
    model = str(conf.get("model") or DEFAULT_EMBED_MODEL)
    out: list[str] = []
    with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)) as conn:
        rows = conn.execute(
            """
            SELECT n.rel_path, n.sha256, n.note_type, n.visibility, n.validity
            FROM notes n
            LEFT JOIN vectors v ON v.rel_path = n.rel_path AND v.chunk = 0
            WHERE v.rel_path IS NULL OR v.sha256 != n.sha256 OR v.model != ?
            UNION
            SELECT n.rel_path, n.sha256, n.note_type, n.visibility, n.validity
            FROM notes n JOIN vector_pending p ON p.rel_path = n.rel_path
            ORDER BY 1
            """,
            (model,),
        ).fetchall()
    for rel, sha, nt, vis, val in rows:
        if is_note_embeddable(rel, nt, vis, val):
            out.append(f"{rel}\t{sha}")
    if not out:
        return "", []
    return hashlib.sha256("\n".join(out).encode("utf-8")).hexdigest()[:16], [r.split("\t", 1)[0] for r in out]


def _spawn_embed_sync_process(vault_root: Path) -> None:
    _spawn_detached(["-m", "brain_eleven", "--vault", str(Path(vault_root).resolve()), "embed", "sync", "--batch-size", "8"])


def _spawn_detached(py_args: list[str]) -> None:
    import subprocess
    import sys

    # -P, our own cwd and no inherited PYTHONPATH: the hook runs in a project folder whose modules must not be imported.
    cmd = [sys.executable, "-P", *py_args]
    # Hooks run through launcher.py, which puts the repo on sys.path; the child needs the same.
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


MODEL_LOAD_STATE_FILENAME = "embed-model-load.json"
_LOAD_MODEL_CODE = (
    "import sys; from brain_eleven.vault.embeddings import EMBED_LOAD_TIMEOUT_S, warm_embeddings; "
    "warm_embeddings(sys.argv[1], timeout=EMBED_LOAD_TIMEOUT_S)"
)


def load_model_in_background(vault: str | Path) -> bool:
    """Load the model from a detached process; fails open.

    Ollama drops a load when the request that started it closes, so a hook's short request can never load a cold model.
    """
    if not BACKGROUND_SYNC or _EMBED_FN_OVERRIDE is not None:
        return False
    try:
        st_path = state_dir_for_vault(vault) / MODEL_LOAD_STATE_FILENAME
        try:
            if 0 <= time.time() - st_path.stat().st_mtime < EMBED_LOAD_TIMEOUT_S:
                return False
        except OSError:
            pass
        _atomic_write_json(st_path, {"started_at": time.time()})
        _spawn_detached(["-c", _LOAD_MODEL_CODE, str(Path(vault).resolve())])
        return True
    except Exception:
        return False


def maybe_start_background_sync(vault: str | Path, *, now: float | None = None) -> dict[str, Any]:
    """Start a detached ``embed sync`` when vectors are active and notes changed; never blocks, fails open.

    Skips when: flag off, vectors off or inactive (auto mode without Ollama/model), nothing to embed,
    a start within ``BG_SYNC_MIN_INTERVAL_S``, or the same backlog already started within 6 hours.
    """
    if not BACKGROUND_SYNC:
        return {"started": False, "reason": "flag_off"}
    try:
        vault_root = Path(vault)
        cfg = load_embed_config(vault_root)
        if not cfg.get("enabled"):
            return {"started": False, "reason": "disabled"}
        if _EMBED_FN_OVERRIDE is not None and _BG_SPAWN_OVERRIDE is None:
            return {"started": False, "reason": "test_override"}
        state = auto_vector_state(vault_root, cfg)
        if not state.get("active"):
            return {"started": False, "reason": f"inactive:{state.get('reason')}"}
        t = time.time() if now is None else now
        st_path = state_dir_for_vault(vault_root) / BG_SYNC_STATE_FILENAME
        try:
            last = json.loads(st_path.read_text(encoding="utf-8"))
            if not isinstance(last, dict):
                last = {}
        except (OSError, ValueError):
            last = {}
        since = t - float(last.get("started_at", 0) or 0)
        if 0 <= since < BG_SYNC_MIN_INTERVAL_S:
            return {"started": False, "reason": "recent"}
        digest, paths = embed_backlog(vault_root, cfg)
        if not paths:
            return {"started": False, "reason": "up_to_date"}
        if digest == last.get("backlog") and 0 <= since < BG_SYNC_RETRY_SAME_BACKLOG_S:
            return {"started": False, "reason": "same_backlog"}
        _atomic_write_json(st_path, {"started_at": t, "backlog": digest, "notes": len(paths)})
        (_BG_SPAWN_OVERRIDE or _spawn_embed_sync_process)(vault_root)
        return {"started": True, "notes": len(paths)}
    except Exception as exc:
        return {"started": False, "reason": f"error:{type(exc).__name__}"}


def ensure_auto_embed_config(vault: str | Path) -> dict[str, Any]:
    """B16 (install): turn on auto vectors only when the owner never chose; never overrides a choice."""
    if embed_config_path(vault).is_file():
        return {"changed": False, "mode": get_embed_stats(vault)["mode"]}
    enable_embeddings(vault, auto=True)
    return {"changed": True, "mode": "auto"}


def get_embed_stats(vault: str | Path, *, db_path: Path | None = None) -> dict[str, Any]:
    """Return fast local config + SQLite vector/pending counts (no network call)."""
    vault_root = validate_vault_root(vault)
    cfg = load_embed_config(vault_root)
    if db_path is None:
        from .index import index_db_path

        db_path = index_db_path(vault_root)
    vector_notes = 0
    vector_rows = 0
    pending_count = 0
    if db_path.is_file():
        from .index import _connect, _ensure_schema

        try:
            with closing(_connect(db_path)) as conn:
                _ensure_schema(conn, vault_root)
                vector_notes = int(conn.execute("SELECT COUNT(DISTINCT rel_path) FROM vectors").fetchone()[0])
                vector_rows = int(conn.execute("SELECT COUNT(*) FROM vectors").fetchone()[0])
                pending_count = int(conn.execute("SELECT COUNT(*) FROM vector_pending").fetchone()[0])
        except sqlite3.Error:
            pass
    return {
        "enabled": bool(cfg.get("enabled")),
        "mode": "off" if not cfg.get("enabled") else ("auto" if cfg.get("auto") else "manual"),
        "url": cfg.get("url"),
        "model": cfg.get("model"),
        "dims": cfg.get("dims"),
        "vector_notes": vector_notes,
        "vector_rows": vector_rows,
        "pending_count": pending_count,
        **({"config_error": cfg["config_error"]} if "config_error" in cfg else {}),
    }


def get_embed_status(vault: str | Path) -> dict[str, Any]:
    """Return detailed embedding status including local Ollama reachability and model availability."""
    stats = get_embed_stats(vault)
    reachable, models = _check_ollama_reachable(str(stats["url"] or DEFAULT_EMBED_URL))
    model = str(stats["model"] or "")
    model_present = _model_present(model, models) if reachable else False
    out: dict[str, Any] = {
        "status": "ENABLED" if stats["enabled"] else "DISABLED",
        **stats,
        "ollama_reachable": reachable,
        "model_installed": model_present,
        "installed_models": models if reachable else [],
    }
    if stats.get("mode") == "auto":
        state = auto_vector_state(vault, refresh=True)
        out["auto"] = {"active": state["active"], "reason": state["reason"]}
    return out


_LAST_QUERY: tuple[str, str, list[float]] | None = None


def last_query_vector(text: str) -> tuple[str, list[float]] | None:
    """``(model, vector)`` of the search this process just made for *text*, or None."""
    if _LAST_QUERY is None or _LAST_QUERY[0] != text.strip():
        return None
    return _LAST_QUERY[1], _LAST_QUERY[2]


def verify_active_chunks(
    query: str, parts: dict[str, str], cfg: dict[str, Any], timeout: float, min_sim: float
) -> dict[str, float]:
    """Recheck only the visible text of mixed chunks against the same local query vector."""
    cached = last_query_vector(query)
    if not cached or timeout <= 0 or not parts:
        return {}
    model, vector = cached
    if model != str(cfg.get("model") or DEFAULT_EMBED_MODEL):
        return {}
    try:
        vectors = call_ollama_embed(
            list(parts.values()), url=str(cfg.get("url") or DEFAULT_EMBED_URL),
            model=model, dims=len(vector), timeout=timeout,
        )
        q_norm = math.sqrt(_DOT_FN(vector, vector))
        scores = {}
        for path, vec in zip(parts, vectors, strict=True):
            norm = q_norm * math.sqrt(_DOT_FN(vec, vec))
            if norm > 0:
                sim = _DOT_FN(vector, vec) / norm
                if math.isfinite(sim) and sim >= min_sim:
                    scores[path] = round(sim, 6)
        return scores
    except Exception:
        return {}


def vector_search_allowed(
    conn: sqlite3.Connection,
    allowed_paths: list[str],
    query: str,
    *,
    cfg: dict[str, Any],
    timeout: float,
    min_sim: float,
    top_k: int = VECTOR_TOP_K,
    chunks_out: dict[str, tuple[int, int]] | None = None,
    expected: dict[str, sqlite3.Row] | None = None,
) -> tuple[list[tuple[str, float]], dict[str, Any]]:
    """Score *allowed_paths* by max chunk cosine similarity against *query*; fail open.

    A vector made from an older text of its note is left out. *chunks_out* gets each note's best chunk number (the first
    of equal ones) and how many chunks it has.
    """
    global _LAST_QUERY
    _LAST_QUERY = None
    if not cfg.get("enabled"):
        return [], {"vector": "off", "vector_reason": cfg.get("config_error") or "disabled"}
    clean_query = (query or "").strip()
    if not clean_query or not allowed_paths:
        return [], {"vector": "off", "vector_reason": "empty_candidates"}

    try:
        clean_url = validate_embed_url(str(cfg.get("url") or DEFAULT_EMBED_URL))
    except ValueError:
        return [], {"vector": "off", "vector_reason": "invalid_url"}

    model = str(cfg.get("model") or DEFAULT_EMBED_MODEL)
    dims = cfg.get("dims")

    from .index import _SQL_CHUNK, _same_note_version

    dims_clause = " AND v.dims = ?" if isinstance(dims, int) and dims > 0 else ""
    def batches() -> Iterator[tuple[str, list[Any]]]:
        for start in range(0, len(allowed_paths), _SQL_CHUNK):
            batch = allowed_paths[start : start + _SQL_CHUNK]
            placeholders = ",".join("?" for _ in batch)
            params: list[Any] = batch + [model]
            if dims_clause:
                params.append(dims)
            source = (
                "FROM vectors v JOIN notes n ON n.rel_path = v.rel_path AND n.sha256 = v.sha256"
                f" WHERE v.rel_path IN ({placeholders}) AND v.model = ?{dims_clause}"
            )
            yield source, params

    # Release the read cursor before waiting for the model.
    for source, params in batches():
        with closing(conn.execute(f"SELECT 1 {source} LIMIT 1", params)) as cursor:
            if cursor.fetchone() is not None:
                break
    else:
        return [], {"vector": "off", "vector_reason": "no_vectors"}

    try:
        q_vecs = call_ollama_embed(
            [clean_query],
            url=clean_url,
            model=model,
            dims=dims if isinstance(dims, int) and dims > 0 else None,
            timeout=timeout,
        )
    except EmbedError as exc:
        return [], {"vector": "off", "vector_reason": exc.reason}
    except Exception as exc:
        return [], {"vector": "off", "vector_reason": type(exc).__name__}

    _LAST_QUERY = (clean_query, model, q_vecs[0])
    q_arr = array("f", q_vecs[0])
    q_norm = math.sqrt(_DOT_FN(q_arr, q_arr))
    if q_norm <= 0.0:
        return [], {"vector": "off", "vector_reason": "zero_query_norm"}
    q_dims = len(q_arr)
    q_unit = array("f", (x / q_norm for x in q_arr))

    best_sim: dict[str, float] = {}
    best_chunk: dict[str, int] = {}
    counts: Counter[str] = Counter()
    fields = "v.rel_path, v.chunk, v.dims, v.norm, v.vec"
    if expected is not None:
        fields += ", n.sha256, n.visibility, n.project, n.validity, n.frontmatter_json"
    for source, params in batches():
        sql = f"SELECT {fields} {source} ORDER BY v.rel_path, v.chunk"
        with closing(conn.execute(sql, params)) as cursor:
            for row in cursor:
                rp = row["rel_path"]
                if expected is not None and not _same_note_version(expected[rp], row):
                    continue
                if chunks_out is not None:
                    counts[rp] += 1
                chunk = row["chunk"]
                if row["dims"] != q_dims or not isinstance(chunk, int):
                    continue
                v_norm = row["norm"]
                if not isinstance(v_norm, (int, float)) or v_norm <= 0.0 or not math.isfinite(v_norm):
                    continue
                v_arr = array("f")
                blob = row["vec"]
                if not isinstance(blob, bytes) or len(blob) != q_dims * v_arr.itemsize:
                    continue
                v_arr.frombytes(blob)
                sim = _DOT_FN(q_unit, v_arr) / v_norm
                if not math.isfinite(sim):
                    continue
                prev = best_sim.get(rp)
                if prev is None or sim > prev:
                    best_sim[rp] = sim
                    best_chunk[rp] = chunk
    if chunks_out is not None:
        chunks_out.update({rp: (chunk, counts[rp]) for rp, chunk in best_chunk.items()})

    ranked = [(rp, round(sim, 6)) for rp, sim in best_sim.items() if sim >= min_sim]
    ranked.sort(key=lambda item: (-item[1], item[0]))
    return ranked[:top_k], {"vector": "on", "vector_model": model, "vector_dims": q_dims}


def warm_embeddings(
    vault: str | Path,
    *,
    timeout: float | None = None,
    connect_timeout: float | None = None,
    keep_alive: str | int = EMBED_KEEP_ALIVE,
) -> dict[str, Any]:
    """Send a tiny warm-up request to Ollama on SessionStart with fast connect gate; fail open."""
    eff_timeout = EMBED_WARM_TIMEOUT_S if timeout is None else float(timeout)
    eff_connect = EMBED_WARM_CONNECT_TIMEOUT_S if connect_timeout is None else float(connect_timeout)
    try:
        cfg = load_embed_config(vault)
    except Exception:
        return {"status": "SKIPPED", "sent": False, "reason": "config_error"}
    if not cfg.get("enabled"):
        return {"status": "DISABLED", "sent": False}
    try:
        clean_url = validate_embed_url(str(cfg.get("url") or DEFAULT_EMBED_URL))
    except ValueError:
        return {"status": "SKIPPED", "sent": False, "reason": "invalid_url"}

    if _EMBED_FN_OVERRIDE is None:
        parsed = urllib.parse.urlparse(clean_url)
        host = (parsed.hostname or "127.0.0.1").strip()
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        try:
            with socket.create_connection((host, port), timeout=eff_connect):
                pass
        except OSError as exc:
            return {"status": "SKIPPED", "sent": False, "reason": f"unreachable:{type(exc).__name__}"}

    try:
        call_ollama_embed(
            [EMBED_WARM_TEXT],
            url=clean_url,
            model=str(cfg.get("model") or DEFAULT_EMBED_MODEL),
            dims=cfg.get("dims"),
            timeout=eff_timeout,
            keep_alive=keep_alive,
        )
        return {"status": "WARM", "sent": True, "keep_alive": keep_alive}
    except EmbedError as exc:
        if exc.reason == "timeout":
            if timeout is None:
                load_model_in_background(vault)
            return {"status": "WARMING", "sent": True, "keep_alive": keep_alive, "reason": "timeout"}
        return {"status": "SKIPPED", "sent": False, "reason": exc.reason}
    except Exception as exc:
        return {"status": "SKIPPED", "sent": False, "reason": type(exc).__name__}


def rrf_fuse(
    keyword_paths: list[str],
    vector_paths: list[str],
    *,
    k: int = RRF_K,
    scale: float = RRF_SCALE,
) -> list[tuple[str, float]]:
    """Fuse ranked keyword and vector path lists with Reciprocal Rank Fusion."""
    scores: dict[str, float] = {}
    for rank, rp in enumerate(keyword_paths, start=1):
        scores[rp] = scores.get(rp, 0.0) + scale / (k + rank)
    for rank, rp in enumerate(vector_paths, start=1):
        scores[rp] = scores.get(rp, 0.0) + scale / (k + rank)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))
