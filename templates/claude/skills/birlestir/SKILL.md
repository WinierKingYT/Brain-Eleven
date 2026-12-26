---
name: birlestir
description: Kullanıcı /birlestir yazınca kullan; testler yeşilse ve başka bir ajan incelediyse PR'ı birleştirir, değilse nedenini söyler.
disable-model-invocation: true
---

# Birleştir

Kullanıcı bu işin birleştirilmesini istiyor. Hangi PR olduğunu ya da ek isteğini yazdıysa: $ARGUMENTS

## Adımlar

1. **PR'ı bul.** Verilen numara, yoksa bu konuşmanın ya da çalışılan dalın PR'ı. PR yoksa projenin
   kurallarına göre commit, push ve PR yap; yalnız bu işin dosyalarını ekle. Birden çok aday varsa sor.
   PR varken yerelde commit'lenmemiş ya da itilmemiş iş kaldıysa önce onu PR'a kat.
2. **Testler.** PR'ın son commit'indeki bütün kontroller bitmiş ve başarılı olmalı. Sürüyorsa bekle.
   Hiç kontrol yoksa projenin testlerini kendin çalıştır ve bunu söyle; test de yoksa dur, sor.
3. **İnceleme.** Kodu yazmamış bir ajan son commit'e bakıp "birleştir" demiş olmalı. Demediyse taze
   bağlamlı bir ajana incelet; `/birlestir` bu ajanı çalıştırma iznidir. Kendi işini kendin onaylama.
4. **Birleştir.** İncelenen commit değişmediyse projenin birleştirme biçimiyle birleştir
   (`gh pr merge --match-head-commit <commit>`), sonra birleştiğini doğrula.

## Birleştirme yok

- Test kırmızı, çakışma var, inceleme "düzelt" dedi: önce düzelt, sonra 2. adımdan yeniden başla.
  Düzeltme işin kapsamını değiştiriyorsa ya da ikinci denemede de olmadıysa dur, nedenini yaz.
- Testi, incelemeyi ya da dal korumasını atlama, gevşetme; `force push` yok.
- Dal silme, sürüm yayınlama ve kurulum bu komuta dahil değildir.

Bitince tek cümle: ne birleşti, kullanıcı için ne değişti, kurulum gerekiyor mu.

Proje notlarının yeri: `{{VAULT_PATH}}` (kaydı `beyin` becerisiyle yaz).
