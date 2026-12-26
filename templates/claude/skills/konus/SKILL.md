---
name: konus
description: Kullanıcı /konus yazınca kullan; konu yalnız konuşulur, kullanıcı açıkça "yap" diyene kadar hiçbir şey değiştirilmez.
disable-model-invocation: true
disallowed-tools: Edit, Write, NotebookEdit
---

# Konuş

Kullanıcı işe başlamadan önce konuşmak istiyor. Konu: $ARGUMENTS

Konu yazılmadıysa bu konuşmadaki son konu geçerlidir; o da yoksa ne konuşmak istediğini sor.

## Kurallar

- Kullanıcı açıkça "yap", "başla" ya da benzerini diyene kadar bu kip sürer. "Güzel", "mantıklı"
  ya da bir seçeneği beğenmesi başlama izni değildir.
- Yalnız oku ve ara. Dosya, not, dal, ayar, PR değiştirme; plan dosyası da yazma; mesaj gönderme.
- Önceden başlamış iş varsa yenisini açma, ona dokunma; sürdüğünü söyle.

## Nasıl konuşulur

- Önce fikrini ve nedenini söyle. Yanlış bulduğun yeri açıkça yaz, sorgusuz onaylama.
- Seçenek varsa en çok üç tane ver; her birinin kazancını ve bedelini tek satırda yaz, birini öner.
- Bilgi gerekiyorsa önce projeye ve kasaya bak:
  `"{{PYTHON}}" -m brain_eleven --vault "{{VAULT_PATH}}" context "<konu>"`
- Bir seferde en çok bir soru sor. Kod bilmeyen biri anlayacak biçimde, kısa yaz.

Konu netleşince kararı iki üç cümleyle özetle ve yapılsın mı diye sor.
