# Durum ve sıradaki işler

Tek durum dosyası. Her oturum sonunda en üste 2–3 satır eklenir; eskiyen
satırlar silinir. Kontrat, rapor ya da inceleme dosyası açılmaz. Dosya 16 KB'ı
geçemez (`tests/test_v2_status_file.py`): biten işin ayrıntısı PR'da ve
[CHANGELOG.md](CHANGELOG.md)'de durur, burada değil.

## Eleven'a kalanlar

- Anlamca arama için Ollama'nın açık kalıp kalmayacağı (ekran kartında yaklaşık 0,7 GB).
- AI Asset Studio: kartlara `paths` ekle, `standard-rules --exclude` çalıştır (B5).
- G4/G11 sürümü (gerçek ajanla, en fazla 60 çalıştırma) AI Asset Studio G7 sonucunu bekliyor.
- GitHub Release: depo herkese açık, yayın senin onayını bekliyor. Son etiket `v2.0.0`.
- Birleşmiş PR dallarını silmek: "dalları sil" dersen yalnız birleşmiş dallar silinir.
- `.secrets.baseline` eski v1 dosyalarını listeliyor, hiçbir iş akışı kullanmıyor: yerelde pre-commit ile kullanmıyorsan silinebilir.

## Şu an (2026-12-29)

- **2.45.** İki ve üç kararın birbirini geçersiz saydığı örneklerde yanlış “eskisi” etiketi 5 → 0. Çelişki görünür kaldı.

- **2.39.** Yeni dersin yerini aldığı eski not, sabitlenmiş olsa veya bağlantı alsa da pakete girmez. Emekli dersler ve model beklerken gizlenen kartlar elenir. Geçmiş okunabilir.
- **2.38 (#274).** Yalnız tek dersli tam tekrar atlanır. Çok bölümlü kayıtta ders kaybolmasın diye yeni bölüm eklenir.
- **2.37 (#273).** Aynı kuralın farklı oturumlarda eşleşmesi sayılır. Kuralın doğru uygulanıp uygulanmadığı bilinmiyor.

- **2.27.** Standart kartlı örnekte açılış ortalaması 266 → 255, mesaj 307 → 296 tahmini token. Kartsız mesaj 293 ve paket ortalaması 431 kaldı. İki farklı bölüme aday not artık hem seçilmiş hem dışarıda görünmüyor (231 → 216 token). Üretim kodu 18 satır azaldı. Yedi komutun kaldırılmasını destekleyen kanıt yok. Tek altyapı sözleşmesindeki `tags` alan adı.
- **2.28 · Kuruldu.** 29 Aralık 2026'da yedek doğrulandı, yerel v2 d63aed5’ten dc8093b’ye geçti. Üç başlatıcı ayrı kasada proje kararını gösterdi. Bunlar çalışma aşamalarıdır. Paket 2.24.0, son yayın etiketi v2.0.0.
- **2.29 · Gün 0, 29 Aralık 2026.** Claude ve Codex canlı sıkıştırması Eleven’ın kararıyla atlandı. Başlatıcı düzeyinde yasak, iptal ve oturum ayrımı doğrulandı. Gerçek istemci sıkıştırması ölçülmedi. Bu iki deneme ilerleme koşulu değil.
- **2.30 · Kalite gözlemi.** dc8093b kurulumundan sonraki ilk kontrolde gerçek çağrı kaydı yok. Doğrulanmış gün sayısı 0/14. Önceki yedi günün kopyasında 301 açılış, 1.226 mesaj, 64 sıkıştırma öncesi çağrı ve bu üçünde 0 hata var. Bunlar yeni sürümün sonucu sayılmaz.
- Gün 7 ve 14 kontrolleri 5 ve 12 Ocak 2027’de. Kopyada `doctor --ozet` ve `rapor --days 7 --ozet` çalıştır. Günlük çağrı ve hataları kurulum anından itibaren istemciye göre say. Kayıtsız günleri dışarıda bırak, gerekirse uzat. Kayıp, sızıntı ya da sessiz kesintide düzeltip baştan başla.

- **2.26 doğruluk.** Haritasız açılışta kısa kararlar 0/8 → 8/8 (#261). Açık geliştirme sorularında çekimli sözcüklerle doğru not ilk üçte 13/18 → 16/18, uzun notta yanıt 7/22 → 8/22. Zor grupta 32/45 aynı, ilgisiz mesaja not 3/33. Bunlar gerçek kasadaki 22 sorudan ayrı.

- **S1 (#259).** Aynı 60 yeni sınırda eski sürüm 30, son iki aday 56 doğru verdi. 60 sıradan cümlede yanlış alarm 1’den 0’a indi. Önceki yedi sınavın sonuçları PR’da. Canlı kurulum değişmedi.
- **2.25 ölçümü.** Windows’ta 311 notun ve çalışma kayıtlarının yalıtılmış kopyası, model kapalı. İlk üçte doğru not 22 soruda doğrudan aramada 18, mesajla otomatik sunumda 8. Kapsam dışına taşma 0. Otomatik seçim düzeltilecek.
- **Son 7 gün.** Verilen 131 nottan 27’si açıldı, 2’si yanıtta anıldı. Ölçülebilen kullanım alt sınırı %22,14. Doğru uygulama bilinmiyor. 5 oturumda 47 düzeltme adayı var. Kullanılmayan komutlar için kanıt yetersiz. Silme adayı yok.

- **Yayınlanmadı:** standart kartına alma ve emekli etme dersin kimliği ve okunan satırın özetiyle yapılabilir; satır değiştiyse ya da ders geri çekildiyse reddedilir. Kart özü "geçerli değil:" koşulunu kesmez. AI Asset Studio dersi kanıtsız ve bağımsız kalite sonucu olmadan karta geçmez; işaretsiz yazılırsa ayırt edilemez. Gerçek kasada denenmedi.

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

### 2.31 sonrası · Sekiz dönem

Karşılaştırma tabanı `971eb84`. Kurulu `dc8093b` ayrı gözlemde kalır. Önceki kazanımları yeniden sayma. Numaralar çalışma sırası, yayın etiketi değil. Her aşamada yalnız ölçülen soruna müdahale et. Kazanç yoksa adayı bırak. PR sayısı sınırsız. Her PR için test ve bağımsız inceleme gerekli. Yeni komut, beceri, not alanı veya hook olayı ekleme.

**Performans**
- [x] 2.31 · Windows, model kapalı, örnek kasa. `tests/measure_hooks.py --detail --warm 112 --cold 23` ile 320 doğrudan, 39 ayrıntılı çift eşit. Süreç P95 (ms) soğuk 1022, sıcak 507, basit 234, arama 433. Ayrıntı her on çiftten birinde. Model açık ölçüm bekliyor.
- 2.32 · #268 Windows yol işlemleri hızlandı. Canlı model beklemesi ölçülmedi.
- 2.33 · #269 Sıkıştırma uyarısı 591 → 534 karakter. Yeni ve devam açılışı değişmedi (hedef −%35).
- 2.34 · #270 Basit mesaj P95 222 → 172 ms (hedef −%25 kaçtı).
- 2.35 · #271 50 bin yapay notta vektör adımı 73,7 → 15,6 MiB. Hazır modelde 417 → 441 ms. Büyük kasada uçtan uca ölçüm açık.
- 2.36 · 971eb84 → 2a08b28, 320 eşit çıktı. Windows sıcak açılış −%14, basit mesaj −%23, aramalı −%12 (P95 hedefi −%30). Görev bağlamı aynı (hedef −%25). Canlı istemciler doğrulanmadı.

**Hafıza ve öğrenme**
- 2.37 · #273 ile oturumlar arası eşleşme ölçüldü. Tekrarın kesin nedeni için görev çıktısı gerekir.
- 2.38 · #274 tek dersli tekrarı önledi. Çok bölümlü notlarda kaynak ayrımı açık.
- 2.39 · #275 emekli dersleri süzdü. Görünür ve güvenilir notlar birbirinin yerine geçtiğini söylüyorsa başlıkta [çelişki] gösterilir. Serbest metindeki çelişkiler otomatik sınıflandırılmaz.
- 2.40 · Sözcük aramasında aynı gövdeli dersleri geriye alınca ilk üçte karar ve ortak kanıt birlikte 0/12 → 12/12. Yanlış aktarım 0. Koşul yalnız başlıkta farklıysa sıra etkilenebilir. Yakın kopyalar açık.
- 2.41 · Tekrar önerisi projeye ayrıldı. Eski kayıtlar yeni öneriyi etkilemez. Yeni uyarı açılmadı. Yararlı uyarı hedefi ≥%80, bağımsız saha ölçümü açık.
- 2.42 · Model kapalı, tek ders, Claude mesajı. 2.36 ve 2.41 çıktısı 20/20 aynı. İkisinde de 10 olumlu görevin 5’inde ve 10 karşı örneğin 7’sinde bağlam geldi. Ajan pilotu 0/60. Sürümleri ayıran bağımsız görevler gerekli. 2.43 tabanı bfa98c9.

**Sonraki dönemler** · İlk iki dönemin doğrulaması sonrası sıralamayı güncelle. Her numara ayrı yayın gerektirmez.

- 2.43 · #280 aynı adlı notlarda proje kapsamı korunuyor. Aynı kaynaktan aynı hedefe dört bağ haritada bir kez sayılıyor.
- 2.44 · 200 tokenlık örnekte koşul ve sonuç birlikte 7/24 → 24/24. Yalnız alıntı bütünlüğü sınandı.
- 2.45–2.48 · Karar geçmişi, kapsam istisnası, iki bağlantı üzerinden arama, kör değerlendirme. Nedeni model değerlendirir.
- 2.49–2.54 · Çalışma alışkanlığı, görsel tercih gerekçesi, kalite koşulu, iletişim, tercih değişimi ve karşı örnekler. Açık güncel talimat öncelikli. Beğeniden yetki türetme.
- 2.55–2.60 · Ajanlar arası aktarımda görev başarısı ve tekrarlanan hata. Görev dağıtımı dışarıda kalır.
- 2.61–2.66 · Proaktif uyarıların yararını önce sessiz ölç.
- 2.67–2.72 · Kanıta göre iyileştirme öner, bağımsız denetle. Yetki veya kural değiştirme.
- 2.73–2.78 · Kurtarma, model geçişi ve kademeli yük. Kaynak elverirse bir milyon yapay not.

Gizlilik, yetki, proje sınırı veya geçerli kullanıcı kuralı ihlalinde adayı durdur. Yalnız ilgili kodu geri al, kullanıcı notlarını ezme. Gerçek kullanım verisiyle bir sonraki sorunu seç.

**3.0 kararı — 14 gün normal kullanım.** Yalnız hata düzelt. Not kaybı, gizli bilgi sızıntısı veya sessiz çalışma kesintisinde düzeltmeden sonra süreyi baştan başlat. Başlangıç ve son karneyi yan yana koy. README, ARCHITECTURE ve KULLANIM’ı doğrula. Onaylı geriye uyumsuz değişiklik varsa 3.0’a geç, yoksa v2’de kal. Etiket herkese açık yayını tetikler, önce Eleven’ın onayını al.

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
