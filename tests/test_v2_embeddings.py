"""Tests for G30 optional local Ollama vector embeddings, safety boundaries, and hybrid RRF retrieval."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import socket

import pytest

from brain_eleven.__main__ import main
from brain_eleven.runtime.retrieval_eval import check_retrieval_gate, run_retrieval_eval
from brain_eleven.vault import (
    HOOK_VECTOR_MIN_SIM,
    EmbedError,
    build_context_pack,
    build_query_context,
    chunk_note_for_embedding,
    disable_embeddings,
    dispatch_hook,
    doctor,
    enable_embeddings,
    get_embed_status,
    init_vault,
    load_embed_config,
    note_create,
    note_edit,
    rrf_fuse,
    search_notes,
    set_embed_fn_override,
    sync_embeddings,
    validate_embed_url,
)


@pytest.fixture(autouse=True)
def _reset_embed_override() -> None:
    set_embed_fn_override(None)
    yield
    set_embed_fn_override(None)


def _setup_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state_dir = tmp_path / "state"
    home_dir = tmp_path / "home"
    home_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(state_dir))
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("USERPROFILE", str(home_dir))
    vault = tmp_path / "Kasa"
    init_vault(vault)
    return vault


def test_loopback_url_validation_and_default_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)

    cfg = load_embed_config(vault)
    assert cfg["enabled"] is False
    assert cfg["url"] == "http://127.0.0.1:11434"

    # Loopback forms accepted
    assert validate_embed_url("http://127.0.0.1:11434/") == "http://127.0.0.1:11434"
    assert validate_embed_url("http://localhost:11434") == "http://localhost:11434"
    assert validate_embed_url("http://[::1]:11434") == "http://[::1]:11434"

    # Non-loopback and malformed forms refused
    for bad_url in (
        "http://192.168.1.25:11434",
        "https://api.example.com:11434",
        "http://0.0.0.0:11434",
        "ftp://127.0.0.1:11434",
        "http://user:pass@127.0.0.1:11434",
        "",
    ):
        with pytest.raises(ValueError):
            validate_embed_url(bad_url)
        with pytest.raises(ValueError):
            enable_embeddings(vault, url=bad_url)

    assert load_embed_config(vault)["enabled"] is False


def test_fail_open_on_connection_refused_and_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    note_create(
        vault,
        "Bilgi/Kavramlar/Retry-Politika.md",
        "# Üstel Bekleme ve Tekrar Deneme\n\nretrybackoff99 ağ geçici hatalarında uygulanır.\n",
        frontmatter={"title": "Üstel Bekleme Politikası", "type": "learning", "scope": "global"},
        allow_similar=True,
    )

    # First index with working fake embedder so vectors table is populated
    set_embed_fn_override(lambda texts, model, dims, timeout: [[1.0, 0.0, 0.0, 0.0] for _ in texts])
    enable_embeddings(vault, model="fake-embed", dims=4)
    sync_res = sync_embeddings(vault)
    assert sync_res["status"] == "SYNCED"
    assert sync_res["embedded_notes"] >= 1
    set_embed_fn_override(None)

    # Point to an unbound ephemeral loopback port -> ConnectionRefusedError -> fail-open
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        unused_port = sock.getsockname()[1]
    enable_embeddings(vault, model="fake-embed", dims=4, url=f"http://127.0.0.1:{unused_port}")

    ctx = build_query_context(vault, "retrybackoff99")
    assert ctx["vector"] == "off"
    assert ctx["vector_reason"] in {"unreachable", "timeout", "io_error"}
    assert ctx["count"] >= 1
    assert any(h["rel_path"] == "Bilgi/Kavramlar/Retry-Politika.md" for h in ctx["hits"])

    # Timeout via override also fails open in context, context_pack, and hook
    def _timeout_embed(texts, model, dims, timeout):
        raise EmbedError("timeout", "simulated timeout")

    enable_embeddings(vault, model="fake-embed", dims=4, url="http://127.0.0.1:11434")
    set_embed_fn_override(_timeout_embed)

    ctx2 = build_query_context(vault, "retrybackoff99")
    assert ctx2["vector"] == "off"
    assert ctx2["vector_reason"] == "timeout"
    assert ctx2["count"] >= 1

    pack = build_context_pack(vault, "retrybackoff99", budget=1500)
    assert pack["vector"] == "off"
    assert pack["vector_reason"] == "timeout"

    hook_res = dispatch_hook(
        vault,
        "claude",
        "UserPromptSubmit",
        {"session_id": "s-failopen", "cwd": str(tmp_path), "prompt": "retrybackoff99 nedir"},
    )
    assert "Retry-Politika" in (hook_res.get("hookSpecificOutput") or {}).get("additionalContext", "")


def test_chunking_secret_scrub_sha256_reuse_pending_and_doctor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)

    long_para = ("uzunparagrafkelime " * 60).strip()
    body = "\n\n".join(
        [
            "Giriş paragrafı özet bilgisi.",
            "OPENAI_API_KEY=sk-proj-abcdefghijklmnopqrstuvwxyz123456",
            "-----BEGIN RSA PRIVATE KEY-----\nSecretKeyMaterial\n-----END RSA PRIVATE KEY-----",
            long_para,
            "Dördüncü paragraf bilgisi.",
            "Beşinci paragraf ek bilgi.",
            "Altıncı paragraf son.",
        ]
    )
    chunks = chunk_note_for_embedding("Uzun Mimarisi", body)
    assert 1 <= len(chunks) <= 4
    assert all(len(c) <= 800 for c in chunks)
    joined = "\n".join(chunks)
    assert "sk-proj-" not in joined
    assert "SecretKeyMaterial" not in joined

    calls: list[list[str]] = []

    def _fail_once(texts, model, dims, timeout):
        raise EmbedError("unreachable", "ollama down")

    enable_embeddings(vault, model="fake-embed", dims=4)
    set_embed_fn_override(_fail_once)

    created = note_create(
        vault,
        "Bilgi/Kavramlar/Pending-Not.md",
        "# Bekleyen Not\n\nBu not Ollama kapalıyken oluşturuldu.\n",
        frontmatter={"title": "Bekleyen Not", "type": "learning", "scope": "global"},
        allow_similar=True,
    )
    assert created["status"] == "CREATED"
    assert created.get("embed_pending") is True

    doc = doctor(vault, home=tmp_path / "home")
    assert doc["embeddings"]["enabled"] is True
    assert doc["embeddings"]["pending_count"] >= 1
    assert any("embed sync" in item for item in doc["advice"])

    # Restore fake embedder and sync -> pending clears, second sync makes 0 calls (sha256 reuse)
    def _counting_embed(texts, model, dims, timeout):
        calls.append(list(texts))
        return [[1.0, 0.2, 0.0, 0.0] for _ in texts]

    set_embed_fn_override(_counting_embed)
    s1 = sync_embeddings(vault)
    assert s1["status"] == "SYNCED"
    assert s1["pending_remaining"] == 0
    assert s1["embedded_notes"] >= 1
    calls.clear()

    s2 = sync_embeddings(vault)
    assert s2["status"] == "SYNCED"
    assert s2["embedded_notes"] == 0
    assert s2["skipped_unchanged"] >= 1
    assert calls == []

    # Edit note -> sha256 changes -> re-embeds only edited note on write
    note_edit(
        vault,
        "Bilgi/Kavramlar/Pending-Not.md",
        expected_hash=created["sha256"],
        body="# Bekleyen Not\n\nGüncellenen içerik metni.\n",
    )
    assert len(calls) == 1


def test_scope_filter_runs_before_similarity_no_client_leak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    client_note = note_create(
        vault,
        "Projeler/MusteriX/GizliMimari.md",
        "# MusteriX İç Mimari\n\nÖzel müşteri mimari kararı.\n",
        frontmatter={"title": "MusteriX İç Mimari", "type": "decision", "project": "MusteriX"},
        allow_similar=True,
    )
    alpha_note = note_create(
        vault,
        "Projeler/Alpha/AcikMimari.md",
        "# Alpha Mimari\n\nAlpha projesi notu.\n",
        frontmatter={"title": "Alpha Mimari", "type": "learning", "project": "Alpha"},
        allow_similar=True,
    )
    note_create(
        vault,
        "Bilgi/Kavramlar/OzelGizli.md",
        "# Özel Not\n\nPaylaşılmamalı.\n",
        frontmatter={"title": "Özel Not", "type": "learning", "visibility": "private"},
        allow_similar=True,
    )

    # Identical 1.0-cosine vectors for everything -> only SQLite scope filter prevents leaking MusteriX/private
    set_embed_fn_override(lambda texts, model, dims, timeout: [[1.0, 0.0, 0.0, 0.0] for _ in texts])
    enable_embeddings(vault, model="fake-embed", dims=4)
    sync_embeddings(vault)

    alpha_hits = search_notes(vault, "alakasız anlamsal sorgu", project="Alpha", limit=10)
    alpha_paths = [h["rel_path"] for h in alpha_hits]
    assert alpha_note["path"] in alpha_paths
    assert client_note["path"] not in alpha_paths
    assert "Bilgi/Kavramlar/OzelGizli.md" not in alpha_paths

    global_hits = search_notes(vault, "alakasız anlamsal sorgu", project=None, limit=10)
    global_paths = [h["rel_path"] for h in global_hits]
    assert client_note["path"] not in global_paths
    assert "Bilgi/Kavramlar/OzelGizli.md" not in global_paths


def test_rrf_fuse_hand_checked_order_and_hook_similarity_floor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Hand-checked RRF calculation (k=60, scale=100.0):
    # A: 100/61 + 100/63 = 3.2266
    # B: 100/62 + 100/61 = 3.2522 -> #1
    # C: 100/63          = 1.5873 -> #4
    # D: 100/62          = 1.6129 -> #3
    fused = rrf_fuse(["A", "B", "C"], ["B", "D", "A"], k=60, scale=100.0)
    assert [p for p, _ in fused] == ["B", "A", "D", "C"]
    score_map = dict(fused)
    assert math.isclose(score_map["B"], 100.0 / 62 + 100.0 / 61, rel_tol=1e-9)
    assert math.isclose(score_map["A"], 100.0 / 61 + 100.0 / 63, rel_tol=1e-9)

    vault = _setup_vault(tmp_path, monkeypatch)
    target = note_create(
        vault,
        "Bilgi/Kavramlar/Paraphrase-Target.md",
        "# Önbellek Katmanı\n\nTekrarlanan pahalı hesaplamalar ara bellekte saklanır.\n",
        frontmatter={"title": "Önbellek Katmanı", "type": "learning", "scope": "global"},
        allow_similar=True,
    )

    # Vector map: target has [1, 0, 0, 0]; weak query has ~0.40 cosine (< HOOK_VECTOR_MIN_SIM);
    # strong semantic paraphrase query has 0.90 cosine (>= HOOK_VECTOR_MIN_SIM) and 0 keyword overlap.
    low_cos = max(0.1, HOOK_VECTOR_MIN_SIM - 0.15)
    low_vec = [low_cos, math.sqrt(max(0.0, 1.0 - low_cos * low_cos)), 0.0, 0.0]

    def _topic_embed(texts, model, dims, timeout):
        out = []
        for txt in texts:
            low = txt.lower()
            if "arabell" in low or "önbellek katmanı" in low:
                out.append([1.0, 0.0, 0.0, 0.0])
            elif "paraphrase_kuvvetli" in low:
                out.append([0.92, math.sqrt(1.0 - 0.92 * 0.92), 0.0, 0.0])
            elif "zayif_sinir_alti" in low:
                out.append(low_vec)
            elif "bugün hava" in low:
                out.append([0.0, 0.0, 1.0, 0.0])
            else:
                out.append([0.0, 0.0, 0.0, 1.0])
        return out

    set_embed_fn_override(_topic_embed)
    enable_embeddings(vault, model="fake-embed", dims=4)
    sync_embeddings(vault)

    # Generic silent prompt (cosine 0.0) -> hook stays silent
    assert (
        dispatch_hook(
            vault,
            "claude",
            "UserPromptSubmit",
            {"session_id": "s-sil", "cwd": str(tmp_path), "prompt": "bugün hava oldukça serin"},
        )
        == {}
    )
    # Borderline vector below HOOK_VECTOR_MIN_SIM -> hook stays silent
    assert (
        dispatch_hook(
            vault,
            "claude",
            "UserPromptSubmit",
            {"session_id": "s-low", "cwd": str(tmp_path), "prompt": "zayif_sinir_alti sorgusu denemesi"},
        )
        == {}
    )
    # Semantic paraphrase above floor -> hook injects target without keyword overlap
    hook_ok = dispatch_hook(
        vault,
        "claude",
        "UserPromptSubmit",
        {"session_id": "s-sem", "cwd": str(tmp_path), "prompt": "paraphrase_kuvvetli yaklaşımı nasıldır"},
    )
    ctx_out = (hook_ok.get("hookSpecificOutput") or {}).get("additionalContext", "")
    assert "Paraphrase-Target" in ctx_out

    # CLI embed status / disable / contract
    assert main(["--vault", str(vault), "embed", "status"]) == 0
    assert get_embed_status(vault)["enabled"] is True
    assert main(["--vault", str(vault), "embed", "disable"]) == 0
    assert load_embed_config(vault)["enabled"] is False
    assert main(["--vault", str(vault), "contract", "--json"]) == 0


def test_fixture_gate_unchanged_vectors_off_and_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state_off"))
    rep_off = run_retrieval_eval(case_set="fixture")
    assert check_retrieval_gate(rep_off) == []

    # Topic-orthogonal fake vectors over fixture vault concepts; generic/silent prompts map to noise axis
    topics = (
        ("zipkin", ("zipkin", "zıpkın", "harpoon", "kopma", "kablo", "gergin", "stiffness")),
        ("tema", ("lacivert", "mercan", "kontrast", "palet", "tema", "renk", "buton", "wcag")),
        ("mikser", ("sidechain", "lufs", "ses", "audio", "fade", "gecis", "geçiş", "klip")),
        ("idempotent", ("idempot", "mukerrer", "mükerrer", "retry", "backoff", "cift", "çift")),
        ("wal", ("sqlite", "wal", "atomik", "atomic", "write", "lock", "dosya")),
        ("oyun", ("pixel", "piksel", "envanter", "izgara", "grid", "frame", "kare", "cache", "önbellek")),
    )

    def _fixture_fake_embed(texts, model, dims, timeout):
        import hashlib
        from brain_eleven.vault.search_text import meaningful_tokens

        dim = 64
        out = []
        for txt in texts:
            low = txt.lower()
            vec = [0.0] * dim
            for idx, (_, kws) in enumerate(topics):
                if any(kw in low for kw in kws):
                    vec[idx] += 1.5
            for tok in meaningful_tokens(txt):
                bucket = 8 + (int.from_bytes(hashlib.blake2b(tok.encode("utf-8"), digest_size=4).digest(), "little") % (dim - 8))
                vec[bucket] += 1.0
            if sum(v * v for v in vec) == 0.0:
                bucket = 8 + (int.from_bytes(hashlib.blake2b(low.encode("utf-8"), digest_size=4).digest(), "little") % (dim - 8))
                vec[bucket] = 1.0
            norm = math.sqrt(sum(v * v for v in vec)) or 1.0
            out.append([v / norm for v in vec])
        return out

    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state_on"))
    set_embed_fn_override(_fixture_fake_embed)
    rep_on = run_retrieval_eval(
        case_set="fixture",
        embed_config={"enabled": True, "model": "fake-embed", "dims": 64},
    )
    assert check_retrieval_gate(rep_on) == []


@pytest.mark.skipif(
    os.environ.get("BRAIN_ELEVEN_OLLAMA_TEST") != "1",
    reason="Set BRAIN_ELEVEN_OLLAMA_TEST=1 to run live local Ollama embedding smoke test",
)
def test_live_ollama_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _setup_vault(tmp_path, monkeypatch)
    note_create(
        vault,
        "Bilgi/Kavramlar/Live-Ollama.md",
        "# Önbellek Mimarisi\n\nTekrarlayan sorgular RAM içinde saklanır.\n",
        frontmatter={"title": "Önbellek Mimarisi", "type": "learning", "scope": "global"},
        allow_similar=True,
    )
    enable_embeddings(vault)
    sync_res = sync_embeddings(vault)
    assert sync_res["status"] == "SYNCED"
    ctx = build_query_context(vault, "aynı işi iki kez yapmamak için hafızada tutma")
    assert ctx["vector"] == "on"
    assert ctx["count"] >= 1
