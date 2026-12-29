"""Tests for G30 optional local Ollama vector embeddings, safety boundaries, and hybrid RRF retrieval."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import socket
import sqlite3
from array import array
from contextlib import closing

import pytest

from brain_eleven.__main__ import main
from brain_eleven.runtime.retrieval_eval import check_retrieval_gate, run_retrieval_eval
from brain_eleven.vault import embeddings, index
from brain_eleven.vault.index import index_db_path, sync_vault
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


def test_g32_session_start_warmup_keep_alive_timeout_and_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import brain_eleven.vault.embeddings as emb_mod
    from brain_eleven.vault import EMBED_KEEP_ALIVE, EMBED_WARM_CONNECT_TIMEOUT_S, EMBED_WARM_TIMEOUT_S, note_read

    assert EMBED_KEEP_ALIVE == "30m"
    assert EMBED_WARM_CONNECT_TIMEOUT_S == 0.2
    assert EMBED_WARM_TIMEOUT_S == 1.8

    vault = _setup_vault(tmp_path, monkeypatch)
    core_cur = note_read(vault, "Companion/Core.md")
    note_edit(
        vault,
        "Companion/Core.md",
        expected_hash=core_cur["sha256"],
        body="# Core\n\nDil: Türkçe. Kural test içeriği.\n",
    )
    note_create(
        vault,
        "Bilgi/Kavramlar/Warm-Target.md",
        "# Sıcak Önbellek\n\nTekrarlanan hesaplama sonucu.\n",
        frontmatter={"title": "Sıcak Önbellek", "type": "learning", "scope": "global"},
        allow_similar=True,
    )

    recorded: list[dict] = []
    delay_s = {"value": 0.0}

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            recorded.append(payload)
            if delay_s["value"] > 0.0:
                time.sleep(delay_s["value"])
            n = len(payload.get("input") or [])
            resp = json.dumps({"embeddings": [[1.0, 0.0, 0.0, 0.0] for _ in range(n)]}).encode("utf-8")
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)
            except OSError:
                pass

        def log_message(self, format: str, *args) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()
    try:
        base_url = f"http://127.0.0.1:{port}"

        # 1. Disabled embeddings -> SessionStart makes 0 HTTP requests
        disable_embeddings(vault)
        dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-off", "cwd": str(tmp_path)})
        assert recorded == []

        # 2. Enabled -> SessionStart sends 1 warm-up with keep_alive="30m"
        enable_embeddings(vault, model="fake-embed", dims=4, url=base_url)
        dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-warm", "cwd": str(tmp_path)})
        assert len(recorded) == 1
        assert recorded[0]["keep_alive"] == "30m"
        assert recorded[0]["model"] == "fake-embed"

        # 3. Sync and query calls also pass keep_alive="30m"
        recorded.clear()
        sync_res = sync_embeddings(vault)
        assert sync_res["status"] == "SYNCED"
        assert len(recorded) >= 1
        assert all(req.get("keep_alive") == "30m" for req in recorded)

        recorded.clear()
        ctx = build_query_context(vault, "anlamsal sorgu")
        assert ctx["vector"] == "on"
        assert len(recorded) == 1
        assert recorded[0]["keep_alive"] == "30m"

        # 4. Warm-up timeout (> EMBED_WARM_TIMEOUT_S) on SessionStart is ignored cleanly without blocking hook
        monkeypatch.setattr(emb_mod, "EMBED_WARM_TIMEOUT_S", 0.3)
        recorded.clear()
        delay_s["value"] = 0.65
        t0 = time.perf_counter()
        ss_timeout = dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-timeout", "cwd": str(tmp_path)})
        elapsed = time.perf_counter() - t0
        assert "hookSpecificOutput" in ss_timeout
        assert len(recorded) == 1
        assert recorded[0]["keep_alive"] == "30m"
        assert elapsed < 1.0
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.skipif(
    os.environ.get("BRAIN_ELEVEN_OLLAMA_TEST") != "1",
    reason="Set BRAIN_ELEVEN_OLLAMA_TEST=1 to run live local Ollama embedding smoke test",
)
def test_live_ollama_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import time
    import urllib.request

    vault = _setup_vault(tmp_path, monkeypatch)
    note = note_create(
        vault,
        "Bilgi/Kavramlar/Live-Ollama.md",
        "# Önbellek Mimarisi\n\nTekrarlayan pahalı hesaplama sonuçları ara bellekte tutulur.\n",
        frontmatter={"title": "Önbellek Mimarisi", "type": "learning", "scope": "global"},
        allow_similar=True,
    )
    enable_embeddings(vault)
    sync_res = sync_embeddings(vault)
    assert sync_res["status"] == "SYNCED"

    # Unload model explicitly and wait until /api/ps confirms unloaded
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    unload_req = urllib.request.Request(
        "http://127.0.0.1:11434/api/embed",
        data=json.dumps({"model": "bge-m3", "keep_alive": 0}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with opener.open(unload_req, timeout=10.0) as resp:
        resp.read()
    for _ in range(50):
        ps_data = json.loads(opener.open("http://127.0.0.1:11434/api/ps", timeout=3.0).read())
        if not any("bge-m3" in (m.get("name") or "") for m in (ps_data.get("models") or [])):
            break
        time.sleep(0.1)

    t0 = time.perf_counter()
    dispatch_hook(vault, "claude", "SessionStart", {"session_id": "s-live-warm", "cwd": str(vault)})
    ctx = build_query_context(vault, "aynı işi iki kez yapmamak için bellek")
    hook_res = dispatch_hook(
        vault,
        "claude",
        "UserPromptSubmit",
        {"session_id": "s-live-warm", "cwd": str(vault), "prompt": "aynı işi iki kez yapmamak için bellek"},
    )
    total_s = time.perf_counter() - t0

    assert ctx["vector"] == "on"
    assert any(h["rel_path"] == note["path"] for h in ctx["hits"])
    assert "Live-Ollama" in (hook_res.get("hookSpecificOutput") or {}).get("additionalContext", "")
    assert total_s <= 2.0, f"cold SessionStart + first prompt took {total_s:.3f}s"


def _keyword_vectors(texts, model, dims, timeout):
    """A text about the pump, or the question on it, points one way; every other text the other way."""
    return [[1.0, 0.0] if "pompa" in t.lower() or "zzsoru" in t else [0.0, 1.0] for t in texts]


FILL = "Bahçedeki çitlerin boyası her bahar yenilenir ve kapı menteşesi yağlanır. " * 8


def _pump_vault(tmp_path, monkeypatch, body):
    vault = _setup_vault(tmp_path, monkeypatch)
    path = vault / "Bilgi/Kararlar/ev.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\ntype: decision\ntitle: Ev\n---\n\n{body}\n", encoding="utf-8")
    set_embed_fn_override(_keyword_vectors)
    enable_embeddings(vault, model="fake", dims=2)
    sync_embeddings(vault)
    return vault, path


PUMP = f"## Çit\n\n{FILL}\n\n## Kuyu\n\nPompa sigortası kilerde duruyor.\n\n## Çatı\n\n{FILL.replace('çit', 'oluk')}"


def test_vector_only_hit_shows_the_section_its_chunk_came_from(tmp_path, monkeypatch):
    vault, path = _pump_vault(tmp_path, monkeypatch, PUMP)
    outputs = [
        dispatch_hook(vault, "claude", "UserPromptSubmit", {"session_id": "s", "cwd": str(tmp_path), "prompt": "zzsoru qqqkelime wwwkelime"})["hookSpecificOutput"]["additionalContext"],
        build_query_context(vault, "zzsoru qqqkelime", all_projects=True)["text"],
        build_context_pack(vault, "zzsoru qqqkelime", all_projects=True)["markdown"],
    ]
    for text in outputs:
        assert "Pompa sigortası kilerde" in text
    assert "vector_part" not in json.dumps(build_query_context(vault, "zzsoru qqqkelime", all_projects=True)["hits"])
    # The words still choose the place when they find the note.
    assert "vector_part" not in search_notes(vault, "zzsoru menteşesi", all_projects=True)[0]


@pytest.mark.parametrize("active", [True, False])
def test_vector_of_active_card_chunk_survives_retirement_elsewhere(tmp_path, monkeypatch, active):
    from brain_eleven.vault import standard_init

    vault = _setup_vault(tmp_path, monkeypatch)
    standard_init(vault, "Sis")
    folder = vault / "Bilgi/Standartlar/sis"
    card = folder / "Kart.md"
    body = PUMP if active else PUMP.replace("Pompa", "Kombi")
    old = "MorKule" if active else "Pompa MorKule"
    card.write_text(card.read_text(encoding="utf-8") + f"\n{body}\n\n## Öğrenilen Farklar\n\n- 2026-12-01 · Fes · {old}\n", encoding="utf-8")
    log = folder / "Denemeler.md"
    log.write_text(log.read_text(encoding="utf-8") + f"\n## Deney\n\nKombi kilerde.\n\n## Eskiyen Farklar\n\n- 2026-12-02 · 2026-12-01 · Fes · {old} · yerine: Yeni\n", encoding="utf-8")
    set_embed_fn_override(_keyword_vectors)
    enable_embeddings(vault, model="fake", dims=2)
    sync_embeddings(vault)
    hits = search_notes(vault, "zzsoru", all_projects=True)
    if not active:
        assert not hits
        return
    assert hits and "Pompa sigortası" in hits[0]["vector_part"]
    assert "MorKule" not in str(hits)

    def fail_recheck(texts, model, dims, timeout):
        if texts != ["zzsoru"]:
            assert "MorKule" not in str(texts)
            raise TimeoutError
        return _keyword_vectors(texts, model, dims, timeout)

    set_embed_fn_override(fail_recheck)
    assert not search_notes(vault, "zzsoru", all_projects=True)
    assert search_notes(vault, "Pompa", all_projects=True)


def test_pack_rechecks_all_sources_after_mixed_vector_verification(tmp_path, monkeypatch):
    from brain_eleven.vault import note_read, standard_init

    vault = _setup_vault(tmp_path, monkeypatch)
    standard_init(vault, "Sis", project="Fes")
    card = "Bilgi/Standartlar/sis/Kart.md"
    log = "Bilgi/Standartlar/sis/Denemeler.md"
    pin = "Projeler/Fes/Sabit.md"
    linked = "Projeler/Fes/Bagli.md"
    note_create(vault, pin, "# Sabit\n\nSabitGizli [[Bagli]]", frontmatter={"pin": True, "project": "Fes"})
    note_create(vault, linked, "# Bağlı\n\nBagliGizli", frontmatter={"project": "Fes"})
    note_edit(vault, card, expected_hash=note_read(vault, card)["sha256"],
              append=f"\n{PUMP}\n\n## Öğrenilen Farklar\n\n- 2026-12-01 · Fes · MorKule\n")
    note_edit(vault, log, expected_hash=note_read(vault, log)["sha256"],
              frontmatter_updates={"pin": True},
              append="\n## Deney\n\nLogGizli [[Sabit]]\n\n## Eskiyen Farklar\n\n- 2026-12-02 · 2026-12-01 · Fes · MorKule · yerine: Yeni\n")
    set_embed_fn_override(_keyword_vectors)
    enable_embeddings(vault, model="fake", dims=2)
    sync_embeddings(vault)
    baseline = str(build_context_pack(vault, "zzsoru", project="Fes", budget=4000))
    assert all(path in baseline for path in (card, pin, linked, log))
    changed = []

    def hide_during_recheck(texts, model, dims, timeout):
        if texts != ["zzsoru"] and not changed:
            for path in (card, pin, linked, log):
                note_edit(vault, path, expected_hash=note_read(vault, path)["sha256"],
                          frontmatter_updates={"visibility": "private"})
                changed.append(path)
        return _keyword_vectors(texts, model, dims, timeout)

    set_embed_fn_override(hide_during_recheck)
    pack = build_context_pack(vault, "zzsoru", project="Fes", budget=4000, index=True)
    assert len(changed) == 4
    assert all(path not in str(pack) for path in changed)
    assert "Gizli" not in str(pack) and "Pompa" not in str(pack)


def test_vector_of_an_older_text_is_no_hit_but_words_still_find_the_note(tmp_path, monkeypatch):
    vault, path = _pump_vault(tmp_path, monkeypatch, PUMP)
    assert search_notes(vault, "zzsoru", all_projects=True)
    path.write_text(path.read_text(encoding="utf-8").replace("Pompa sigortası kilerde", "Kombi vanası holde"), encoding="utf-8")
    assert search_notes(vault, "zzsoru", all_projects=True) == []  # auto_sync reads the new text, the old vector stays
    assert search_notes(vault, "kombi vanası", all_projects=True)[0]["rel_path"] == "Bilgi/Kararlar/ev.md"
    sync_embeddings(vault)
    assert search_notes(vault, "zzsoru", all_projects=True) == []


def test_equal_chunks_give_the_first_one_every_time(tmp_path, monkeypatch):
    body = PUMP.replace("## Çatı", "## Depo\n\nPompa yedeği depoda.\n\n## Çatı").replace("Pompa yedeği depoda.", "Pompa yedeği depoda. " + FILL)
    vault, _ = _pump_vault(tmp_path, monkeypatch, body)
    parts = {search_notes(vault, "zzsoru", all_projects=True)[0]["vector_part"] for _ in range(5)}
    assert len(parts) == 1 and "Pompa sigortası kilerde" in parts.pop()


@pytest.mark.parametrize("surface", ["search", "context"])
@pytest.mark.parametrize("before,after", [("A", "Other"), ("Other", "A"), ("Other", "C"), ("A", "A")])
def test_model_wait_rechecks_replacement_graph(tmp_path, monkeypatch, surface, before, after):
    vault, _ = _pump_vault(tmp_path, monkeypatch, PUMP)
    for name, target in [("A", "B"), ("B", before), ("C", "Other"), ("Other", "Other")]:
        word = "Kobalt" if name == "A" or (name == "C" and after == "C") else "Safir"
        note_create(vault, f"Bilgi/{name}.md", f"# {name}\n\n{word} {name}.",
                    frontmatter={"yerine": f"[[Bilgi/{target}]]"}, allow_similar=True)
    path = vault / "Bilgi/B.md"
    scans = []
    original = index._replace_cycles

    def counted(edges):
        scans.append(1)
        return original(edges)

    def change_relation(*args, **kwargs):
        if before != after:
            text = path.read_text(encoding="utf-8")
            path.write_text(text.replace(f"Bilgi/{before}", f"Bilgi/{after}"), encoding="utf-8")
            sync_vault(vault)
        return [], {"vector": "off"}

    monkeypatch.setattr(index, "_replace_cycles", counted)
    monkeypatch.setattr(embeddings, "vector_search_allowed", change_relation)
    hits = search_notes(vault, "kobalt") if surface == "search" else build_query_context(vault, "kobalt")["hits"]
    assert [hit["rel_path"] for hit in hits] == ["Bilgi/A.md"]
    assert ("çelişki" in hits[0]["title"]) == (after == "A")
    assert len(scans) == (1 if before == after else 2)


@pytest.mark.parametrize("change", ["private", "project", "sha", "private_keyword", "timeout"])
def test_model_wait_cannot_mix_note_versions(tmp_path, monkeypatch, change):
    vault, _ = _pump_vault(tmp_path, monkeypatch, PUMP)
    db = index_db_path(vault)
    path = "Bilgi/Kararlar/ev.md"
    calls = []

    def embed(texts, model, dims, timeout):
        calls.append(texts)
        with closing(sqlite3.connect(db, timeout=0)) as writer, writer:
            writer.execute("UPDATE notes SET body='SYNTHETIC_PRIVATE' WHERE rel_path=?", (path,))
            if change in {"private", "private_keyword", "timeout"}:
                writer.execute("UPDATE notes SET visibility='private' WHERE rel_path=?", (path,))
            if change == "project":
                writer.execute("UPDATE notes SET project='other' WHERE rel_path=?", (path,))
            if change in {"private", "sha"}:
                writer.execute("UPDATE notes SET sha256='new' WHERE rel_path=?", (path,))
                writer.execute("UPDATE vectors SET sha256='new' WHERE rel_path=?", (path,))
        if change == "timeout":
            raise TimeoutError
        return [[1.0, 0.0]]

    set_embed_fn_override(embed)
    query = "pompa" if change in {"private_keyword", "timeout"} else "zzsoru"
    hits = search_notes(vault, query, project="here", auto_sync=False)
    assert calls
    assert all(hit["rel_path"] != path for hit in hits)


def test_note_becoming_private_after_vector_ranking_is_not_returned(tmp_path, monkeypatch):
    vault, _ = _pump_vault(tmp_path, monkeypatch, PUMP)
    rank = embeddings.vector_search_allowed

    def rank_then_edit(*args, **kwargs):
        ranked, meta = rank(*args, **kwargs)
        assert ranked
        with closing(sqlite3.connect(index_db_path(vault), timeout=0)) as writer, writer:
            writer.execute("UPDATE notes SET visibility='private', body='SYNTHETIC_PRIVATE' WHERE rel_path=?",
                           ("Bilgi/Kararlar/ev.md",))
        return ranked, meta

    monkeypatch.setattr(embeddings, "vector_search_allowed", rank_then_edit)
    hits = search_notes(vault, "zzsoru", all_projects=True, auto_sync=False)
    assert all(hit["rel_path"] != "Bilgi/Kararlar/ev.md" for hit in hits)


def test_malformed_vectors_do_not_hide_valid_chunks(tmp_path, monkeypatch):
    vault, _ = _pump_vault(tmp_path, monkeypatch, PUMP)
    with closing(sqlite3.connect(index_db_path(vault))) as writer, writer:
        writer.execute("UPDATE vectors SET vec=x'01' WHERE chunk=0")
        writer.execute("UPDATE vectors SET vec=x'00000000' WHERE chunk=2")
    hits = search_notes(vault, "zzsoru", all_projects=True, auto_sync=False)
    assert "Pompa sigortası" in hits[0]["vector_part"]


@pytest.mark.parametrize("field,value", [
    ("dims", "broken"), ("norm", "broken"), ("chunk", "broken"),
    ("norm", math.inf), ("vec", array("f", [math.inf, 0]).tobytes()),
])
def test_invalid_vector_numbers_are_skipped(tmp_path, monkeypatch, field, value):
    vault, _ = _pump_vault(tmp_path, monkeypatch, PUMP)
    path = "Bilgi/Kararlar/ev.md"
    chunks = {}
    with closing(sqlite3.connect(index_db_path(vault))) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("UPDATE vectors SET vec=? WHERE rel_path=?", (array("f", [-1, 0]).tobytes(), path))
        conn.execute("UPDATE vectors SET vec=? WHERE rel_path=? AND chunk=1",
                     (array("f", [1, 0]).tobytes(), path))
        conn.execute(f"UPDATE vectors SET {field}=? WHERE rel_path=? AND chunk=1", (value, path))
        hits, _ = embeddings.vector_search_allowed(
            conn, [path], "zzsoru", cfg={"enabled": True, "model": "fake"},
            timeout=1, min_sim=-1, chunks_out=chunks,
        )
    assert hits == [(path, -1.0)]
    assert chunks[path][0] == 0


@pytest.mark.parametrize("mode", ["no_vectors", "unavailable", "success"])
def test_vector_search_reads_only_current_blobs_after_embedding(tmp_path, monkeypatch, mode):
    db = tmp_path / "vectors.sqlite"
    reads = []
    calls = []
    chunks = {}
    with closing(sqlite3.connect(db)) as conn:
        conn.row_factory = sqlite3.Row
        conn.create_function("read_blob", 1, lambda path: reads.append(path) or array("f", [1, 0]).tobytes())
        conn.executescript("""
            CREATE TABLE notes(rel_path, sha256);
            INSERT INTO notes VALUES ('old', 'new'), ('other', 'new'), ('wrong', 'new'), ('hidden', 'new'),
                                     ('a', 'new'), ('b', 'new');
            CREATE TABLE data(rel_path, sha256, model, dims, chunk, norm);
            INSERT INTO data VALUES ('old', 'old', 'fake', 2, 0, 1), ('other', 'new', 'other', 2, 0, 1),
                                    ('wrong', 'new', 'fake', 3, 0, 1), ('hidden', 'new', 'fake', 2, 0, 1),
                                    ('a', 'new', 'fake', 2, 2, 1), ('a', 'new', 'fake', 2, 1, 1),
                                    ('a', 'new', 'fake', 2, 0, 0), ('b', 'new', 'fake', 2, 0, 1);
            CREATE VIEW vectors AS SELECT *, read_blob(rel_path) AS vec FROM data;
        """)

        def embed(*args, **kwargs):
            calls.append(list(reads))
            with closing(sqlite3.connect(db, timeout=0)) as writer:
                writer.execute("BEGIN EXCLUSIVE")
            if mode == "unavailable":
                raise TimeoutError
            return [[1.0, 0.0]]

        monkeypatch.setattr(embeddings, "call_ollama_embed", embed)
        paths = ["old", "other", "wrong"]
        if mode != "no_vectors":
            paths.extend(["b", "a"])
        hits, meta = embeddings.vector_search_allowed(
            conn, paths, "query", cfg={"enabled": True, "model": "fake", "dims": 2},
            timeout=1, min_sim=0, chunks_out=chunks,
        )
    assert calls == ([] if mode == "no_vectors" else [[]])
    if mode == "success":
        assert sorted(reads) == ["a", "a", "a", "b"]
        assert hits == [("a", 1.0), ("b", 1.0)]
        assert chunks == {"a": (1, 3), "b": (0, 1)}
    else:
        assert reads == []
        assert hits == [] and chunks == {}
        assert meta["vector_reason"] == ("no_vectors" if mode == "no_vectors" else "TimeoutError")


def test_chunk_section_never_guesses_a_place_or_a_heading():
    from brain_eleven.vault.index import chunk_section

    count = len(chunk_note_for_embedding("Ev", PUMP))
    found = [chunk_section("Ev", PUMP, n, count) for n in range(count)]
    assert any(p.startswith("…") or p.startswith("## ") for p in found) and all(found)
    assert chunk_section("Ev", PUMP, 0, count + 1) == ""  # a chunk is missing
    assert chunk_section("Ev", PUMP, count, count) == ""
    # The same text twice: nobody knows which of the two it was.
    twin = f"Giriş.\n\n{FILL.strip()}\n\n## A\n\n{FILL.strip()}"
    chunks = chunk_note_for_embedding("Ev", twin)
    assert [chunk_section("Ev", twin, n, len(chunks)) for n, c in enumerate(chunks) if c == FILL.strip()] in ([""], ["", ""])
    # A removed line may have been the nearer heading; a comment in a code block is no heading.
    hidden = f"Giriş.\n\n## Çit\n\n{FILL}\n\n## parola=hunter2Xy9!\n\nPompa {FILL}"
    code = f"Giriş.\n\n## Çit\n\n{FILL}\n\n```\n# yorum\nx\n```\n\nPompa {FILL}"
    for body, bad in ((hidden, "## Çit"), (code, "# yorum")):
        chunks = chunk_note_for_embedding("Ev", body)
        last = chunk_section("Ev", body, len(chunks) - 1, len(chunks))
        assert "Pompa" in last and "hunter2" not in last and not last.startswith(bad)
    near = f"Giriş.\n\n## Çit\n\n{FILL}\n\n## parola=hunter2Xy9!\n\nPompa kilerde."
    assert "\n## [redacted]\n\nPompa kilerde." in chunk_section("Ev", near, 1, 2)
