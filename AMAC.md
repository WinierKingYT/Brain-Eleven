# Brain-Eleven'ın amacı

Projenin pusulası. Her ajan işe başlamadan önce okur. Nasıl yapılacağı [CLAUDE.md](CLAUDE.md)'de,
sıradaki işler [NEXT.md](NEXT.md)'de. Bir iş bu sayfaya uymuyorsa yapılmaz.

## Ne için var

Brain-Eleven, Eleven'ın ve ajanlarının ortak hafızasıdır. Eleven'ın fikirleri, konseptleri, stili,
işleri ve kişisel notları ile ajanların öğrendikleri, kararları ve iş sonuçları burada durur.

En çok ajanlar kullanır; notların çoğunu, Eleven'ın söylediklerini de, ajanlar yazar.

## Hedef

Ajan, Eleven'a tekrar sormadan onun istediği gibi iş çıkarsın. İşe yaradığını şunlar gösterir:

- Verilen notlar gerçekten kullanılıyor (`rapor --ozet`, "Mesajda verilen not" satırı).
- Eleven aynı şeyi ikinci kez anlatmak zorunda kalmıyor.
- Ajanlar aynı hatayı tekrarlamıyor.

Son ikisi henüz ölçülmüyor. Test, PR ya da özellik sayısı başarı ölçüsü değildir.

## Not ilkeleri

1. **Serbest yaz, geri alınabilir olsun.** Ajanlar notları yazar, düzeltir, birleştirir ve siler; her
   değişiklik geri alınabilmelidir. *Bugünkü durum: ajanların
   değişiklikleri `note-restore` ile geri alınır (2.8.0); Obsidian'da elle yapılanlar da geri alınır (2.24.0).*
2. **Kimin sözü olduğu belli olsun.** Not, Eleven'ın kararı mı, Eleven'ın fikri mi, yoksa ajanın
   çıkarımı mı, bunu söyler. Notu ajanın yazması bunu değiştirmez. Çelişkide Eleven'ın kararı geçerlidir;
   fikir iş emri değildir. *Bugünkü durum: notun `soz` alanı bunu
   söyler (2.9.0); eski notlarda ve alan yazılmayan notlarda belirtilmemiştir.*
3. **Açık, gizli denmedikçe.** Notlar ajanlara açıktır. Eleven'ın "gizli kalsın" dediği not
   `visibility: private` olur.

## Kendi kendine gelişme

Eleven çoğu zaman geliştirmenin başında olmayacak. Düzenli çalışan ajan:

1. Gerçek kullanım verisine bakar (`rapor`, `doctor`) ve en büyük sorunu seçer.
2. Beklediği sonucu işe başlamadan yazar.
3. Haftada en fazla 2-3 PR açar. Uğraşmaya değer bir sorun yoksa PR açmaz; bu da geçerli bir sonuçtur.
4. Sonraki turda sonucu ölçer, işe yaramayanı geri alır.

Kodu yazan ajan kendi işini tek başına onaylamaz; başka bir ajan inceler. Her PR üç sade Türkçe
cümleyle başlar: ne değişti, neden, Eleven'a etkisi ne.

## Sınırlar

- Şifre ve gizli anahtar girmez.
- Büyük dosyalar (model, video, kod) kendi yerinde kalır; burada ne olduğu, neden yapıldığı ve
  nerede durduğu yazar.
- Ajanlara iş dağıtmak ve bu döngüyü çalıştırmak 11 Orchestration'ın işidir, Brain'in değil.

Bu sayfa yalnız Eleven'ın onayıyla değişir.
