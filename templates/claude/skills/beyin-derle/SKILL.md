---
name: beyin-derle
description: Aynı konuda biriken öğrenimleri (`compile-candidates` ≥ 8 ders) yeniden kullanılabilir tek bir derleme kontrol listesine (`Bilgi/Derlemeler/<slug>.md`) dönüştürmek gerektiğinde kullan.
---

# Beyin Derle (v2)

Amaç: Dağınık ders notlarını tek, okunur ve uygulanabilir bir kontrol listesinde toplamak; tek seferlik olay ayrıntılarını atıp kalıcı kuralları kaynak `[[wikilink]]` atıflarıyla korumak. Tüm yazımlar Brain-Eleven CLI üzerinden yapılır (`{{VAULT_PATH}}`).

```text
"{{PYTHON}}" -m brain_eleven --vault "{{VAULT_PATH}}" <komut>
```

## Adımlar

1. **Adayları gör:**
   `compile-candidates --json` (veya `--project "<Proje>" --min 8 --json`).
2. **Dersleri hazırla:**
   `compile-prepare --tag "<etiket>" --project "<Proje>" --json` (veya `--cluster "<küme>"`).
   En yeni dersler yaklaşık 6.000 token bütçesiyle gelir; bütçeyi aşan en eski dersler `omitted` listesinde görünür.
3. **Derleme Markdown dosyasını yaz:**
   - Frontmatter'a `title`, `sources: ["[[<ders-yolu>]]", ...]` ekle.
   - Yalnızca **yeniden kullanılabilir kuralları** seç; her kuralı kısa bir **kontrol listesi (`- [ ] ...`)** maddesi yap.
   - Her maddenin yanına dayandığı ders notunun `[[<ders-yolu>]]` bağlantısını koy.
   - Tek seferlik hata kayıtlarını, dosya yollarını veya geçici ayrıntıları ele.
4. **Doğrula ve uygula:**
   `compile-apply --tag "<etiket>" --file "<hazırlanan-dosya.md>" --project "<Proje>"`
   Komut `Bilgi/Derlemeler/<slug>.md` notunu oluşturur veya günceller ve her kaynak derse `compiled_into` yazar.
   Derleme yeterince olgunlaşırsa `standard-init` ile standart kartına yükseltip geri bağlayabilirsin.
