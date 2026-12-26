# Brain-Eleven kullanım kılavuzu

Brain-Eleven, Claude Code ve Codex oturumlarına Obsidian kasandaki notlardan bağlam veren ve
oturumda öğrenilenleri kasaya geri yazan bir hafıza katmanıdır. Notlar kasada kalır; dizin,
kilitler ve oturum durumları kasanın dışında (`~/.brain-eleven/state/`) tutulur.

## Kurulum (Windows)

```powershell
.\kur.ps1 -Kasa "C:\Yol\Brain-Eleven-Kasa"          # yalnız Claude Code
.\kur.ps1 -Kasa "C:\Yol\Brain-Eleven-Kasa" -Codex   # Claude Code ve Codex
.\kur.ps1 -Kasa "C:\Yol\Brain-Eleven-Kasa" -Antigravity   # Claude Code ve Antigravity
```

Betik kasayı hazırlar, hook'ları ve becerileri kurar, dizini eşitler ve kısa bir durum özetiyle
biter. Özette "dikkat gerekiyor" görmek kurulumun başarısız olduğu anlamına gelmez; altında kalan
adımlar komutlarıyla yazılıdır. Codex kurduysan Codex'te `/hooks` yazıp Brain hook'larını onayla.

Güncellemek için: `.\kur.ps1 -Guncelle` (kasa yolu hatırlanır). Ya da bir oturumda "beynimi güncelle" de.

İsteğe bağlı vektör arama: Ollama kuruluysa `ollama pull bge-m3`. Model gelince kendiliğinden açılır.

## Günlük kullanım

Bir şey yapman gerekmiyor. Oturum başında hook kuralları, sahip profilini (`Companion/Core.md`),
son devir kartını ve açık konuları bağlama koyar; her mesajda ilgili notları arar. Oturum biterken
ajan kısa bir devir kartı yazar.

Ajana doğal dille söyleyebileceklerin (beceriler):

| Söyle | Beceri | Ne yapar |
|---|---|---|
| "nerede kalmıştık", "bunu kaydet", "ne biliyoruz" | `beyin` | arar, kaydeder, görev ve devir kartı yazar |
| "şunu beyne at", "gelen kutusu" | `beyin-yakala` | `Gelen/` klasöründekileri işleyip doğru yere taşır |
| "toparla" (ya da oturum başı hatırlatınca) | `beyin-toparla` | çelişen/tekrar eden kararları eskitir, hiçbir notu silmez |
| oturum başı "madencilik bekliyor" deyince | `beyin-maden` | biten uzun oturumlardan karar ve dersleri çıkarır |
| aynı konuda çok ders birikince | `beyin-derle` | dersleri tek bir kontrol listesine derler |
| "beyin çalışmıyor" | `beyin-doktor` | sorunu bulur, durumu kısa özetle anlatır |
| "beynimi güncelle" | `beyin-guncelle` | kodu günceller, gerekirse geri alır |

Kendin yazdığın kısa komutlar; Codex'te `/` yerine `$` yazılır, ör. `$devam` (ajan bunları kendiliğinden açmaz; ardına söz ekleyebilirsin,
örneğin `/konus menü nasıl olsun`):

| Komut | Ne yapar |
|---|---|
| `/devam` | kaldığı yeri bulur, önerilen işi yapar; silme, birleştirme, yayınlama ve para harcamada sorar |
| `/durum` | ne bitti, ne kaldı, sırada ne var; hiçbir şeyi değiştirmez |
| `/birlestir` | testler yeşilse ve başka bir ajan incelediyse birleştirir |
| `/konus` | yalnız konuşur; sen "yap" diyene kadar hiçbir şeyi değiştirmez |

Claude Code `/durum` ve `/konus` sırasında dosya düzenleme araçlarını kapatır; Codex'te bu yalnız talimattır.

Hızlı not: `python -m brain_eleven yakala ekle "<bağlantı, dosya ya da metin>"`. Windows'ta
`yakala kur` bunun için `Ctrl+Alt+B` kısayolu ekler.

## Günlük yedek

Kasan özel bir GitHub deposuna bağlı bir git deposuysa her gün kendiliğinden yedeklenebilir:

```powershell
python -m brain_eleven yedek ac      # aç (kapatmak için: kapat)
python -m brain_eleven yedek durum   # son yedek ne zaman, durduysa neden
python -m brain_eleven yedek simdi   # beklemeden yedekle
```

Depo özel değilse ya da bir dosyada şifre görürse göndermez, nedenini `yedek durum` yazar.

## Durumu kontrol etmek

```powershell
python -m brain_eleven doctor --ozet   # hazır mı, yapılacaklar
python -m brain_eleven rapor --ozet    # son 7 günün raporu (hook'lar, standartlar, notlar, bakım)
```

`rapor`'un "Ölçüm verisi" satırı, arama ayarlarını gerçek notlarla yeniden ölçmek için yeterli veri
birikip birikmediğini söyler (50 gerçek not, 20 gerçek soru; tahmini eşik).

## Kasa düzeni

- `Companion/` — sahip profili (`Core.md`), kurallar, son oturumlar, açık konular
- `Projeler/<proje>/` — projeye özel notlar, kurallar ve harita
- `Bilgi/` — projelerden bağımsız kavramlar, bağlantılar ve standartlar
- `Görevler/`, `Sonuçlar/`, `Günlük/` — görevler, iş makbuzları, günlük özet
- `Gelen/` — hızlı yakalananlar; `Arşiv/` — eskiyen bölümler

Notları Obsidian'da serbestçe düzenleyebilirsin; dizin bir sonraki oturumda ya da `sync` ile güncellenir.
Ajanlar notları düzeltip silebilir; eski hâli kasanın dışında saklanır. "Şu notu geri al" ya da "silinen notları göster" demen yeter. Son 20 sürüm hep durur, daha eskilerden günde biri 180 gün kalır, silinen notun son hâli hiç atılmaz. Obsidian'da kendi elinle sildiğin ya da değiştirdiğin not da geri gelir; art arda yaptığın değişikliklerin hepsi değil, Brain-Eleven'ın son gördüğü hâl saklanır.

Notun `soz` alanı kimin sözü olduğunu söyler: `eleven-karar` (senin kararın), `eleven-fikir` (senin fikrin, iş emri değil), `ajan` (ajanın çıkarımı). Ajanlar yazar; yanlışsa Obsidian'da düzelt ya da "bu benim kararım" de. Bir ajan notu senin kararının yerine geçemez; ajan kararının kendisini düzeltir ya da silerse uyarı alır ve eski hâli geri gelebilir.

Frontmatter'ına `visibility: private` yazdığın not aramaya ve oturum bağlamına girmez, MCP ile de okunamaz.

## Kasayı taşımak

Kasa klasörünü taşıdıysan ya da adını değiştirdiysen yeni yerde kurulumu bir kez çalıştır:

```powershell
python -m brain_eleven --vault D:\Yeni\Brain-Eleven-Kasa install --client claude --client codex
```

Eski yere bağlı hook'lar ve beceriler yeni yere geçer (iki kez çalışmaz), kayıtlı projeler de taşınır.
Kasa bulunamazsa hook'lar sessiz kalır ama `doctor --ozet` "Son hook: kasayı bulamadı" der ve bu komutu gösterir.

## Bir proje eklemek

```powershell
python -m brain_eleven project add C:\Yol\Proje --label proje-adi
```

Kayıt şart değil: oturum klasörünün adı kasadaki `Projeler/<ad>` ile eşleşirse proje yine bulunur.

```powershell
python -m brain_eleven project liste --ozet           # kayıtlı klasörler ve adları
python -m brain_eleven project arsivle C:\Yol\Proje   # klasör artık bu projeye bağlanmaz
python -m brain_eleven project geri-al C:\Yol\Proje   # yeniden bağlar (project add de bağlar)
python -m brain_eleven project tasi C:\Eski\Proje C:\Yeni\Proje   # klasörü taşıdıysan kaydı yeni yere aktarır
```

## Kaldırmak

`python -m brain_eleven uninstall` yalnız Brain hook'larını ve değiştirmediğin becerileri kaldırır;
kasadaki notlara dokunmaz.
