"""B6: IDF term weighting and `embed enable --auto` (vectors only while local Ollama is ready)."""

from __future__ import annotations

import json
from pathlib import Path
import socket

import pytest

from brain_eleven.__main__ import main
from brain_eleven.vault import (
    build_query_context,
    disable_embeddings,
    enable_embeddings,
    get_embed_status,
    init_vault,
    load_embed_config,
    note_create,
    search_notes,
    set_embed_fn_override,
)
from brain_eleven.vault import embeddings as emb_mod
from brain_eleven.vault import index as ix


@pytest.fixture(autouse=True)
def _reset_embed_override() -> None:
    set_embed_fn_override(None)
    yield
    set_embed_fn_override(None)


def _setup_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home_dir = tmp_path / "home"
    home_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("USERPROFILE", str(home_dir))
    vault = tmp_path / "Kasa"
    init_vault(vault)
    return vault


def _note(vault: Path, rel: str, title: str, body: str) -> None:
    note_create(
        vault,
        rel,
        f"# {title}\n\n{body}\n",
        frontmatter={"title": title, "type": "learning", "scope": "global"},
        allow_similar=True,
    )


def _closed_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_b6_idf_lets_rare_term_beat_common_term(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    # "ortakkelime" is in six titles; "nadirkelime" is in one note only, in the body.
    for i in range(6):
        _note(vault, f"Bilgi/Kavramlar/Ortak-{i}.md", f"Ortakkelime Notu {i}", "ortakkelime ortakkelime genel bilgi")
    _note(vault, "Bilgi/Kavramlar/Nadir.md", "Baska Bir Not", "nadirkelime burada gecer")

    monkeypatch.setattr(ix, "TERM_SCORING", "plain")
    plain = search_notes(vault, "ortakkelime nadirkelime", limit=3)
    monkeypatch.setattr(ix, "TERM_SCORING", "idf")
    idf = search_notes(vault, "ortakkelime nadirkelime", limit=3)

    assert idf and idf[0]["rel_path"] == "Bilgi/Kavramlar/Nadir.md"
    # Plain scoring lets the common title match (x3) outrank the rare body match.
    assert plain[0]["rel_path"] != "Bilgi/Kavramlar/Nadir.md"


def test_b6_idf_single_term_query_keeps_scores_ordered(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    _note(vault, "Bilgi/Kavramlar/Tek.md", "Tekilterim Rehberi", "tekilterim nasil kullanilir")
    hits = search_notes(vault, "tekilterim", limit=3)
    assert hits and hits[0]["rel_path"] == "Bilgi/Kavramlar/Tek.md"
    assert ix._idf(10, 1) > ix._idf(10, 5) > ix._idf(10, 10) >= 0.0


def test_b6_embed_auto_unreachable_stays_keyword_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    _note(vault, "Bilgi/Kavramlar/Auto.md", "Otomod Notu", "otomodkelime anahtar arama")
    enable_embeddings(vault, model="fake-embed", dims=4, url=f"http://127.0.0.1:{_closed_port()}", auto=True)
    assert load_embed_config(vault)["auto"] is True

    ctx = build_query_context(vault, "otomodkelime")
    assert ctx["vector"] == "off"
    assert ctx["vector_reason"] == "auto_off:ollama_unreachable"
    assert any(h["rel_path"] == "Bilgi/Kavramlar/Auto.md" for h in ctx["hits"])

    status = get_embed_status(vault)
    assert status["mode"] == "auto"
    assert status["auto"] == {"active": False, "reason": "ollama_unreachable"}

    # The probe is cached in the state dir, never in the vault.
    assert not list(vault.rglob(emb_mod.AUTO_PROBE_FILENAME))

    disable_embeddings(vault)
    cfg = load_embed_config(vault)
    assert cfg["enabled"] is False and cfg["auto"] is False


def test_b6_embed_auto_model_missing_and_ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    enable_embeddings(vault, model="fake-embed", dims=4, auto=True)

    monkeypatch.setattr(emb_mod, "_check_ollama_reachable", lambda url, timeout=0.8: (True, ["other:latest"]))
    assert emb_mod.auto_vector_state(vault, refresh=True) == {"mode": "auto", "active": False, "reason": "model_missing"}

    monkeypatch.setattr(emb_mod, "_check_ollama_reachable", lambda url, timeout=0.8: (True, ["fake-embed:latest"]))
    # Cached answer is reused until refresh (or TTL / config change).
    assert emb_mod.auto_vector_state(vault)["reason"] == "model_missing"
    assert emb_mod.auto_vector_state(vault, refresh=True) == {"mode": "auto", "active": True, "reason": "ollama_ready"}

    # Manual mode is unaffected by the probe.
    enable_embeddings(vault, model="fake-embed", dims=4)
    assert emb_mod.auto_vector_state(vault) == {"mode": "manual", "active": True, "reason": "enabled"}


def test_b6_cli_embed_enable_auto(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    assert main(["--vault", str(vault), "embed", "enable", "--auto", "--url", f"http://127.0.0.1:{_closed_port()}"]) == 0
    assert load_embed_config(vault)["auto"] is True
    capsys.readouterr()
    assert main(["--vault", str(vault), "contract", "--json"]) == 0
    contract = json.loads(capsys.readouterr().out)
    assert "--auto" in json.dumps(contract)
