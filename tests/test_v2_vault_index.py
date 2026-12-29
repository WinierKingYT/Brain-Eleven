"""Tests for Stage 2: Brain-Eleven v2 vault layout, frontmatter, Turkish search, and SQLite index."""

from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

import pytest

from brain_eleven.__main__ import main
from brain_eleven.vault import (
    VAULT_DIRS,
    build_query_context,
    default_vault_config_path,
    extract_title,
    extract_wikilinks,
    get_default_vault,
    init_vault,
    is_v2_vault,
    normalize_turkish,
    parse_note,
    render_note,
    resolve_vault_note,
    search_notes,
    set_default_vault,
    state_dir_for_vault,
    sync_vault,
    token_matches,
    tokenize,
)
from brain_eleven.vault import index as index_module
from brain_eleven.vault.index import index_db_path, update_note_in_index
from brain_eleven.vault.doctor import doctor
from brain_eleven.vault.paths import VaultPathError
from brain_eleven.vault.writer import note_create


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))


def test_init_vault_creates_layout_and_keeps_state_outside_vault(tmp_path):
    vault = tmp_path / "Brain-Eleven-Kasa"
    result = init_vault(vault)

    assert result["status"] == "INITIALIZED"
    assert is_v2_vault(vault)
    for rel_dir in VAULT_DIRS:
        assert (vault / rel_dir).is_dir()

    for starter in (
        "Companion/Core.md",
        "Companion/Kurallar.md",
        "Companion/Last-Session.md",
        "Companion/Threads.md",
        "Bilgi/index.md",
    ):
        assert (vault / starter).is_file()

    # Zero runtime/sqlite/json/lock files inside the vault.
    inside_files = [p.name for p in vault.rglob("*") if p.is_file()]
    assert all(name.endswith(".md") for name in inside_files)
    assert not (vault / ".brain-eleven").exists()

    state_dir = state_dir_for_vault(vault)
    assert state_dir.is_dir()
    assert index_db_path(vault).is_file()


def test_init_vault_does_not_overwrite_existing_starter_notes(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    core = vault / "Companion" / "Core.md"
    core.write_text("# Core\n\nBenim özel profilim.\n", encoding="utf-8")

    again = init_vault(vault)
    assert "Companion/Core.md" in again["skipped_existing"]
    assert "Benim özel profilim." in core.read_text(encoding="utf-8")


def test_frontmatter_parser_yaml_json_plain_crlf_bom_and_wikilinks():
    yaml_text = (
        "\ufeff---\r\n"
        "title: \"Karar: SQLite İndeks\"\r\n"
        "type: decision\r\n"
        "project: Brain-Eleven\r\n"
        "revision: 3\r\n"
        "active: true\r\n"
        "tags: [mimari, sqlite]\r\n"
        "sources:\r\n"
        "  - brain_eleven/vault/index.py\r\n"
        "  - \"#120\"\r\n"
        "---\r\n\r\n"
        "Bakınız [[Bilgi/Kavramlar/SQLite|SQLite Notu]] ve [[Companion/Core#Baslik]].\n"
        "```python\n"
        "# [[KodIcindekiLinkYoksayilir]]\n"
        "```\n"
        "Satir ici `[[InlineKodLinkYoksayilir]]`.\n"
    )
    fm, body = parse_note(yaml_text)
    assert fm["title"] == "Karar: SQLite İndeks"
    assert fm["type"] == "decision"
    assert fm["revision"] == 3
    assert fm["active"] is True
    assert fm["tags"] == ["mimari", "sqlite"]
    assert fm["sources"] == ["brain_eleven/vault/index.py", "#120"]
    assert extract_title("Projeler/x.md", fm, body) == "Karar: SQLite İndeks"
    assert extract_wikilinks(body) == ["Bilgi/Kavramlar/SQLite", "Companion/Core"]

    json_text = '---json\n{"title": "JSON Not", "visibility": "private"}\n---\nİçerik.\n'
    fm_j, body_j = parse_note(json_text)
    assert fm_j == {"title": "JSON Not", "visibility": "private"}
    assert body_j.strip() == "İçerik."

    plain_fm, plain_body = parse_note("# Başlık\n\nGövde metni.\n")
    assert plain_fm == {}
    assert extract_title("Bilgi/deneme.md", plain_fm, plain_body) == "Başlık"

    rendered = render_note({"title": "A: B", "tags": ["t1", "t2"], "count": 2}, "Gövde")
    rt_fm, rt_body = parse_note(rendered)
    assert rt_fm == {"title": "A: B", "tags": ["t1", "t2"], "count": 2}
    assert rt_body.strip() == "Gövde"


def test_sync_tracks_added_updated_deleted_renamed_and_rebuilds_when_db_deleted(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)

    note_a = vault / "Bilgi" / "Kavramlar" / "eski.md"
    note_a.write_text("# Eski Başlık\n\nİlk içerik burada.\n", encoding="utf-8")
    res1 = sync_vault(vault)
    assert res1["added"] == 1
    assert len(search_notes(vault, "İlk içerik", auto_sync=False)) == 1

    # Edit note (ensure distinct mtime/size)
    time.sleep(0.02)
    note_a.write_text("# Eski Başlık\n\nGüncellenmiş benzersiz kelime: zümrüt.\n", encoding="utf-8")
    res2 = sync_vault(vault)
    assert res2["updated"] == 1
    assert search_notes(vault, "zümrüt", auto_sync=False)[0]["rel_path"] == "Bilgi/Kavramlar/eski.md"

    # Rename note
    note_b = vault / "Bilgi" / "Kavramlar" / "yeni.md"
    note_a.rename(note_b)
    res3 = sync_vault(vault)
    assert res3["added"] == 1
    assert res3["removed"] == 1
    hits = search_notes(vault, "zümrüt", auto_sync=False)
    assert [h["rel_path"] for h in hits] == ["Bilgi/Kavramlar/yeni.md"]

    # Delete SQLite index completely -> sync must rebuild cleanly from Markdown
    db = index_db_path(vault)
    db.unlink()
    assert not db.exists()
    res4 = sync_vault(vault)
    assert res4["total"] >= 6
    assert [h["rel_path"] for h in search_notes(vault, "zümrüt", auto_sync=False)] == ["Bilgi/Kavramlar/yeni.md"]

    # Delete note
    note_b.unlink()
    res5 = sync_vault(vault)
    assert res5["removed"] == 1
    assert search_notes(vault, "zümrüt", auto_sync=False) == []


def test_turkish_folding_and_suffix_prefix_search(tmp_path):
    assert normalize_turkish("İstanbul Işık Şehir") == "istanbul isik sehir"
    assert normalize_turkish("Intelligence Index") == "intelligence index"
    assert token_matches("karar", "kararlari") > 0
    assert token_matches("kararlari", "karar") > 0
    assert "kararlari" in tokenize("Kararları")

    vault = tmp_path / "kasa"
    init_vault(vault)
    (vault / "Projeler" / "Alpha").mkdir(parents=True)
    (vault / "Projeler" / "Alpha" / "notlar.md").write_text(
        "---\nproject: Alpha\n---\n# İstanbul Işık Planı\n\n"
        "Mimari kararları burada anlatılır. Intelligence test metni.\n",
        encoding="utf-8",
    )
    sync_vault(vault)

    assert len(search_notes(vault, "istanbul", project="Alpha", auto_sync=False)) == 1
    assert len(search_notes(vault, "İSTANBUL", project="Alpha", auto_sync=False)) == 1
    assert len(search_notes(vault, "ışık", project="Alpha", auto_sync=False)) == 1
    assert len(search_notes(vault, "IŞIK", project="Alpha", auto_sync=False)) == 1
    assert len(search_notes(vault, "karar", project="Alpha", auto_sync=False)) == 1
    assert len(search_notes(vault, "kararlar", project="Alpha", auto_sync=False)) == 1
    assert len(search_notes(vault, "intelligence", project="Alpha", auto_sync=False)) == 1


def test_privacy_rejected_and_archive_filtering(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    (vault / "Projeler" / "P1").mkdir(parents=True)
    (vault / "Projeler" / "P1" / "gizli.md").write_text(
        "---\nvisibility: private\n---\n# Gizli Not\n\nparola123 gizlimadde.\n",
        encoding="utf-8",
    )
    (vault / "Projeler" / "P1" / "yanlis.md").write_text(
        "---\nvalidity: rejected\n---\n# Reddedilen\n\ngizlimadde reddedildi.\n",
        encoding="utf-8",
    )
    (vault / "Arşiv" / "eski.md").write_text(
        "# Arşiv\n\ngizlimadde arsivde.\n",
        encoding="utf-8",
    )
    (vault / "Bilgi" / "Kavramlar" / "acik.md").write_text(
        "# Açık Bilgi\n\ngizlimadde genel bilgide.\n",
        encoding="utf-8",
    )
    sync_vault(vault)

    hits = search_notes(vault, "gizlimadde", auto_sync=False)
    assert [h["rel_path"] for h in hits] == ["Bilgi/Kavramlar/acik.md"]

    ctx = build_query_context(vault, "gizlimadde", project="BaskaProje")
    assert ctx["count"] == 1
    assert "Bilgi/Kavramlar/acik" in ctx["text"]
    assert "parola123" not in ctx["text"]

    # Archived notes appear only when explicitly requested, private/rejected never do.
    arch_hits = search_notes(vault, "gizlimadde", include_archive=True, auto_sync=False)
    assert {h["rel_path"] for h in arch_hits} == {"Bilgi/Kavramlar/acik.md", "Arşiv/eski.md"}


def test_path_traversal_and_cli_commands(tmp_path, capsys):
    vault = tmp_path / "kasa"
    with pytest.raises(VaultPathError):
        resolve_vault_note(vault, "../disari.md")
    with pytest.raises(VaultPathError):
        resolve_vault_note(vault, "/etc/passwd")
    with pytest.raises(VaultPathError):
        resolve_vault_note(vault, "C:\\Windows\\system.ini")

    assert main(["init-vault", str(vault)]) == 0
    out_init = json.loads(capsys.readouterr().out)
    assert out_init["status"] == "INITIALIZED"

    (vault / "Bilgi" / "Kavramlar" / "redis-kilit.md").write_text(
        "# Redis Dağıtık Kilit\n\nKısa TTL ile kilit yenileme deseni.\n",
        encoding="utf-8",
    )
    assert main(["--vault", str(vault), "sync"]) == 0
    out_sync = json.loads(capsys.readouterr().out)
    assert out_sync["added"] == 1

    assert main(["--vault", str(vault), "context", "kilit yenileme", "--project", "Diger"]) == 0
    out_ctx = json.loads(capsys.readouterr().out)
    assert out_ctx["count"] == 1
    assert "Redis Dağıtık Kilit" in out_ctx["text"]


def test_counterexample_fixes_yaml_privacy_secrets_turkish_and_truncation(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)

    # Inline YAML comments must not defeat visibility/validity checks
    (vault / "Bilgi" / "Kavramlar" / "commented.md").write_text(
        "---\nvisibility: private # keep hidden\nvalidity: rejected # old\n---\n# Gizli\n"
        "ozel_gizli_kelime_ce09.\n",
        encoding="utf-8",
    )
    # Multi-line PEM private key must be completely scrubbed
    (vault / "Bilgi" / "Kavramlar" / "pem.md").write_text(
        "# Deploy Key\n\nGiriş satırı.\n-----BEGIN RSA PRIVATE KEY-----\n"
        "MIIEowIBAAKCAQEASecretPemPayloadLine1\n"
        "-----END RSA PRIVATE KEY-----\nSon satır.\n",
        encoding="utf-8",
    )
    # Secret in topic/title metadata must be redacted
    (vault / "Bilgi" / "Kavramlar" / "meta_secret.md").write_text(
        "---\ntitle: \"Meta sk_live_1234567890abcdef1234\"\n"
        "topic: \"token=abcd1234efgh5678ijkl\"\n---\n# Not\n\nmeta_secret_body_marker.\n",
        encoding="utf-8",
    )
    # Case-different / NFD Arşiv/ folder must still be excluded
    (vault / "Bilgi" / "Kavramlar" / "nfd_check.md").write_text(
        "# Normal\n\nuniquenfdword77.\n", encoding="utf-8"
    )
    os.makedirs(vault / "arşiv", exist_ok=True)
    (vault / "arşiv" / "lower.md").write_text("# Arşiv\n\nuniquenfdword77.\n", encoding="utf-8")

    # 3-char root and long Turkish agglutination
    (vault / "Bilgi" / "Kavramlar" / "kodlar.md").write_text(
        "# Kodlama ve Yapılandırma\n\nBurada kodlar ve yapılandırıldı bilgisi var.\n",
        encoding="utf-8",
    )

    sync_vault(vault)

    assert search_notes(vault, "ozel_gizli_kelime_ce09", auto_sync=False) == []

    pem_ctx = build_query_context(vault, "Deploy Key")
    assert "SecretPemPayloadLine1" not in pem_ctx["text"]
    assert "Giriş satırı." in pem_ctx["text"]

    meta_ctx = build_query_context(vault, "meta_secret_body_marker")
    dumped = json.dumps(meta_ctx, ensure_ascii=False)
    assert "sk_live_1234567890abcdef1234" not in dumped
    assert "abcd1234efgh5678ijkl" not in dumped

    nfd_hits = search_notes(vault, "uniquenfdword77", auto_sync=False)
    assert [h["rel_path"] for h in nfd_hits] == ["Bilgi/Kavramlar/nfd_check.md"]

    assert len(search_notes(vault, "kod", auto_sync=False)) == 1
    assert len(search_notes(vault, "yapılandırmalarımız", auto_sync=False)) == 1
    assert search_notes(vault, "kod", limit=-1, auto_sync=False) == []

    # Truncation respects max_chars
    (vault / "Bilgi" / "Kavramlar" / "uzun.md").write_text(
        "# Uzun\n\nKısa.\n" + ("uzunkelime " * 100) + "\n", encoding="utf-8"
    )
    sync_vault(vault)
    bounded = build_query_context(vault, "uzunkelime", max_chars=200)
    assert len(bounded["text"]) <= 200
    assert bounded["count"] >= 1


def test_frontmatter_edge_cases_and_paths_hardening(tmp_path):
    # Turkish keys, nested map, multiline block scalar, inline escaped quotes, numeric string roundtrip
    raw = (
        "--- \n"
        "tür: metin\n"
        "yakalandı: 2026-12-02\n"
        "tags: [\"a\\\"b,c\", \"d\"]\n"
        "meta:\n"
        "  nested: yes\n"
        "summary: |\n"
        "  birinci satır\n"
        "  ikinci satır\n"
        "--- \n"
        "```python\n# code_comment_not_title\n```\n"
        "Metin `` `[[FakeInlineLink]]` `` ve [[GercekLink]].\n"
    )
    fm, body = parse_note(raw)
    assert fm["tür"] == "metin"
    assert fm["tags"] == ['a"b,c', "d"]
    assert fm["meta"] == {"nested": "yes"}
    assert "birinci satır" in fm["summary"]
    assert extract_title("Bilgi/dosya.md", fm, body) == "dosya"
    assert extract_wikilinks(body) == ["GercekLink"]

    rt_fm, _ = parse_note(render_note({"id": "007", "s": "'hi'"}, "gövde"))
    assert rt_fm == {"id": "007", "s": "'hi'"}

    # Paths hardening: empty vault, ADS colon, default vault config, update_note_in_index containment
    vault = tmp_path / "kasa"
    init_vault(vault)
    with pytest.raises(VaultPathError):
        init_vault("")
    with pytest.raises(VaultPathError):
        resolve_vault_note(vault, "Companion/Core.md:stream")

    set_default_vault(vault)
    assert default_vault_config_path().is_file()
    assert Path(get_default_vault()).resolve() == vault.resolve()

    outside = tmp_path / "outside.md"
    outside.write_text("# Outside\n\nsecret_outside\n", encoding="utf-8")
    with pytest.raises((VaultPathError, ValueError)):
        update_note_in_index(vault, outside, "../outside.md")


def test_project_search_prefers_distinct_experience_over_copies(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    query = "sqlite kilit"
    lesson = "SQLite kilit beklemesi için 5 saniye sınırı uygula."
    for name, text in (("a", lesson), ("b", lesson), ("c", lesson.replace(" ", "  "))):
        note_create(
            vault, f"Projeler/Alpha/{name}.md", f"# SQLite kilit\n\n{text}",
            frontmatter={"type": "learning", "trace_id": "tr-20261229-00000240", "tags": ["db"]},
            allow_similar=True,
        )
    note_create(
        vault, "Projeler/Alpha/karar.md", "SQLite kilit süresini kaydet.",
        frontmatter={"type": "decision", "soz": "eleven-karar"},
    )
    note_create(
        vault, "Projeler/Beta/kanit.md", "SQLite kilit testi 20 kez geçti. [[Projeler/Alpha/karar]]",
        frontmatter={"type": "learning", "scope": "shared"},
    )
    for name, meta in (("yerel", {}), ("gizli", {"scope": "shared", "visibility": "private"})):
        note_create(vault, f"Projeler/Beta/{name}.md", query, frontmatter={"title": query, **meta})

    def paths(**options):
        return [Path(hit["rel_path"]).stem for hit in search_notes(vault, query, limit=3, project="Alpha", **options)]

    before = paths(trace_id="tr-20261229-00000240")
    assert set(before) == {"a", "b", "c"}
    assert paths(tags=["db"]) == before
    assert set(paths()) == {before[0], "karar", "kanit"}
    assert paths(note_types=["learning"]) == before
    assert paths(note_types=["decision"]) == ["karar"]
    assert [Path(hit["rel_path"]).stem for hit in search_notes(vault, query, project="Gamma")] == ["kanit"]


def test_project_search_keeps_distinct_lesson_conditions(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    for name, instruction in (
        ("a", "5 saniye bekle."),
        ("b", "5 saniye bekle."),
        ("c", "6 saniye bekle."),
        ("d", "5 saniye bekleme."),
        ("e", "Yalnızca yazarken 5 saniye bekle."),
    ):
        note_create(
            vault, f"Projeler/Alpha/{name}.md", f"# SQLite kilit\n\n{instruction}",
            frontmatter={"type": "learning"}, allow_similar=True,
        )
    hits = search_notes(vault, "sqlite kilit", project="Alpha", limit=4)
    assert {Path(hit["rel_path"]).stem for hit in hits} >= {"c", "d", "e"}


def test_g2_project_scope_isolation_shared_and_all_projects(tmp_path, capsys):
    from brain_eleven.vault import dispatch_hook

    # Exact 2-note reproduction without shared/global notes
    v2 = tmp_path / "kasa_repro"
    init_vault(v2)
    (v2 / "Projeler" / "musteri-a").mkdir(parents=True)
    (v2 / "Projeler" / "ai-tv").mkdir(parents=True)
    (v2 / "Projeler" / "musteri-a" / "Fiyat.md").write_text(
        "---\nproject: musteri-a\n---\n# Fiyat\n\nfiyat stratejisi indirim fiyat\n",
        encoding="utf-8",
    )
    (v2 / "Projeler" / "ai-tv" / "Not.md").write_text(
        "---\nproject: ai-tv\n---\n# Not\n\nfiyat\n",
        encoding="utf-8",
    )
    sync_vault(v2)
    repro = build_query_context(v2, "fiyat stratejisi", project="ai-tv")
    assert [h["rel_path"] for h in repro["hits"]] == ["Projeler/ai-tv/Not.md"]

    # Extended scope vault: global, scope: shared, private, rejected, CLI --all-projects, and hook
    vault = tmp_path / "kasa_full"
    init_vault(vault)
    for rel, content in {
        "Projeler/musteri-a/Fiyat.md": "---\nproject: musteri-a\n---\n# Müşteri A\n\nfiyat stratejisi indirim fiyat\n",
        "Projeler/musteri-a/OrtakDers.md": "---\nproject: musteri-a\nscope: shared\n---\n# Ortak Ders\n\nfiyat stratejisi ortak ders\n",
        "Projeler/ai-tv/Not.md": "---\nproject: ai-tv\n---\n# AI TV Not\n\nfiyat stratejisi\n",
        "Projeler/ai-tv/GizliFiyat.md": "---\nproject: ai-tv\nvisibility: private\n---\n# Gizli\n\nfiyat gizli\n",
        "Projeler/ai-tv/EskiFiyat.md": "---\nproject: ai-tv\nvalidity: rejected\n---\n# Eski\n\nfiyat reddedildi\n",
        "Bilgi/Kavramlar/genel-fiyat.md": "# Genel Fiyat\n\ngenel fiyat stratejisi ilkesi\n",
    }.items():
        p = vault / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    sync_vault(vault)

    scoped = build_query_context(vault, "fiyat stratejisi", project="ai-tv")
    scoped_paths = {h["rel_path"] for h in scoped["hits"]}
    assert scoped_paths == {
        "Projeler/ai-tv/Not.md",
        "Projeler/musteri-a/OrtakDers.md",
        "Bilgi/Kavramlar/genel-fiyat.md",
    }

    # No-project search returns NO non-shared Projeler/* note
    no_proj_hits = search_notes(vault, "fiyat stratejisi", auto_sync=False)
    no_proj_ctx = build_query_context(vault, "fiyat stratejisi")
    assert {h["rel_path"] for h in no_proj_hits} == {
        "Projeler/musteri-a/OrtakDers.md",
        "Bilgi/Kavramlar/genel-fiyat.md",
    }
    assert {h["rel_path"] for h in no_proj_ctx["hits"]} == {
        "Projeler/musteri-a/OrtakDers.md",
        "Bilgi/Kavramlar/genel-fiyat.md",
    }

    # CLI context --all-projects sees all projects except private/rejected
    capsys.readouterr()
    assert main(["--vault", str(vault), "context", "fiyat stratejisi", "--all-projects"]) == 0
    cli_out = json.loads(capsys.readouterr().out)
    cli_paths = {h["rel_path"] for h in cli_out["hits"]}
    assert cli_paths == {
        "Projeler/musteri-a/Fiyat.md",
        "Projeler/musteri-a/OrtakDers.md",
        "Projeler/ai-tv/Not.md",
        "Bilgi/Kavramlar/genel-fiyat.md",
    }
    assert "Projeler/ai-tv/GizliFiyat.md" not in cli_paths
    assert "Projeler/ai-tv/EskiFiyat.md" not in cli_paths

    # UserPromptSubmit hook in ai-tv never leaks Projeler/musteri-a/Fiyat.md
    ai_tv_dir = tmp_path / "ai-tv"
    ai_tv_dir.mkdir()
    up = dispatch_hook(
        vault,
        "claude",
        "UserPromptSubmit",
        {"session_id": "s-g2-hook", "cwd": str(ai_tv_dir), "prompt": "fiyat stratejisi indirim"},
    )
    up_ctx = (up.get("hookSpecificOutput") or {}).get("additionalContext", "")
    assert "Projeler/musteri-a/Fiyat" not in up_ctx
    assert "Projeler/ai-tv/Not" in up_ctx


def test_g4_match_centered_excerpt_in_context_and_hook(tmp_path):
    from brain_eleven.vault import dispatch_hook

    vault = tmp_path / "kasa"
    init_vault(vault)
    ai_dir = tmp_path / "ai-tv"
    ai_dir.mkdir()

    lines = ["# AI-TV Oyun Tasarımı", ""]
    for i in range(1, 38):
        lines.append(f"Satır {i}: genel sahne yerleşimi, arka plan ve kamera açısı notları.")
    lines.append("ÖNEMLİ: zıpkın mekaniği kararı burada")
    for i in range(41, 46):
        lines.append(f"Satır {i}: kapanış ve görsel cilalama maddesi.")

    p = vault / "Projeler" / "ai-tv" / "mekanik.md"
    p.parent.mkdir(parents=True)
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")

    short_p = vault / "Projeler" / "ai-tv" / "kisa.md"
    short_p.write_text("# Kısa\n\nzıpkın kısa özet.\n", encoding="utf-8")
    sync_vault(vault)

    ctx = build_query_context(vault, "zıpkın mekaniği", project="ai-tv")
    assert "ÖNEMLİ: zıpkın mekaniği kararı burada" in ctx["text"]
    assert "zıpkın kısa özet." in ctx["text"]

    up = dispatch_hook(
        vault,
        "claude",
        "UserPromptSubmit",
        {"session_id": "s-g4", "cwd": str(ai_dir), "prompt": "zıpkın mekaniği kararı nedir?"},
    )
    up_ctx = (up.get("hookSpecificOutput") or {}).get("additionalContext", "")
    assert "ÖNEMLİ: zıpkın mekaniği kararı burada" in up_ctx


@pytest.mark.parametrize(
    ("a", "b", "should_match"),
    [
        ("karar", "kararlari", True),
        ("kamera", "kameranin", True),
        ("isik", "isiklandirma", True),
        ("kararlar", "kararlarin", True),
        ("telefonu", "telefonla", True),
        ("projeksiyon", "projelerden", False),
        ("programlama", "progresif", False),
        ("istanbul", "istasyon", False),
        ("bilgisayar", "bilgilendirme", False),
    ],
)
def test_g10_prefix_matching_precision_table(a, b, should_match):
    score = token_matches(a, b)
    if should_match:
        assert score > 0.0
    else:
        assert score == 0.0


def _damage(vault, how):
    db = index_db_path(vault)
    if how == "whole":
        db.write_bytes(b"\0" * 8192)
        return
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        size = conn.execute("PRAGMA page_size").fetchone()[0]
        page = conn.execute("SELECT rootpage FROM sqlite_master WHERE name = ?", (how,)).fetchone()[0]
    with db.open("r+b") as fh:
        fh.seek((page - 1) * size)
        fh.write(b"\xff" * size)


@pytest.mark.parametrize("how", ["whole", "notes", "links"])
def test_a_damaged_index_is_rebuilt_from_the_notes(tmp_path, how):
    vault = tmp_path / "vault"
    init_vault(vault)
    note_create(vault, "Bilgi/Kavramlar/Turşu.md", "# Turşu\n\npancar tarifi [[Kurallar]]\n")
    before = {p: p.read_bytes() for p in vault.rglob("*.md")}
    _damage(vault, how)
    sync_vault(vault, force=True)
    assert [h["rel_path"] for h in search_notes(vault, "pancar tarifi")] == ["Bilgi/Kavramlar/Turşu.md"]
    assert {p: p.read_bytes() for p in vault.rglob("*.md")} == before
    assert not list(index_db_path(vault).parent.glob("*.bozuk"))


def test_doctor_repairs_index_pages_that_sync_does_not_read(tmp_path):
    vault = tmp_path / "vault"
    init_vault(vault)
    note_create(vault, "Bilgi/Kavramlar/Turşu.md", "# Turşu\n\npancar tarifi\n")
    _damage(vault, "idx_note_terms_term")
    assert doctor(vault, home=tmp_path / "home")["index"]["ok"]
    with closing(sqlite3.connect(index_db_path(vault))) as conn:
        assert conn.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok"


def test_a_query_that_meets_a_damaged_page_repairs_the_index(tmp_path):
    from brain_eleven.vault.index import term_spread

    vault = tmp_path / "vault"
    init_vault(vault)
    note_create(vault, "Bilgi/Kavramlar/Turşu.md", "# Turşu\n\npancar tarifi\n")
    _damage(vault, "idx_note_terms_term")
    waiting = index_db_path(vault).with_name("embed-bg-sync.json")
    waiting.write_text("{}", encoding="utf-8")
    assert [h["rel_path"] for h in search_notes(vault, "pancar tarifi", auto_sync=False)] == ["Bilgi/Kavramlar/Turşu.md"]
    assert not waiting.exists()  # the vectors went with the index: the next background run must not wait
    _damage(vault, "idx_note_terms_term")
    assert term_spread(vault, ["pancar"])["pancar"][0] == 1


def test_a_rebuild_cut_short_goes_on_where_it_stopped(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    init_vault(vault)
    for i in range(12):
        (vault / "Bilgi" / "Kavramlar" / f"not-{i}.md").write_text(f"# Not {i}\n\npancar [[not-{(i + 1) % 12}]]\n", encoding="utf-8")
    index_db_path(vault).unlink()
    monkeypatch.setattr(index_module, "_SYNC_BATCH", 5)
    real, calls = index_module._build_note_record, []

    def cut(*args):
        calls.append(args[0])
        if len(calls) == 13:
            raise KeyboardInterrupt
        return real(*args)

    monkeypatch.setattr(index_module, "_build_note_record", cut)
    with pytest.raises(KeyboardInterrupt):
        sync_vault(vault)
    assert index_module.should_run_hook_sync(vault) == (True, "stale_marker")
    done = index_module.sync_vault_if_needed(vault)
    assert done["unchanged"] == 10 and done["added"] == done["total"] - 10
    with closing(sqlite3.connect(index_db_path(vault))) as conn:
        assert conn.execute("SELECT COUNT(*) FROM links WHERE src_rel LIKE '%not-%' AND status = 'resolved'").fetchone()[0] == 12
    assert index_module.should_run_hook_sync(vault)[0] is False


def test_a_locked_or_healthy_index_is_never_dropped(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    init_vault(vault)
    db = index_db_path(vault)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("INSERT INTO meta VALUES ('isaret', '1')")
        conn.commit()

    real = index_module._connect

    def quick(path):
        conn = real(path)
        conn.execute("PRAGMA busy_timeout=50")
        return conn

    monkeypatch.setattr(index_module, "_connect", quick)
    with closing(sqlite3.connect(db, isolation_level=None)) as holder:
        holder.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            sync_vault(vault)
        holder.execute("ROLLBACK")
    assert index_module.drop_corrupt_index(db) is False
    monkeypatch.setattr(index_module, "_connect", lambda _p: (_ for _ in ()).throw(PermissionError("yok")))
    with pytest.raises(PermissionError):
        sync_vault(vault)
    monkeypatch.undo()
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT value FROM meta WHERE key = 'isaret'").fetchone() == ("1",)


def test_processes_repairing_the_same_index_do_not_break_each_other(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    init_vault(vault)
    note_create(vault, "Bilgi/Kavramlar/Turşu.md", "# Turşu\n\npancar tarifi\n")
    _damage(vault, "whole")
    code = "import sys; from brain_eleven.vault import sync_vault; [sync_vault(sys.argv[1]) for _ in range(3)]"
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(root)}
    procs = [
        subprocess.Popen([sys.executable, "-c", code, str(vault)], env=env, stderr=subprocess.PIPE) for _ in range(4)
    ]
    for proc in procs:
        err = proc.communicate(timeout=60)[1]
        assert proc.returncode == 0, err.decode("utf-8", "replace")
    assert search_notes(vault, "pancar tarifi", auto_sync=False)
