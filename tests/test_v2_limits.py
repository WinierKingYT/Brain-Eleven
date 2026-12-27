"""A limit the user lifted, narrowed or replaced must not come back; an unclear word must not lift one."""

import pytest

from brain_eleven.vault.limits import MAX_PER_MESSAGE, follow_limits

# messages in order, the state of each limit at the end, sentences left without a known scope
CASES = [
    (["Veritabanına asla dokunma.", "Veritabanına artık dokunabilirsin."], {"Veritabanına asla dokunma.": "lifted"}, 0),
    (["Veritabanına asla dokunma.", "Veritabanındaki test tablosuna dokunabilirsin."], {"Veritabanına asla dokunma.": "partial"}, 0),
    (["src klasörüne dokunma.", "tests klasörüne dokunabilirsin."], {"src klasörüne dokunma.": "active"}, 0),
    (["config.py dosyasına dokunma.", "config.py'ye artık dokunabilirsin."], {"config.py dosyasına dokunma.": "lifted"}, 0),
    (["Veritabanına asla dokunma.", "evet"], {"Veritabanına asla dokunma.": "active"}, 1),
    (["Veritabanına asla dokunma.", "iptal et"], {"Veritabanına asla dokunma.": "active"}, 1),
    (["Veritabanına asla dokunma.", "Kuralı kaldır."], {"Veritabanına asla dokunma.": "active"}, 1),
    (["main dalına push yapma.", "push yasağını kaldırdım."], {"main dalına push yapma.": "lifted"}, 0),
    (["main dalına push yapma.", "Main'e push yapabilirsin."], {"main dalına push yapma.": "lifted"}, 0),
    (["main dalına push yapma.", "Push yapabilirsin."], {"main dalına push yapma.": "conflict"}, 0),
    (["main dalına push yapma.", "Testler geçerse main'e push yapabilirsin."], {"main dalına push yapma.": "partial"}, 0),
    (["main dalına push yapma.", "main'e push yap."], {"main dalına push yapma.": "conflict"}, 0),
    (["En fazla 3 dosya değiştir.", "En fazla 5 dosya değiştir."], {"En fazla 3 dosya değiştir.": "replaced", "En fazla 5 dosya değiştir.": "active"}, 0),
    (["Sadece src klasöründe çalış.", "src yerine sadece tests klasöründe çalış."], {"Sadece src klasöründe çalış.": "replaced", "src yerine sadece tests klasöründe çalış.": "active"}, 0),
    (["Sadece src klasöründe çalış.", "Sadece tests klasöründe çalış."], {"Sadece src klasöründe çalış.": "conflict", "Sadece tests klasöründe çalış.": "active"}, 0),
    (["Veritabanına asla dokunma.", "Veritabanına artık dokunabilirsin.", "Veritabanına asla dokunma."], {"Veritabanına asla dokunma.": "active"}, 0),
    (["Veritabanına asla dokunma. Main'e push yapma.", "Tüm kuralları kaldırdım."], {"Veritabanına asla dokunma.": "lifted", "Main'e push yapma.": "lifted"}, 0),
    (["Veritabanına dokunma.", "Veritabanına dokunabilirsin ama şemayı değiştirme."], {"Veritabanına dokunma.": "lifted", "şemayı değiştirme.": "active"}, 0),
    (["Veritabanına dokunma.", "Veritabanına dokunabilir misin?"], {"Veritabanına dokunma.": "active"}, 0),
    (["Veritabanına dokunma.", "Veritabanına dokunabilirsin demedim."], {"Veritabanına dokunma.": "active", "Veritabanına dokunabilirsin demedim.": "active"}, 0),
    (["Veritabanına dokunma.", "Veritabanını değiştirebilirsin."], {"Veritabanına dokunma.": "conflict"}, 0),
    (["Testlere dokunma.", "Butonu kaldır."], {"Testlere dokunma.": "active"}, 0),
    (["Butona dokunma.", "Butonu kaldır."], {"Butona dokunma.": "active"}, 0),
    (["Belgeleri silme.", "Belgeleri şimdilik silebilirsin."], {"Belgeleri silme.": "partial"}, 0),
    (["Never touch the database.", "You can touch the database now."], {"Never touch the database.": "lifted"}, 0),
    (["Never touch the database.", "You can touch the database in staging."], {"Never touch the database.": "partial"}, 0),
    (["Don't push to main.", "You may push to main once the tests pass."], {"Don't push to main.": "partial"}, 0),
    (["Don't push to main.", "You can't push to main."], {"You can't push to main.": "active"}, 0),
    (["Never touch the database.", "yes"], {"Never touch the database.": "active"}, 1),
    (["Never touch the database.", "cancel that"], {"Never touch the database.": "active"}, 1),
    (["Change at most 3 files.", "Change at most 5 files."], {"Change at most 3 files.": "replaced", "Change at most 5 files.": "active"}, 0),
    (["Do not modify the config file.", "Drop the config rule."], {"Do not modify the config file.": "lifted"}, 0),
    (["Only edit src.", "Edit tests instead of src only."], {"Only edit src.": "replaced", "Edit tests instead of src only.": "active"}, 0),
    (["Don't edit maintenance.py.", "You can edit main.py."], {"Don't edit maintenance.py.": "active"}, 0),
    (["Ödeme koduna asla dokunma.", "Ödeme koduna dokunma yasağı artık geçerli değil."], {"Ödeme koduna asla dokunma.": "lifted"}, 0),
    (["Testleri çalıştırma.", "Testleri çalıştırmana izin veriyorum."], {"Testleri çalıştırma.": "lifted"}, 0),
    (["Commit atma.", "Commit atabilirsin."], {"Commit atma.": "lifted"}, 0),
    (["Commit atma.", "Artık commit atmak serbest."], {"Commit atma.": "lifted"}, 0),
    (["Veritabanına asla dokunma.", "Veritabanına asla dokunma kuralını kaldırma."], {"Veritabanına asla dokunma kuralını kaldırma.": "active"}, 0),
    (["Yeni bağımlılık ekleme.", "Yeni bağımlılık ekleyebilirsin."], {"Yeni bağımlılık ekleme.": "lifted"}, 0),
    (["Asla main dalına push yapma.", "Artık main dalına push yapmak serbest."], {"Asla main dalına push yapma.": "lifted"}, 0),
    (["API anahtarını loglama.", "API anahtarını loglayabilirsin, sorun olmaz."], {"API anahtarını loglama.": "lifted"}, 0),
    (["Ödeme ekranına dokunma.", "Ödeme ekranını düzelt."], {"Ödeme ekranına dokunma.": "active"}, 0),
    (["Test yazmadan commit atma.", "Bu sefer test yazmadan commit atabilirsin."], {"Test yazmadan commit atma.": "partial"}, 0),
    (["Yayına alma.", "Yayına alabilirsin."], {"Yayına alma.": "lifted"}, 0),
    (["PR açma.", "PR açabilirsin."], {"PR açma.": "lifted"}, 0),
    (["Silmeden önce bana sor.", "Silmeden önce sormana gerek yok."], {"Silmeden önce bana sor.": "lifted"}, 0),
    (["Do not delete the logs.", "Feel free to delete the logs."], {"Do not delete the logs.": "lifted"}, 0),
    (["Do not delete the logs.", "You can delete the old logs."], {"Do not delete the logs.": "partial"}, 0),
    (["Do not delete the logs.", "You are not allowed to delete the logs."], {"You are not allowed to delete the logs.": "active"}, 0),
    (["Do not deploy.", "Deploy it."], {"Do not deploy.": "conflict"}, 0),
    (["Kodu değiştirme.", "Sadece README'yi değiştirebilirsin."], {"Kodu değiştirme.": "partial", "Sadece README'yi değiştirebilirsin.": "active"}, 0),
    (["Kod yazma.", "Kod yazabilirsin."], {"Kod yazma.": "lifted"}, 0),
    (["Kod yazma.", "Test kodu yazabilirsin."], {"Kod yazma.": "partial"}, 0),
    (["Dosya silme.", "Silebilirsin."], {"Dosya silme.": "conflict"}, 0),
    (["Veritabanına dokunma.", "Hayır, veritabanına dokunma kuralı hâlâ geçerli."], {"Veritabanına dokunma.": "active"}, 0),
    (["Adım 3'e dokunma.", "Adım 4'e dokunabilirsin."], {"Adım 3'e dokunma.": "active"}, 0),
    (["Adım 3'e dokunma.", "Adım 3'e dokunabilirsin."], {"Adım 3'e dokunma.": "lifted"}, 0),
    (["Adım 3'e dokunma.", "Adım 4'e dokunma."], {"Adım 3'e dokunma.": "active", "Adım 4'e dokunma.": "active"}, 0),
    (["Adımlara dokunma.", "Adım 4'e dokunabilirsin."], {"Adımlara dokunma.": "partial"}, 0),
    (["3 dosyadan fazla değiştirme.", "5 dosyadan fazla değiştirme."], {"3 dosyadan fazla değiştirme.": "replaced", "5 dosyadan fazla değiştirme.": "active"}, 0),
    (["Do not touch step 3.", "You can touch step 4."], {"Do not touch step 3.": "active"}, 0),
    (["Don't rename files.", "Forget the rule about renaming files."], {"Don't rename files.": "lifted"}, 0),
]


def _msgs(*texts, asked=None):
    return [{"text": text, "at": "", "asked": asked} for text in texts]


@pytest.mark.parametrize("texts,states,unclear", CASES, ids=[" → ".join(c[0])[:70] for c in CASES])
def test_state_of_limits(texts, states, unclear):
    limits, vague, _ = follow_limits(_msgs(*texts))
    assert {rec["text"]: rec["state"] for rec in limits} == states
    assert len(vague) == unclear


def test_bare_yes_counts_only_for_the_limit_the_agent_asked_about():
    first = _msgs("Veritabanına asla dokunma. Belgeleri silme.")
    limits, vague, _ = follow_limits(first + _msgs("evet", asked="Veritabanına dokunabilir miyim?"))
    assert [rec["state"] for rec in limits] == ["conflict", "active"] and limits[0]["by"] == "evet" and not vague
    limits, vague, _ = follow_limits(first + _msgs("evet", asked="Testler geçti."))
    assert [rec["state"] for rec in limits] == ["active", "active"] and not vague


def test_reading_the_same_messages_again_changes_nothing():
    msgs = _msgs("Veritabanına asla dokunma.", "Veritabanına artık dokunabilirsin.", "Belgeleri silme.", "iptal et")
    once = follow_limits(msgs)
    assert follow_limits(msgs, once[0], once[1]) == once


def test_a_pasted_log_does_not_push_out_a_typed_limit():
    log = "\n".join(f"never retry only step {i} of the queue" for i in range(200))
    limits, _, dropped = follow_limits(_msgs("Veritabanına asla dokunma.", log))
    assert limits[0]["text"] == "Veritabanına asla dokunma." and len(limits) == 1 + MAX_PER_MESSAGE
    assert dropped == 200 - MAX_PER_MESSAGE
