---
name: beyin-doktor
description: Brain-Eleven v2 çalışmıyor gibi göründüğünde kullan — bağlam gelmiyor, arama bulmuyor, kasa senkron değil veya hook hatası görünüyor.
---

# Beyin doktoru (v2)

Önce ölç, sonra düzelt. Komut öneki:

```text
"{{PYTHON}}" -m brain_eleven --vault "{{VAULT_PATH}}" <komut>
```

## 1. Teşhis

`doctor` çalıştır ve JSON çıktısını oku. `status: READY` ise kasa, SQLite
indeksi, hook'lar ve skill'ler sağlamdır.

Sahibine durumu anlatırken `doctor --ozet` kullan: birkaç satırlık Türkçe özet
ve yapması gereken adımlar, komutlarıyla.

| Bulgu | Anlamı | Çözüm |
|---|---|---|
| Kasa klasörleri eksik | Kasa başlatılmamış | `init-vault "{{VAULT_PATH}}"` |
| İndeks güncel değil / eksik | Değişen notlar indekslenmemiş | `sync` (gerekirse `sync --force`) |
| `clients.claude.configured: false` | Hook kurulu değil veya değişmiş | `install` (kullanıcıya hook güven onayını hatırlat) |
| Kırık `[[bağlantı]]` uyarıları | Hedef not taşınmış/silinmiş | İlgili nottaki bağlantıyı `note-read` + `note-edit` ile güncelle |
| `Last-Session.md` / `Threads.md` > 3000 kr. | Companion notları büyümüş | `companion-compact` (açık konular kalır; bitenlere önce `**Durum:** kapandı` yaz) |
| Çakışan/bayat taslak notlar | Aynı konuda çift not veya eski taslak | Birleştir veya eski nota `validity: rejected` ekle |

## 2. Arama ve Bağlam Testi

- `context "<soru>" --project "<Proje>"` ile aramanın doğru notları bulduğunu
  doğrula.
- Bir not mesajda gelmediyse `doctor --mesaj "<mesaj>" --project "<Proje>"`: adayları ve gelmeme nedenini söyler, hiçbir şey yazmaz.
- `recall-probe` ile oturum başı ve istem anı bağlam kapsamını ölç.
- `measure` ile kasa boyutlarını ve son hook gecikmesini gör.

## Kurallar

- Kasa dışı durum klasörünü (`~/.brain-eleven/state/`) elle silme; gerekirse
  yalnız `sync --force` ile `index.sqlite` yeniden kurulabilir.
- Kasa notlarını her zaman `note-read` + `note-edit` ile düzenle.
