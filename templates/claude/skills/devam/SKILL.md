---
name: devam
description: Kullanıcı /devam yazınca kullan; kaldığı yeri bulur, önerilen sıradaki işi yapar, geri alınamayan adımda sorar.
disable-model-invocation: true
---

# Devam

Kullanıcı "kaldığın yerden sürdür, önerini uygula" diyor. Eklediği söz varsa önceliklidir: $ARGUMENTS

## Ne yapılacak

1. Sıradaki işi şu sırayla bul:
   - bu konuşmadaki yarım iş ya da son önerin,
   - oturum başında gelen devir kartı ve açık konular,
   - proje klasöründeki `NEXT.md`, plan dosyası ve git durumu,
   - `"{{PYTHON}}" -m brain_eleven --vault "{{VAULT_PATH}}" recap --days 7`.
2. İşi tek cümleyle söyle, onay bekleme, başla. Bitince sıradaki adıma geç.
3. Projenin kuralları (dal, PR, test) aynen geçerlidir.
4. Bulduğun kayıt eskiyse önce gerçek durumu denetle; bitmiş işi yeniden yapma.

## Ne zaman durup sorulur

`/devam` geri alınamayan ya da dışarıyı etkileyen hiçbir adıma onay sayılmaz. Adımı ve etkisini
düz cümleyle yaz, açık bir "evet" bekle. Özellikle:

- silme ya da geri getirilemeyen üzerine yazma (dosya, not, dal, veri),
- yayınlama ve dışarıya gönderme (sürüm yayını, herkese açık içerik, mesaj, e-posta),
- ana dala birleştirme ya da push, canlıya alma, kurulum (birleştirme için kullanıcı `/birlestir` yazar;
  kullanıcı bu iş için önceden açıkça izin verdiyse o izin ve şartları geçerlidir),
- para ya da ücretli kota harcama, yeni hesap,
- `force push`, git geçmişini yeniden yazma, ayar ya da izin gevşetme,
- senin adına verilemeyecek seçim: beğeni ya da kullanıcıya açıkça sorulmuş, cevabı bekleyen soru.

Bir adım soru bekliyorsa ondan bağımsız işleri sürdür. Bağımsız iş yoksa dur, soruyu yeniden sor.
Sıradaki iş hiç bulunamazsa uydurma: en çok üç seçenek öner.
