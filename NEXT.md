# Durum ve sıradaki işler

Tek durum dosyası. Her oturum sonunda en üste 2–3 satır eklenir; eskiyen
satırlar silinir. Kontrat, rapor ya da inceleme dosyası açılmaz. Dosya 16 KB'ı
geçemez (`tests/test_v2_status_file.py`): biten işin ayrıntısı PR'da ve
[CHANGELOG.md](CHANGELOG.md)'de durur, burada değil.

## Eleven'a kalanlar

- Anlamca arama için Ollama'nın açık kalıp kalmayacağı (ekran kartında yaklaşık 0,7 GB).
- Codex'te `/hooks` ekranında Brain hook'larını onayla (kurulu, hiç çalışmadı).
- AI Asset Studio: kartlara `paths` ekle, `standard-rules --exclude` çalıştır (B5).
- G4/G11 sürümü (gerçek ajanla, en fazla 60 çalıştırma) AI Asset Studio G7 sonucunu bekliyor.
- GitHub Release: depo herkese açık, yayın senin onayını bekliyor. Son etiket `v2.0.0`.
- Birleşmiş PR dallarını silmek: "dalları sil" dersen yalnız birleşmiş dallar silinir.
- `.secrets.baseline` eski v1 dosyalarını listeliyor, hiçbir iş akışı kullanmıyor: yerelde pre-commit ile kullanmıyorsan silinebilir.

## Şu an (2026-12-29)

- **2.27.** Standart kartlı örnekte açılış ortalaması 266 → 255, mesaj 307 → 296 tahmini token. Kartsız mesaj 293 ve paket ortalaması 431 kaldı. İki farklı bölüme aday not artık hem seçilmiş hem dışarıda görünmüyor (231 → 216 token). Üretim kodu 18 satır azaldı. Yedi komutun kaldırılmasını destekleyen kanıt yok. Tek altyapı sözleşmesindeki `tags` alan adı.
- **14 gün başlamadı.** Kurulum onayı sonrası iki istemcinin aynı sürümü çalıştırdığını doğrula. İlk gün geçici kasada bir sınır koy, gerçek sıkıştır, kartta kaldığını ve iptalden sonra dönmediğini denetle. Claude limitte, ayrı Codex profili oturumsuz. İkisi doğrulanınca başlangıç tarihini ve commit’i buraya yaz.
- Gün 0, 7 ve 14’te kopyada `doctor --ozet` ve `rapor --days 7 --ozet` sonuçlarını karşılaştır. Her gün iki istemcide çağrı ve hata sayılarını kontrol et. Kayıp, sızıntı veya sessiz kesintide düzeltip sayacı sıfırla. Kayıtsız günü başarılı sayma.

- **2.26 doğruluk.** Haritasız açılışta kısa kararlar 0/8 → 8/8 (#261). Açık geliştirme sorularında çekimli sözcüklerle doğru not ilk üçte 13/18 → 16/18, uzun notta yanıt 7/22 → 8/22. Zor grupta 32/45 aynı, ilgisiz mesaja not 3/33. Bunlar gerçek kasadaki 22 sorudan ayrı.

- **S1 (#259).** Aynı 60 yeni sınırda eski sürüm 30, son iki aday 56 doğru verdi. 60 sıradan cümlede yanlış alarm 1’den 0’a indi. Önceki yedi sınavın sonuçları PR’da. Canlı kurulum değişmedi.
- **2.25 ölçümü.** Windows’ta 311 notun ve çalışma kayıtlarının yalıtılmış kopyası, model kapalı. İlk üçte doğru not 22 soruda doğrudan aramada 18, mesajla otomatik sunumda 8. Kapsam dışına taşma 0. Otomatik seçim düzeltilecek.
- **Son 7 gün.** Verilen 131 nottan 27’si açıldı, 2’si yanıtta anıldı. Ölçülebilen kullanım alt sınırı %22,14. Doğru uygulama bilinmiyor. 5 oturumda 47 düzeltme adayı var. Aynı düzeltmenin tekrarı ve kullanılmayan komutlar için kanıt yetersiz. Silme adayı yok.
- **Canlı doğrulama eksik.** Kopyada 11 beceri kurulu olmadığı için sağlık kontrolü uyarı verdi. Eski kayıtlarda Claude’un 64 sıkıştırma öncesi çağrısı başarılı, Codex kaydı yok. Yeni denemede Claude ilk mesajdan sonra durdu, ayrı Codex profilinde oturum açılmadı. Kartın sıkıştırma sonrası geri geldiği iki istemcide de ölçülemedi.

- #256 ve #257 v2'de birleşti. Son etiket v2.0.0, paket 2.24.0. Kurulu klasörün kodu #257'yi içeriyor, #256'yı içermiyor. Canlı istemcilerin hangi kodu çalıştırdığı ayrıca doğrulanacak.
- **Yayınlanmadı:** standart kartına alma ve emekli etme dersin kimliği ve okunan satırın özetiyle yapılabilir; satır değiştiyse ya da ders geri çekildiyse reddedilir. Kart özü "geçerli değil:" koşulunu kesmez. AI Asset Studio dersi kanıtsız ve bağımsız kalite sonucu olmadan karta geçmez; işaretsiz yazılırsa ayırt edilemez. Gerçek kasada denenmedi.
- **Birleşti (#257), sınır ve istek güncelliği B6.** Kaldırılan ya da değişen sınır sıkıştırmadan sonra geri gelmez. Belirsiz söz UNKNOWN kalır. Oturum kaydı gerideyse istek güncel diye gösterilmez. Mesaj sayacı kilitli. Canlı sıkıştırma hâlâ denenmedi.
- **Kuruldu (#255, sürüm numarası artmadı), bağlam kalitesi B0-B4:** sıkıştırmadan sonra oturum yalnız kendi kartını okur, kart yoksa UNKNOWN yazar; uzun nottan doğru bölüm gelir, notun verilmemiş bölümü aynı oturumda gelebilir; gizli bilgi süzgeci bütün çıktılarda aynı.
- Denenmedi: gerçek Claude ve Codex penceresinde canlı sıkıştırma. Bilinen sınır: sınırlar kelimeyle bulunur (bazısı kaçar); 200 KB yapıştırılmış kayıtta tur sonu yaklaşık 0,6-1,5 sn sürer.
- **Sürüm 2.24.0:** Obsidian'da elle değişen ya da silinen not da `note-restore` ile geri gelir. İki eşitleme arasındaki ara adımlar görülmez.
- **Sürüm 2.23.0:** tekrar yakalayıcı; aynı şey en az bir saat sonra başka oturumda ikinci kez anlatılınca ajan kural önerir, kendiliğinden yazmaz. Ollama açık olmalı. 598 gerçek mesajda 6 uyarı, 4'ü yerinde (eşik aynı veride seçildi).
- **Sürüm 2.22.0:** Codex'te aynı 11 beceri ve kısa komutlar (`$devam` gibi). Geçici projede gerçek Codex ile `$durum`, `$konus`, `$devam` ve kart okuma denendi; `$birlestir` denenmedi. Kartın kendiliğinden gelmesi hâlâ `/hooks` onayını bekler.
- **Sürüm 2.21.0:** anlamca arama ölçüldü ve ayarlandı (2.13 işi). Kasanın kopyasında 22 gerçek soruda doğru not 7'den 16'ya çıktı; alakasız not 66'da 7'den 10'a. Saklı yarıda alakasız not hedefi (4/33) tutmadı: 6/33. Eşiği saklı yarıya bakarak yeniden ayarlama. Çalışması için Ollama açık olmalı.
- **Sürüm 2.20.0:** kısa komutlar `/devam`, `/durum`, `/birlestir`, `/konus` (Claude Code).
- **2.19 modelleme dersleri (kod değişmedi, sürüm numarası artmadı):** en az iki oturumda tekrar eden 6 hata ve çözümü kasada `roblox-3b-modelleme` kartında. Temiz bağlamda tek ajan tam kartı okudu (kartın yolu ve okuma maddesi görev metnindeydi); demirci dükkânının tesliminde 6 hata yok, ara turlarda üç yakın sorunu kendisi düzeltti. Tek deneme, kartsız karşılaştırma yok: kanıt değil.
- **Sürüm 2.18.0:** hiç kullanılmamış iki komut (`measure`, `recall-probe`) kaldırıldı. `search`, `links`, `map`, `tags`, `questions`, `task-create`, `task-update` da hiç çağrılmamış ama dış sözleşmede (`contract_baseline.json`); silmek Eleven'ın kararı.
- **Sürüm 2.17.0:** yeni proje eski karar, stil ve hatalardan seçilmiş bir başlangıç notuyla açılır (`project add --konu`).
- **Sürüm 2.16.0:** projeler arası ders aktarımı; genel ders kendi projesinde kilitli kalmaz. Kasanın kopyasında başka projeden sorulan 7 sorudan ders gelen 2'den 6'ya çıktı, gereksiz not değişmedi.
- **Sürüm 2.15.0:** stil hafızası; Eleven'ın beğenisi, nedeni ve nedenin kimin sözü olduğu kartla sonraki işe gider. Temiz oturum sınavı (köy demircisi) geçti: ajan tam kartı okudu, farkı kendisi yazdı; 2.14.1 gerekmedi.
- **Sürüm 2.14.0:** standart kartındaki teknikler ve öğrenilen farklar artık sonraki işe ulaşır (öğrenme döngüsü). Kör NPC denemesi PR'da; tek deneme, kanıt değil.
- **Sürüm 2.12.11:** not yazarken elle yazılan satır kaybolmaz; gizlilik ve şifre süzgeci sıkılaştı (hata avı 2).
- **Sürüm 2.12.10:** bozulan dizin kendini onarır; kurulum ve proje tanıma hataları düzeldi (hata avı 1).
- **Sürüm 2.12.9:** uzun notta soruya uyan bölüm gelir (gelişim paketi 4); alt ajan raporlarına not eklenmez.
- **Sürüm 2.12.8:** `doctor --mesaj` bir notun neden gelip gelmediğini söyler (gelişim paketi 7).
- **Sürüm 2.12.7:** otomatik mesajlara not eklenmez; not metninin yaklaşık yarısı onlara gidiyordu.
- **Sürüm 2.12.6:** kural yazılmadan biten düzeltme aynı oturumda bir kez hatırlatılır (gelişim paketi 6).
- **Sürüm 2.12.5:** dışarıdan yakalanan metin hook'la verilmez, aramada etiketli görünür (gelişim paketi 5).
- **Sürüm 2.12.4:** oturum başında kurallar ortadan kesilmez; sığmayanın sayısı ve dosyası yazılır (gelişim paketi 3).
- **Sürüm 2.12.3:** açık konular arşivde kaybolmaz (30 konuluk kasada 20 yerine 30'u kalır); eski karttaki karar ve açık işler taşınır; `companion-compact --kurtar` eskiden gidenleri geri koyar.
- **Sürüm 2.12.2:** alakasız mesaja gelen not 63'te 23'ten 12'ye indi (hedef 17); uzun mesajda doğru not kısa hâlinden en çok 2 puan düşük (önce 17-19).
- **Sürüm 2.12.1:** iş kaydı ipucu kalıcı bilgilerin 31/40'ını yakalar (önce 5/40), yanlış alarm 2/60 (önce 7/60); başkasının yazdığı saklı sette ölçüldü.
- **Sürüm 2.12.0:** `receipt` karar ya da ders görürse hazır `learn` komutu verir; haritada karar ve dersler üstte; yedek zip içini de tarar. Bekleyen 11 oturumdan 16 geçerli not çıktı.
- **Sürüm 2.11.0:** kurala dönüşmeyen düzeltme sonraki oturumda bir kez hatırlatılır; `rapor --ozet` tekrar eden düzeltmeyi sayar (tahmin).
- **Sürüm 2.10.0:** günlük kasa yedeği (`yedek ac`), Antigravity bağlantısı, `receipt --client` araç etiketleri.
- **Sürüm 2.9.1:** gereksiz not 44/63 -> 23/63; hedef 17 idi, Eleven bu hâliyle kabul etti.
- **Sürüm 2.9.0:** `soz` alanı (Eleven'ın kararı, Eleven'ın fikri, ajanın çıkarımı); ajan notu Eleven'ın kararının yerine geçemez. Eski notlar etiketlenmedi.
- **Amaç sayfası ([AMAC.md](AMAC.md)):** projenin neden var olduğu, başarı ölçüsü ve sınırları; her işten önce okunur (PR #222).

## Sırada

### 2.24.0’dan sonra toparlama (27 Aralık)

**Önce ölç, sonra düzelt.** Sonuç tek cümleye sığacak. Örneğin “Brain, daha önce görmediği N sorunun K tanesinde doğru notu ilk üçte getirdi.” İlgisiz mesajdaki yanlış önerileri ayrıca say. Yeni özellik, komut, beceri, not alanı veya hook olayı yok. İstisnayı Eleven belirler. Yeni fikirleri burada birer satır beklet.

Aşağıdaki numaralar iş sırasını gösterir. Gerçek sürümü [CHANGELOG](CHANGELOG.md) kuralları belirler. Ölçüme başlamadan önce mevcut davranışı kaydet. Her karşılaştırmada aynı koşullarda çalışan iki sürümün commit’ini, işletim sistemini, istemciyi, Ollama durumunu ve örnek sayısını belirt.

1. **2.24.1 — Sınırları koru (S1).** #256 ve #257 dahil birleşen, kurulan ve yayınlanan değişiklikleri ayır. PATCH’e yalnız düzeltme girer. Vektör arama dahil eski belgeleri düzelt. Sıkıştırmada kısa yasakları, koşullu izinleri ve kaldırılan sınırları sına. Ayrı ajanın saklı 60 sınır cümlesinden en az 54’ü (%90) yakalanmalı. 60 sıradan cümlede en çok 3 yanlış alarm. Kaldırılan yasak geri gelmemeli.
2. **2.25 — Gerçek durumu ölç.** Eleven’ın bilgisayarında kasa ve çalışma durumunun yalıtılmış kopyasında `doctor --ozet`, `rapor --ozet`, `eval-retrieval --set vault` çalıştır. Claude Code ve Codex’te gerçek sıkıştırmayı ayrı dene. Çalışmamış hook’u veya eksik kaydı “ölçülemedi” diye belirt. Tek ekranda notun verilmesi, açılması, doğru uygulanması, tekrarlanan düzeltmeler ve komut/beceri kullanımı ayrı görünsün. Ölçülenleri çalışıyor / düzeltilecek / gereksiz diye ayır. Açılmayan notu kullanılmadı sayma.
3. **2.26 — Doğruluğu artır.** Karneye göre en çok zarar veren üç sorunu seç. Adaylar harita üretilmeden proje kararına erişim, başka kelimelerle sorulan sorular, uzun notta doğru bölüm ve ilgisiz açılış kartları. Önce aynı hatayı güncel dalda göster. Her düzeltmenin hedef sayısı iyileşmeli. Diğer doğruluk ölçüleri gerilerse değişikliği geri al. Ollama açık ve kapalı sonuçlarını karıştırma.
4. **2.27 — Sadeleştir ve hızlandır.** Önce açılış ve mesaj başına metin miktarını, işlem süresini ve en yavaş %5’in başladığı süreyi ölç. Python açılışı ile son yazımlar günlükteki iç sürenin dışında. İlk doğru yanıta kadar beklemeyi ve geri okumaları da say. Model beklemesi, kasa taraması ve tekrarlı aramadan ölçülen en pahalı işi azalt. `main`, `build_context_pack`, `doctor` ve `search_notes` içinde gerçek tekrarı ayır. Kod ve ortalama bağlam küçülürken aynı sınavda kalite korunmalı. Kullanım görülmemesi silme gerekçesi sayılmaz. Adayları 11 Orchestration’daki `docs/tek-altyapi/SOZLESME.md` ile karşılaştır. `map` korunacak. Kaldırma listesini bir kez Eleven’a sun. v2’de komut silme.
5. **3.0 kararı — 14 gün normal kullanım.** Yalnız hata düzelt. Not kaybı, gizli bilgi sızıntısı veya sessiz çalışma kesintisinde düzeltmeden sonra süreyi baştan başlat. Başlangıç ve son karneyi yan yana koy. README, ARCHITECTURE ve KULLANIM’ı doğrula. Onaylı geriye uyumsuz değişiklik varsa 3.0’a geç, yoksa v2’de kal. Etiket herkese açık yayını tetikler, önce Eleven’ın onayını al.

Her aşamayı ayrı PR’larla yürüt. Önce kısa planı PR açıklamasına yaz. Her PR için hata düzeltme, ölçüm, sadeleştirme veya hızlandırmadan birini seç. Önce/sonra sayılarını yaz. Bağımsız inceleyen değişikliği okumadan önce kendi örneklerini hazırlayıp çalıştırır, sonra son hali denetler. Ayar ve saklı örnekleri ayır. Saklı seti yalnız sürüm sonunda bir kez aç, sonuçtan sonra aynı örneklerle yeniden puanlama yapma. Windows ve Ubuntu testleri yeşil, inceleme temiz ve dal çakışmasızsa birleştir. Force-push yok.

- Gerçek kasa üzerinde deney yapma. Özel not içeriğini depoya, PR’a veya günlüklere koyma. Not kaybı, gizlilik ihlali veya kritik sınır kaybında ilerlemeyi durdur.
- 11 Orchestration motorunu çalıştırma. En çok iki yazan ajan, `hooks.py`, `index.py` ve `__main__.py` için dosya başına tek yazar.
- Komut silme, AMAC.md değişikliği, yayın, harcama ve geri alınamayan işler için Eleven’ın onayını al. Her sürüm sonunda en çok beş sade satırda ne düzeldiğini, sayının nasıl değiştiğini ve ne kaldığını anlat.

Bekleyen fikir — Jane’in tanım sorusu şimdilik bekler.

## Denenip alınmayanlar

Aynı şeyi yeniden denemeden önce bak; yeni veri yoksa sonuç değişmez.

- Tekrar eden düzeltmeyi ortak kelimeyle bulmak: gerçek mesajlarda 6 eşleşmenin en çok 2'si gerçek tekrardı. Bütün mesajları anlamca karşılaştırmak: çoğu "devam et", "sırada ne var".
- Eşanlam ağırlığını 0.5 → 0.7 yapmak: farklı kelimeyle sorulan 1 soru düzeldi, zamanlı sorular 1.0 → 0.9 düştü. Asıl aday vektör arama.
- `context-pack` not dizininin (`--index`) varsayılan açık olması: token %10'dan fazla arttı, zor sette 2 vaka kaybetti.
- Eşit standartlarda kart başlığını da saymak: yanlış enjeksiyon 1 → 2.
- Başlangıç notlarına `description` eklemek: Companion notlarını sıradan sorgulara sokardı.
- `projects/identity.py` ve `runtime/path_safety.py` içindeki çağrılmayan koruyucu fonksiyonları silmek: başka depo içe aktarıyor olabilir.

## Açık konular

- `map` profilinde ajanın doğru konu notunu kendiliğinden açıp açmadığı ölçülmedi.
- Canlı doğrulanmayanlar: alt klasörde gerçek oturum, fiziksel Ctrl+Alt+B.
- Luna (Hermes) kotası açılınca etiketli sette ölçülecek.
- Codex çift hook uyarısı sürüyor: `config.toml`'daki girdi başka bir aracın; taşımak sahibin kararı.
- `kur.ps1` yalnız Windows; başka sistemde üç adım elle.

Daha eski kayıtlar: `git show 7f3e2ed:NEXT.md`.
