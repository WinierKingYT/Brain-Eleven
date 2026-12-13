---
title: Standart: Roblox Sahne UI
type: standard
project: roblox-ui
scope: shared
tags:
  - roblox
  - ui
---

# Standart: Roblox Sahne UI

Roblox arayüzlerinde ölçekleme, kontrast ve güvenli dokunma alanı kontrol listesi.

## Teknikler

- Konum ve boyut için Offset yerine Scale kullanılır; oran UIAspectRatioConstraint ile kilitlenir.

## Kaçınılacaklar

- Sabit piksel Offset ile yerleştirilmiş tam ekran paneller.
- Koyu lacivert üstüne koyu gri metin gibi düşük kontrastlı etiketler.

## Kontrol Listesi

- [ ] Her düğme en az 48 piksel dokunma hedefine sahip.
- [ ] Metin ile arka plan arasında en az 4.5:1 kontrast oranı var.
- [ ] Arayüz 720p telefon ve 1440p masaüstü ekranda kırpılmadan görünüyor.
