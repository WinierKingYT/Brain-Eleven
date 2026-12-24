---
name: beyin-toparla
description: Kasada haftalık toparlama gerektiğinde (SessionStart "Toparlama 7 gündür yapılmadı" dediğinde ya da çelişen, tekrar eden kararlar birikince) kullan; eski kararı eskitir, yenisine bağlar, hiçbir notu silmez.
---

# Beyin Toparla (v2)

Amaç: Son günlerin oturum özetlerini, maden notlarını, açık soruları ve kararları karşılaştırıp çelişenleri ve tekrarları düzeltmek. Tüm yazımlar Brain-Eleven CLI üzerinden yapılır (`{{VAULT_PATH}}`).

```text
"{{PYTHON}}" -m brain_eleven --vault "{{VAULT_PATH}}" <komut>
```

## Adımlar

1. **Paketi hazırla:** `dream prepare --project "<Proje>" --days 7`
   Çıktıda `packet` (oturum bölümleri, açık sorular, kararlar) ve `candidates` (olası çelişki, tekrar, bağlantısız not, kırık link) var. Bu bir aday listesi, kesin karar değil.
2. **Her aday için karar ver ve JSON yaz:** `{"project": "<Proje>", "items": [...]}`. Her madde:
   - `action`: `ekle` | `guncelle` | `birlestir` | `eskit` | `dokunma`
   - `target`: notun yolu (`ekle` için `path` + `content` + `soz`: `eleven-karar` | `eleven-fikir` | `ajan`)
   - `new`: `eskit` ve `birlestir` için yerine geçen notun yolu
   - `append`: `guncelle` için eklenecek metin (`soz` yazmazsan ek ajanın çıkarımı sayılır; Eleven'ın kararı başka türden bir nota eklenmez, `ekle` ile kendi notunu aç)
   - `reason`: kısa gerekçe
   - `quote`: hedef ya da yeni nottan birebir alıntı (`dokunma` hariç zorunlu)
   Emin değilsen `dokunma` seç. `soz: eleven-karar` olan not yalnız başka bir `eleven-karar` notuyla eskir; değilse madde atlanır (`eleven_karari`).
3. **Uygula:** `dream apply "<plan.json>" --project "<Proje>"`
   `eskit`/`birlestir` eski notu `validity: rejected` yapar, yeni nota `yerine: [[eski]]` yazar; not silinmez, taşınmaz. Bir çalıştırmada en fazla 10 not eskir, fazlası `deferred` listesinde sonraki çalıştırmaya kalır. Geçersiz plan hiçbir şey yazmadan reddedilir.
