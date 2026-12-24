import json
from pathlib import Path

import pytest

from brain_eleven.vault import corrections as c

DEV = Path(__file__).resolve().parent.parent / "evals" / "corrections" / "dev.json"


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))


def test_dev_set_thresholds():
    cases = json.loads(DEV.read_text(encoding="utf-8"))["cases"]
    pos = [x for x in cases if x["expected"] == "duzeltme"]
    neg = [x for x in cases if x["expected"] == "degil"]
    recall = sum(c.is_correction(x["text"]) for x in pos) / len(pos)
    false_alarm = sum(c.is_correction(x["text"]) for x in neg) / len(neg)
    assert recall >= 0.70, recall
    assert false_alarm <= 0.10, false_alarm


@pytest.mark.parametrize("text", ["yine", "demiştim", "asla", "bundan sonra", "istemiyorum", ""])
def test_single_word_not_enough(text):
    assert not c.is_correction(text)


def test_ignored_sources():
    ok = "bundan sonra raporları Türkçe yaz"
    assert c.is_correction(ok)
    assert not c.is_correction(ok, is_subagent=True)
    assert not c.is_correction("<task-notification>bundan sonra raporları Türkçe yaz</task-notification>")
    assert not c.is_correction("bundan sonra yaz <system-reminder>x</system-reminder>")
    assert not c.is_correction('<agent-message from="a">bundan sonra yaz')
    assert not c.is_correction("/clear bundan sonra raporları yaz")
    assert not c.is_correction(ok + " " + "x" * 500)
    assert not c.is_correction("\n".join([ok] * 8))


def test_case_and_suffix_variants():
    assert c.is_correction("BUNDAN SONRA RAPORLARI TÜRKÇE YAZ")
    assert c.is_correction("Ona dokunma DEMİŞTİM")
    assert c.is_correction("Sana dememiştim ki")
    assert c.is_correction("TEKRAR aynı hatayı yaptın")


def _vault(tmp_path):
    v = tmp_path / "vault"
    (v / "Companion").mkdir(parents=True)
    (v / "Projeler" / "A").mkdir(parents=True)
    (v / "Projeler" / "B").mkdir(parents=True)
    return v


def test_similar_rules(tmp_path):
    v = _vault(tmp_path)
    (v / "Companion" / "Kurallar.md").write_text("# Kurallar\n\n- Raporları Türkçe yaz\n", encoding="utf-8")
    (v / "Projeler" / "A" / "Kurallar.md").write_text("1. Ödeme ekranına asla dokunma\n", encoding="utf-8")
    (v / "Projeler" / "B" / "Kurallar.md").write_text("- Tabloları kısa tut lütfen\n", encoding="utf-8")
    hit = c.find_similar_rule(v, "bundan sonra raporları Türkçe yaz", "A")
    assert hit and hit["rel_path"] == "Companion/Kurallar.md" and hit["head"] == "Raporları Türkçe yaz"
    hit = c.find_similar_rule(v, "ödeme ekranına dokunma demiştim", "A")
    assert hit and hit["rel_path"] == "Projeler/A/Kurallar.md"
    assert c.find_similar_rule(v, "ödeme ekranına dokunma demiştim", "B") is None
    assert c.find_similar_rule(v, "tabloları kısa tut demiştim", "A") is None
    assert c.find_similar_rule(v, "ödeme ekranına dokunma", "../B") is None


def test_private_and_rejected_skipped(tmp_path):
    v = _vault(tmp_path)
    (v / "Companion" / "Kurallar.md").write_text("---\nvisibility: private\n---\n- Raporları Türkçe yaz\n", encoding="utf-8")
    (v / "Projeler" / "A" / "Kurallar.md").write_text("---\nvalidity: rejected\n---\n- Ödeme ekranına dokunma\n", encoding="utf-8")
    assert c.find_similar_rule(v, "raporları Türkçe yaz demiştim", "A") is None
    assert c.find_similar_rule(v, "ödeme ekranına dokunma demiştim", "A") is None


def test_classify_and_head_for_hash(tmp_path):
    v = _vault(tmp_path)
    rules = v / "Companion" / "Kurallar.md"
    rules.write_text("- Raporları Türkçe yaz\n", encoding="utf-8")
    r = c.classify(v, "raporları Türkçe yaz demiştim", "A")
    assert r["kind"] == "kural_vardi" and r["rule_hash"] == c.rule_hash("Raporları Türkçe yaz")
    assert c.rule_head_for_hash(v, "A", r["rule_hash"]) == "Raporları Türkçe yaz"
    assert c.classify(v, "zaten rengi maviydi dememiştim", "A")["kind"] == "yeni"
    assert c.classify(v, "durum ne", "A") is None
    rules.write_text("- Başka kural\n", encoding="utf-8")
    assert c.rule_head_for_hash(v, "A", r["rule_hash"]) is None


@pytest.mark.parametrize(
    "text",
    [
        "emoji kullanma",
        "sormadan paket kurma",
        "bunu hep powershell ile çalıştır",
        "artık testleri sen çalıştır",
        "sakın env dosyasına dokunma",
        "unutma: önce sürümü yükselt",
        "kaç kere söyledim önce loga bak",
        "bi daha dosya silme",
        "yanlış dosyayı değiştirmişsin",
        "yaptığın son değişikliği geri al",
        "niye bana sormadan sildin",
        "çok uzun yazıyorsun kısa kes",
        "oyle deil, once plan yap",
        "telefondan değil bilgisayardan açıyorum",
    ],
)
def test_general_patterns(text):
    assert c.is_correction(text)


@pytest.mark.parametrize(
    "text",
    [
        "test çalıştırma komutu ne",
        "derleme bitti mi",
        "arama ekle",
        "kaydetme butonu çalışmıyor",
        "geçen hafta bunu denemiştim çalışmadı",
        "az önce commit atmıştım kontrol et",
        "dosyayı dün silmiştim, geri getir",
        "ne dedin anlamadım",
        "hayır sorun değil devam et",
        "yanlış yapılandırma var mı kontrol et",
        "geçen sefer nerede kalmıştık",
        "kullanıcı asla admin paneline girmesin",
        "menü her zaman üstte dursun",
        "merak etme",
        "şimdilik push etme, bakayım",
        "butonda 'sil' yerine \"bir daha silme\" yazsın",
        "müşteriye yarın biter demiştim",
    ],
)
def test_general_non_corrections(text):
    assert not c.is_correction(text)


@pytest.mark.parametrize(
    "text",
    [
        "Another Claude session sent a message:\nbundan sonra raporları Türkçe yaz",
        "Stop hook feedback:\nbundan sonra raporları Türkçe yaz",
        "[SYSTEM NOTIFICATION - NOT USER INPUT]\nbundan sonra raporları Türkçe yaz",
        "[Scheduled task] bundan sonra raporları Türkçe yaz",
        "# AGENTS.md instructions for x\nbundan sonra raporları Türkçe yaz",
        "Caveat: bundan sonra raporları Türkçe yaz",
        "This session is being continued from a previous one. bundan sonra raporları Türkçe yaz",
        "not: <SYSTEM-REMINDER>bundan sonra raporları Türkçe yaz</SYSTEM-REMINDER>",
        "bundan sonra raporları Türkçe yaz <environment_context>",
    ],
)
def test_automatic_text_is_not_typed(text):
    assert not c.is_correction(text)


@pytest.mark.parametrize(
    "rule,text,same",
    [
        ("Raporları Türkçe yaz, tablo kullanma", "kaç kere dedim raporları türkçe yaz", True),
        ("Cevap kısa olur, önce sonuç yazılır", "cevabı kısa yaz demiştim", True),
        ("Commit mesajları Türkçe yazılır", "hayır ben sana commit mesajını türkçe yaz demiştim", True),
        ("Değiştirilen ayarları bildir", "bundan sonra değiştirdiğin ayarı bildir", True),
        ("Tablo kısa olsun", "yine tabloyu yapmışsın, tablo istemiyorum", False),
        ("Büyük dosyaları kullanma, özet çıkar", "bir daha dosyaları kullanma", False),
        ("Rapor dili Türkçe olur", "raporu bana ingilizce yazma demiştim", False),
    ],
)
def test_rule_matching(tmp_path, rule, text, same):
    v = _vault(tmp_path)
    (v / "Companion" / "Kurallar.md").write_text(f"- {rule}\n", encoding="utf-8")
    assert bool(c.find_similar_rule(v, text, "A")) is same


def test_commented_and_secret_lines_are_not_rules(tmp_path):
    v = _vault(tmp_path)
    rules = v / "Companion" / "Kurallar.md"
    rules.write_text("# K\n<!-- örnek\n- Raporları Türkçe yaz\n-->\n- Ödeme ekranına dokunma\n", encoding="utf-8")
    assert c.find_similar_rule(v, "raporları Türkçe yaz demiştim", "A") is None
    assert c.find_similar_rule(v, "ödeme ekranına dokunma demiştim", "A")
    line = "Raporları Türkçe yaz api_key=" + "sk-" + "ant-api03-" + "AbCdEf1234567890" * 2
    rules.write_text(f"- {line}\n", encoding="utf-8")
    assert c.find_similar_rule(v, "raporları Türkçe yaz demiştim", "A") is None
    assert c.rule_head_for_hash(v, "A", c.rule_hash(line)) is None


def test_detection_stays_fast():
    import time

    texts = [("a" * 7 + " ") * 48, "yok " * 99, "hayir degil " * 33, "ma me " * 60, "x" * 400, "iki kere " * 44]
    start = time.perf_counter()
    for t in texts:
        c.is_correction(t)
    assert time.perf_counter() - start < 0.5


@pytest.mark.parametrize(
    "text",
    [
        "Böyle birleştir, sonra PC'me kur",
        "yeni sürümü pcme kur",
        "sonucu ekranıma getir",
        "kodu repoma yükle",
        "sunucuma bağlan",
        "karakterime zıplama ver",
        "yeni çalışma başlat",
    ],
)
def test_noun_in_ma_is_not_a_prohibition(text):
    assert not c.is_correction(text)


@pytest.mark.parametrize("text", ["sormadan paket kurma, önce sor", "dosyayı silme arşive taşı", "gizli dosyaları okuma"])
def test_prohibition_before_a_command_still_counts(text):
    assert c.is_correction(text)


def test_deme_is_a_prohibition():
    assert c.is_correction("testleri çalıştırmadan bitti deme")
    assert not c.is_correction("bu ne demek")


def test_long_suffix_does_not_backtrack():
    import time

    start = time.perf_counter()
    assert not c._same_word("mesaj" + "ini" * 25 + "x", "mesajlari")
    assert time.perf_counter() - start < 0.5
