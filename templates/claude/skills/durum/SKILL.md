---
name: durum
description: Kullanıcı /durum yazınca kullan; ne bitti, ne kaldı, sırada ne var sade dille anlatır, hiçbir şeyi değiştirmez.
disable-model-invocation: true
disallowed-tools: Edit, Write, NotebookEdit
---

# Durum

Kullanıcı projenin nerede olduğunu soruyor. Sorduğu özel konu varsa ona odaklan: $ARGUMENTS

Yalnız oku: dosya, not, dal ya da ayar değiştirme; işe başlama.

## Nereden bakılır

- Bu konuşma, devir kartı ve açık konular.
- Projedeki `NEXT.md` ya da plan dosyası, `git status`, son commit'ler, açık PR'lar ve testleri.
- `"{{PYTHON}}" -m brain_eleven --vault "{{VAULT_PATH}}" recap --days 7`

Kayıt ile gerçek durum ayrılırsa gerçek durumu yaz, farkı söyle. Bakamadığın şeyi "bilmiyorum" diye belirt.

## Cevap

İlk satır tek cümlelik sonuç: proje şu an çalışıyor mu, nerede. Sonra kısa başlıklar:

- **Bitti:** son işler, kullanıcıya ne kazandırdığıyla.
- **Kaldı:** yarım işler ve engeller.
- **Sırada:** önerin ve nedeni.
- **Senden beklenen:** onun kararı ya da yapacağı şey; yoksa bu başlığı yazma.

En çok 15 satır. Kod bilmeyen biri anlayacak biçimde yaz; övme, yüzde uydurma.
