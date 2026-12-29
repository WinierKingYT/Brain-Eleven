"""Notice when the owner explains the same thing again in another session, so the agent can suggest a rule.

Only while local vectors are on: shared words alone found almost no real repeats in the owner's own messages.
``repeats.sqlite`` in the state folder holds hashes for the session and project, and the timed vector; never message text.
"""

from __future__ import annotations

import hashlib
import math
import sqlite3
import time
from array import array
from contextlib import closing
from pathlib import Path

from .corrections import _automatic, _blocked, find_similar_rule, is_correction
from .index import _is_corrupt_error
from .paths import state_dir_for_vault

DB_NAME = "repeats.sqlite"
# Measured with bge-m3 on 598 of the owner's real messages: under these, pairs were mostly "what is next?" talk.
CORRECTION_SIM = 0.72
EXPLANATION_SIM = 0.80
EXPLANATION_MIN_WORDS = 10
MIN_GAP_S = 3600.0  # the same text sent again to a new window is not a second explanation
MAX_ROWS = 400
MAX_AGE_S = 180 * 86400.0


def repeat_line(vault: str | Path, prompt: str, project: str | None, session_id: str, *, now: float | None = None) -> str | None:
    """Remember this message's vector; a line for the agent when an earlier session has one that means the same.

    The vector is the one the prompt search just asked for, so this adds no model call. Asked once per subject.
    A message over the correction limits (400 characters, 5 lines) is taken for a paste and skipped.
    """
    from .embeddings import last_query_vector
    from .hooks import _is_secret_line

    path = state_dir_for_vault(vault) / DB_NAME
    try:
        if _blocked(prompt, False) or _is_secret_line(prompt) or _automatic(prompt):
            return None
        correction = is_correction(prompt)
        if not correction and len(prompt.split()) < EXPLANATION_MIN_WORDS:
            return None
        found = last_query_vector(prompt)
        if found is None:
            return None
        model, raw = found
        norm = math.hypot(*raw)
        if norm <= 0.0:
            return None
        unit = array("f", (x / norm for x in raw))
        t = time.time() if now is None else now
        session = hashlib.sha256(session_id.encode("utf-8", "replace")).hexdigest()[:12]
        # A versioned BLOB stays distinct from every legacy TEXT model name, including after rollback.
        model_key = b"v1:" + hashlib.sha256(model.encode("utf-8")).digest() + hashlib.sha256(
            (project or "").encode("utf-8")
        ).digest()
        limit = CORRECTION_SIM if correction else EXPLANATION_SIM
        best_sim, best_ts, asked_before = 0.0, 0.0, False
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(str(path), timeout=0.2, isolation_level=None)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("CREATE TABLE IF NOT EXISTS said (ts REAL, session TEXT, model TEXT, asked INTEGER, vec BLOB)")
            conn.execute("DELETE FROM said WHERE ts < ?", (t - MAX_AGE_S,))
            for ts, said_in, asked, blob in conn.execute(
                "SELECT ts, session, asked, vec FROM said WHERE model = ?", (model_key,)
            ):
                other = array("f")
                other.frombytes(blob)
                if len(other) != len(unit):
                    continue
                sim = sum(a * b for a, b in zip(unit, other))
                if sim < limit:
                    continue
                asked_before = asked_before or bool(asked)
                if sim > best_sim and said_in != session and t - ts >= MIN_GAP_S:
                    best_sim, best_ts = sim, ts
            ask = best_sim > 0.0 and not asked_before and find_similar_rule(vault, prompt, project) is None
            conn.execute(
                "INSERT INTO said VALUES (?, ?, ?, ?, ?)",
                (t, session, model_key, int(ask or asked_before), unit.tobytes()),
            )
            conn.execute("DELETE FROM said WHERE rowid NOT IN (SELECT rowid FROM said ORDER BY ts DESC LIMIT ?)", (MAX_ROWS,))
            conn.execute("COMMIT")
        if not ask:
            return None
        day = time.strftime("%Y-%m-%d", time.localtime(best_ts))
        return (
            f"Brain-Eleven: Eleven buna çok benzer bir şeyi {day} günü başka bir oturumda da söylemişti. "
            "Gerçekten aynı istek ya da açıklamaysa işin sonunda tek cümlelik bir kural öner ve kaydedilsin mi diye sor; "
            "o onaylamadan yazma. Değilse bu satırı yok say."
        )
    except sqlite3.DatabaseError as exc:
        if _is_corrupt_error(exc):  # only vectors are lost; the next message starts a new file
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        return None
    except Exception:
        return None
