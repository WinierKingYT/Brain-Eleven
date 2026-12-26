---
name: beyin-maden
description: Biten uzun oturumlardan (oturum madenciliği kuyruğu) kalıcı kararları, dersleri, hataları ve açık soruları kanıta dayalı olarak çıkarıp Brain-Eleven kasasına işlemek gerektiğinde kullan.
---

# Beyin Maden (v2)

Amaç: Tamamlanan oturum transkriptlerinden gürültü ve sır üretmeden yalnızca kanıtlı, tekrar kullanılabilir öğrenimleri çıkarmaktır (`{{VAULT_PATH}}`).

```text
"{{PYTHON}}" -m brain_eleven --vault "{{VAULT_PATH}}" <komut>
```

## İş Akışı

1. **Özeti hazırla:**
   `mine prepare --next --client <istemci> --json` (veya `--job <job_id> --client <istemci> --json`).
   Komut ham araç çıktılarını, dosya içeriklerini ve olası sırları eler; yaklaşık 6.000 token sınırı içinde güvenli bir özet döndürür. Müşteri projelerinde (`--client-project`) `free:` ön ekli istemcilere özet hazırlanmaz ve reddedilir.
2. **En fazla 5 öğe çıkar (sabit JSON şeması):**
   ```json
   [
     {
       "kind": "decision | lesson | mistake | question | technique",
       "title": "Kısa ve net başlık",
       "body": "En fazla 600 karakter kalıcı özet veya soru",
       "project": "<proje-adı veya boş>",
       "evidence": "Özette birebir geçen en fazla 200 karakter alıntı",
       "confidence": "low | medium | high",
       "soz": "eleven-karar | eleven-fikir | ajan",
       "scope": "project | shared"
     }
   ]
   ```
   - `evidence` alanı `mine prepare` çıktısından birebir alıntı olmalıdır; tahmine dayalı kanıt yazma.
   - `soz`: kararı ya da fikri Eleven söylediyse `eleven-karar` / `eleven-fikir`, ajan söylediyse `ajan`. İlk ikisinde `evidence` bir `[Kullanıcı n]` satırından olmalı (`[Otomatik n]` Eleven'ın yazdığı değildir); değilse not `ajan` olarak yazılır (`soz_lowered`).
   - `scope`: ders, hata ya da teknik başka projede de aynen işe yarıyorsa `shared`; başlık ve gövdeyi o zaman proje adı ve dosya yolu olmadan, genel kural olarak yaz. Kanıt alıntısı da nota girer; içinde proje adı, kişi ya da yol varsa `project` yaz. Yalnız bu projenin düzenine aitse `project` (alan yoksa böyledir). Karar ve soru paylaşılmaz; müşteri projesinin dersi her durumda projede kalır.
   - Emin olmadığın çıkarımlara `low` ver (otomatik elenir).
   - İşe yarayan bir teknik `technique`; bir standarda aitse `"standard": "<slug>"` ekle: karta değil, o standardın `Denemeler.md` "Aday Farklar" bölümüne düşer (`standard-record <slug> --promote <no>` ile karta taşınır).
3. **Doğrula ve kasaya işle:**
   `mine apply --job <job_id> --file <sonuc.json> --client <istemci>`
   `--client` değeri `mine prepare` aşamasında verilen istemciyle aynı olmalıdır. Benzer not varsa otomatik `Ek Kanıt` ekler; `question` öğelerini `Açık-Sorular.md`ye yazar; günlükte tek özet satır açar.
4. **Hızlı denetim:**
   `mine report --last 10` ile son çıkarılan notları kontrol et.
