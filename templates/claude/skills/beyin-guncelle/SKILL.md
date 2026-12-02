---
name: beyin-guncelle
description: Brain-Eleven kod reposunu güncellemek, güncel olup olmadığını kontrol etmek ya da son güncellemeyi geri almak istendiğinde kullan ("beynimi güncelle", "yeni sürüm var mı", "güncellemeyi geri al").
---

# Beyin güncelle (v2)

Brain-Eleven kod reposu (`{{REPO_PATH}}`) ve Obsidian kasan (`{{VAULT_PATH}}`)
ayrıdır. Kodu güncellemek kasadaki Markdown notlarına kesinlikle dokunmaz.
Çekirdek yalnız Python standart kütüphanesini kullanır; ek paket kurulumu yok.

## Kontrol

```text
git -C "{{REPO_PATH}}" fetch origin v2
git -C "{{REPO_PATH}}" log --oneline HEAD..origin/v2
```

Çıktı boşsa güncel; değilse gelecek değişiklikleri kullanıcıya özetle.

## Güncelle

1. `git -C "{{REPO_PATH}}" status --porcelain --untracked-files=no` temiz olmalı.
   Değilse dur ve kullanıcıya göster.
2. Geri alma için mevcut commit'i not et: `git -C "{{REPO_PATH}}" rev-parse HEAD`.
3. `git -C "{{REPO_PATH}}" pull --ff-only origin <aktif-dal>`.
   Hızlı ileri olmuyorsa dur ve kullanıcıya bildir.
4. Hook ve skill şablonlarını yenile:
   `"{{PYTHON}}" -m brain_eleven --vault "{{VAULT_PATH}}" install`
5. İndeksi ve sağlığı doğrula:
   `"{{PYTHON}}" -m brain_eleven --vault "{{VAULT_PATH}}" sync`
   `"{{PYTHON}}" -m brain_eleven --vault "{{VAULT_PATH}}" doctor` → `READY` olmalı.
   (Windows'ta 1–5 yerine tek komut: `powershell -ExecutionPolicy Bypass -File "{{REPO_PATH}}/kur.ps1" -Kasa "{{VAULT_PATH}}" -Guncelle`.)

## Geri al

```text
git -C "{{REPO_PATH}}" checkout <eski-commit>
"{{PYTHON}}" -m brain_eleven --vault "{{VAULT_PATH}}" install
"{{PYTHON}}" -m brain_eleven --vault "{{VAULT_PATH}}" doctor
```

## Kurallar

- `reset --hard`, `clean`, force push yok.
- Güncelleme kasa notlarına dokunmaz; sorun çıkarsa dur ve geri alma komutunu ver.
