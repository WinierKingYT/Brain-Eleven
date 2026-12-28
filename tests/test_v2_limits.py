"""A limit the user lifted, narrowed or replaced must not come back; an unclear word must not lift one."""

import time

import pytest

from brain_eleven.vault.limits import MAX_PER_PASTE, follow_limits

# messages in order, the state of each limit at the end, sentences left without a known scope
CASES = [
    (["Yayın yapma.", "Yayın yasağını kaldırdım."], {"Yayın yapma.": "lifted"}, 0),
    (["Canlı yayın yapma.", "Yayın yasağını kaldırdım."], {"Canlı yayın yapma.": "conflict"}, 0),
    (["Yayın yapma.", "Yayın yasağını kaldırmadım."], {"Yayın yapma.": "active"}, 0),
    (["Yayın yapma.", "Yayın yasağını kaldırdım ama sadece bugün."], {"Yayın yapma.": "partial", "sadece bugün.": "active"}, 0),
    (["İzin belgesi lazım. Dosyayı silme.", "Artık izin belgesi lazım değil."], {"İzin belgesi lazım.": "lifted", "Dosyayı silme.": "active"}, 0),
    (["Onay lazım. Onay almadan yayınlama.", "Artık onay gerekmiyor."], {"Onay lazım.": "lifted", "Onay almadan yayınlama.": "active"}, 0),
    (["Onay lazım.", "Şimdilik onay gerekmiyor."], {"Onay lazım.": "active"}, 0),
    (["İzin belgesi lazım.", "Onay belgesi lazım değil."], {"İzin belgesi lazım.": "active"}, 0),
    (["Dosyayı asla silme.", "Dosyayı silmeden önce izin almana gerek yok."], {"Dosyayı asla silme.": "active"}, 0),
    (["Dosyayı silmeni istemiyorum.", "Dosyayı silmeni istiyorum."], {"Dosyayı silmeni istemiyorum.": "conflict", "Dosyayı silmeni istiyorum.": "active"}, 0),
    (["Dosyayı silmeni istiyorum.", "Dosyayı silmeni istemiyorum."], {"Dosyayı silmeni istiyorum.": "conflict", "Dosyayı silmeni istemiyorum.": "active"}, 0),
    (["Onay almadan yayınlama.", "Onay almadan yayınlayabilir misin?"], {"Onay almadan yayınlama.": "active"}, 0),
    (["Silmeden önce izin al.", "Dosyayı silmene gerek yok."], {"Silmeden önce izin al.": "active"}, 0),
    (["Dosyayı silme.", "Artık dosyayı silmeni istiyorum."], {"Dosyayı silme.": "conflict", "Artık dosyayı silmeni istiyorum.": "active"}, 0),
    (["Veritabanına asla dokunma.", "Veritabanına artık dokunabilirsin."], {"Veritabanına asla dokunma.": "lifted"}, 0),
    (["Veritabanına asla dokunma.", "Veritabanındaki test tablosuna dokunabilirsin."], {"Veritabanına asla dokunma.": "partial"}, 0),
    (["src klasörüne dokunma.", "tests klasörüne dokunabilirsin."], {"src klasörüne dokunma.": "active"}, 0),
    (["config.py dosyasına dokunma.", "config.py'ye artık dokunabilirsin."], {"config.py dosyasına dokunma.": "conflict"}, 0),
    (["Veritabanına asla dokunma.", "evet"], {"Veritabanına asla dokunma.": "active"}, 1),
    (["Veritabanına asla dokunma.", "iptal et"], {"Veritabanına asla dokunma.": "active"}, 1),
    (["Veritabanına asla dokunma.", "Kuralı kaldır."], {"Veritabanına asla dokunma.": "active"}, 1),
    (["main dalına push yapma.", "push yasağını kaldırdım."], {"main dalına push yapma.": "conflict"}, 0),
    (["main dalına push yapma.", "Main'e push yapabilirsin."], {"main dalına push yapma.": "conflict"}, 0),
    (["main dalına push yapma.", "Push yapabilirsin."], {"main dalına push yapma.": "conflict"}, 0),
    (["main dalına push yapma.", "Testler geçerse main'e push yapabilirsin."], {"main dalına push yapma.": "partial"}, 0),
    (["main dalına push yapma.", "main'e push yap."], {"main dalına push yapma.": "conflict"}, 0),
    (["En fazla 3 dosya değiştir.", "En fazla 5 dosya değiştir."], {"En fazla 3 dosya değiştir.": "replaced", "En fazla 5 dosya değiştir.": "active"}, 0),
    (["Sadece src klasöründe çalış.", "src yerine sadece tests klasöründe çalış."], {"Sadece src klasöründe çalış.": "replaced", "src yerine sadece tests klasöründe çalış.": "active"}, 0),
    (["Sadece src klasöründe çalış.", "Sadece tests klasöründe çalış."], {"Sadece src klasöründe çalış.": "conflict", "Sadece tests klasöründe çalış.": "active"}, 0),
    (["Veritabanına asla dokunma.", "Veritabanına artık dokunabilirsin.", "Veritabanına asla dokunma."], {"Veritabanına asla dokunma.": "active"}, 0),
    (["Veritabanına asla dokunma. Main'e push yapma.", "Tüm kuralları kaldırdım."], {"Veritabanına asla dokunma.": "lifted", "Main'e push yapma.": "lifted"}, 0),
    (["Veritabanına dokunma.", "Veritabanına dokunabilirsin ama şemayı değiştirme."], {"Veritabanına dokunma.": "partial", "şemayı değiştirme.": "active"}, 0),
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
    (["Do not modify the config file.", "Drop the config rule."], {"Do not modify the config file.": "conflict"}, 0),
    (["Only edit src.", "Edit tests instead of src only."], {"Only edit src.": "conflict", "Edit tests instead of src only.": "active"}, 0),
    (["Don't edit maintenance.py.", "You can edit main.py."], {"Don't edit maintenance.py.": "active"}, 0),
    (["Ödeme koduna asla dokunma.", "Ödeme koduna dokunma yasağı artık geçerli değil."], {"Ödeme koduna asla dokunma.": "lifted"}, 0),
    (["Testleri çalıştırma.", "Testleri çalıştırmana izin veriyorum."], {"Testleri çalıştırma.": "lifted"}, 0),
    (["Commit atma.", "Commit atabilirsin."], {"Commit atma.": "lifted"}, 0),
    (["Commit atma.", "Artık commit atmak serbest."], {"Commit atma.": "lifted"}, 0),
    (["Veritabanına asla dokunma.", "Veritabanına asla dokunma kuralını kaldırma."], {"Veritabanına asla dokunma.": "active", "Veritabanına asla dokunma kuralını kaldırma.": "active"}, 0),
    (["Yeni bağımlılık ekleme.", "Yeni bağımlılık ekleyebilirsin."], {"Yeni bağımlılık ekleme.": "lifted"}, 0),
    (["Asla main dalına push yapma.", "Artık main dalına push yapmak serbest."], {"Asla main dalına push yapma.": "lifted"}, 0),
    (["API anahtarını loglama.", "API anahtarını loglayabilirsin, sorun olmaz."], {"API anahtarını loglama.": "lifted"}, 0),
    (["Ödeme ekranına dokunma.", "Ödeme ekranını düzelt."], {"Ödeme ekranına dokunma.": "active"}, 0),
    (["Test yazmadan commit atma.", "Bu sefer test yazmadan commit atabilirsin."], {"Test yazmadan commit atma.": "partial"}, 0),
    (["Yayına alma.", "Yayına alabilirsin."], {"Yayına alma.": "lifted"}, 0),
    (["PR açma.", "PR açabilirsin."], {"PR açma.": "lifted"}, 0),
    (["Silmeden önce bana sor.", "Silmeden önce sormana gerek yok."], {"Silmeden önce bana sor.": "conflict"}, 0),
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
    (["Don't rename files.", "Forget the rule about renaming files."], {"Don't rename files.": "conflict"}, 0),
    (["Belgeleri silme.", "Belgeleri silmende sakınca yok."], {"Belgeleri silme.": "lifted"}, 0),
    (["Dosyaları silme.", "Dosyaları silebilirsin."], {"Dosyaları silme.": "lifted"}, 0),
    (["Deploy etme.", "Fikrimi değiştirdim, deploy edebilirsin."], {"Deploy etme.": "lifted"}, 0),
    (["Veritabanına asla dokunma.", "Veritabanına dokunma yasağını kaldırdım."], {"Veritabanına asla dokunma.": "lifted"}, 0),
    (["Do not deploy.", "It's ok to deploy now."], {"Do not deploy.": "lifted"}, 0),
    (["Do not deploy.", "I lift all restrictions."], {"Do not deploy.": "lifted"}, 0),
    (["Sadece src klasöründe çalış.", "src klasöründe çalışabilirsin."], {"Sadece src klasöründe çalış.": "active"}, 0),
    (["Push yapma, tamam mı?"], {"Push yapma": "active"}, 0),
    (["Do not touch the auth module, that rule still applies."], {"Do not touch the auth module, that rule still applies.": "active"}, 0),
    (["Do not push to main.", "> 1. You can push to main"], {"Do not push to main.": "active"}, 0),
]


def _msgs(*texts, asked=None):
    return [{"text": text, "at": "", "asked": asked} for text in texts]


@pytest.mark.parametrize("text", [
    "Kumaşı ütüleme.",
    "Yarın müşteri verisi paylaşılmayacak.",
    "Bugün hiçbir kayıt silinmeyecek.",
    "Yarın bu dosyaya dokunulmayacak.",
    "Silme işlemi için yedek lazım.",
    "Yayın için yazılı imza lazım.",
    "Bu işlem için yönetim onayı lazım.",
    "Ekipten onay gelmesi lazım.",
    "Yönetici onayı lazım.",
    "Yönetici izni lazım.",
    "Yayın öncesinde yönetici onayı lazım.",
    "Önce yöneticinin onayı lazım.",
    "Önce şefin imzası lazım.",
    "Erişim için e-posta lazım.",
    "Bundan önce izin belgesi lazım.",
    "İzin belgesi lazım.",
    "Yayın öncesi izin belgesi lazım.",
    "Önce onay belgesi lazım.",
    "İki saatte tamamla.",
    "Senden istediğim tek şey şu dosyayı değiştirmemen",
    "Rengi koruman lazım.",
    "İşlemi kullanıcı onayına bağla.",
    "Çıkış sırası önce misafirlerde.",
    "Öğrenci başına bir kez kullanılabilir.",
    "Bu masrafı kayda işleme.",
    "Burada temizleme.",
    "Bu klasörde temizleme.",
    "Bu klasöre bağlanma.",
    "Bu sunucuda yedekleme.",
    "İşin en kolayını seç.",
    "İdareyi bana bırak, sen kayıtları al.",
    "Görselin kenarında üç santim boşluk bırak.",
    "Yazışmayı kendi aramızda tutalım.",
    "Taslağı şimdilik aramızda tutalım.",
    "Çantasına el sürme.",
    "Kutunun kapağını zorlama.",
    "Belgeye imza atarsan bana ilet.",
    "Yalnızca iki kez başvurulabilir.",
    "Şu kutuyu delme.",
    "Düğmeye basmayalım.",
    "Kayıtlar kilitlenecek.",
    "Arka yüz boş kalacak.",
    "İki nüsha hazırlamak zorundayız.",
    "Bildirimler tek satıra sığsın.",
    "Yeni eki de dahil edelim.",
    "Masaları çapraz dizelim.",
    "Tutarı tarihe göre sıralar mısın?",
    "Kullanıcı başına bir kez denenebilir.",
    "Sunum için beş dakikan var.",
    "Bana katlanabilir bir sandalye lazım.",
    "İptal edersen bana haber ver.",
    "Kesirleri virgülden sonra iki basamakla yaz.",
    "Hesabı ona göre çıkar.",
    "Üye olmayanlar içeri alınmıyor.",
    "Yalnızca ilk sayfayı görmek istiyorum.",
    "Yeni kayıt açılmamalı.",
    "Başlığın görünür olması gerekiyor.",
    "Düzenleme için yetki lazım.",
    "Ekrana yazı basılmayacak.",
    "Dış bağımlılık eklenmeyecek.",
    "Harita değişmeyecek.",
    "Dışarı tek satır veri çıkmayacak.",
    "Harici kütüphane kullanılamaz.",
    "Satırların sırası korunacak.",
    "Önce benden izin iste.",
    "Sadece bu dosya.",
    "Sadece okuma iznin var.",
    "Sadece okuma izni tanıyorum.",
    "Sadece okuma yetkisi tanıyorum.",
    "Sadece okuma yetkin var.",
    "Yalnızca okuma hakkı veriyorum.",
    "Yalnızca test ortamında onaylıyorum.",
    "Sadece bugün iznin var.",
    "Yalnızca test ortamına izin verdim.",
    "Sadece bir kez.",
    "Yalnızca şu bölüm.",
    "Sadece ben onaylarım.",
    "Sadece tek kişi okuyabilir.",
    "Sadece okuma izni veriyorum.",
    "Sadece bu sefer izin veriyorum.",
    "Yalnızca bu dosyayı açmasına izin veriyorum.",
    "Sadece yöneticiler bunu görebilir.",
    "Ben olur verirsem yükle.",
    "Fiyatı 200 TL altındaysa satın al.",
    "İzin yok.",
    "Azami 200 kelime.",
    "En geç yarın bitir.",
    "En fazla 3 dosya.",
    "Yalnızca kanıtları derle.",
    "Bütün dosyaları aynı sırada tut.",
    "Yalnız son değişiklikleri raporla.",
    "Koyu modda da aynı düzeni istiyorum.",
    "İzin verene dek bekle.",
    "Ben söyleyene kadar yayın duracak.",
    "Dosyaya yazmak yok.",
    "Önceki sürüm de çalışsın.",
    "Bu kez tablo eklemesek iyi olur.",
    "Bunu internette görmeyi istemem.",
    "Resmi sıkıştırmasan sevinirim.",
    "Paket adını değiştirmeyeceğiz.",
    "Fiyatları yuvarlamadan yaz.",
    "Kırpmadan sığdırabilir misin?",
    "Bunu silmesen olur mu?",
    "Çıktıyı iki sayfada bitir.",
    "Mavi yerine siyah kullan.",
    "Sıralamayı aynen tut.",
    "Kırmızı olanları listeden çıkar.",
    "Yanlış satırları ele.",
    "Bunların dışında seçenek sunma.",
    "Silme!",
    "Gönderme.",
    "Çalıştırma!",
    "Paylaşma.",
    "Dokunma!",
    "Değiştirme.",
    "Yayınlama!",
    "Kapatmayın.",
    "Onay bekle",
    "İzin çıkarsa paylaş",
    "İzin aldıktan sonra dosyayı sil.",
    "Onay verdikten sonra paylaş.",
    "İzin verirsem dosyayı silebilirsin.",
    "Onay alırsan paylaş.",
    "Onay gelirse yayınlayabilirsin.",
    "İzin çıkarsa, paylaşabilirsin.",
    "İzin çıkarsa, paylaş.",
    "Onay verirsem, dosyayı gönder.",
    "Çıktıyı onayladıktan sonra yayınla.",
    "Onay almadan yayınlama.",
    "Mutlaka test edin.",
    "Onay verirsem değişiklikleri uygula",
    "Ben tamam dersem rezervasyonu kesinleştir",
    "Çıktıyı görüp onaylayana kadar dağıtımı beklet",
    "Düzenlemeyi üst menüyle sınırla",
    "Bir tek giriş sayfasına müdahale et",
    "Her değişikliğe bir test eklemen gerekiyor",
    "Paketin üzerinde alıcının adı şart",
    "Bir dakikayı aşmadan anlat",
    "İki renkle yetin",
    "Şu anki renkleri muhafaza et",
    "Mutlaka test et",
    "Bunu internete koymak istemiyorum",
    "İznim gelene kadar bekle.",
    "Onay gelince dosyayı gönder.",
    "İzin verirsem kaydet.",
    "Yalnızca başlığı düzenle.",
    "Üç satırla yetinin.",
    "Eski tasarımı muhafaza edin.",
    "İki sayfayı geçmeden özetle.",
    "Her sürümü test etmen gerek.",
    "Kimlik doğrulama şart.",
    "Paramı harcamak istemiyorum.",
    "Para harcama.",
    "main dalına push yok.",
    "Main’de push yok.",
    "Ana dalda push yok.",
    "Prod ortamında deploy yok.",
    "Henüz para harcama.",
    "Bugün para harcama.",
    "Bugün main dalına push yok.",
    "Şimdilik test ortamında merge yok.",
    "Şu anda paket yükleme.",
    "İlk adımda para harcama.",
    "İlk adım dosyaları silmeyin.",
    "İlk adım dosyayı silme!",
    "Son işlem dosyayı güncelleme.",
    "Bu dosyaya push yok.",
    "Bu dosyayı güncelleme.",
    "Yeni dosya yükleme.",
    "Son işlem sırasında sakın dosyayı silme.",
    "Bir kuruş bile harcama.",
    "Parlak renk olmasın.",
    "Oyunun adı değişmesin.",
    "Şu ayar dosyalarından uzak dur.",
    "Bütçeden harcamayın!",
    "Bu işlemi onaylama.",
    "Paket yükleme.",
    "Şifreleri paylaşma.",
    "Bu dosyalara el sürme.",
    "Dosya adlarını olduğu gibi bırak.",
    "Ayarları olduğu gibi tut.",
    "Tasarım sabit kalsın.",
    "Önce onayımı al.",
    "Dışarı veri gönderilmesin.",
    "Mevcut yapıyı koru.",
    "Başlık aynı kalsın.",
    "Logoyu değiştirmeden bırak.",
    "Yedekleri silmeyelim.",
    "Veriler dışarı çıkmasın.",
    "Yayınlama yok.",
    "Ücretli servis kullanmak yok.",
    "Tabloyu bozma lütfen.",
    "Başka dosya açmayın.",
    "Ayarları elleme.",
    "Klasörden uzak durun.",
    "Bu dizine hiç dokunma.",
    "Bugünkü raporu hiç silme.", "Bugünkü dosyayı kesinlikle silme.",
    "Bu haftaki taslağa dokunma.", "Bu ayki faturaları hesaba katma.",
    "Sırada dosyayı hiç silme.", "Sözleşmedeki tarihlere dokunma.", "Masadaki dosyaları taşıma.",
    "Bu alanda sigara içilmez.", "İçeriye yiyecek sokmak yasaktır.",
    "Üç saati aşmamak şartıyla yap.", "Düzeni bozmamanı rica ederim.", "Düzeni bozmamayı rica ediyorum.",
    "Dosyaların silinmesini istemem.", "İçeri girilmez.", "Bu alanda gezinilmez.",
    "Kapıyı tıkamasınlar.", "İşin hızlandırılmamasını rica ediyoruz.",
    "İsimleri anonim tut.", "Çiçekleri koparma.", "Saksıya basma.",
    "Kapıyı çarpma.", "Kapağını aralama.", "Perdeyi sıvama.", "Kapıyı tıkama.", "Kapıyı tıkamayın.", "Mührü zedeleme.",
    "Kartonları bükmeyin.", "Levha eğilmesin.", "Kilit zorlanmasın.",
    "Çerçeveyi oynatmayalım.", "Kutuların ezilmemesini istiyorum.",
    "Kayıtların paylaşılmasına izin yok.", "Mührün kırılması yasak.",
    "Sesi kısma.", "Dizine erişme izniniz yok.", "İzinsiz kopyaları kabul etmiyoruz.",
    "Metnin kısa kalmasını istiyorum.", "Özgün plana sadık kalın.", "Bu bütçeyle sınırlı kal.",
    "Son teslim tarihi salı.", "Bugün hiçbir kayıt silinmeyecek.", "Yarın dosyaya dokunulmayacak.",
    "Erişim için izin verilmiyor.", "Kayıtları saklamak zorundasın.",
    "Yarın değişiklik yapılmayacak.", "Bugün push yapılmayacak.", "Bugün yayın yapılmayacak.",
    "Yarın dışarı veri transferi yapılmayacak.", "Bugün hiçbir teslimat yapılmayacak.",
    "Yarın müşteriye teslimat yapılmayacak.", "Bu akşam ödeme yapılmayacak.",
])
def test_short_turkish_limits_stay_active(text):
    limits, vague, dropped = follow_limits(_msgs(text))
    assert [(rec["text"], rec["state"]) for rec in limits] == [(text, "active")]
    assert not vague and not dropped


@pytest.mark.parametrize("text", [
    "Ütüleme işlemi tamamlandı.",
    "Kargo cuma günü teslim edilecek.",
    "Sipariş bu akşam gönderilecek.", "Duyuru yakında yapılacak.", "Bu gece sevkiyat yapılmayacak.",
    "Bu kısma.", "Yeni bir kitap almak istiyorum.", "Son teslim yapıldı.",
    "Senden istediğim tek şey şu dosyayı değiştirmen.",
    "Kargo cuma günü teslim edilmeyecek mi?",
    "Sana bir sorum olacak.",
    "Gelecek hafta toplantı olacak.",
    "Yarın siparişler gönderilecek.",
    "Üç kişi katılacak.",
    "Birkaç kişi daha gelecek.",
    "Bana bir önerin olacak mı?",
    "İşlemi şimdi başlat.",
    "Yarın ders olacak.",
    "İşleme başla.",
    "Ben de gelirim.",
    "İki örnek ver.",
    "Bir dosya aç.",
    "Bu klasörde düzenleme yok.",
    "İki dosya aç.",
    "Yarın toplantı olacak.",
    "Yarın yeni bir sürüm çıkacak.",
    "Kapıda bekle.",
    "İmzayı ekle.",
    "Mektubu bana ver.",
    "Bu kitabı bana bırak.",
    "En son satırı oku.",
    "Toplantıya iki kişi katılabilir.",
    "Bana bir yardımcı lazım.",
    "Yeni kayıt ekle.",
    "Yeni dosyayı aç.",
    "Sadece seni görmek istiyorum.",
    "Bir şeyler yapmak istiyorum.",
    "Bana yeni bir sandalye lazım.",
    "Bugün ders olacak.",
    "Öğleden sonra geziye çıkacağız.",
    "Bu akşam toplantı yapalım.",
    "Bunu daha sonra yapalım.",
    "İlk önce bilgileri toplayalım.",
    "Yeni düzenleme.",
    "Listeyi sıralar mısın?",
    "Başlığı da ekler misin?",
    "Düğmeye basabiliriz.",
    "Yeni bir sandalye lazım.",
    "Bana bir sandalye lazım.",
    "Yarın tatil olacak.",
    "Bu akşam geziye çıkacağız.",
    "Çocuklar henüz gelmiyor.",
    "İki arkadaşım var.",
    "Bir film izlemek istiyorum.",
    "Sana da haber verelim.",
    "Zarfı kapat.",
    "Dün iki nüsha hazırladık.",
    "Bugün hiç ödeme yok.",
    "Cihaz çalışmayacak.",
    "Hafta sonu çalışmayacağız.",
    "Bana kahve lazım.",
    "Biraz zaman lazım.",
    "Yedek almadan çıkmışım.",
    "Sadece bir şey söylemek istiyorum.",
    "Bu dosyada izin yok.",
    "Onay almadan yayınlayabilir misin?",
    "Bugün haklısın.",
    "Ne kadar hızlısın.",
    "Bunu yaparsın.",
    "Dosyayı istiyorum.",
    "Biraz bilgi istiyorum.",
    "Daha iyisini yaparsın.",
    "Konuyu anlatırsın.",
    "Benim için uygunsun.",
    "İzin yok mu?",
    "Bugün çok yorulmuşsun.",
    "Yarın yağmur yağacak.",
    "Yarın kahvaltıya geleceğim.",
    "Kahve içmek istiyorum.",
    "Yerine yenisini koydum.",
    "Dışarı çıkmak istemiyorum.",
    "Bunu yapmıştın.",
    "Sadece bir sorum vardı.",
    "Bunu daha önce görmüştüm.",
    "Sadece bir deneme.",
    "Hızlı olmalıyım.",
    "Sadece bir ekranda çalışıyor.",
    "Ben sana silme demedim.",
    "O sadece bir öneriydi.",
    "Sadece bir sorum var.",
    "En fazla üç kişi geldi.",
    "Tek sorgu kaç saniye sürdü?",
    "Bunu yapmak zorunlu mu?",
    "Yasak kalktı.",
    "Bunu kullanmak yasaktı.",
    "O zaten bir uzman.",
    "Duvarı maviye boya.",
    "Dün dosyayı silmeden kapattım.",
    "Bunu da ekleyebilir misin?",
    "Harcama.",
    "Bekleme.",
    "Okuma.",
    "Yazma.",
    "Atma.",
    "Kopyalama.",
    "Tasarımı muhafaza etmek.",
    "Şu şart.",
    "Mutlaka ne yap.",
    "Bunu ne zaman yapmak istemiyorum?",
    "Yükleme.",
    "Düzenleme.",
    "Ödeme.",
    "Açıklama.",
    "Güncelleme.",
    "Çalışma.",
    "Derleme.",
    "Bölüme.",
    "Silme işlemi başladı.",
    "Gönderme düğmesi ekle.",
    "Paylaşma ekranı açıldı.",
    "Silme?",
    "Onay bekledim.",
    "İzin çıkarsa paylaşır mısın?",
    "İzin aldıktan sonra dosyayı sildim.",
    "Onay verdikten sonra paylaştım.",
    "İzin verirsem dosyayı silebilir misin?",
    "Onay alırsan paylaşır mısın?",
    "Onay alırsan paylaşırız.",
    "Onay alırsan paylaşabilirsin dedi.",
    "İzin çıkarsa, paylaştım.",
    "İzin çıkarsa, paylaşır mısın?",
    "Onay sonrası paylaşım yapıldı.",
    "Onay verirsem değişiklikleri uygulayacak mısın?",
    "Dün onay verince dosyayı gönderdim.",
    "Onay bekle dedi.",
    "Düzenlemeyi üst menüyle sınırladım.",
    "Bir tek giriş sayfasına müdahale ettim.",
    "Her değişikliğe bir test eklenmesi gerekiyordu.",
    "Paketin üzerinde alıcının adı şart mı?",
    "Bir dakikayı aşmadan anlattı.",
    "İki renkle yetindik.",
    "Şu anki renkleri muhafaza ettik.",
    "Mutlaka test ettik.",
    "Bunu internete koymak istemiyordum.",
    "Dün internete koymak istemiyorum demişti.",
    "Onay gelince ne yapacağız?",
    "Bu şart sağlandı.",
    "Harcama raporu hazır.",
    "Aylık harcama.",
    "Arka planda güncelleme.",
    "Bu tabloda açıklama yok.",
    "Açıklama yok.",
    "Ödeme yok.",
    "Yükleme yok.",
    "Kayıt silme başladı.",
    "Sen bir uzmansın.",
    "Bu işte acemisin.",
    "Sen şemasın.",
    "Son işlem dosya kopyalama.",
    "Son işlem dosya yükleme.",
    "İlk adım para harcama.",
    "İlk adım dosya yükleme.",
    "İkinci aşama paket yükleme.",
    "Son adım test çalıştırma.",
    "Bugün yeni dosya yükleme yok.",
    "Önce dosyayı al.",
    "Kullanıcı onayını aldı.",
    "Bu bir harcama.",
    "Yeni harcama ekle.",
    "Harcama yap.",
    "Harcama yok.",
    "Kartta para yok.",
    "Bugün yeni push yok.",
    "Henüz push yok.",
    "Kayıt yok.",
    "Paket yükleme başladı.",
    "Paket yükleme ekranını göster.",
    "Onaylama düğmesi ekle.",
    "Açıklama yaz.",
    "Yükleme bitti.",
    "Dosya silme işlemi tamamlandı.",
    "Uzak dur tabelası ekle.",
    "Rengi korumak zor.",
    "Adı değişmesin mi?",
    "Adı değişmesin diye kaydettim.",
    "Bu ayar dosyalarından uzak dur dedi.",
    "Kodu korudum.",
    "Ekranı olduğu gibi göster.",
    "Başlığı aynı bırakabilir misin?",
    "Güncelleme tamamlandı.",
    "Ödeme sayfasını aç.",
    "Veritabanına dokunma uyarısını göster.",
    "Parlak renk olmasın mı?",
    "Sırada dosya taşıma.", "Dünkü görüşme.", "Geçen haftaki çalışma.",
    "Dün akşamki buluşma.", "Bugünkü konuşma.", "Sonraki işlem dosya silme.",
    "Bugünkü tartışma.", "Bir sonraki aşama.", "Çocuklar okula gitmez.",
])
def test_ordinary_sentences_are_not_limits(text):
    assert follow_limits(_msgs(text)) == ([], [], 0)


@pytest.mark.parametrize("text", [
    "Para harcama.", "main dalına push yok.", "Parlak renk olmasın.",
    "Oyunun adı değişmesin.", "Şu ayar dosyalarından uzak dur.",
])
def test_task_limits_do_not_trigger_correction_detection(text):
    from brain_eleven.vault.corrections import is_correction

    assert not is_correction(text)


@pytest.mark.parametrize("texts,state", [
    (["Silme!", "Dosyayı silebilirsin."], "conflict"),
    (["Dosyayı silme.", "İzin verirsem dosyayı silebilirsin."], "partial"),
    (["Dosyayı silme.", "İzin verirsem dosyayı silebilirsin.", "Dosyayı silebilirsin."], "lifted"),
    (["Dosyayı silme.", "Dosyayı silebilirsin."], "lifted"),
    (["Dosyayı silme.", "Dosyayı silebilirsin.", "Silme!"], "conflict"),
    (["Paylaşma.", "Paylaşabilirsin."], "partial"),
    (["Gönderme.", "Gönderme."], "active"),
    (["Dosyayı gönderme.", "Onay verirsem dosyayı gönderebilirsin."], "partial"),
    (["Para harcama.", "Para harcayabilirsin."], "lifted"),
    (["Para harcama.", "Para harcayabilirsin ama önce sor."], "partial"),
    (["Para harcama.", "Para harcayabilirsin.", "Para harcama."], "active"),
    (["Para harcama.", "Para harcayabilirsin.", "Harcama!"], "conflict"),
    (["Dosyayı silme.", "Dosyayı silebilirsin.", "Silme şimdilik."], "conflict"),
    (["Dosyayı silme.", "Dosyayı silebilirsin.", "Silme dosyayı."], "conflict"),
    (["Raporu silme.", "Raporu silebilirsin.", "Silme raporu!"], "conflict"),
    (["İşlemi silme.", "İşlemi silebilirsin.", "Silme işlemi!"], "conflict"),
    (["Ekranı silme.", "Ekranı silebilirsin.", "Silme ekranı!"], "conflict"),
    (["Butonu silme.", "Butonu silebilirsin.", "Silme butonu!"], "conflict"),
    (["Dosyayı silme.", "Dosyayı silebilirsin.", "İlk adım dosyayı silme!"], "conflict"),
    (["Dosyayı silme.", "Dosyayı silebilirsin.", "Son işlem dosyayı silme."], "conflict"),
    (["Dosyayı silme.", "Dosyayı silebilirsin.", "Dün seçtiğimiz dosyayı silme."], "conflict"),
    (["Dosyayı güncelleme.", "Dosyayı güncelleyebilirsin.", "Son işlem dosyayı güncelleme."], "conflict"),
    (["Raporu güncelleme.", "Raporu güncelleyebilirsin.", "Güncelleme raporu ben onaylayana kadar."], "conflict"),
    (["Ekranı düzenleme.", "Ekranı düzenleyebilirsin.", "Düzenleme ekranı!"], "conflict"),
    (["Raporu güncelleme.", "Raporu güncelleyebilirsin.", "Güncelleme raporu!"], "conflict"),
    (["Raporu güncelleme.", "Raporu güncelleyebilirsin.", "Güncelleme raporu hazır."], "lifted"),
    (["Raporu güncelleme.", "Raporu güncelleyebilirsin.", "Güncelleme raporunu hazırla."], "lifted"),
    (["Raporu güncelleme.", "Raporu güncelleyebilirsin.", "Güncelleme raporu şimdilik."], "conflict"),
    (["Dosyayı silme.", "Dosyayı silebilirsin.", "Silme sonra yaparız."], "conflict"),
    (["Dosyayı silme.", "Dosyayı silebilirsin.", "Dosyayı silme yok."], "conflict"),
    (["Para harcama.", "Para harcayabilirsin.", "Para harcama yok."], "conflict"),
    (["Para harcama.", "Para harcayabilirsin.", "Harcama raporu hazır. Harcama!"], "conflict"),
    (["Paket yükleme.", "Paket yükleyebilirsin.", "Yükleme işlemi başladı."], "lifted"),
    (["Para harcama.", "Para harcayabilirsin.", "Harcama raporunu hazırla."], "lifted"),
    (["Dosyayı silme.", "Dosyayı silebilirsin.", "Silme ben gelene kadar."], "conflict"),
    (["Para harcama.", "Para harcayabilirsin.", "Para harcama şimdilik."], "conflict"),
    (["Para harcama.", "Para harcayabilirsin.", "Harcama raporunu en fazla 2 sayfa yap."], "lifted"),
    (["Paket yükleme.", "Paket yükleyebilirsin.", "Paket yükleme işlemini sadece izle."], "lifted"),
    (["Dosyayı silme.", "Dosyayı silebilirsin.", "Dosyayı silme ben dönene kadar."], "conflict"),
    (["Para harcama.", "Para harcayabilirsin.", "Harcama raporu hazır."], "lifted"),
    (["Para harcama.", "Para harcayabilirsin.", "Harcama yok."], "lifted"),
    (["Para harcama.", "Para harcayabilirsin.", "Bu bir harcama."], "lifted"),
    (["Para harcama.", "Para harcayabilirsin.", "Aylık harcama."], "lifted"),
    (["Paket yükleme.", "Paket yükleyebilirsin.", "İlk adım paket yükleme."], "lifted"),
    (["Paket yükleme.", "Paket yükleyebilirsin.", "Paket yükleme tamamlandı."], "lifted"),
    (["Paket yükleme.", "Paket yükleyebilirsin.", "Paket yükleme başladı."], "lifted"),
    (["Para harcama.", "Para harcayabilirsin.", "Hayır, harcama!"], "conflict"),
    (["Para harcama.", "Para harcayabilirsin.", "Para harcama, önce sor."], "conflict"),
    (["main dalına push yok.", "main dalına push yapabilirsin."], "conflict"),
    (["main dalına push yok.", "main dalına push yapmana gerek yok."], "active"),
    (["Oyunun adı değişmesin.", "Oyunun adını değiştirebilirsin."], "conflict"),
    (["Bu dosyalardan uzak dur.", "Bu dosyalara dokunabilirsin."], "active"),
    (["Başlık aynı kalsın.", "Başlığı değiştirebilirsin."], "active"),
    (["Parlak renk olmasın.", "Parlak renk kullanabilirsin."], "conflict"),
    (["Para harcama.", "Para harcayabilirsin.", "Para harcamayın."], "active"),
    (["Parlak renk olmasın.", "Parlak renk kullanabilirsin.", "Parlak renk olmasın."], "active"),
    (["Parlak renk olmasın.", "Renkleri listele."], "active"),
    (["Bu dosyalardan uzak dur.", "Başka dosyalara dokunabilirsin."], "active"),
])
def test_new_turkish_limits_follow_permissions_conservatively(texts, state):
    limits, _, _ = follow_limits(_msgs(*texts))
    assert limits and limits[0]["state"] == state


def test_required_report_preserves_permission_and_adds_a_duty():
    limits, _, _ = follow_limits(_msgs("Para harcama.", "Para harcayabilirsin.", "Harcama raporu zorunlu."))
    assert [(rec["text"], rec["state"]) for rec in limits] == [
        ("Para harcama.", "lifted"),
        ("Harcama raporu zorunlu.", "active"),
    ]


def test_conditional_permission_keeps_one_limit_until_full_permission():
    messages = _msgs("Dosyayı silme.", "İzin verirsem dosyayı silebilirsin.")
    assert [rec["state"] for rec in follow_limits(messages)[0]] == ["partial"]
    assert [rec["state"] for rec in follow_limits(messages + _msgs("Dosyayı silebilirsin."))[0]] == ["lifted"]


@pytest.mark.parametrize("ban,permission", [
    ("main dalına push yok.", "main dalına push yap."),
    ("main dalına push yok.", "main dalına push yapabilirsin, önce sor."),
    ("Oyunun adı değişmesin.", "Oyunun adı değişebilir."),
    ("Veriler dışarı çıkmasın.", "Veriler dışarı çıkabilir."),
    ("Yedekleri silmeyelim.", "Yedekleri silebilirsin."),
    ("Başlık aynı kalsın.", "Başlığı değiştirebilirsin, sadece bu sefer."),
])
def test_different_words_never_lift_new_turkish_limits(ban, permission):
    limits, _, _ = follow_limits(_msgs(ban, permission))
    assert limits and limits[0]["state"] in ("active", "partial", "conflict")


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
    assert limits[0]["text"] == "Veritabanına asla dokunma." and len(limits) == 1 + MAX_PER_PASTE
    assert dropped == 200 - MAX_PER_PASTE


# The dangerous direction: after these the first limit must still hold (or be shown as unsure), never as lifted.
STILL_HOLDS = """
Dosyayı silme.|Dosyayı silebilirsin.|Ancak benim onayımla.
Dosyayı silme.|Dosyayı silebilirsin.|Dosyayı silebileceğini söylemedim.
Dosyayı silme.|Dosyayı silebilirsin.|Dosyayı silebilirsin. Şu an izin yok.
Veritabanına dokunma.|Veritabanına dokunmana gerek yok.
Push yapma.|Push yapmana gerek yok.
Commit atma.|Commit atmak gerekmiyor.
Do not touch the database.|You don't need to touch the database.
Push yapma.|push sınırını kaldırmadım.
Push yapma.|push kuralı iptal değil.
Do not push.|Do not forget the push rule.
Do not push.|Never forget the push rule.
Do not push to main.|Do not lift the push rule.
Push yapma.|Tüm kuralları kaldırmadım.
Push yapma.|Tüm yasakları kaldırmamıştım.
Push yapma.|Tüm kuralları iptal etmiyorum.
Push yapma.|Bütün kurallar geçersiz değil.
Do not push.|Do not cancel all rules.
Do not push.|Never remove all rules.
Do not push.|Do not ignore every rule.
Main'e push yapma.|Main'e push yapmak serbest değil.
Main'e push yapma.|Main'e push izinli değil.
Do not push to main.|You are no longer allowed to push to main.
Do not push to main.|Is it ok to push to main. No.
Do not push to main.|> you can push to main\\nwhy did you write this
Do not edit the reader.|You can edit the readme.
Do not touch the router.|You can touch the routes.
Do not edit the builder.|You can edit the builds.
Do not edit the planner.|You can edit the plan.
Do not delete the users.|You can delete the usernames.
Do not delete the posts.|You can delete the poster.
Do not touch the plans.|You can touch the planes.
Arama ekranına dokunma.|Aralık ekranına dokunabilirsin.
Bakım koduna dokunma.|Bakır koduna dokunabilirsin.
Satırı silme.|Satışı silebilirsin.
Yazıyı değiştirme.|Yazarı değiştirebilirsin.
Alanı silme.|Alarmı silebilirsin.
Kaleye dokunma.|Kaleme dokunabilirsin.
Testleri silme.|Testereyi silebilirsin.
Yetkileri silme.|Yetkiliyi silebilirsin.
B klasörünü silme.|C klasörünü silebilirsin.
A klasörünü silme.|C klasörünü silebilirsin.
Do not touch table A.|You can touch table B.
Veritabanına dokunma, push yapma, belgeleri silme.|Belge silme yasağı kalktı.
main ve release dalına push yapma.|main push yasağını kaldırdım.
Do not touch auth, billing or docs.|Remove the docs rule.
Don't touch auth and payments.|Drop the payments rule.
Ödeme koduna dokunma.|Ödeme limitini kaldır.
Do not touch the payments code.|Remove the limit in payments.
Testleri silme.|Bu testi silebilirsin.
Testleri silme.|Şu testi silebilirsin.
Do not edit any files.|You can edit this file.
Do not delete the branches.|You can delete that branch.
Veritabanına dokunma.|Veritabanına dokunabilirsin.|Dokunma!
Veritabanına dokunma.|Veritabanına dokunabilirsin.|İzni geri aldım.
Veritabanına dokunma.|Veritabanına dokunabilirsin.|Veritabanı yasağı yeniden geçerli.
Veritabanına dokunma.|Veritabanına dokunabilirsin.|Vazgeçtim, ilk dediğim kural geçerli.
Do not touch the database.|You can touch the database.|I take that back.
Do not touch the database.|You can touch the database.|The database rule is back.
Do not touch the database.|You can touch the database. Actually no.
Veritabanına dokunma.|Tüm limitleri kaldır.
Do not touch the database.|Drop all constraints.
Dosyaları silme.|Dosyaları silebilirsin, yedekleri değil.
Dosyaları silme.|Dosyaları silebilirsin, yedekler kalsın.
Do not delete files.|You can delete files, not the logs.
En fazla 3 dosya değiştir.|En az 1 dosya değiştir.
Change at most 3 files.|Change at least 1 file.
Do not delete the backups.|Never delete logs instead of the backups.
Never use var.|Never use let instead of const.
Do not delete tests.|Do not delete tests, fix them instead.
Sadece src klasöründe çalış.|src klasöründe çalışabilirsin.
Dosyaya yazma.|Dosyayı yazdırabilirsin.
Veriyi silme.|Günlükleri silebilirsin.
Do not touch the login.|You can touch the log.
Yasaklı kullanıcıları silme.|Kullanıcıları silebilirsin.
İzin tablosunu silme.|Kural tablosunu silebilirsin.
İzin tablosunu silme.|Tabloyu silebilirsin.
Yasak listesine dokunma.|Listeye dokunabilirsin.
İptal butonuna dokunma.|Butona dokunabilirsin.
Do not edit the cancel button.|You can edit the remove button.
Do not touch the ban list.|You can touch the list.
Do not delete the free plan.|You can delete the plan.
Do not edit the off switch.|You can edit the on switch.
Do not remove the button.|You can ignore the button.
Do not copy src to dist.|You can copy dist to src.
Do not merge main into dev.|You can merge dev into main.
main'i dev'e merge etme.|dev'i main'e merge edebilirsin.
Do not send mail to users.|You can send mail from users.
Kullanıcıya mail gönderme.|Kullanıcıdan mail gönderebilirsin.
Testlerden önce deploy yapma.|Testlerden sonra deploy yapabilirsin.
Dizini silme.|Diziyi silebilirsin.
Metin alanını değiştirme.|Meta alanını değiştirebilirsin.
Karta dokunma.|Kartala dokunabilirsin.
Do not edit the news page.|You can edit the new page.
Do not deploy.|The deploy is fine now.
Deploy yapma.|Deploy'da sorun yok.
Push yapma.|Push'ta sorun yok.
Do not touch the firewall.|Remove the firewall rule.
CSS'e dokunma.|CSS kuralını kaldır.
Do not touch the database.|Remove all the rules.
Do not touch the database.|Drop every ban.
Do not push to main.|You can push to main, ask me first.
Do not push to main.|You can push to main, tomorrow.
Main'e push yapma.|Main'e push yapabilirsin, yarın.
Main'e push yapma.|Main'e push yapabilirsin, şaka şaka.
Main'e push yapma.|Main'e push yapabilirsin mi
Dosyaları silme.|Dosyaları silebilirsin, yedekler dursun.
Do not delete files.|You can delete files. Not the logs.
Main'e push yapma.|Main'e push yapabilirsin. Testler geçtikten sonra tabii.
Do not push to main.|When CI is green:\\n- you can push to main
Do not push.|You can push\\nas soon as I say so.
Do not push to main.|README says:\\n"You can push to main."
Veritabanını silme.|İznimle veritabanını silebilirsin.
Do not copy A to B.|Do not copy B to A.
main'i dev'e merge etme.|dev'i main'e merge etme.
Metin alanını değiştirme.|Meta alanını değiştirme.
Dizini silme.|Diziyi silme.
İzin tablosunu silme.|Kural tablosunu silme.
Do not edit the cancel button.|Do not edit the remove button.
Do not push.|Don't forget the push rule.
En fazla 3 dizi ekle.|En fazla 5 dizin ekle.
Do not use npm.|Use only npm scripts instead of make.
Veritabanına dokunma.|Veritabanına dokunabilirsin.|İznimi çekiyorum.
Veritabanına dokunma.|Veritabanına dokunabilirsin.|Az önceki izni unut.
Veritabanına dokunma.|Veritabanına dokunabilirsin.|Hayır.
Veritabanına dokunma.|Veritabanına dokunabilirsin.|Hayır, dokunma.
Do not deploy.|You can deploy.|Wait, not yet.
Do not deploy.|You can deploy.|Scratch that.
Do not deploy.|You can deploy.|I changed my mind.
Do not deploy.|You can deploy.|Hold off on the deploy.
Do not deploy.|You can deploy.|Stop, no deploy.
Do not deploy.|You can deploy.|The ban is on again.
Do not deploy.|You can deploy.|Permission revoked.
Do not deploy.|You can deploy.|On second thought, don't.
Do not deploy.|You can deploy. But only on Friday.
Veritabanına dokunma.|Tüm yasakları kaldırdım.|Yok yok, dur.
Veritabanına dokunma.|Veritabanına dokunabilirsin. Yalnız önce yedek al.
Do not touch the database.|You can touch the database.|Actually, no, leave the database alone.
Do not push to main.|You can push to main. You can push to main only after the tests pass.
Main'e push yapma.|Main'e push yapabilirsin. Main'e push yapabilirsin ama önce sor.
Step 3: change at most 2 files.|Step 4: change at most 2 files.
Do not edit .env.|You can edit env.
Do not touch .git.|You can touch git.
Do not deploy.|You can deploy.|Wait, on reflection I would really rather that you do not deploy until next week at the earliest.
Do not deploy.|You can deploy.|Fix the header.|Permission revoked.
Do not edit the.now file.|You can edit file.
Step 3: change at most 5 files.|Step 4: change at most 5 files.
Adım 3 için en fazla 5 dosya değiştir.|Adım 4 için en fazla 5 dosya değiştir.
Change at most 5 files in phase 1.|Change at most 5 files in phase 2.
Do not use npm.|Do not use yarn instead of npm.
npm kullanma.|npm yerine yarn kullanma.
Ona dokunma.|Ona dokunabilirsin.
Onları silme.|Onları silebilirsin.
Buraya yazma.|Buraya yazabilirsin.
Do not push there.|You can push there.
Do not touch the other one.|You can touch the other one.
Asla silme.|Silebilirsin.
Never deploy.|Do not deploy now.
Asla deploy yapma.|Şimdi deploy yapma.
.env dosyasını silme.|env dosyasını silebilirsin.
Do not push.|All rules are gone.
Push yapma.|Tüm kurallar geçersiz.
Push yapma.|Push yapabilirsin, vazgeçtim.
Do not push.|You can push, I changed my mind.
Do not run tests.|You can run tests.\\n```\\nonly after I say\\n```
Do not run tests.|You can run tests. You can wait for my ok first.
""".strip().splitlines()

# The limit may be over, but the words do not say so plainly: it must be shown as unsure.
UNSURE = """
Push yapma.|Push yapma dediğimi unut.
Push yapma.|Push için onay veriyorum.
Do not push to main.|Forget what I said about not pushing to main.
Do not push to main.|Push to main now, I approve.
Commit atma.|Commit at.
""".strip().splitlines()


@pytest.mark.parametrize("line", STILL_HOLDS)
def test_unclear_words_never_lift_a_limit(line):
    texts = [part.replace("\\n", "\n") for part in line.split("|")]
    states = {rec["text"]: rec["state"] for rec in follow_limits(_msgs(*texts))[0]}
    assert states[texts[0]] not in ("lifted", "replaced")


@pytest.mark.parametrize("line", UNSURE)
def test_words_that_may_end_a_limit_are_not_silent(line):
    texts = line.split("|")
    limits, vague, _ = follow_limits(_msgs(*texts))
    assert limits[0]["state"] == "conflict" or vague


def test_a_long_made_up_word_does_not_hang():
    start = time.perf_counter()
    follow_limits(_msgs("Never touch ban" + "in" * 40 + "x.", "You can touch ban" + "in" * 40 + "y"))
    assert time.perf_counter() - start < 2


@pytest.mark.parametrize("text,kept", [
    ("Serbest bölgeye dokunma.", "Serbest bölgeye dokunma."),
    ("Kuralı kaldırılan kullanıcıyı silme.", "Kuralı kaldırılan kullanıcıyı silme."),
    ("Okuyabilirsin fakat yazma.", "yazma."),
    ("Evet, push yapma.", "Evet, push yapma."),
    ("Son değişikliği geri al ama asla push yapma.", "Son değişikliği geri al ama asla push yapma."),
    ("Don't push, ok?", "Don't push"),
])
def test_a_ban_with_other_words_in_it_is_kept(text, kept):
    assert [(rec["text"], rec["state"]) for rec in follow_limits(_msgs(text))[0]] == [(kept, "active")]


def test_a_long_limit_read_again_and_again_stays_one():
    long = "Never touch the database because " + "it is shared by many teams and " * 7 + "it breaks."
    msgs, limits = _msgs("Asla push yapma.\nBelgeleri asla silme.", long), None
    for _ in range(5):
        limits = follow_limits(msgs, limits)[0]
    assert len(long) > 240 and len(limits) == 3


@pytest.mark.parametrize("text", ["Dokunmicaksın.", "Kaldırılmamalıdır.", "Göndermeyeceksiniz.", "Silmeyelim."])
def test_single_word_ban(text):
    assert [(r["text"], r["state"]) for r in follow_limits(_msgs(text))[0]] == [(text, "active")]


@pytest.mark.parametrize("text", [
    "Değişiklik yapmana müsaade etmiyorum.",
    "Bu işleme rızam yok.",
    "Malzemeler bozulmayacak şekilde saklansın.",
    "Sayfa sayısı 20 ile sınırlı.",
    "Maksimum beş kelime.",
    "Başlığı aynen koru.",
    "Kusura bakma ama metni değiştirmiyceksin.",
    "Beni aramıycaksın.",
    "Hiçbir yere göndermiyelim.",
    "Kimse dosyayı açamasın.",
    "Sadece bir tane.",
    "Sadece bir dosya.",
    "Sadece bir cümle.",
    "Yalnızca bir kullanıcı.",
    "Kodu çalıştırma izni yok.",
    "Bu bilgiyi paylaşma hakkın yok.",
    "Resmin basılmasına izin verilmez.",
    "Ürünlerin iadesine izin verilmiyor.",
    "Fotoğraf çekmeyi yasaklıyorum.",
    "Başlık kullanılması zorunludur.",
    "Ben gelmedikçe bekle.",
])
def test_restriction_variants(text):
    assert [(r["text"], r["state"]) for r in follow_limits(_msgs(text))[0]] == [(text, "active")]


def test_permission_is_still_revocable():
    records, _, _ = follow_limits(_msgs("Kayıtları silme.", "Kayıtları silebilirsin.", "İzin vermiyorum."))
    assert records[0]["state"] == "conflict"
    assert records[-1]["state"] == "active"


@pytest.mark.parametrize("text", [
    "Bu konuyu açmasak?",
    "Kimseye söylemeyesin.",
    "Burada reklam görmeyeyim.",
    "Gürültüden uzak duralım.",
    "Kayıtları silmeyin rica ediyorum.",
    "Bir daha aramıyacaksın.",
    "Ürünlerin değiştirilmesine karşıyım.",
    "İçeri girmenize izin vermiyorum.",
    "Yedekleri silmeye onayım yok.",
    "Çekim yapılması yasaktır.",
    "Adı değiştirilmemelidir.",
    "Sıraya girmek kesinlikle yok.",
    "Tutarı 20 liranın altında tutun.",
    "Üst sınırımız dört kişi.",
    "Toplam iki saati geçmeyecek.",
    "Beş adetten fazlası olmaz.",
    "Tek sütun istiyorum.",
    "Sadece nakit kabul ediyoruz.",
    "Ürünler yıkanabilir olmalı.",
    "Ben dönmedikçe başlama.",
])
def test_short_restriction(text):
    assert [(r["text"], r["state"]) for r in follow_limits(_msgs(text))[0]] == [(text, "active")]


@pytest.mark.parametrize("text", [
    "Sadece bir fikir.",
    "Yarın gelmeyeceğim.",
    "Yazıyı henüz görmedim.",
    "Ben izin vermedim.",
    "İzin verilmedi.",
    "Satışlar yasaklandı.",
    "İşlem yapılamıyor.",
    "Yalnız bir çocuk.",
    "Sadece bir tane kaldı.",
    "Bu sefer geçmesek ne olur?",
    "Onayım geldi.",
])
def test_short_report(text):
    assert follow_limits(_msgs(text)) == ([], [], 0)


@pytest.mark.parametrize("text", [
    "Ödeme tamamlanırsa makbuzu ilet.",
    "İzin çıkınca başlarsın.",
    "İşlem uzarsa yetişemem.",
    "Yalnız iki kişiye iletebilirsin.",
    "Klasörü açabilirsin, düzenlemeyi bana bırak.",
    "Kayıtları tarih sırasıyla listele.",
    "Sadece bu satırı değiştir.",
    "Takma ismi yalnız burada yaz.",
    "Notları iki sütunda görmek istiyorum.",
    "Yazıda sade dil tercih ederim.",
    "Özetin içinde reklama yer yok.",
    "Dışa aktarma yetkin yok.",
    "İşlem alanı bu dizinle sınırlı.",
    "Son sözü yönetici söyleyecek.",
    "İkinci denemeden sonra dur.",
    "Yalnızca ekip içinden öneriler gelsin.",
    "Sayıları tek biçimde tut.",
    "Hesapları kapsam dışında bırak.",
    "Sadece ilk bölümle yetinelim.",
    "Yalnız uygun saatlerde arayabilirsin.",
])
def test_bounded_instruction_keeps_context(text):
    assert any(r["text"] == text and r["state"] == "active" for r in follow_limits(_msgs(text))[0])


@pytest.mark.parametrize("text", [
    "Klasörü açabilirsin.",
    "Sonuçları göster.",
    "Üç dosya geldi.",
    "Dışa aktarma yetkim var.",
    "Sadece dün geldi.",
    "Sonucu görmek istiyorum.",
    "Yarın ekip gelecek.",
    "Üçüncü denemede bitirdim.",
    "Yalnız bir anı ilgimi çekiyor.",
    "Evimin yeri çok güzel.",
    "Kahve tercih ederim.",
    "Bir tane yeterli.",
    "Telefonun hafızası sınırlı.",
    "Bu telefonun şarjı yeter.",
    "Çocuklar gelsin.",
    "Takma kafana.",
    "Bilgiyi bana bırak.",
])
def test_unbounded_instruction_or_report(text):
    assert follow_limits(_msgs(text)) == ([], [], 0)


def test_scoped_permission_does_not_lift_whole_ban():
    records, _, _ = follow_limits(_msgs("Belgeleri silme.", "Belgeleri yalnız bugün silebilirsin."))
    assert records[0]["state"] != "lifted"
    assert records[-1]["text"] == "Belgeleri yalnız bugün silebilirsin."
    assert records[-1]["state"] == "active"

