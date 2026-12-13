---
title: Standart: 3D Model
type: standard
project: roblox-ui
domain: 3d
scope: shared
tags:
  - 3d
  - blockbench
  - model
---

# Standart: 3D Model

Blockbench ile hazırlanan oyun modelleri için poligon, doku ve pivot kartı.

## Teknikler

- Parçalar mantıksal kemik gruplarına ayrılır; animasyon pivotu eklem noktasına konur.

## Kaçınılacaklar

- Görünmeyen iç yüzleri silinmemiş kutu modeller.
- Tek modelde birden fazla doku atlası kullanmak.

## Kontrol Listesi

- [ ] Model toplamda 2000 üçgenin altında kalıyor.
- [ ] Doku atlası 256x256 piksel ve tek dosya.
- [ ] Kök pivot modelin taban merkezinde duruyor.
