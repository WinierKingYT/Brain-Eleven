"""Tests for G20: deterministic token-budgeted context-pack, dedup, sentence cuts, scope, MCP, and eval."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from brain_eleven.__main__ import main
from brain_eleven.runtime.retrieval_eval import check_retrieval_gate
from brain_eleven.vault import build_context_pack, init_vault, note_create, note_read, search_notes, standard_init
from brain_eleven.vault import index as vault_index
from brain_eleven.vault.index import build_query_context
from brain_eleven.vault.records import write_learning


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "b11_state"))
    monkeypatch.delenv("BRAIN_ELEVEN_DEFAULT_VAULT", raising=False)
    monkeypatch.delenv("ORCHESTRA_TRACE_ID", raising=False)


@pytest.mark.parametrize("condition, result, limit", [
    ("Yalnız üçgen sayısı yarıya indi.", "Kare süresi 20 ms iken 16 ms oldu.", ""),
    ("Yalnız doku boyutu yarıya indi.", "Kare süresi 16 ms iken 14 ms oldu.", ""),
    ("Üçgen sayısı ve doku boyutu yarıya indi.", "Kare süresi 20 ms iken 14 ms oldu.",
     "Geçerli değil: Tek değişkene bağlanamaz."),
    ("Yalnız doku boyutu yarıya indi.", "Görüntü daha akıcı göründü.",
     "Kanıt: Ölçüm yok, hız artışı bilinmiyor."),
])
@pytest.mark.parametrize("scene, count, separator", [
    ("Avlu", 8, " "), ("Köprü", 8, "\n"), ("Salon", 9, " "),
    ("Bahçe", 9, "\n"), ("Meydan", 10, " "), ("Liman", 10, "\n"),
])
def test_experiment_lesson_keeps_conditions_and_limits(tmp_path, condition, result, limit, scene, count, separator):
    vault = tmp_path / "kasa"
    init_vault(vault)
    setup = f"{scene} sahnesi, kamera ve cihaz aynı."
    evidence = f"{setup} {condition} {result}{separator}{limit}".strip()
    preparation = " ".join(f"{i}. denemede önbellek temizlendi." for i in range(1, count + 1))
    write_learning(vault, scene, f"{preparation}\n{evidence}",
                   project="Alpha", scope="project", source="Deneme günlüğü", log_daily=False)
    pack = build_context_pack(vault, f"{scene} kare süresi", project="Alpha", budget=200)
    assert pack["used"] <= pack["budget"]
    assert evidence in pack["markdown"]


@pytest.mark.parametrize("soz", ["ajan", "eleven-karar"])
@pytest.mark.parametrize("limit", ["Ölçüm yok.", "Geçerli değil: Eski ölçüm.", ""])
def test_learning_keeps_first_complete_result_before_quote(tmp_path, soz, limit):
    vault = tmp_path / "kasa"
    init_vault(vault)
    content = "Hız 19 ms oldu.\n" + "Aynı ayar tekrarlandı. " * 24 + f"\n> Hız 21 ms oldu.\n{limit}"
    write_learning(vault, "Atlas0", content, project="Atlas0", source="Deneme", soz=soz, log_daily=False)
    pack = build_context_pack(vault, "Atlas0 hız", project="Atlas0", budget=200)
    assert "Hız 19 ms oldu." in pack["markdown"]
    assert "21 ms" not in pack["markdown"]


@pytest.mark.parametrize("later", ["Atlas0 hız 21 ms oldu.", "> Atlas0 hız 21 ms oldu."])
def test_learning_does_not_displace_earlier_result_with_later_match(tmp_path, later):
    vault = tmp_path / "kasa"
    init_vault(vault)
    content = f"Hız 19 ms oldu.\n{'Aynı ayar tekrarlandı. ' * 24}\n{later}"
    write_learning(vault, "Atlas0", content, project="Atlas0", log_daily=False)
    pack = build_context_pack(vault, "Atlas0 hız", project="Atlas0", budget=200)
    assert "Hız 19 ms oldu." in pack["markdown"]
    assert "21 ms" not in pack["markdown"]


def test_learning_repeated_quote_does_not_replace_source_line(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    claim = "Hız 19 ms oldu."
    content = f"{claim}\n{'Aynı ayar tekrarlandı. ' * 24}\n> {claim}\nÖlçüm yok."
    write_learning(vault, "Atlas0", content, project="Atlas0", log_daily=False)
    pack = build_context_pack(vault, "Atlas0 hız", project="Atlas0", budget=200)
    assert f"\n{claim}\n" in pack["markdown"]
    assert f"> {claim}" not in pack["markdown"]


def test_experiment_limit_too_long_for_budget_omits_claim(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    claim = "Üçgen sayısı ve doku boyutu değişti. Kare süresi 20 ms iken 14 ms oldu."
    limit = "Geçerli değil: Tek değişkene bağlanamaz. " + "Aynı cihazdaki ölçüm tekrarlandı. " * 16
    write_learning(vault, "Avlu", f"{claim}\n{limit}", project="Alpha", log_daily=False)
    pack = build_context_pack(vault, "kare süresi", project="Alpha", budget=200)
    assert pack["used"] <= pack["budget"]
    assert "14 ms" not in pack["markdown"]


@pytest.mark.parametrize("peer", [
    {}, {"visibility": "private"}, {"validity": "rejected"}, {"trust": "untrusted"},
    {"project": "Beta"}, {"type": "standard"}, {"tags": ["baska"]}, {"soz": "eleven-karar"},
])
def test_cycle_warning_requires_visible_peers(tmp_path, peer):
    vault = tmp_path / "kasa"
    init_vault(vault)
    fields = {"project": "Alpha", "type": "learning", "tags": ["renk"], "soz": "ajan"}
    for name, target, extra in [("Ilk", "Ikinci", {}), ("Ikinci", "Ucuncu", {}), ("Ucuncu", "Ilk", peer)]:
        project = extra.get("project", "Alpha")
        path = f"Projeler/{project}/{name}.md"
        text = f"# {name}\n\nKobalt {name}."
        note_create(vault, path, text, frontmatter={**fields, **extra, "yerine": [f"[[{target}]]"]})
    scope = {"project": "Alpha", "tags": ["renk"], "note_types": ["learning"]}
    hits = search_notes(vault, "kobalt", **scope)
    context = build_query_context(vault, "kobalt", **scope)
    pack = build_context_pack(vault, "kobalt", budget=1000, index=True, **scope)
    items = [item for section in pack["sections"] for item in section["items"]]
    assert hits and items
    for title in [item["title"] for item in hits + items]:
        assert ("çelişki" in title) == (not peer)
    for output in (context["text"], pack["markdown"]):
        assert ("çelişki" in output) == (not peer)
    assert "çelişki" not in note_read(vault, "Projeler/Alpha/Ilk.md")["body"]
    if not peer:
        assert len(hits) == len(items) == 3
        assert "çelişki" in search_notes(vault, "kobalt", limit=1, **scope)[0]["title"]
    if "soz" in peer:
        assert hits[0]["soz"] == "eleven-karar"


def test_cycle_warning_trace_and_pack_scan_count(tmp_path, monkeypatch):
    vault = tmp_path / "kasa"
    init_vault(vault)
    trace = "tr-20261204-a1b2c3d4"
    for name, peer, trace_id in [("A", "B", trace), ("B", "A", "tr-20261204-b1c2d3e4")]:
        note_create(vault, f"Bilgi/Kavramlar/{name}.md", f"# {name}\n\nKobalt {name}.",
                    frontmatter={"trace_id": trace_id, "yerine": f"[[{peer}]]"})
    assert "çelişki" not in search_notes(vault, "kobalt", trace_id=trace)[0]["title"]
    calls = []
    original = vault_index._replace_cycles

    def counted(edges):
        calls.append(1)
        return original(edges)

    monkeypatch.setattr(vault_index, "_replace_cycles", counted)
    pack = build_context_pack(vault, "kobalt", budget=200)
    assert "çelişki" in pack["markdown"]
    assert pack["used"] <= pack["budget"]
    assert len(calls) == 2  # Initial snapshot and post-search revalidation.


@pytest.mark.parametrize("pin", [True, False])
def test_replaced_lesson_stays_in_history_but_not_in_pack(tmp_path, pin):
    vault = tmp_path / "kasa"
    init_vault(vault)
    old = "Projeler/Alpha/Eski.md"
    new = "Projeler/Alpha/Yeni.md"
    fields = {"project": "Alpha", "type": "learning"}
    note_create(vault, old, "# Eski\n\nKobalt kullan.", frontmatter={**fields, "pin": pin})
    note_create(vault, new, "# Yeni\n\nSafir kullan. [[Eski]]",
                frontmatter={**fields, "yerine": ["[[Eski]]"]})
    assert not search_notes(vault, "kobalt", project="Alpha")
    assert "Kobalt" in note_read(vault, old)["body"]
    assert "Kobalt" not in str(build_query_context(vault, "safir", project="Alpha", with_links=True))
    for task in ("safir", ""):
        pack = build_context_pack(vault, task, project="Alpha", budget=1000)
        paths = [item["rel_path"] for section in pack["sections"] for item in section["items"]]
        assert new in paths
        assert old not in paths


def test_g20_section_order_budget_dedup_sentence_cut_determinism_and_scope(tmp_path, capsys):
    vault = tmp_path / "kasa"
    init_vault(vault)

    # Rules (pin + Kurallar)
    note_create(
        vault,
        "Projeler/Alpha/Kurallar.md",
        "# Kurallar\n\n- Her zaman güvenli kilitli yazım kullan. [[BagliNot]]\n",
        frontmatter={"title": "Alpha Kuralları", "project": "Alpha", "type": "rules"},
    )
    note_create(
        vault,
        "Projeler/Alpha/SabitNot.md",
        "# Sabit Kural Notu\n\nZıpkın halatı gerginliği sabittir. Bağlı karar: [[BagliNot]].",
        frontmatter={"title": "Sabit Kural Notu", "project": "Alpha", "type": "decision", "pin": True},
    )

    # Standard
    standard_init(vault, "Zıpkın UI", domain="roblox", project="Alpha", summary="Zıpkın nişan arayüzü kartı.")

    # Model card + Linked note (duplicate sha256 vs second copy tested via content)
    note_create(
        vault,
        "Bilgi/Kavramlar/Model-Sonnet.md",
        "# Model Karnesi: Sonnet\n\nZıpkın kodunda testleri koşturmadan tamam deme.",
        frontmatter={"title": "Model Karnesi: Sonnet", "type": "model_card", "scope": "shared"},
    )
    shared_body = "# Bağlı Kavram\n\nZıpkın fizik motoru ilk cümle burada biter. İkinci cümle ek ayrıntıdır."
    note_create(
        vault,
        "Bilgi/Kavramlar/BagliNot.md",
        shared_body,
        frontmatter={"title": "Bağlı Kavram", "type": "learning", "scope": "shared"},
    )
    # Identical sha256 note under another path -> must be deduplicated by sha256!
    note_create(
        vault,
        "Bilgi/Kavramlar/BagliNotKopya.md",
        shared_body,
        frontmatter={"title": "Bağlı Kavram", "type": "learning", "scope": "shared"},
        allow_similar=True,
    )

    # Knowledge decisions: older vs newer with equal score -> newer comes first; plus big filler notes to force omitted
    note_create(
        vault,
        "Projeler/Alpha/KararEski.md",
        "# Zıpkın Eski Karar\n\nzıpkın halat menzili hesabı eski sürüm.",
        frontmatter={"title": "Zıpkın Eski Karar", "project": "Alpha", "type": "decision", "updated_at": "2026-11-01T10:00:00"},
    )
    note_create(
        vault,
        "Projeler/Alpha/KararYeni.md",
        "# Zıpkın Yeni Karar\n\nzıpkın halat menzili hesabı yeni sürüm.",
        frontmatter={"title": "Zıpkın Yeni Karar", "project": "Alpha", "type": "decision", "updated_at": "2026-12-04T10:00:00"},
        allow_similar=True,
    )
    long_sentences = " ".join(f"Zıpkın optimizasyon cümlesi {i}." for i in range(1, 80))
    for k in range(4):
        note_create(
            vault,
            f"Projeler/Alpha/Detay-{k}.md",
            f"# Zıpkın Detay {k}\n\n{long_sentences}",
            frontmatter={"title": f"Zıpkın Detay {k}", "project": "Alpha", "type": "learning", "updated_at": f"2026-12-03T0{k}:00:00"},
            allow_similar=True,
        )

    # Compilation covering KararEski -> prefers compilation and suppresses covered lesson/note
    note_create(
        vault,
        "Bilgi/Derlemeler/ZipkinDerleme.md",
        "# Zıpkın Derlemesi\n\nzıpkın halat menzili hesabı özet kontrol listesi.",
        frontmatter={
            "title": "Zıpkın Derlemesi",
            "type": "compilation",
            "project": "Alpha",
            "sources": ["[[Projeler/Alpha/KararEski]]"],
        },
        allow_similar=True,
    )

    # Beta project note must NEVER appear in Alpha pack
    note_create(
        vault,
        "Projeler/Beta/GizliZipkin.md",
        "# Beta Zıpkın\n\nzıpkın gizli başka proje notu.",
        frontmatter={"title": "Beta Zıpkın", "project": "Beta", "type": "decision"},
    )

    p1 = build_context_pack(vault, "zıpkın halat menzili ui", project="Alpha", budget=500)
    p2 = build_context_pack(vault, "zıpkın halat menzili ui", project="Alpha", budget=500)
    assert p1["used"] <= 500
    assert p1["markdown"] == p2["markdown"]  # deterministic bytes

    sec_names = [s["name"] for s in p1["sections"]]
    assert sec_names == ["rules", "standards", "linked", "knowledge", "open_questions"]

    all_paths = [it["rel_path"] for s in p1["sections"] for it in s["items"]]
    all_hashes = [it["sha256"] for s in p1["sections"] for it in s["items"]]
    assert len(all_paths) == len(set(all_paths))
    assert len(all_hashes) == len(set(all_hashes))
    assert "Projeler/Beta/GizliZipkin.md" not in all_paths
    assert p1["omitted"]  # tight 500-token budget leaves overflow in omitted

    # Higher budget includes KararYeni and suppresses KararEski when ZipkinDerleme is included
    p_big = build_context_pack(vault, "zıpkın halat menzili", project="Alpha", budget=2500)
    kn_paths = [it["rel_path"] for s in p_big["sections"] if s["name"] == "knowledge" for it in s["items"]]
    assert "Bilgi/Derlemeler/ZipkinDerleme.md" in kn_paths
    assert "Projeler/Alpha/KararYeni.md" in kn_paths
    assert "Projeler/Alpha/KararEski.md" not in kn_paths
    assert "*Kaynak: [[" in p_big["markdown"]

    # CLI context-pack + contract --json
    capsys.readouterr()
    assert main(["--vault", str(vault), "context-pack", "--task", "zıpkın halat", "--project", "Alpha", "--budget", "600", "--json"]) == 0
    cli_pack = json.loads(capsys.readouterr().out)
    assert cli_pack["used"] <= 600

    assert main(["contract", "--json"]) == 0
    contract = json.loads(capsys.readouterr().out)
    assert "context-pack" in {c["name"] for c in contract["commands"]}


def test_later_section_recovers_note_omitted_from_linked_section(tmp_path):
    vault = tmp_path / "kasa"
    init_vault(vault)
    links = "[[Karar]] [[UzunNot]]"
    for name, body, kind in (
        ("Karnem", links + "Karnem " * 30, "model_card"),
        ("Kaynak", f"Zıpkın menzili {links}", "decision"),
        ("Karar", "Zıpkın menzili sabittir.", "decision"),
        ("UzunNot", "Tamam.", "learning"),
    ):
        note_create(
            vault, f"Projeler/Alpha/{name}.md", body,
            frontmatter={"title": name, "project": "Alpha", "type": kind},
        )

    pack = build_context_pack(vault, "zıpkın menzili", project="Alpha", budget=200)
    sections = {s["name"]: [i["rel_path"] for i in s["items"]] for s in pack["sections"]}
    assert sections["linked"] == ["Projeler/Alpha/Karnem.md"]
    assert sections["knowledge"] == ["Projeler/Alpha/Karar.md"]
    assert [i["rel_path"] for i in pack["omitted"]] == ["Projeler/Alpha/UzunNot.md", "Projeler/Alpha/Kaynak.md"]
    overflow = pack["markdown"].split("## Bütçe Dışında Kalanlar")[1]
    assert "[[Projeler/Alpha/Karar]]" not in overflow
    assert "[[Projeler/Alpha/UzunNot]]" in overflow and "[[Projeler/Alpha/Kaynak]]" in overflow


def test_g20_mcp_brain_context_pack_and_g18_eval(tmp_path, capsys):
    vault = tmp_path / "kasa"
    init_vault(vault)
    note_create(vault, "Projeler/Alpha/P.md", "# Alpha Paket\n\npaket test içeriği.", frontmatter={"project": "Alpha"})
    note_create(vault, "Projeler/Beta/B.md", "# Beta Gizli\n\npaket sızmamalı.", frontmatter={"project": "Beta"})

    proc = subprocess.Popen(
        [sys.executable, "-m", "brain_eleven", "--vault", str(vault), "mcp", "--project", "Alpha"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        assert proc.stdin and proc.stdout
        req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "brain_context_pack", "arguments": {"task": "paket test", "budget": 500}},
        }
        proc.stdin.write((json.dumps(req) + "\n").encode("utf-8"))
        proc.stdin.flush()
        resp = json.loads(proc.stdout.readline().decode("utf-8"))["result"]
        assert resp["isError"] is False
        paths = [it["rel_path"] for s in resp["structuredContent"]["sections"] for it in s["items"]]
        assert "Projeler/Alpha/P.md" in paths
        assert "Projeler/Beta/B.md" not in paths
        proc.stdin.close()
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    capsys.readouterr()
    assert main(["eval-retrieval", "--set", "fixture", "--json"]) == 0
    ev = json.loads(capsys.readouterr().out)
    assert check_retrieval_gate(ev) == []
    assert "pack" in ev["sets"]["fixture"]
    assert ev["sets"]["fixture"]["pack"]["scope_leaks"] == 0


def test_b3_context_pack_standard_section_carries_card_essence(tmp_path):
    vault = tmp_path / "vault"
    init_vault(vault)
    standard_init(vault, "Zıpkın UI", domain="roblox", project="Alpha", tags=["roblox"])
    card = vault / "Bilgi/Standartlar/zipkin-ui/Kart.md"
    text = card.read_text(encoding="utf-8")
    text = text.replace("- (İçerikten ayrılmış temel yapı ve stil teknikleri.)", "- TEKNIK-UZUN " + "x" * 50)
    text = text.replace("- (Kaçınılacak hata ve anti-pattern'ler.)", "- Zıpkın nişangahını ekran kenarına yapıştırma.")
    text = text.replace("- [ ] Çıktı standart kartı ölçütlerini karşılıyor.", "- [ ] Nişangah 48 piksel dokunma alanında.")
    card.write_text(text, encoding="utf-8")
    pack = build_context_pack(vault, "zıpkın nişangah arayüzü", project="Alpha", budget=2000)
    std = next(sec for sec in pack["sections"] if sec["name"] == "standards")
    item = next(i for i in std["items"] if i["rel_path"].endswith("zipkin-ui/Kart.md"))
    assert item["text"].startswith("### Kontrol Listesi")
    assert "Nişangah 48 piksel" in item["text"] and "kenarına yapıştırma" in item["text"]
    assert "TEKNIK-UZUN" not in item["text"]
    assert item["text"].rstrip().endswith("Tam kart: Bilgi/Standartlar/zipkin-ui/Kart.md")
