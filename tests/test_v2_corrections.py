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
