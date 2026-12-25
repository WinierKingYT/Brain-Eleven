# Durum ve sıradaki işler

Tek durum dosyası. Her oturum sonunda en üste 2–3 satır eklenir; eskiyen
satırlar silinir. Kontrat, rapor ya da inceleme dosyası açılmaz. Dosya 16 KB'ı
geçemez (`tests/test_v2_status_file.py`): biten işin ayrıntısı PR'da ve
[CHANGELOG.md](CHANGELOG.md)'de durur, burada değil.

## Eleven'a kalanlar

- Codex: `.\kur.ps1 -Codex` (ya da `install --client codex`), sonra Codex'te `/hooks` ile Brain hook'larını onayla (B12).
- AI Asset Studio: kartlara `paths` ekle, `standard-rules --exclude` çalıştır (B5).
- `ollama pull bge-m3` (Ollama kuruluysa). `install` artık vektörü otomatik moda alıyor, model gelince kendiliğinden açılır (B16); ardından vektör açık sınav.
- Gerçek kasa yolu (`~/.brain-eleven/vault.json`): Görev 6-7 ağırlıkları gerçek veriyle yeniden ölçülecek.
- Kasada birkaç hafta veri birikince ilk `dream prepare` / `beyin-toparla` (B8).
- `.secrets.baseline` (detect-secrets) artık olmayan v1 dosyalarını listeliyor ve hiçbir iş akışı kullanmıyor: yerelde pre-commit ile kullanıyorsan `detect-secrets scan > .secrets.baseline` ile yenile, kullanmıyorsan sil. Depoda gerçek gizli anahtar bulunmadı (yalnız testlerdeki sahte örnekler).
- GitHub Release yayını: depo herkese açık olduğu için yayın senin onayını bekliyor. Hiç etiket atılmadı (son etiket `v2.0.0`). `v2` şimdi 2.9.0'da (`CHANGELOG.md`); 2.1.0–2.8.0 bölümleri de yerinde. "Yayınla" dersen `v2.9.0` etiketi atılır, `release.yml` testleri çalıştırıp arşivi ve SHA256 özetini yayınlar (istersen önceki sürümler de kendi commit'lerine).
- Gerçek ölçüm sürümü (arama ayarlarını gerçek notlarla yeniden ölçmek; eski planda 2.4.0, numarası başlarken verilir) senin 1-2 haftalık kullanımını bekliyor: `rapor --ozet` çıktısındaki "Ölçüm verisi" satırı "yeterli" deyince başlanır (50 gerçek not ve 20 gerçek soru, tahmin). Vektör ölçümü için `ollama pull bge-m3` de gerekli.
- G4/G11 sürümü (eski planda 2.5.0; G4/G11 gerçek ajanla, en fazla 60 çalıştırma) AI Asset Studio G7 sonucunu bekliyor.
- Birleşmiş PR dallarını silmek: otomatik mod engelledi; "dalları sil" dersen yalnız birleşmiş dallar silinir (arşiv dalları ve açık PR'lar kalır).

## Şu an (2026-12-24)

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
- **Sürüm 2.12.0:** `receipt` karar ya da ders görürse hazır `learn` komutu verir; haritada karar ve dersler üstte; yedek zip içini de tarar. Bekleyen 11 oturumdan 16 geçerli not çıktı. 2.13.0 (anlamca arama) ölçüm verisini bekliyor: gerçek soru 0/20, kullanım günü en az 7 olmalı.
- **Sürüm 2.11.0:** kurala dönüşmeyen düzeltme sonraki oturumda bir kez hatırlatılır; `rapor --ozet` tekrar eden düzeltmeyi sayar (tahmin).
- **Sürüm 2.10.0:** günlük kasa yedeği (`yedek ac`), Antigravity bağlantısı, `receipt --client` araç etiketleri.
- **Sürüm 2.9.1:** gereksiz not 44/63 -> 23/63; hedef 17 idi, Eleven bu hâliyle kabul etti.
- **Sürüm 2.9.0:** `soz` alanı (Eleven'ın kararı, Eleven'ın fikri, ajanın çıkarımı); ajan notu Eleven'ın kararının yerine geçemez. Eski notlar etiketlenmedi.
- **Sürüm 2.8.0:** not geçmişi, `note-delete`, `note-history`, `note-restore` ve MCP karşılıkları. Saklama süreleri (20 sürüm, 180 gün) tahmin.
- **Sürüm 2.7.1:** gizli anahtar filtresi (eksik biçimler eklendi, `task-...` gibi not adları artık reddedilmiyor), büyük mesajda kapanan hook, yeni kasada yanlış toparlama hatırlatması, bu dosyanın kısaltılması.
- **Amaç sayfası ([AMAC.md](AMAC.md)):** projenin neden var olduğu, başarı ölçüsü ve sınırları; her işten önce okunur (PR #222).

## Sırada

- Sıradaki sürüm gerçek kullanım verisine göre seçilir (AMAC.md, "Kendi kendine gelişme").

## Denenip alınmayanlar

Aynı şeyi yeniden denemeden önce bak; yeni veri yoksa sonuç değişmez.

- Eşanlam ağırlığını 0.5 → 0.7 yapmak: farklı kelimeyle sorulan 1 soru düzeldi, zamanlı sorular 1.0 → 0.9 düştü. Asıl aday vektör arama.
- `context-pack` not dizininin (`--index`) varsayılan açık olması: token %10'dan fazla arttı, zor sette 2 vaka kaybetti.
- Eşit standartlarda kart başlığını da saymak: yanlış enjeksiyon 1 → 2.
- Başlangıç notlarına `description` eklemek: Companion notlarını sıradan sorgulara sokardı.
- `projects/identity.py` ve `runtime/path_safety.py` içindeki çağrılmayan koruyucu fonksiyonları silmek: başka depo içe aktarıyor olabilir.

## Açık konular

- `recall-probe` soruları var olan kayıtlardan seçildi (kolay); zor soru eklemek
  sahibin kararı.
- `map` profilinde ajanın doğru konu notunu kendiliğinden açıp açmadığı ölçülmedi.
- Canlı doğrulanmayanlar: alt klasörde gerçek oturum, fiziksel Ctrl+Alt+B.
- Luna (Hermes) kotası açılınca etiketli sette ölçülecek.
- Codex çift hook uyarısı sürüyor: `config.toml`'daki girdi başka bir aracın; taşımak sahibin kararı.
- `kur.ps1` yalnız Windows; başka sistemde üç adım elle.

Daha eski kayıtlar: `git show 7f3e2ed:NEXT.md`.
