"""The second time the owner explains the same thing, the agent is told to suggest a rule (never to write it)."""

import sqlite3
import time
from contextlib import closing
from types import SimpleNamespace

import pytest

from brain_eleven.vault import enable_embeddings, init_vault, note_create, set_embed_fn_override, sync_embeddings
from brain_eleven.vault import hooks, repeats
from brain_eleven.vault.hooks import handle_user_prompt
from brain_eleven.vault.paths import state_dir_for_vault
from brain_eleven.vault.repeats import DB_NAME

PRAISE = "Projeyi değerlendirirken övme, sert ve katı değerlendir"
PRAISE_AGAIN = "Değerlendirmede övgü yağdırma, katı ol lütfen"
STORY = "ben fikrimi yazacağım, yapay zeka soru soracak, sonra kartlar çıkacak ve ben birini seçeceğim"
STORY_AGAIN = "fikir yazılınca yapay zeka bana soru sorsun, ardından kartlar gelsin, ben de aralarından seçeyim"
NEXT = "peki şimdi sırada ne var"
CLOCK = [time.time()]
MARK = "başka bir oturumda da söylemişti"


@pytest.fixture()
def vault(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    root = tmp_path / "Kasa"
    init_vault(root)
    note_create(root, "Bilgi/Kavramlar/Baska.md", "# Başka\n\nilgisiz bir not\n")

    def _embed(texts, model, dims, timeout):
        axis = {PRAISE: 0, PRAISE_AGAIN: 0, STORY: 1, STORY_AGAIN: 1, NEXT: 2}
        return [[1.0 if i == axis.get(t, 3) else 0.0 for i in range(4)] for t in texts]

    set_embed_fn_override(_embed)
    enable_embeddings(root, model="fake-embed", dims=4)
    sync_embeddings(root)
    yield root
    set_embed_fn_override(None)


def _ask(vault, prompt, session, *, extra=None, later=7200, **kw):
    """Each message comes *later* seconds after the one before it."""
    CLOCK[0] += later
    payload = {"session_id": session, "prompt": prompt, "cwd": str(vault.parent), **(extra or {})}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(repeats, "time", SimpleNamespace(time=lambda: CLOCK[0], strftime=time.strftime, localtime=time.localtime))
        out = handle_user_prompt(vault, payload, **kw)
    return str((out.get("hookSpecificOutput") or {}).get("additionalContext") or "")


@pytest.mark.parametrize("first, second", [(PRAISE, PRAISE_AGAIN), (STORY, STORY_AGAIN)])
def test_second_telling_in_another_session_is_noticed_once(vault, first, second):
    assert MARK not in _ask(vault, first, "a")
    assert MARK not in _ask(vault, second, "a")  # the same session: still the same talk
    text = _ask(vault, second, "b")
    assert MARK in text and "onaylamadan yazma" in text
    assert MARK not in _ask(vault, second, "b")
    assert MARK not in _ask(vault, second, "c")  # asked already; a "no" is not asked again


def test_repeat_and_prior_suggestion_are_scoped_to_the_project(vault):
    for name in ("Birinci", "İkinci"):
        (vault / "Projeler" / name).mkdir()
    first = {"cwd": str(vault.parent / "Birinci")}
    second = {"cwd": str(vault.parent / "İkinci")}
    assert MARK not in _ask(vault, PRAISE, "a", extra=first)
    assert MARK not in _ask(vault, PRAISE_AGAIN, "b", extra=second)
    assert MARK in _ask(vault, PRAISE_AGAIN, "c", extra=first)
    assert MARK in _ask(vault, PRAISE, "d", extra=second)
    assert MARK not in _ask(vault, PRAISE, "e", extra=first)
    data = (state_dir_for_vault(vault) / DB_NAME).read_bytes()
    assert b"Birinci" not in data and "İkinci".encode() not in data


def test_legacy_rows_cannot_trigger_or_suppress_project_suggestions(vault, monkeypatch):
    from brain_eleven.vault import embeddings

    monkeypatch.setattr(embeddings, "last_query_vector", lambda _: ("fake-embed", [1.0]))
    path = state_dir_for_vault(vault) / DB_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("CREATE TABLE said (ts REAL, session TEXT, model TEXT, asked INTEGER, vec BLOB)")
        conn.execute("INSERT INTO said VALUES (?, 'old', 'fake-embed', 0, X'0000803F')", (CLOCK[0],))
    assert repeats.repeat_line(vault, STORY, "Birinci", "a", now=CLOCK[0] + 7200) is None
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("INSERT INTO said VALUES (?, 'old', 'fake-embed', 1, X'0000803F')", (CLOCK[0] + 8000,))
        assert conn.execute("SELECT count(*) FROM said WHERE model = 'fake-embed'").fetchone()[0] == 2
        key = conn.execute("SELECT model FROM said WHERE typeof(model) = 'blob'").fetchone()[0]
        assert key.startswith(b"v1:") and b"fake-embed" not in key and b"Birinci" not in key
    assert repeats.repeat_line(vault, STORY_AGAIN, "Birinci", "b", now=CLOCK[0] + 14400)


@pytest.mark.parametrize("prompt", ["yalnızca incele", "ayrıntılı anlat", "şimdi uygula"])
def test_one_off_requests_do_not_become_rules(vault, prompt):
    rules = vault / "Companion" / "Kurallar.md"
    before = rules.read_bytes()
    for session in ("a", "a", "b"):
        assert MARK not in _ask(vault, prompt, session)
    assert _rows(vault) == 0
    assert rules.read_bytes() == before


def test_short_talk_measurements_and_vectors_off_stay_silent(vault):
    _ask(vault, NEXT, "a")
    assert MARK not in _ask(vault, NEXT, "b")
    _ask(vault, PRAISE, "a", track_corrections=False)
    assert MARK not in _ask(vault, PRAISE_AGAIN, "b")

    def _down(*args):
        raise RuntimeError("Ollama kapalı")

    set_embed_fn_override(_down)
    assert MARK not in _ask(vault, PRAISE_AGAIN, "c")


def test_an_existing_rule_is_not_suggested_again(vault):
    rules = vault / "Companion" / "Kurallar.md"
    rules.write_text("# Kurallar\n\n- **kural:** Değerlendirmede övgü yok, katı değerlendir.\n", encoding="utf-8")
    _ask(vault, PRAISE, "a")
    assert MARK not in _ask(vault, PRAISE_AGAIN, "b")


def test_the_message_itself_is_never_stored(vault):
    _ask(vault, PRAISE, "a")
    data = (state_dir_for_vault(vault) / DB_NAME).read_bytes()
    assert data and not any(word.encode("utf-8") in data for word in ("övme", "sert", "Projeyi"))


def _rows(vault):
    path = state_dir_for_vault(vault) / DB_NAME
    if not path.is_file():
        return 0
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("SELECT COUNT(*) FROM said").fetchone()[0]


def test_secrets_subagents_and_automatic_messages_are_not_remembered(vault):
    _ask(vault, PRAISE + " parola: CokGizli123!", "a")
    _ask(vault, PRAISE, "a", extra={"agent_id": "alt-1"})
    _ask(vault, "[Scheduled Task] " + STORY, "a")
    assert _rows(vault) == 0


def test_the_same_text_sent_again_at_once_is_not_a_repeat(vault):
    _ask(vault, PRAISE, "a")
    assert MARK not in _ask(vault, PRAISE, "b", later=60)


def test_another_model_and_old_messages_do_not_match(vault, monkeypatch):
    _ask(vault, PRAISE, "a")
    assert MARK not in _ask(vault, PRAISE_AGAIN, "b", later=repeats.MAX_AGE_S + 1)
    with closing(sqlite3.connect(state_dir_for_vault(vault) / DB_NAME)) as conn, conn:
        conn.execute("UPDATE said SET model = 'başka'")
    assert MARK not in _ask(vault, PRAISE, "c")
    monkeypatch.setattr(repeats, "MAX_ROWS", 2)
    _ask(vault, STORY, "c")
    assert _rows(vault) == 2


def test_a_damaged_file_is_replaced(vault):
    path = state_dir_for_vault(vault) / DB_NAME
    path.write_bytes("bozuk ".encode() * 400)
    _ask(vault, PRAISE, "a")
    _ask(vault, PRAISE, "a")
    assert MARK in _ask(vault, PRAISE_AGAIN, "b")


def test_the_line_does_not_push_a_note_out(vault, monkeypatch):
    block = "x" * (hooks.MAX_PROMPT_CHARS - len(hooks.PROMPT_NOTES_HEADER) - 5) + "SON"
    _ask(vault, PRAISE, "a")
    real = hooks.prompt_candidates

    def _full(*args):
        list(real(*args))  # the search that asks for the vector
        yield {"outcome": "given", "rel_path": "Bilgi/Kavramlar/Dolu.md", "title": "Dolu", "sha256": "x", "block": block}

    monkeypatch.setattr(hooks, "prompt_candidates", _full)
    text = _ask(vault, PRAISE_AGAIN, "b")
    assert MARK in text and "SON" in text
