---
name: beyin
description: '"nerede kalmıştık", "bunu kaydet", "ne biliyoruz", "son işler", "yeni proje başlat", genel bilgi ya da devir kartı yazmak gerektiğinde kullan (Brain-Eleven v2 Obsidian kasası protokolü).'
---

# Beyin (v2)

Brain-Eleven v2 kasası (`{{VAULT_PATH}}`) tek doğru kaynaktır; notları doğrudan
ajan yazar, onay kuyruğu yoktur. **Kasaya asla doğrudan dosya yazma/düzenleme;**
her zaman aşağıdaki kilitli ve hash kontrollü CLI komutlarını kullan:

```text
"{{PYTHON}}" -m brain_eleven --vault "{{VAULT_PATH}}" <komut>
```

## Hızlı Başvuru

| Ne zaman | Komut / Yol |
|---|---|
| Arama ("X hakkında ne biliyoruz?") | `context "<sorgu>" --project "<Proje>"` |
| Not oku (hash al) | `note-read "<kasa-göreli-yol.md>"` |
| Yeni not oluştur | `note-create "<yol.md>" --content "<metin>" --frontmatter '{"type":...}'` |
| Var olan notu düzenle | `note-edit "<yol.md>" --expected-hash "<sha256>" --append "<metin>"` |
| Son işler özeti | `recap --days 7` (veya `--project "<Proje>"`) |
| İş sonucu kaydı (receipt) | `receipt "<ne bitti>" --next "<sıradaki>" --source <göreli/yol> --client claude` |
| Olgunlaşmamış öğrenim | `learn "<Başlık>" "<kısa öğrenim>" --project "<Proje>" --tag <etiket>` |
| Yeni proje başlat | `project add "<klasör>" --label "<ad>" --konu "<ne yapılacak>" --benzer "<eski proje>"` |
| Kasa indeksini yenile | `sync` |
| Companion arşivleme | `companion-compact` |

## Ajan Yazım Protokolü

1. **Oturum sonu ve sıkıştırma öncesi (`PreCompact`) devir kartı:**
   Aktif bir projedeysen `Projeler/<proje>/Last-Session.md`, proje dışı bir
   oturumdaysan `Companion/Last-Session.md` dosyasını `note-read` ile okuyup
   hash'ini al (dosya yoksa `note-create` ile aç), ardından `note-edit --append`
   ile en alta tarihli kısa bir devir kartı ekle (`SessionStart` sondan okuyup
   gerekirse otomatik `Arşiv/`'e sıkıştırır):
   - `## YYYY-MM-DD · <Proje>`
   - Nerede kalındı, ne yapıldı, açık risk/engel, sıradaki adım.
   - `**Karar:** <verilen karar>` ve `**Açık:** <bekleyen konu>` (varsa, her biri ayrı satır;
     kart arşive giderken `Kararlar.md` ve `Threads.md`'ye kopyalanır). Kartın kararları tek
     kişininse `**Söz:** eleven-karar` gibi bir satır ekle.
2. **Açık konular (`Threads.md`):**
   Proje özelindeki takipleri `Projeler/<proje>/Threads.md`, projeler arası
   konuları `Companion/Threads.md` sonuna ekle; kapanan konunun durumunu
   kapandı yap (başlığın altına tek başına `**Durum:** kapandı`; başlıksız listede `- [x]`). Dosya 3.000 karakteri aşınca `SessionStart` ya da
   `companion-compact` yalnız kapananları arşivler. Yeni açık işi
   `## Kapananlar` altına ekleme. Eskiden arşive giden açık konular:
   `companion-compact --kurtar` listeler, `--uygula` ekle, geri koyar. Önce listeyi oku: sonradan
   düzenlenmiş konu yeniden görünebilir.
3. **Seni tanıma ve kurallar (`Companion/Core.md`, `Companion/Kurallar.md`, `Projeler/<proje>/Kurallar.md`):**
   - Sahip seni düzelttiğinde (`"böyle değil, şöyle yap"`) ilgili `Kurallar.md`
     dosyasına `- **kural:** … **neden:** …` satırını `note-read` + `note-edit`
     ile ekle.
   - Sahip kendisi hakkında kalıcı tercih paylaştığında `Companion/Core.md`
     notunu güncelle.
4. **Proje notları (`Projeler/<proje>/`):**
   Yeni projede eski projelere (`Projeler/` klasörleri) bak, benzeyeni `--benzer` ile ver (birden
   çok olabilir, yoksa yazma; yanlış adda komut bilinenleri yazar). Komut eski karar, stil ve hatalardan
   `Projeler/<ad>/Başlangıç.md` yazar: işe başlamadan oku, ilgisiz satırı sil.
   Proje mimarisi ve önemli kararları `Projeler/<proje>/<konu>.md` altına yaz
   (`frontmatter`: `project: <proje>`, `type: decision`).
5. **Genel bilgi (`Bilgi/Kavramlar/`, `Bilgi/Bağlantılar/`, `Bilgi/index.md`):**
   Projeden bağımsız, başka projelerde de işine yarayacak desenleri
   `Bilgi/Kavramlar/<konu>.md` altına yaz; henüz taslak öğrenimler için
   `learn` komutunu kullan. `note-create` veya `learn` çıktısı `SIMILAR_EXISTS`
   döndürürse aynı konuda ikinci not açma: aday notu `note-read` + `note-edit`
   ile güncelle; konu gerçekten farklıysa `--new` bayrağıyla yeni notu aç.
6. **İş sonucu (`receipt`):**
   Anlamlı bir iş bittiğinde (`PR açıldı`, `hata çözüldü`, `aşama bitti`)
   `receipt` çalıştır. Kaynaklarda göreli yol, URL, commit id veya `#numara`
   kullan; tam dosya yolu yazma.
7. **Model karnesi ve Skill neden notu:**
   - Tekrarlayan model hatası dersi için `type: model_card`, `topic: Model karnesi - <model>`
     frontmatter'lı not oluştur (oturum ve alt ajan başında otomatik verilir).
   - Skill düzeltmesi için `topic: Skill - <skill adı>` notu yaz (o skill
     açılınca bağlama eklenir).
8. **Kalite Standartları (`Bilgi/Standartlar/<ad>/`):**
   - Hook özü vermediyse `standard-load --project <p>` (tam kart: `note-read Bilgi/Standartlar/<slug>/Kart.md`).
   - Kartta `paths` varsa projede `standard-rules --project-dir <proje> --exclude` dosya türüne bağlı kural üretir; Codex için `--format agents` AGENTS.md bloğunu basar.
   - Yeni standart açmak: `standard-init "<Ad>" --domain "<Alan>" --reference "<Yol/URL>"`
   - Örnekten öğrenmek (model, çizim, bileşen, arayüz): örneği ölç; oran, sayı, açı, renk sayısı ve sırayı Teknikler'e yaz, örneğin kendi içeriğini yazma. Birden çok örnek varsa hepsinde aynı kalanı al. Kural ve sayı ilk cümlede dursun: sonraki ajana yalnız o gider. Kartı 2.000 karakterlik öze sığdır.
   - Beğeni (görsel, arayüz, metin): Eleven beğendiğini ya da beğenmediğini söyleyince `standard-record <slug> --outcome "<ne oldu>" --source "<işin adı>" --verdict begendi|begenmedi`. Nedenini o söylediyse `--reason "<onun sözü>" --soz eleven-fikir`; söylemediyse ya boş bırak ya da tahminini `--soz` olmadan yaz, kart onu "ajanın tahmini" diye ayırır. Bu türün kartı yoksa önce `standard-init` ile iki üç ayırt edici etiketle aç. Tek beğeniden teknik ya da kontrol maddesi yazma.
   - Deneme sonucu ve fark kaydetmek: `standard-record <slug> --outcome "<sonuç>" --mode with_card --tokens <sayı> --turns <tur> --diff-note "<fark>"` (`--source "<kaynak>"`; eski bir farkın yerine geçiyorsa `--supersedes <no>`, eskisi `Denemeler.md`'ye taşınır). Aday farkı karta almak: `standard-record <slug> --promote <no>`. Satır `[aas-… v1]` gibi bir kimlikle başlıyorsa numara yerine kimliği ve okuduğun satırın SHA-256 özetini ver: `--promote "aas-… v1" --expected-hash <özet>` (`--supersedes` için de aynı); satır değiştiyse komut reddeder, yeniden oku. `standard-list --json` kartın `tools` listesini (araç yolu + tek satır açıklama) verir.

## Kimin Sözü (`soz`)

Karar ve bilgi notunda (`note-create`, `learn`) `--soz <değer>` yaz:

- `eleven-karar`: Eleven'ın (kasanın sahibi) açıkça verdiği karar ya da onayladığı seçenek.
- `eleven-fikir`: Eleven'ın söylediği ama karar vermediği fikir. İş emri değildir, uygulamadan önce sor.
- `ajan`: senin çıkarımın, bulgun ya da önerin.

Emin değilsen `eleven-karar` yazma. Notu senin yazman değeri değiştirmez: söz kiminse odur.
Bağlamda not başlığının yanında görünür; çelişkide Eleven'ın kararına uy. Onun kararını
yalnız yeni bir `eleven-karar` notu (`--yerine`) aramadan kaldırır. Fikri karara dönerse
`note-edit --frontmatter '{"soz":"eleven-karar"}'`. Etiketi seninkinden farklı bir nota ek
yaparken ekin sonuna `- Söz: ajanın çıkarımı` satırı koy (`learn` bunu kendisi yapar).

## Düzeltme ve Gizlilik

- Notları serbestçe düzelt, birleştir, sil; eski hâli kendiliğinden saklanır.
  Silmek: `note-delete "<yol.md>" --expected-hash "<sha256>" --reason "<neden>"`
  (dönen `backlinks` notlarındaki bağlantıları düzelt).
  Geri almak: `note-history "<yol.md>"`, sonra `note-restore "<yol.md>" --version "<sürüm>"`;
  sürüm yazılmazsa son hâl gelir. Yolsuz `note-history` silinen notları listeler.
- Yanlış veya eskimiş bir notu `note-read` + `note-edit` ile düzelt ya da
  frontmatter'ına `"validity": "rejected"` yaz; bağlama bir daha girmez.
- Tek projede kilitli (`scope: project`) ders her projede geçerliyse başlık ve metnini genelleştir, sonra
  `note-edit --frontmatter '{"scope":"shared"}'`. Müşteri projesinin dersini açma, metnini paylaşılan nota ekleme (`--new` ile kendi notunu aç).
- Bağlama ve aramaya hiç girmemesi gereken özel notlara `"visibility": "private"`
  ekle.
- Sır, parola, token, özel anahtar veya tam yerel dosya yolu asla yazma (yazıcı
  otomatik reddeder).
- Sorun yaşarsan `beyin-doktor` skill'ini kullan.
