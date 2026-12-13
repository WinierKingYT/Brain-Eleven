# Durum ve sıradaki işler

Tek durum dosyası. Her oturum sonunda en üste 2–3 satır eklenir; eskiyen
satırlar silinir. Kontrat, rapor ya da inceleme dosyası açılmaz.

## Eleven'a kalanlar

- Codex: `install --client codex`, sonra Codex'te `/hooks` ile Brain hook'larını onayla (B12).
- AI Asset Studio: kartlara `paths` ekle, `standard-rules --exclude` çalıştır (B5).
- `ollama pull bge-m3`, sonra `embed enable --auto`, ardından vektör açık sınav (B6).
- Gerçek kasa yolu (`~/.brain-eleven/vault.json`): Görev 6-7 ağırlıkları gerçek veriyle yeniden ölçülecek.
- Kasada birkaç hafta veri birikince ilk `dream prepare` / `beyin-toparla` (B8).

## Şu an (2026-12-13)

- **Geliştirme — hızlı oturum başı (B15):** neden: SessionStart ve her SubagentStart model karnesini bulmak için kasadaki bütün notları okuyordu; 3.000 notlu kasada SubagentStart ~430 ms, SessionStart ~700 ms. Artık indeks aday notları veriyor (`model_card` türü ya da başlıkta "model karnesi"), yalnız onlar okunuyor; son kontrol yine dosyanın kendisinde. İndeks yoksa eski tarama. Ölçüm (3.000 not): SubagentStart `430 → 9 ms`, SessionStart `~700 → ~310 ms`; karne metni iki yolda birebir aynı (test). `MODEL_CARDS_FROM_INDEX` bayrağı.
- **Geliştirme — örtük eski sürüm (B14):** neden: aynı başlıklı iki karar notu (`yerine` bağı olmadan, elle ya da `--new` ile yazılmış) hook'ta yan yana çıkıyordu; zor setin `update` vakalarında hook eski ve yeni değeri birlikte veriyordu (ör. kapak 1280x720 ve 1920x1080), ajan hangisinin güncel olduğunu bilemiyordu. Aynı klasör + aynı proje + aynı tür (yalnız `decision`/`learning`) + aynı başlık ve frontmatter tarihi (`updated_at`/`created_at`/`date`; dosya saati asla) kesin daha yeni not varsa eskisi `yerine` ile değiştirilmiş gibi aramadan çıkıyor, context `← eskisi` gösteriyor. Aynı tarih, tarihsiz not, farklı klasör hiçbir şeyi gizlemiyor; `IMPLICIT_REPLACE` bayrağı. Karar kuralı önce yazıldı, ilk değerle tuttu: hook çıktısında eski sürüm `dev 5 → 0`, `holdout 5 → 0`; update hook token ort. `dev 161 → 149`; hiçbir kategoride hit@1/hit@3/çıktıda beklenen düşmedi (paraphrase mrr `0.27 → 0.28`), sessizlik ve standart eval aynı. Bilinmeyen terim kapısı ölçümde ayrım vermediği için yapılmadı (vektör gerekir).
- **CI — zaman aşımı ve eski koşu iptali:** neden: PR'lar arka arkaya güncellenince her biri için windows koşuları (8-15 dk) sıraya giriyordu, asılı bir koşu 6 saat bekleyebilirdi. `test.yml`: iş başına `timeout-minutes: 30`, test adımı 25 dk; aynı PR'a yeni commit gelince eski koşu iptal (`concurrency`); `--durations=5` en yavaş testleri gösteriyor. Testler değişmedi.
- **Geliştirme — hook kayıt defteri ve haftalık rapor (paketin "Sonra" tablosundan, tarihli arama dalından):** neden: Brain'in gerçek kullanımda işe yarayıp yaramadığını (hook'lar ne sıklıkla konuşuyor, kaç token harcıyor, standartlar açılıyor mu) görecek veri hiç toplanmıyordu, yalnız `last-hook.json` son çalışmayı tutuyordu. Rapor bir ay veri isteyeceği için kayda şimdi başlamak gerekiyor. Her hook çalışması durum klasöründe `hook_events.jsonl`'e bir satır yazıyor: olay, istemci, durum, gecikme; bağlam veren olaylarda karakter, tahmini token, not sayısı, standart özü var mı. Prompt metni ve not yolu yazılmıyor, 5.000 satırı geçince yarıya iniyor, hata verirse sessizce geçiyor. Yeni `rapor [--days 7]` (salt okuma, kasaya yazmıyor) tek sayfa veriyor: hook başına çalışma, sessizlik oranı, konuşunca ortalama/p95 token, standart özü oranı, gecikme p95, hata; standart kullanım satırları (G2 sayacı); dönemde yeni karar/ders/sonuç notları; son toparlama ve bekleyen madencilik. Arama ve hook çıktısı değişmedi.
- **Geliştirme — tarihli arama (paketin "Sonra" tablosundan, B10 dalından):** neden: zor setin `temporal` kategorisinde hit@1 `0,2`'ydi; "dün / geçen hafta / son oturumda ne yaptık" gerçek kullanımda sık soru, vakaların `today` alanı hiç kullanılmıyordu. Yeni [temporal.py](brain_eleven/vault/temporal.py): dün, bugün, önceki gün, N gün önce, bu/geçen hafta (geçen hafta = önceki takvim haftası ya da son 7 gün, hangisi önce başlıyorsa), bu/geçen ay, son oturum, `YYYY-MM-DD`. Arama zaman kelimelerini terimden çıkarıyor; projenin `Sonuçlar/` notları (`created_at`, yoksa dosya adındaki tarih; dosya saati asla) aralıktaysa `+4` alıyor ve terim eşleşmesi olmasa da aday oluyor; "son oturum" `Last-Session` ile bugüne kadarki en yeni sonucu öne alıyor. Gerçek kullanımda `today = date.today()`, eval her vakada `fixed_today` ile sabitliyor. Karar kuralı önce yazıldı (temporal dev hit@1 artsın, hit@3 düşmesin, diğer kategoriler ve fixture seti birebir aynı kalsın), ilk değerle tuttu, ayar yapılmadı: temporal hit@1 context/hook `dev 0,2 → 1,0`, `holdout 0,2 → 1,0`; hit@3 `dev 0,6 → 1,0`, `holdout 0,8 → 1,0`; hook çıktıda beklenen `dev 0,5 → 1,0`; diğer kategoriler aynı. `210 passed, 2 skipped`.
- **B10 — Standart kartı öğrenmesi (PR açılıyor, B8 dalından):** yeni kart şablonu altı bölüm: mevcut dört başlık aynen, araya `## Doğrulama` ve `## Örnekler` (Kontrol Listesi ile Araçlar arasında); Teknikler'e örnek satırı. `standard-record --source <kaynak> --supersedes <n>`: fark satırı artık `- YYYY-MM-DD · <kaynak> · <fark>` (kaynak yoksa mod), `--supersedes` eski maddeyi silmeden `Denemeler.md` `## Eskiyen Farklar`'a taşıyor (`yerine: <yeni>`). Madencilikte yeni tür `technique` (`standard` alanıyla): karta yazmıyor, `Denemeler.md` `## Aday Farklar`'a aday olarak düşüyor; `standard-record <slug> --promote <n>` adayı Öğrenilen Farklar'a taşıyor. `standard-list` her karta `tools` alanı ekliyor (kart `Araçlar` satırları `- `yol` — açıklama` + kasadaki `Araçlar/` dosyaları). Birleşik not gereği araç kodu proje reposunda kalıyor, kart yalnız yolu ve tek satır açıklamayı tutuyor; kasaya kopyalanmıyor. Öz sırası Kontrol Listesi → Doğrulama → Kaçınılacaklar. 11 Orchestration bölümleri başlık adıyla okuduğu için yeni bölümler ve satır biçimi sözleşmeyi bozmuyor (yeni bölümler 11O üzerinden işçiye gitmiyor, dört başlık gidiyor). `207 passed, 2 skipped`.
- **B8 — Haftalık toparlama (`dream`) (PR açılıyor, B9 dalından):** [dream.py](brain_eleven/vault/dream.py) `dream prepare --project <p> [--days 7] [--budget 6000]` model çağırmadan son N günün `Last-Session` bölümlerini, `Açık-Sorular`'ı, karar/ders/maden notlarını ve aynı etiketli eski kararları ~6.000 token'a koyuyor (projenin kendi notları önce); aday listesi: aynı başlıklı (büyük/küçük harf dışında birebir) ya da ortak etiketli ve başlığı yarı yarıya örtüşen farklı karar cümleleri, `find_similar_notes` tekrarları, bağlantısız yeni notlar, kırık linkler. `dream apply <plan.json>` `ekle | guncelle | birlestir | eskit | dokunma` maddelerini doğruluyor (geçersiz JSON, bilinmeyen işlem, bulunamayan not, gerekçesiz ya da notta geçmeyen alıntı → hiçbir şey yazmadan red); `eskit`/`birlestir` eski notu `validity: rejected` yapıyor, yeni nota `yerine: [[eski]]` yazıyor (paket eski nota `yerine` diyordu; Görev 9 yönüyle tutarlı olsun diye yeni nota yazıldı, Kural 12). Hiçbir not silinmiyor ya da taşınmıyor; bir çalıştırmada en fazla 10 eskitme (tahmin), fazlası `deferred`. Tek `Günlük/` satırı. Skill `beyin-toparla`; SessionStart 7 gündür toparlama yoksa (karar notu varsa) günde bir satır, madencilik hatırlatmasıyla aynı gün tek satır. MCP aracı eklenmedi.
- **B8 ölçüm (fixture kopyası, kurala dayalı plan: her aynı başlık çiftinde eskiyi eskit, proje başına 10):** `update` h@1 context/hook, yeniyi öne alma kapalıyken `dev 0.4 → 1.0`, `holdout 0.0 → 1.0`; açıkken zaten `1.0`, aynı kalıyor. Zor set context h@3 yeniyi öne alma açıkken `0.7556 → 0.7444` (1 vaka): kural sentetik aynı başlıklı dolgu notlarından birini de eskitti. Gerçek kullanımda planı ajan yazıyor, emin değilse `dokunma`. Aday listesi fixture'da büyük (proje başına ~200 aynı başlık çifti; dolgu notları `#020` gibi başlıkları YAML yorumu sayıldığı için aynı başlıkta). Gerçek kasada birkaç hafta veriyle ilk çalıştırma anlamlı olacak. `201 passed, 2 skipped`.
- **B9 — Not ilişkileri ve güncel olanı öne alma (PR açılıyor, B7 dalından):** frontmatter `yerine: [[eski]]` ve `dayanir: [[temel]]` (`note-create`/`learn --yerine/--dayanir`); `links` tablosunda `relation` sütunu (`replaces`/`based_on`, şema `5`), `links` çıktısı türü gösteriyor. Canlı bir notun `yerine` gösterdiği eski not aramadan (context, hook, pack) çıkıyor, yeni notun başlığında `← eskisi: [[...]]` duruyor. Kendini gösteren ya da döngüdeki `yerine` hiçbir notu gizlemiyor; `doctor` ikisini de `quality.replace_self`/`replace_cycles` ve tavsiye olarak bildiriyor. `SIMILAR_EXISTS` üç seçenek veriyor (`note-edit` ile güncelle, `--new --yerine`, `--new --dayanir`); varsayılan yine yazmamak. Eşit puana yakın (fark ≤%10) aynı proje, aynı not türü ve ortak etiketli (ya da ikisi de etiketsiz) notlarda yenisi öne geçiyor (`RECENCY_TIEBREAK`). `190 passed, 2 skipped`.
- **B9 ölçüm ve karar (vektör kapalı, önce → sonra):** `update` h@1 context/hook `dev 0.4 → 1.0` (+3 vaka), `holdout 0.0 → 1.0`; zor set hit@1 context `0.5111 → 0.6`, hook `0.4889 → 0.5778`; `temporal` hit@3 `0.6 → 0.7`. Normal kapı aynı, başka kategoride kayıp yok. Kural (`dev` update ≥2 vaka artsın, `holdout`'ta başka kategori 2'den fazla düşmesin) tuttu → yeniyi öne alma açık kalıyor. Not: eşitlik kuralına "aynı not türü" şartı ölçümden önce eklendi (yoksa derlemenin kaynak dersi derlemenin önüne geçiyordu).
- **Windows'ta rastgele düşen standart eval testi (düzeltildi):** neden: kasa kopyasında dosya saatleri checkout sırasına göre birkaç saniye farklıydı. `Harita.md` notları bu saate göre sıralıyor, `Render-Kuyrugu` satırı listenin sonuna düşünce `n03` alıntısı `## Standartlar` bölümüne taşıyordu (`false_injections 2`). `standard_eval` artık kopyadaki tüm dosyalara aynı saati veriyor. Saat elle kaydırılınca hata Linux'ta da çıktı, düzeltmeyle çıkmıyor. Özet çıktıya ek alan: `false_injection_cases`.
- **B3b — Eşit standartlarda prompt seçiyor (G3'ün 3 kaçan vakası):** projede iki standart eşit puan alınca SessionStart yalnız adları veriyordu; şimdi UserPromptSubmit, kelime eşleşmesi bir standart bulamazsa eşit kartlar arasından gövdesi (başlık satırları hariç, 4+ harfli kelimeler, birebir ya da ilk 5 harfi ortak) prompta en çok değeni seçiyor; en az 1 isabet ve ikinciden kesin önde olmalı, yoksa sessiz. Karar kuralı önce yazıldı: tam senaryo `any` artsın, `user_prompt` yanlış enjeksiyon artmasın, fixture seti değişmesin. 1. deneme (başlık dahil) `any 8 → 9` ama yanlış enjeksiyon `1 → 2` (`n05`: "ui" kartın H1 başlığında) → bırakıldı. 2. deneme (başlık ve kısa kelimeler hariç): tam senaryo `any 8 → 10`, `user_prompt 4 → 6`, yanlış enjeksiyon `1 → 1`, yanlış standart aynı; boş senaryo aynı; fixture seti yalnız gecikme gürültüsü. Uyarı: aynı 20 vakada ikinci deneme, ayrı dev/holdout yok; gerçek kasada izlenecek.
- **B7 — Not açıklaması, isteğe bağlı pack dizini, kısa MCP cevabı (PR açılıyor, B6 dalından):** frontmatter'da isteğe bağlı tek satır `description` (en fazla 160 karakter; `note-create`/`learn`/`receipt`/`standard-init --description`, MCP yazma araçlarında aynı alan, `standard-list` alanı). İndekste ayrı alan, ağırlık `2` (başlık 3, gövde 1; şema `4`, eski indeks kendini yeniden kuruyor). `context-pack --index` başa "Dizin" ekliyor (not başına `başlık — açıklama — yol`, en fazla 300 token, bütçeden ayrılıyor), `--skip-section standards` (11 Orchestration için) o bölümü vermiyor; bayraksız çıktı aynı. MCP `brain_context`/`brain_context_pack`/`brain_links`/`brain_standard_list` `response_format: concise` (başlık + açıklama + yol). `brain_note_read` bulamazsa en yakın 3 notu öneriyor, `SIMILAR_EXISTS` hangi aracı çağıracağını söylüyor, `brain_learn`/`brain_contract`'ta örnek var. `doctor` açıklamasız notu sayıyor (`without_description`). Skill açıklamaları ≤250 karakter, tetikleyici ilk cümlede (test). MCP araç sayısı 12. `185 passed, 2 skipped`.
- **B7 ölçüm ve karar:** `--index` açıkken pack: normal set `in_out 1.0 → 1.0`, `tokens_mean 1215 → 1339` (+%10,2); zor set `in_out 0.9 → 0.8778` (`dev 0.8667 → 0.8222`, 2 vaka kayıp; `holdout` aynı), `tokens_mean 1205 → 1363` (+%13). Kural (`in_out` düşmesin VE token +%10'u geçmesin) tutmadı → MCP'de de varsayılan kapalı, `index: true` ile açılıyor. Açıklama ağırlığı ölçülemedi: sınav kasasında `description` taşıyan not yok, sonuçlar B6 ile aynı (`holdout` kayıp 0); `2` başlangıç değeri (tahmin), gerçek veri gelince ayarlanacak.
- **B6 — Aramaya nadirlik (IDF) ve `embed enable --auto` (PR açılıyor):** [index.py](brain_eleven/vault/index.py) `TERM_SCORING = "idf"`: her sorgu teriminin ağırlığı `idf(df)/idf(1)` (`df` = terimle eşleşen not sayısı, sorgu başına bir kez), hook eşiği `1.5 → 1.2` (sadece `dev`'de seçildi; 0,8-1,2 aynı, 1,5 dev hook h@3'ü bir vaka düşürüyor). Tam BM25 (`k1=1.2`, `b=0.75`) kodda seçenek olarak duruyor ama kapalı. `embed enable --auto`: Ollama loopback'te yanıt veriyor ve model yüklüyse vektör açık, değilse sessizce kelime araması (`vector_reason: auto_off:<neden>`); kontrol 0,3 sn, sonucu 10 dk kasa dışında önbellekte; `embed status` `mode` ve `auto: {active, reason}` gösteriyor. Varsayılan değişmedi.
- **B6 ölçüm (vektör kapalı, zor set context/hook hit@3):** önce `dev 0.7111/0.6444`, `holdout 0.7111/0.7333`; IDF `dev 0.7333/0.6667`, `holdout 0.7556/0.7333`; BM25 `dev 0.7556/0.6889`, `holdout 0.7333/0.7333`. hit@1 IDF'de biraz düştü (`dev` context `0.5778 → 0.5333`, hook `0.5333 → 0.5111`). Normal kapı aynı (fark 0), hook sessizlik `1.0`, `abstain` `0.6` aynı. 2.000 not arama ortancası `26.1 → 26.2 ms` (sınav context ortancası IDF `~27,5 ms`, BM25 `~34,6 ms`). **Karar:** IDF kalır (`dev` context düşmedi, `holdout` context +2 vaka; paketteki `≥0,067` 30 vakalık sete göre yazılmış, set 45 vaka olduğu için "en az 2 vaka" kuralı uygulandı). BM25 IDF'ye göre `dev`'de kapı başına sadece +1 vaka → tutulmadı. Gerçek veri kapısı kapalı, ağırlıklar geçici. Vektör açık ölçüm bu ortamda yapılamadı (Ollama yok). `179 passed, 2 skipped`. **Cihaz adımı (yapılmadı):** `ollama pull bge-m3` sonra `embed enable --auto`, ardından vektör açık sınav.
- **B5 — Dosya türüne bağlı kurallar ve Codex yedek özü (PR #165, birleştirildi):** kart frontmatter'ında isteğe bağlı `paths` (`standard-init --paths`, `standard-list` alanı). `standard-rules --project-dir <yol> [--dry-run] [--exclude]` eşleşen ve `paths`'i olan her standart için `<yol>/.claude/rules/brain-<slug>.md` yazıyor (frontmatter `paths:` + `<!-- b11-rules:start/end -->` içinde Görev 3 özü); işaret dışı sahip metni korunuyor, değişiklik yoksa dosyaya dokunmuyor, `--exclude` `.git/info/exclude`'a satırı bir kez ekliyor (`.gitignore`'a dokunmuyor). `--format agents` AGENTS.md için en fazla 15 satırlık blok basıyor (kontrol listesi, kart yolu, `brain_standard_load`), dosyaya yazmıyor. Hook ya da `install` proje klasörüne hiç yazmıyor. `174 passed, 2 skipped`. **Karar kuralı bir hafta gerçek kullanım istiyor:** `rule_loaded` sayacına bak. **Cihaz adımı (yapılmadı):** AI Asset Studio'da kartlara `paths` ekleyip `standard-rules --exclude` çalıştırmak.
- **B12 — Codex için Brain hook'ları (PR #164, birleştirildi):** `install --client codex` (tekrarlanabilir, varsayılan yine `claude`) `~/.codex/hooks.json`'a (`CODEX_HOME` varsa oraya) `SessionStart`, `UserPromptSubmit`, `SubagentStart`, `PreCompact`, `Stop`, `SessionEnd` yazıyor; Codex belgesinde `args` yok, bu yüzden tek `command` dizesi (Windows'ta `commandWindows`), zaman aşımı 3 sn. Codex çıktısı tutucu tahminle en fazla `2.200` token (tahmin; Codex sınırı ~2.500), sıra korunuyor, öz düşmüyor. Boş sonuçta Codex'e hiçbir şey basılmıyor (düz çıktı bağlama ekleniyor). `Stop` için `decision: block` Codex'te destekleniyor (gerekçe yeni istem olarak gidiyor), ayrı sürüm gerekmedi. Tekrar kurulum dosyaya dokunmuyor; `uninstall` sadece Brain kayıtlarını siliyor. Codex güven kaydının yeri belgede yok: `doctor` Codex hook'u hiç çalışmadıysa "`/hooks` ile güvenilir işaretle" diyor (`last-hook-by-client.json`). Sayaçta `client: codex` ayrı (`(codex: ...)`). `170 passed, 2 skipped`. **Cihaz adımı (yapılmadı):** Eleven'ın bilgisayarında `install --client codex` ve Codex'te `/hooks` onayı.
- **B3 — Hook'ta işaret satırı yerine kart özü (PR #163, karar kuralı TUTMADI, Eleven'ın kararıyla bu haliyle birleştirildi):** [standards.py](brain_eleven/vault/standards.py) `standard_essence`/`standard_load` (Kontrol Listesi + Kaçınılacaklar, madde sınırında kırpma, son satır `Tam kart:`); SessionStart özü model karnesinden hemen sonra 2.000 karakterle, SubagentStart 1.200, UserPromptSubmit istemle güçlü eşleşmede oturumda bir kez 1.200; eşit eşleşmede sadece adlar + `standard-load --project`. Yeni CLI `standard-load`, MCP `brain_standard_load` (12 araç), `context-pack` standart bölümü özü veriyor, `doctor` 2.000 karakteri geçen öz için uyarıyor. 11 Orchestration TA G3 sözleşme testi henüz yok; Kural 9 elle kontrol edildi (`note-read`, `standard-list`, `context-pack` alanları ve kart başlıkları aynı, `contract` sadece yeni komut ekliyor): bozulmuyor.
- **B3 ölçüm (`--set standard`, önce → sonra):** boş kasa içerik SessionStart `0 → 7/10`, UserPromptSubmit `6 → 3/10`, herhangi kapı `6 → 10/10`; dolu kasa SessionStart `0 → 4/10`, herhangi `5 → 7/10` (roblox-ui'de iki standart eşit, kural gereği sadece ad). Gereksiz enjeksiyon UserPromptSubmit `2 → 1/10`; SessionStart/SubagentStart `8/10` (proje eşleşmesi, istem bilinmeden, öncekiyle aynı). Ortalama verilen öz `392` karakter / `~127` token (SessionStart, boş kasa). Dolu kasada SessionStart en fazla `8.071/9.500`. Normal kapı ve zor set aynı. **Karar:** dolu kasada `7/10 < 8` olduğu için kural tutmadı; sahip bu haliyle birleştirmeyi seçti. **Kalan 3 vaka (sonra düzelt):** dolu kasada roblox-ui projesine roblox-sahne ve 3d-model eşit puan alıyor (proje ana notunda etiket yok), belirsizlik kuralı sadece ad veriyor; ayrım için proje ana notuna etiket ya da istemdeki kelimeyle seçim gerekir. Boş kasada aynı vakalarda ana not bulunamayınca Envanter-Grid etiketleri roblox-sahne'yi seçiyor, 3d-model vakalarına yanlış öz gidiyor. `167 passed, 2 skipped`.
- **B2 — Standart etkinlik sayacı eklendi (PR açılıyor):** [standard_usage.py](brain_eleven/vault/standard_usage.py) kasa dışında `<state>/standard_usage.jsonl` yazar (`injected` SessionStart/SubagentStart işaret satırı ve UserPromptSubmit kart bağlantısı son çıktıda kaldıysa, `read` CLI `note-read` ve MCP `brain_note_read`, `rule_loaded` yeni async `InstructionsLoaded` hook'u `brain-<slug>.md` için, `recorded` `standard-record`); `BRAIN_ELEVEN_MODE=orchestra` → `source: orchestra`, hata olursa sessiz geçer (kayıt ~0,3 ms), 5.000 satırı geçince eski yarısı atılır; `doctor` ve `measure` son 7 gün özetini gösterir. Bu ortamda gerçek oturum yok, sayaç sıfırdan başlıyor. `161 passed, 2 skipped`.
- **B1 — Sınav genişledi: 4 yeni zor kategori + `--set standard` kapısı (PR açılıyor):** [fixture_hard_cases.json](evals/retrieval/fixture_hard_cases.json) 100 vaka (`update`/`temporal`/`abstain`/`multi_note` 10'ar, yarı `dev`/`holdout`; 26 yeni not `Guncellemeler/` ve `Sonuçlar/` altında, eski 150 not ve normal kapı aynı). Sıfır noktası (context/hook): `update` yeni not 1. sırada h@1 `0.2/0.2` (h@3 `1.0`), `temporal` h@3 `0.6/0.6`, `abstain` hook sessizlik `0.6` (dev `0.4`), `multi_note` ikisi de ilk 3'te `1.0/0.9`; eski kategoriler değişmedi.
- **B1 standart kapısı** ([standard_eval.py](brain_eleven/runtime/standard_eval.py), 20 istem, 3 standart, kopya kasada): SessionStart ve SubagentStart kart içeriği `0/10` (sadece işaret satırı), UserPromptSubmit aramayla `6/10` (dolu kasa `5/10`); uygun olmayan 10 istemin `8`'inde gereksiz standart adı veriliyor (proje eşleşmesi); dolu kasada SessionStart `7.747/9.500` karakter. `155 passed, 2 skipped`.
- **B0 — Uygulama paketi (sürüm 2) başladı (PR açılıyor):** `v2` hâlâ `a891756`, arada değişiklik yok; Görev 1-12'nin hepsi "yapılacak" (kodla çelişen yok, Görev 9'daki `rejected` süzgeci `index.py:797`'de doğrulandı). Bu ortamda sahibin kasası yok (`~/.brain-eleven/vault.json` yok), gerçek not sayısı ölçülemedi: gerçek veri kapısı kapalı sayılır, Görev 6-7 ağırlıkları "geçici". Başlangıç testleri `153 passed, 2 skipped`.

## Önceki (2026-12-05)

- **T24 — `learn --domain <alan> --review-at` ve `stale` eklendi (PR açılıyor):** [records.py](brain_eleven/vault/records.py) `write_learning` alan notunu `Bilgi/<alan>/` altına yazar (`type: learning` kalır, `date`/`source`/`review_at` frontmatter, `--domain` için `--source` zorunlu); `stale_notes` salt okunur listeler. `contract: 1` korunur, `learn` bayrakları ve `stale` girdisi eklendi.

## Önceki (2026-12-03)

- **G32 — `SessionStart` anında Ollama model ısıtma ve `keep_alive="30m"` eklendi (PR açılıyor):** [embeddings.py](brain_eleven/vault/embeddings.py) (`EMBED_KEEP_ALIVE = "30m"`, `EMBED_WARM_CONNECT_TIMEOUT_S = 0.2`, `EMBED_WARM_TIMEOUT_S = 1.8`, `warm_embeddings`) tüm Ollama çağrılarına `keep_alive` gönderir ve [hooks.py](brain_eleven/vault/hooks.py) `SessionStart` başında paralel arka plan iş parçacığında model yüklemesini başlatır; Ollama kapalıysa 200 ms bağlanma kapısıyla bloklamadan geçer, kapatılan sokette Ollama iptali önlenir. Canlı soğuk-boşaltma testi (`BRAIN_ELEVEN_OLLAMA_TEST=1`): `bge-m3` VRAM'den silindikten sonra `SessionStart` (`1654.5 ms`) + ilk `UserPromptSubmit` (`139.0 ms`) toplam `1793.5 ms` (`<= 2.0 s`), ilk mesajda `"vector": "on"` (`149 passed, 1 skipped`; canlı Ollama testleri dahil `8 passed`).
- **G31 — Hook tam Kasa taraması 60 sn / klasör mtime kısıtıyla hızlandırıldı (PR #157 birleşti):** [index.py](brain_eleven/vault/index.py) (`HOOK_SYNC_INTERVAL_S = 60.0`, `<state>/last_full_sync.json`, saat geri alım koruması + kök/üst klasör `mtime_ns` değişim denetimi + `sync_vault_if_needed`), [hooks.py](brain_eleven/vault/hooks.py) (`SessionStart` her zaman tam tarar; `UserPromptSubmit`/`SubagentStart` aralığa uyar ve `auto_sync=False` kullanır; CLI `context`, `context-pack`, MCP ve `eval-retrieval` tam taramayı korur) ve [doctor.py](brain_eleven/vault/doctor.py) (`last_full_sync`) eklendi. 2.007 notluk Windows benchmark: vektör kapalı `1026.7 ms -> 35.0 ms` (p95 `1047.0 -> 36.4 ms`), `bge-m3` vektör açık `1307.3 ms -> 313.6 ms` (p95 `1339.7 -> 326.4 ms`); normal kapı değişmedi (`148 passed, 1 skipped`).
- **G30 — İsteğe bağlı yerel Ollama vektör araması ve RRF melez sıralama eklendi (PR #156 birleşti):** [embeddings.py](brain_eleven/vault/embeddings.py) (`enabled: false` varsayılan, yalnızca loopback `127.0.0.1`/`::1`/`localhost`, önerilen model `bge-m3` 1024-dim, `HOOK_VECTOR_MIN_SIM = 0.50`, `RRF_K = 60`, `sha256` önbellek + yazım sonrası `pending` kuyruğu, scope-önce tarama, hata/zaman aşımında açık-kalma `"vector": "off"`) ve CLI `embed enable|disable|status|sync` + `doctor` durumu eklendi. `bge-m3` zor sorular (`G29 -> G30`): `dev` `context` `0.6000/0.6667 -> 0.6667/0.8667`, `hook` `0.5333/0.5667 -> 0.6333/0.8333`, `pack` `0.8333 -> 0.9333`; `holdout` `context` `0.5333/0.6000 -> 0.6000/0.8000`, `hook` `0.5333/0.6333 -> 0.6667/0.8667`, `pack` `0.9000 -> 0.9667`; normal kapı tam yeşil (`sil=1.0`, `leaks=0`), 2.000 not / 8.000 vektör saf Python tarama medyanı `192.0 ms` (`<= 400 ms`). Kurulum: `ollama pull bge-m3` ardından `python -m brain_eleven embed enable` (`146 passed, 1 skipped`; canlı Ollama testi `BRAIN_ELEVEN_OLLAMA_TEST=1` ile geçti).
- **G29 — Sorgu anında eşanlamlı genişletme ve `context --explain` eklendi (PR #155 birleşti):** [synonyms_builtin.txt](brain_eleven/vault/synonyms_builtin.txt) (204 genel Türkçe↔İngilizce yazılım/oyun/video terim grubu, 696 anahtar) ve [synonyms.py](brain_eleven/vault/synonyms.py) (`SYNONYM_EXPANSION_WEIGHT = 0.5`, Türkçe son ek kök eşleme + sahip `Bilgi/Eşanlamlılar.md` genişletme/`!` ezme) eklendi; `search_notes`/`hooks` salt-eşanlamlı eşik korumasını ve `context --explain` raporlamasını destekliyor. Zor sorular sonuçları (`G28 -> G29`): `dev` `context` h@1/3 `0.4333/0.4667 -> 0.6000/0.6667`, `hook` `0.3333/0.3333 -> 0.5333/0.5667`, `pack` `0.5333 -> 0.8333`; `holdout` `context` `0.3333/0.4667 -> 0.5333/0.6000`, `hook` `0.2667/0.4333 -> 0.5333/0.6333`, `pack` `0.7667 -> 0.9000` (tüm kapılar temiz, `140 passed`).
- **G28 — 60 vakalık zor sorular seti ve dondurulmuş `dev`/`holdout` ayrımı eklendi (PR #154 birleşti):** [fixture_hard_cases.json](evals/retrieval/fixture_hard_cases.json) 60 vakaya büyütüldü (`paraphrase`: 24, `language_switch`: 18, `typo_ascii`: 12, `concept`: 6; her kategoride yarı yarıya `dev`/`holdout` + üstte ayar kuralı) ve [retrieval_eval.py](brain_eleven/runtime/retrieval_eval.py) `by_split` raporlaması eklendi; taban: `dev` context h@1/3 `0.4333/0.4667`, `hook` `0.3333/0.3333`; `holdout` context `0.3333/0.4667`, `hook` `0.2667/0.4333` (`136 passed`).
- **G27 — Sınav temizliği (`baseline.json` + `pack`/`context` çıktı düzeni) eklendi (PR #153 birleşti):** [baseline.json](evals/retrieval/baseline.json) 36 vakalık güncel sete yenilendi (G23 ile eklenen 2 derleme vakası nedeniyle `cases_total` 34→36, `active_query_cases` 26→28); `pack` kapısı yalnızca `expected_in_output`, `scope_leaks`, `tokens_mean/p95` ve gecikme metriklerini döner (kuralları üste koyduğu için anlamsız `hit@1`/`hit@3`/`mrr`/`silence_precision` kaldırıldı); `context` çıktısına sessizlik kapısının yalnız `hook`'ta uygulandığını açıklayan `silence_note` eklendi ve `eval-retrieval --help` çıktı biçimi belgelendi (`136 passed`).
- **G26 — Hafıza sınavı zor sorular seti (`evals/retrieval/fixture_hard_cases.json`) eklendi (PR #152 birleşti):** 20 zor vaka (`paraphrase`: 8, `language_switch`: 6, `typo_ascii`: 6), `eval-retrieval --set hard` (kapısız, kategori kırılımlı) ve `--set both` kapsamı eklendi; sıralamaya dokunulmadı; ilk zor set ölçümleri: `paraphrase` context h@1/3 `0.375/0.375` (`hook` `0.125/0.25`), `language_switch` context `0.5/0.5` (`hook` `0.1667/0.1667`), `typo_ascii` context `0.8333/1.0` (`hook` `0.8333/1.0`); `fixture` tabanı korundu (`135 passed`).
- **G25 — Müşteri projesi madencilik ön kontrolü (`mine prepare --client`) eklendi (PR #151 birleşti):** Müşteri projelerinde (`--client-project`) `free:` ön ekli istemci transkript özetini daha `mine prepare` aşamasında (çıktı üretilmeden ve önbellek yazılmadan) `PermissionError` ile reddeder; önbelleğe `prepared_by_client` yazar ve `mine apply` istemci uyuşmazlığını engeller; `beyin-maden` ve testler güncellendi (`134 passed`).
- **G24 — Oturum madenciliği Faz 1 (`mine prepare`/`apply`/`report`) eklendi (PR #150 birleşti):** `Stop`/`SessionEnd` hook'ları (<6 tur ve `orchestra` hariç, 3 sn fail-open) `<state>/mining/queue.jsonl` kuyruğuna yazar; `mine prepare` savunmacı JSONL ayrıştırıcı (Claude + OpenAI + olay kayıtları) ham araç çıktısı ve sırları atıp ~6.000 token özet çıkarır; `beyin-maden` + `mine apply` şema/`low`/özette kanıt doğrulaması, G15 `Ek Kanıt` birleştirme, G22 soru yönlendirme, `--client-project` + `free:` reddi ve tek G16 günlük satırı uygular; `SessionStart` günde en fazla 1 kez hatırlatır, `doctor` 60+ gün geri bağlantısız/derlenmemiş maden notlarını raporlar (`134 passed`).
- **G23 — Derleme notları (`compile-candidates`/`prepare`/`apply`) eklendi (PR #149 birleşti):** `Bilgi/Derlemeler/<slug>.md` (`type: compilation`), kanonik etiket/bağlantı kümesi aday tespiti (`doctor` ilk 5), ~6.000 token bütçeli en yeni öncelikli `compile-prepare`, kaynak+wikilink doğrulamalı ve çakışma atlamalı `compile-apply`, arama sıralama önceliği, `beyin-derle` skill'i ve G18 sentetik derleme soruları eklendi (`36` vaka: `context`/`hook` hit@1/3 `1.0/1.0`, leaks `0`), `129 passed`.
- **G22 — Açık sorular (`Açık-Sorular.md`) eklendi (PR #148 birleşti):** Proje/genel `Açık-Sorular.md` (`type: open_questions`), `ask` / `questions` CLI, `brain_ask` MCP aracı (sabit kapsam, `--read-only` modda kapalı), G15 benzer açık soru engelleme (`DUPLICATE_OPEN`), aynı/sonraki girintili satır `→` yanıt ayrıştırma, G16 günlük satırı ve G20 `context-pack` açık/yanıtlanan bölümlemesi eklendi; G18 tabanı korundu (`125 passed`).
- **G21 — Kanonik etiket sözlüğü (`Bilgi/Etiketler.md`) eklendi (PR #147 birleşti):** `Bilgi/Etiketler.md` (`init` ile oluşturulur), yazma sırasında (`note_create`/`note_edit`) Türkçe duyarlı küçük harf + `#` temizleme + eşanlamlı kanonikleştirme (bilinmeyen etiketler korunur), eşanlamlı duyarlı `--tag` filtresi (`search`/`context`/`context-pack`), `tags [--json]`, `doctor` `difflib` önerileri ve `doctor --fix-tags` eklendi; G18 tabanı korundu (`119 passed`).
- **G20 — Bağlam motoru (`context-pack`) eklendi (PR #146 birleşti):** 5 sabit bölümlü (kurallar/standartlar/bağlı+model karnesi/bilgi/açık sorular), `sha256`+link tekilleştirmeli, cümle sınırı kırpmalı, derleme öncelikli `build_context_pack` + `brain_context_pack` MCP aracı + G18 `pack` metriği eklendi (`expected_in_output: 1.0`, `tokens_mean: 1002.0`, `scope_leaks: 0`; `context`/`hook` tabanı değişmedi), `112 passed`.
- **G19 — Saf stdlib stdio MCP sunucusu eklendi (PR #145 birleşti):** `mcp` (JSON-RPC 2.0 `initialize`/`ping`/`tools/list`/`tools/call`, `--read-only`, başlangıçta sabitlenen proje/istemci kapsamı, eşzamanlı kilit güvenliği, `write_learning` `client` alanı) + `mcp-config <claude|codex|gemini|opencode>` + `contract --json` eklendi; G18 tabanı korundu (leaks `0`, hit@3 `1.0`), `110 passed`.
- **G18 — Hafıza sınavı (`eval-retrieval`) eklendi (PR #144 birleşti):** `evals/retrieval/fixture_vault/` (150 sentetik not, 34 soru) + `Bilgi/Sınav/Hafıza-Sınavı.md` okuyucu + `baseline.json` kapısı (`context`: hit@1/3 `1.0/1.0`, MRR `1.0`, leaks `0`, 100.56 ms; `hook`: hit@1/3 `1.0/1.0`, silence `1.0`, leaks `0`, 104.01 ms); `108 passed`.
- **v2.0.0 sürümü kesildi (PR #143 birleşti, `v2.0.0` etiketi atıldı):** G1–G17 + canlı Windows G12 doğrulaması (`brain-eleven` ve `ai-tv` projeleri, `doctor READY`, `106 passed`) tamamlanarak `2.0.0` sürümüne yükseltildi.
- **G17 — Proje haritası notu (`Harita.md`) eklendi (PR #142 birleşti):** `Projeler/<proje>/Harita.md` (`type: project_map`, `generated: true`) türlere göre (en fazla 30) + G14 geri bağlantı ilk 10 ile oluşturulur; `<!-- b11-map:start/end -->` dışı sahip metni korunur (işaret yoksa reddeder, değişim yoksa bayta dokunmadan `UNCHANGED` döner); `map <proje>|--all`, `companion_compact`, `doctor --fix`, `context --project` (boş/genel sorgu) ve `contract --json` eklendi; `106 passed`.
- **G16 — Günlük tüm ajan yazımlarını kapsar (PR #141 birleşti):** `receipt`, `learn`, `note_create`, `standard_init`, `standard_record`, `task_create`, `task_update` `Günlük/YYYY-MM-DD.md` içine 160 kar. sınırlı, sır-süzgeçli, ` · trace <id>` ekli ve kilitli satır yazar (50 paralel yazım kayıpsız); hata durumunda `daily_note: "skipped"` döner, `Günlük/`/`Sonuçlar/`/`companion_compact` döngü üretmez, varsayılan aramalar `--type daily` dışında `Günlük/` sızdırmaz; `104 passed`.
- **G15 — Benzer not uyarısı (PR #140 birleşti):** `note_create` / `learn` oluşturma öncesi G2 kapsamı içinde `find_similar_notes` (`SequenceMatcher` + ilk ~500 kar. anlamlı terim örtüşmesi, 2.000 notta `< 300 ms`) çalıştırır, aday varsa `SIMILAR_EXISTS` döndürür; `--new` / `allow_similar=True` ile oluşturulursa `similar_to: [[...]]` yazar; `beyin` ve `beyin-yakala` skill'leri + `contract --json` güncellendi, `102 passed`.
- **G14 — Bağlantı haritası (PR #139 birleşti):** `extract_links` (`frontmatter.py`), `SCHEMA_VERSION=3` SQLite `links` tablosu (tam/gövde+frontmatter, aynı-klasör/en-kısa-yol, `ambiguous`/`unresolved`), `links <not> [--json]`, `context --with-links` (not başı 3, toplam 6, G2 kapsamı içinde), `doctor` belirsiz/çözülmemiş raporlama ve `contract --json` eklendi; `100 passed`.
- **G13 — İz kimliği (`trace_id`) desteği (PR #138 birleşti):** `receipt` ve `learn` için `--trace-id` (`ORCHESTRA_TRACE_ID` yedekli, `tr-<YYYYMMDD>-<8 hex>` doğrulamalı, `event_id` deduplikasyonunu bozmadan) frontmatter + SQLite `notes.trace_id` (`SCHEMA_VERSION=2` otomatik yükselterek onarım) + `context`/`search --trace-id` (G2 kapsamı içinde) + `contract --json` eklendi; `97 passed`.
- **G11 — Çakışma/kesinti/kilit test paketi ve G12 hazır (PR #137 birleşti):** `tests/test_v2_safe_write.py` içine 2×50=100 eşzamanlı alt-süreç ekleme, temp→intent ve intent→replace kesinti kurtarma, eski hash reddi (`NoteConflictError`), süreçler arası `VaultLockTimeout` ve NFC/NFD + büyük-küçük harf kilit paylaşımı testleri eklendi; `95 passed`, temiz stdlib venv doğrulaması (`CLEAN_VENV_OK 2.0.0-dev`) geçti.
- **G10 — Önek eşleşmesi sıkılaştırıldı (birleşti):** `token_matches` (`search_text.py`) kısmi ortak önekte kısa sözcüğün en az `%80`'i eşleşme şartına bağlandı (`projeksiyon` ↔ `projelerden` elenir, Türkçe ekler korunur); test 90/90 geçti.
- **G9 — 2.000 notta arama hızı (birleşti):** İki aşamalı `note_terms` puanlama ve top-K gövde okumayla 2.005 notta ortanca arama **547.9 ms → 30.0 ms**'ye indi (`< 300 ms`); test 81/81 geçti.
- **G8 — Stop kancası ajana ulaşıyor (birleşti):** `Stop` kancası oturum başı en çok 1 kez `{"decision": "block", "reason": ...}` döndürür (ve `stop_hook_active: true` gelirse hemen `{}` döner), `Projeler/<proje>/Last-Session.md` yolunu adlandırır; test 80/80 geçti.
- **G7 — Standart kartı yönlendirmesi (birleşti):** `beyin` skill'i iş öncesi `standard-list` + `note-read` ile `Kart.md` yüklemeyi tanımlar; `SessionStart` ve `SubagentStart` proje/etiketle eşleşen standartlar için `<= 300` kar. yönlendirme satırı ekler; test 79/79 geçti.
- **G6 — Orkestrasyon CLI sözleşmesi (birleşti):** `BRAIN_ELEVEN_MODE=orchestra` tüm kancaları dosya yazmadan `{}` ile susturur; `contract --json`, `context --type/--tag`, `receipt --client orchestra --event-id`, `standard-init --project/--tag`, `standard-list --json` eklendi; test 78/78 geçti.
- **G5 — Kilitli indekste yazım dayanıklılığı (birleşti):** `_publish_atomic` dosya değişimini kesinleştirip indeks hatasını `index_stale: true` + `index-stale.marker` ile döner (sonraki arama onarır), `recover_intents` 1 saatten eski yetim `.b11tmp-*.md` dosyalarını temizler, `note_create` yalnız `.md` kabul eder; test 76/76 geçti.
- **G4 — Eşleşen satır odaklı bağlam özetleri (birleşti):** `build_match_excerpt` (`index.py` + `hooks.py`) en iyi eşleşen satırların çevresindeki ±3 satırlık pencereleri birleştirip ilk başlıkla sunar (kısa notlar değişmeden kalır); test 75/75 geçti.
- **G3 — Stop-word ve gürültü süzgeci (birleşti):** `STOP_WORDS` + `meaningful_tokens` (`search_text.py`), güçlü eşleşme ve min skor (`1.5`) eşiği ile `UserPromptSubmit` istem başı en çok 3 not sınırına çekildi; `recall-probe` 5/5 korunup toplam bağlam 2421 → 1302 karaktere düştü, test 74/74 geçti.
- **G2 — Proje kapsamı izolasyonu (PR #128 birleşti):** `search_notes` / `build_query_context` artık proje belirtildiğinde yalnız o proje + genel (`Bilgi/`/`Companion/`) + `scope: shared` notlarını döndürür; proje yoksa yalnız genel + `scope: shared` döner; CLI `context --all-projects` ve `write_learning` `scope: shared` eklendi. Ölçüm: G2 1/1, tüm paket 73/73 geçti.
- **G1 — Proje bazlı devir kartı ve otomatik sıkıştırma (PR #127 birleşti):** `Projeler/<proje>/Last-Session.md` ve `Threads.md` eklendi; `SessionStart` artık en yeni bölümleri sondan okur, 3.000 kar. üstünü `Arşiv/`'e otomatik taşır, `PreCompact` ve `beyin` skill'i proje yoluna uyarlandı. Ölçüm: G1 2/2, tüm paket 72/72 geçti.
- **v1.5 → v2 kurulum geçişi eklendi:** `install.py` eski
  `.brain-eleven/runtime/installation.json` hash kayıtlarını okuyup değişmemiş
  v1.5 hook'larını (`claude`/`codex`), 4 eski skill'i ve `/remember`/`/study`
  komutlarını kullanıcı özelleştirmelerine dokunmadan v2'ye geçirir; test 70/70.
- **v2 7. Aşama + 8. Aşama kasa temeli tamamlandı:** Windows `kur.ps1`
  (`-Kasa`, `-Guncelle`, `-Dal`, `.pth` ve repo-içi kasa koruması) ve Obsidian Web
  Clipper (`beyne-at.json`) v2'ye uyarlandı; `Bilgi/Standartlar/<slug>/` için
  `standards.py` (`standard-init`/`list`/`record`), `beyin` skill eki ve 6 kabul
  ölçütü uçtan uca testleri eklendi. Ölçüm: AST + temiz venv + tüm testler 69/69
  geçti; `v2.0.0` etiketi öncesi canlı Windows kurulumu (`.\kur.ps1 -Kasa <yol>`),
  2 projede gerçek Claude Code oturumu ve Obsidian doğrulaması bekliyor (8. Aşama
  orkestrasyon döngüsü orkestrasyon adımına bırakıldı).
- **v2 6. Aşama (Temizlik) tamamlandı:** Rafa kalkan v1.5 modülleri (`memory/`,
  `extraction/`, `retrieval/`, `search/`, `graph/`, `lifecycle/`, `state/`,
  `support/`, `scripts/`, eski kasa/UI/testler) çıkarıldı; `doctor.py` v2
  kalite/kanca/skill denetimleriyle, `install`/`launcher`/`recall_probe`/`measure`
  yalnız Python standart kütüphanesiyle yenilendi, `pyproject.toml` sıfır ek
  bağımlılığa indirildi, belgeler (`README`/`ARCHITECTURE`/`CLAUDE`) güncellendi.
  Denetçi bulguları giderildi; temiz venv doğrulaması + tüm testler 66/66 geçti.
- **v2 5. Aşama (Skill'ler ve companion-compact) tamamlandı:** `compact.py`
  (kelimesi kelimesine `Arşiv/` taşıma, önce-arşivle çökme koruması), v2 ajan
  protokolüyle yeniden yazılan 4 skill (`beyin`, `beyin-doktor`, `beyin-guncelle`,
  `beyin-yakala`), `render_skill` `{{REPO_PATH}}` desteği ve `companion-compact`
  CLI eklendi; denetçi bulguları giderildi. Ölçüm: Stage 2–5 + skill testleri
  31/31 geçti.
- **v2 4. Aşama (Hook'lar ve Bağlam) tamamlandı:** `hooks.py` (SessionStart ≤
  9500 kar., UserPromptSubmit oturum-içi tekilleştirme ≤ 3500 kar., PreCompact
  yedek kart, Stop/SessionEnd tek seferlik receipt uyarısı, SubagentStart ≤
  2500 kar., Skill notu ≤ 800 kar., fail-open) ve `launcher.py` v2 yönlendirmesi
  eklendi; denetçi bulguları (çapraz-proje izolasyonu, gizli görev/başlık sır
  süzgeci, sha256 tabanlı yedek kart, atomik yazım yarışı) giderildi. Ölçüm:
  Stage 2–4 20/20 geçti; 100 notluk kasada ortanca hook gecikmesi SessionStart
  208.6 ms, UserPromptSubmit 127.5 ms, PreCompact 8.5 ms, Stop 59.4 ms,
  SubagentStart 103.7 ms.
- **v2 3. Aşama (Güvenli Yazım) tamamlandı:** `writer.py` (kasa dışı
  `msvcrt`/`flock` kilit + sha256 çakışma kontrolü + niyet kurtarma), `tasks.py`,
  `records.py` (`receipt` + `Günlük/`, `learn`, `recap`, `yakala`) ve CLI
  eklendi; denetçi bulguları (kilit sızıntısı, case/NFC çakışması, kesinti
  temizliği, UTF-16 sır taraması) giderildi. Ölçüm: Stage 2–3 + güvenlik 65/65
  geçti (düzeltme öncesi tam paket 1370+4 atlandı; tam koşu CI'da).
- **v2 2. Aşama (Kasa ve İndeks) tamamlandı:** `brain_eleven/vault/` paketi
  (yalnız Python standart kütüphanesi: numarasız klasör düzeni, YAML/JSON
  frontmatter, dış SQLite indeks, Türkçe normalizasyon/önek araması, gizlilik
  ve sır süzgeci) ve `init-vault`/`sync`/v2 `context` CLI eklendi. Ölçüm:
  `test_v2_vault_index.py` + yol güvenliği 30/30 geçti (tam paket 1364+4 atlandı
  düzeltme öncesi; CI tam koşu PR'da).
- **v2 1. Aşama (Hazırlık) tamamlandı:** `master` (`2403553`) üzerine `v1.5-final`
  etiketi atıldı, `v2` dalı açıldı, `THIRD_PARTY_NOTICES.md` (`avenoxbeyin` MIT)
  ve `v2` CI iş akışları eklendi. Ölçüm: `pytest tests -q` → 1357 geçti, 4 atlandı.

## Önceki (2026-11-15)

- **v1.5 kapandı (PR #109–#115): proje, ajanın bağlam penceresi olsun.** Oturum
  kartı sıkıştırma özetinden kalınan yeri tutuyor; sıkıştırmadan sonra bağlam
  yeniden veriliyor, oturumun kendi kartı başta; alt ajan raporları proje notuna
  yazılıyor; oturum başı eskimiş "sıradaki" satırı vermiyor (3.121 → 2.737
  karakter); model karnesi her oturum ve alt ajan başında; skill açılınca neden
  notu ekleniyor; `/orchestrate` faz sonunda iş kaydı yazıyor ve karneyi Luna'ya
  veriyor. Ölçüm: testler 1356 geçti, 0 kırmızı; `recall-probe` önce/sonra aynı
  (oturum başı 0/5 puan + 5/5 konu notunda; `--mode prompt` 5/5, ama bu mod
  çalışan eski servisi ölçer). `doctor` ATTENTION: 23 bekleyen aday, 24 eskimiş
  aday. **Ölçülmeyen: v1.5'in hiçbir parçası gerçek oturumda denenmedi**; kurulum
  güncellenmedi (`kur.ps1 -Guncelle`). Başarı ölçütü (gerçek bir sıkıştırmadan
  sonra "neredeyiz, sırada ne var" kayıtlardan cevaplanır) henüz sınanmadı.
  Gerçek kurulumda karne ve skill notu kaydı yok.
- **v1.4 kapandı (PR #106–#108): ölçebilir hale getir.** Hatırlama sınaması yeni
  beş soruyla ve `map` profilini anlayarak çalışıyor (oturum başı 0/5 puan + 5/5
  konu notunda, `--mode prompt` 5/5). 80 bekleyen aday ayıklandı: 17 sohbetten
  onaylandı (deneme süresinde), 4 ders temiz metinle yeniden kaydedildi, gerisi
  reddedildi; kuyruk 0, etkin kayıt 87 → 108, hepsi konulu. Eski kurulum betiği
  silindi. Ölçüm: testler 1347 geçti, 0 kırmızı; `doctor` READY. Ölçülmeyen: ajanın `map` profilinde doğru notu gerçekten açtığı;
  `normal` profilde oturum başı; `/remember` ve `/study` eğik çizgi komutu olarak.
- **v1.3 kapandı (PR #102–#104): Obsidian'dan oku.** Kayıtlar konu taşıyor, her
  konunun kısa bir notu var, `profile map` oturum başında kayıt metni yerine konu
  listesi veriyor (Brain-Eleven'da 2.301 → 581 karakter). Gerçek kurulum `map`
  profilinde. Sahibin onayıyla 13 eski dönem kaydı iptal edildi (etkin 100 → 87).
  Ölçüm: testler 1361 geçti, 0 kırmızı; `doctor` READY. `recall-probe` artık bir şey
  ölçmüyor: oturum başı 4/5 → 0/5, `--mode prompt` 5/5 → 1/5. Neden: beş sorunun
  üçünün yanıtı iptal edilen kayıtlardı (`NOT_IN_MEMORY`) ve `map` profili oturum
  başında kayıt metni vermiyor. Sorular sahibin yazdığı sorular; yenilenmeden
  sınama hatırlamanın bozulup bozulmadığını söyleyemez.
- **v1.2 kapandı (PR #97–#100): adaylar boşa gitmesin.** `decide` ile adaylar
  sohbetten onaylanıyor (kayıt deneme süresinde kalır); oturum başı hafıza yeri
  8 → 12; `install` `/remember` ve `/study`'yi de kuruyor; Codex yakalamasında
  hata yok, `doctor` önerileri nedenini söylüyor. Ölçüm: testler 1356 geçti, 0
  kırmızı; `recall-probe` oturum başı 2/5 → 4/5; `--mode prompt` güncelleme
  öncesi servisle 5/5 (yeni kodla güncellemeden sonra ölçülecek). Onay yükünün
  sonrası ölçümü bir hafta kullanım ister (başlangıç: bakılmadan düşen 164).
- **v1.1 kapandı (PR #90–#94): yakalama güvenilir.** Alt klasör/worktree
  oturumları yakalanıyor, süzgece takılan aday oturumu düşürmüyor, Ctrl+Alt+B
  hatası görünür, iki ölü betik gitti, `close-milestone` eski durum satırını
  kapattı. Ölçüm: testler 1354 geçti, 0 kırmızı; `doctor` READY; `recall-probe`
  önce/sonra aynı (oturum başı 2/5 `SLOT_LIMIT`, `--mode prompt` 5/5). Ölü
  mektup 50 → 32 (kalanların dökümü yok, kurtarılamaz).
- **Güvenlik süzgecine takılan aday artık oturumu düşürmüyor.** 18
  `REVIEW_PERSIST_FAILED` ölü mektubunun hepsi tek nedendi: 80 satırı aşan bir
  kullanıcı mesajı (`too_many_lines`). Ret kalıcı olduğu için iş 3 kez düşüp
  oturumun tüm adaylarını kaybediyordu. Şimdi ret `UNSAFE_*` koduyla
  `auto-triage` sayacına (doctor) yazılır, metin yazılmaz; gerçek yazım hatası
  yine yeniden denenir. Kurtarma: `worker --retry-dead-letter` artık bu kodu
  da kapsıyor (18 dökümün hepsi duruyor; sahip çalıştıracak).
- **Alt klasör ve worktree oturumları yakalanıyor.** Kayıtlı bir kökün altındaki
  cwd (ör. `tests/`, `.claude/worktrees/…`) en yakın kayıtlı köke çözülür; yakalama,
  bağlam ve döküm sahipliği o projeyi görür. Sınır: kökün dışındaki worktree'ler.
- **v1.0: sadeleştirme (PR #79–#89).** Gölgedeki V2 bağlam derleyicisi (beş
  paket, ~6.500 satır) canlı yolda çalışmıyordu, silindi; kullandığı tek
  bayatlık kontrolü `context.py` içinde `_inputs_current` oldu. Canlı kod
  `scripts/`'ten `brain_eleven/` altına taşındı, `_legacy.py` köprüsü, 15 ince
  adaptör ve 5 ölü betik gitti; `scripts/`'te kalan her dosya ARCHITECTURE.md'de
  yazılı. Docker/Postgres/Redis ve `search-api.py` kullanılmıyordu, kaldırıldı
  (`redis`, `python-dotenv`, `defusedxml` bağımlılıkları da).
- **v1.0: ölçümler.** Testler 1637 → 1327 geçti, 0 kırmızı (gidenler silinen
  kodun testleri). `recall-probe` önce/sonra aynı: oturum başı 2/5 (üç yanıt
  hafızada ama 8 yere sığmıyor: `SLOT_LIMIT`), `--mode prompt` 5/5. Servis istem
  başına bağlam süresi ortanca 460 ms → 430 ms, en çok 491 → 505 ms (20 istek,
  sıcak servis, tekrar eden 5 soru).
- **v1.0: sürüm ve kurulum.** `kur.ps1` kurulumu, `-Guncelle` ile güncellemeyi
  tek komuta indirir ve eski servisi durdurur (`install` servisi yeniden
  başlatmıyor; servis eski kodu boşta 4 saate kadar tutuyordu). `v*` etiketi
  itilince `release.yml` testleri çalıştırır, kaynak arşivini ve `SHA256SUMS`'ı
  sürüme ekler. Gerçek Windows kurulumunda `doctor` READY. İlk Ctrl+Alt+B
  denemesinde `yakala pano` 64 bit pano tutamacında sessizce çöküyordu; düzeltildi.
- **v1.0: vault.** `Jane - Core.md` arşiv olarak işaretlendi (silinmedi);
  sahibin profili `Core.md`.
- **`why` (PR #78).** `why <mem_id>`: hafızanın içeriği, durumu, sahip onayı ve
  her kanıtı için rol ve asıl mesaj. Kanıt yalnız hash tuttuğu için döküm,
  güvenilen köklerde yol hash'iyle bulunur ve bayt aralığı normal okuyucuyla
  yeniden okunur; alıntı yalnız evidence id birebir tutarsa gösterilir
  (değişmiş dosya `SOURCE_CHANGED`, silinmiş `SOURCE_DELETED`). `doctor`
  artık Claude'un döküm saklama süresini (`cleanupPeriodDays`, varsayılan 30)
  gösterir ve 90 günden azsa önerir; ayarı değiştirmez. TencentDB
  araştırmasının tek "alınmalı" maddesi buydu; diğerleri ertelendi ya da
  gereksiz bulundu (proxy gerektiren offload, ekip odaklı asset/ACL).
- **Yakala (PR #77, Windows kısayolu denenmedi).** `yakala ekle <URL|dosya|metin>`
  `📥 Gelen/` altına bekleyen öğe yazar (sır reddedilir, dosyalar `Ekler/`e
  kopyalanır). `yakala kur` Windows'ta Başlat Menüsü'ne `Ctrl+Alt+B` kısayolu
  ekler (panodakini atar; dinleyici yok). `beyin-yakala` skill'i öğeleri okuyup
  `🧠 Bilgi/` notlarına çevirir, içeriği güvenilmeyen veri sayar, `yakala bitti`
  ile işaretler. Obsidian Web Clipper şablonu: `templates/obsidian/beyne-at.json`.
  Açık: kısayolun gerçek Windows'ta denenmesi; YouTube transkripti ajanın kendi
  araçlarına bağlı.
- **İş sonucu kayıtları (PR #76).** `receipt "<ne bitti>" --next … --source …`:
  ajan anlamlı bir iş bitince kısa, kaynaklı bir sonuç bırakır (beyin skill'i
  söyler). Kayıtlar değişmez, aynısı tekrar gönderilirse kopya oluşmaz; tam
  dosya yolu ve sır reddedilir. Proje notunda "Son iş sonuçları", SessionStart'ta
  son 3 sonuç, `recap`'te projenin ilk bölümü olarak görünür. Kanonik hafıza
  değildir, ajanın iddiasıdır.
- **Seni tanıma (PR #75).** `🔮 Companion/Core.md` (sahip kim, nasıl
  çalışılır) ve `Kurallar.md` (sahibin düzeltmeleri: kural + neden) proje
  bağımsız; her SessionStart bağlamı bunlarla açılır, sonra oturum kartları,
  sonra hafıza. "Nerede kalmıştık / beni tanıyor musun" türü istemlerde de
  eklenir (avenoxbeyin'in kalıbı). `install` iki başlangıç notunu bir kez
  oluşturur, var olanı ezmez; boşken ajana doldurma talimatı gider. Claude'a
  giden bağlam 9500 karakterde satır sınırında kesilir (baş kısım korunur).
- **Skill üçlüsü (PR #74).** `install` `~/.claude/skills/` altına `beyin`,
  `beyin-doktor`, `beyin-guncelle` yazar (Python ve vault yolu doldurulmuş).
  Sahibin değiştirdiği ya da başka kaynaktan gelen aynı adlı dosya ezilmez;
  `uninstall` yalnız kendi yazdığı, değişmemiş dosyaları siler. Güncelleme
  skill'i git tabanlı: yalnız `pull --ff-only`, yerel değişiklik varsa durur.
- **Hafıza notları (PR #73).** `🔮 Companion/Hafıza/<proje>.md` ve `Genel.md`:
  aktif hafızalar türlerine göre (Kararlar, Dersler, …), id ve tarihle. Servis
  hafıza revizyonu değişince en çok 30 sn'de bir yeniler; `notes` hemen yazar.
  Notlar türetilmiş görünüm: elle düzenleme hafızaya geri yazılmaz. "Markdown
  kaynak" yönü (notu düzenleyip hafızayı değiştirmek) hâlâ açık.
- **Tüketim modları (PR #72).** `profile normal|economical|manual`. Normal:
  oturum başı + her istem (eskisi gibi). Ekonomik: yalnız oturum başı, en çok
  2000 karakter; alt ajana 1000 karakter; istemlerde hiçbir şey derlenmez.
  Manuel: hiçbir bağlam eklenmez. Yakalama her modda sürer. Oturum kartları
  artık bağlamın başında, kısaltmada ilk onlar kalır.
- **`recap` (PR #71).** `recap --days 7` (ya da `--since/--until`, `--project`)
  oturum kartlarından ve o aralıkta yazılmış aktif hafızalardan Markdown liste
  basar. Model çağırmaz, döküm okumaz. Arşive taşınmış kartlar listelenmez.
- **Oturum kartları ve açık konular (PR #70).** Her yakalanan oturum, proje
  notunda (`🔮 Companion/Oturumlar/<proje>.md`) kısa bir kart tutuyor: ilk ve
  son istek, son yanıt, özetten sıradaki adım. Notun üstünde StateStore'daki
  açık konular var. Kart bölümü 3000 karakteri aşınca en eski kartlar
  kelimesi kelimesine `🔮 Companion/Arşiv/` altına taşınıyor. SessionStart son
  iki kartı bağlama ekliyor. Model çağrısı yok. Repodaki eski proje hook'ları
  (bayat "Last Session" basan `session-start.sh` vb.) kaldırıldı.
- **Alt ajan desteği (PR #69).** `SubagentStart` hook'u her alt ajana proje
  hafızasını (en çok 2500 karakter) ve raporunun sonuna
  `### Brain-Eleven bulguları` başlığıyla kalıcı bulgularını yazma talimatını
  veriyor. Ana dökümdeki rapor (ön plan araç sonucu ya da arka plan dönüşü)
  `subagent` rolüyle okunuyor; yalnız o başlığın maddeleri aday oluyor ve
  her zaman incelemeye düşüyor. Codex'te alt ajan hook'u yok. Sınır: alt
  ajanın raporuna yazmadığı ara bilgi hâlâ yakalanmıyor (alt ajan dökümleri
  okunmuyor). Kurulumda yeni hook için `install` yeniden çalıştırılmalı.
- **Büyük temizlik yapıldı.** 300'den fazla süreç belgesi, kontrat ve rapor;
  IG/PRE-13 eval korpusları; holdout ve graduation kalite kapıları; her
  istemde çalışan baseline karşılaştırması; ölü betikler ve bunların testleri
  kaldırıldı. Eski hali `pre-cleanup` etiketinde duruyor.
- Testler: 1563 geçti, 0 kırmızı (eskiden 15 kalıcı kırmızı vardı).
- `rollout ACTIVE` artık kapısız. Gerçek kurulum `SHADOW` + `shadow_recall`
  ile çalışıyordu; `rollout ACTIVE` ile normal moda geçilebilir.
  `approval ON` açık kaldıkça her hafıza yine onaydan geçer.
- Çalışan kısım: ana oturum yakalama, istem anında hatırlama (resmî 5/5,
  401 kayıtta 9/10), projeler arası referans, deneme süresi, `/study`.

## Sıradaki işler

v1.6 taslağı sahibin onayını bekliyor. İlk iş her durumda: kurulumu güncelle ve
v1.5'i gerçek oturumda sına.

## v1.5 maddeleri (kapandı 2026-11-15) — proje, ajanın bağlam penceresi olsun

Hedef: yapılan iş ve öğrenilen bilgi sıkıştırmadan (compaction) sonra da
kalsın; yeni ajana aynı şey yeniden öğretilmesin. Başarı ölçüsü: gerçek bir
sıkıştırmadan sonra "neredeyiz, sırada ne var" sorusu yalnız kayıtlardan
yanıtlanabilsin.

1. ~~Sıkıştırma özeti oturum kartına.~~ **Yapıldı.** Kart artık özetten dört
   şey tutuyor: kalınan yer (300 karakter), yapılan ve yarım kalan (ikişer madde,
   160'ar karakter), sıradaki adım. Onay istemez, sır süzgecinden geçer. Sınır:
   özette "karar" başlığı yok, kararlar ayrı tutulmuyor; kart büyüdü, oturum
   başındaki 1500 karakterlik pay aynı (madde 4'te ölçülecek).
2. ~~Sıkıştırmadan sonra oturum kendi kartını geri alsın.~~ **Yapıldı.** İki kök
   neden bulundu ve testle yeniden üretildi: sıkıştırma sonrası oturum başı
   "bu oturuma zaten verildi" sayılıp hiç bağlam vermiyordu; verseydi de oturumun
   kendi kartı dışarıda kalıyordu. Artık her sıkıştırmadan sonra bağlam bir kez
   daha veriliyor, oturumun kendi kartı en başta. Sınır: kart son yanıt
   kancasında güncelleniyor, yani o anki sıkıştırmanın özeti kartta olmaz
   (bir öncekininki olur). Canlı sıkıştırmada denenmedi.
3. ~~Her alt ajan raporu projenin altına iş kaydı olarak.~~ **Yapıldı.** Arka
   plandaki her alt ajan raporunun ilk satırı (300 karakter) `🔮 Companion/Oturumlar/
   <proje> - alt ajanlar.md` notuna eklenir (silinmez) ve son üçü oturum kartında
   durur; hafıza adayı olmaz, sır süzgecinden geçer. Çerçeve sızıntısı düzeldi:
   rapor artık dökümdeki temiz alandan okunuyor. Sınır: ön planda çalışan ve
   bulgular başlığı yazmayan alt ajanın raporu hâlâ görünmüyor; satırda ajan türü yok.
4. ~~Oturum başı = durum.~~ **Yapıldı.** Ölçüm (gerçek kurulum, `map`): oturum başı
   3.121 karakter; kart 1.500'de satır ortasında kesiliyordu, eski iş sonuçlarının
   "sıradaki" satırları ve kartın eski sıkıştırmadan kalan "sıradaki" satırı
   çoktan yapılmış işleri gösteriyordu. Artık: yalnız en yeni iş sonucu "sıradaki"
   taşır; sıkıştırmadan sonra yeni istek geldiyse kartın "kalınan yer / sıradaki"
   satırları gösterilmez; kart ya bütün verilir ya hiç. Sonra: 2.737 karakter.
   Dokunulmayan: sahip notları (bu projeyle ilgisiz satırlar var, sahibin metni),
   içi boş "CURRENT PROJECT STATE" başlığı (282 karakter), ikinci kart sığmıyor.
5. ~~Model karnesi.~~ **Yapıldı (basit biçim, sahip kararı 2026-11-15).** Konusu
   `Model karnesi` ile başlayan onaylı kayıtlar (`Model karnesi - Opus 5.5`) her
   projede, her oturumun ve alt ajanın başında en üstte verilir (en çok 800
   karakter). Yeni yazım yolu yok: ders normal onaydan geçer, `topic` ile bağlanır.
   Sınır: sayı tutulmaz; hatayı sistem bulmaz, ajan yazar; karne modele göre
   süzülmez, hepsi herkese verilir. Gerçek kurulumda henüz karne kaydı yok.
6. ~~Skill'ler "neden" notuna bağlansın.~~ **Yapıldı (sahip kararı 2026-11-15:
   skill açılınca ver).** Konusu `Skill - <skill adı>` olan onaylı kayıtlar, o
   skill açıldığı anda (ajan açınca ya da sahip `/skill` yazınca) bağlama eklenir;
   en çok 800 karakter, yalnız Claude. Kuruluma iki kanca eklendi: `PostToolUse`
   (yalnız Skill aracı) ve `UserPromptExpansion`. Sınır: kancanın bağlam
   ekleyebildiği belgeden doğrulandı, gerçek oturumda denenmedi; skill her
   açılışta notu yeniden alır; gerçek kurulumda henüz böyle bir kayıt yok.
7. ~~`/orchestrate` sonuçlarını Brain-Eleven'a yazsın, karneyi okusun.~~ **Yapıldı
   (2026-11-15).** Depoda: `karne` komutu karneyi yazdırır (kayıtlı olmayan
   klasörden de). Skill'de (depo dışı, `~/.claude/skills/orchestrate`): faz sonunda
   iş kaydı (`receipt`) yazılır, karne Luna'nın iş emrine eklenir, yeni dersler
   "karne adayı" olarak listelenir ve sahibe sorulur. Anahtar:
   `brain_eleven_work_log` (açıldı). Skill'in eski karar kaydetme adımı sahibe
   sormadan hafızaya yazdığı için kapalı bırakıldı. Sınır: gerçek `/orchestrate`
   denemesi yapılmadı (sahip kararı: en sonda); iş kaydı için proje Brain-Eleven'a
   kayıtlı olmalı.

## v1.4 maddeleri (kapandı 2026-11-14) — ölçebilir hale getir

1. ~~Hatırlama sınamasının sorularını yenile.~~ **Yapıldı (sahip onayı 2026-11-14).**
   Beş sorudan biri eskisinden kaldı; dördü güncel kayıtlardan. Gerçek kurulumda
   (`map` profili): oturum başı 0/5 puan + 5/5 konu notunda, `--mode prompt` 5/5.
   `normal` profilde oturum başı ölçülmedi.
2. ~~Sınama harita profilini anlasın.~~ **Yapıldı.** `map` profilinde yanıtı tutan
   kaydın konusu oturum başındaki listede ise durum `IN_TOPIC_NOTE` (bir okuma
   uzakta); ayrı sayılır, puana girmez. Eski beş soruda oturum başı 0/5, biri konu notunda
   (üçünün yanıtı hafızada değil); taslak beş soruda oturum başı 0/5 puan + 5/5 konu notunda,
   `--mode prompt` 5/5. Sınır: taslak sorular var olan kayıtlardan seçildi, yani
   kolay; ajanın notu gerçekten açtığını ölçmez.
3. ~~Bekleyen adayları ayıkla.~~ **Yapıldı (2026-11-14).** 80 adayı Sonnet
   ayıkladı, orkestratör denetledi: 17'si `decide` ile sohbetten onaylandı (ilk
   gerçek deneme; 14 günlük deneme süresinde), 63'ü reddedildi. Bulunan hata:
   alt ajan teslim çerçevesinin metni 9 adayın içine sızmıştı; değerli dördü
   kirli haliyle kabul edilmedi, `remember.py` ile temiz yazıldı (bu yol kaydı
   doğrudan onaylı yazar, deneme süresi yok). Sızıntının düzeltmesi v1.5 madde 3.
4. ~~Eski kurulum betiğini sil.~~ **Yapıldı.** `install-cross-project-memory.py`,
   yalnız onun kurduğu hook ve `legacy` şablonları ve testleri silindi.
   `context-compiler.py` ve `remember_opt_in.py` kaldı: eski kurulumlarda duran
   hook dosyaları hâlâ onları çağırabilir.

## v1.3 maddeleri (kapandı 2026-11-13) — Obsidian'dan oku

Ölçüm (2026-11-11): 100 etkin kayıt, hiçbiri konu taşımıyordu. Bölmeden harita
kazandırmıyor: kayıt başına 60 karakterlik başlıkla harita 1.716 karakter
(bugünkü oturum başı 2.301), tek ayrıntı için notun tamamı (+6.319) okunuyor.

1. ~~Konu alanı.~~ **Yapıldı.** Kayıtta `topic` alanı; `topic` komutu listeler ve
   atar, `decide --topic` onaylananı konuya bağlar. Yalnız gruplar; içerik,
   durum ve onay değişmez. Sınır: yerine yenisi yazılan (supersede) kayıt konuyu
   devralmıyor.
2. ~~Mevcut 100 kaydı konulandır.~~ **Yapıldı (2026-11-12).** Sahibin sohbetteki
   onayıyla 100 kaydın tamamı 20 konuya ayrıldı (5 grup).
3. ~~Konu notları.~~ **Yapıldı.** Konusu olan kayıt `Hafıza/<proje>/<konu>.md`
   notunda; proje notu **Konular** başlığıyla harita. Gerçek boylar: harita
   299–654, konu notu 1.133–3.618 karakter. Konular arası bağlantı yok.
4. ~~Konu haritası.~~ **Yapıldı, seçilebilir.** `profile map`: oturum başında kayıt
   metni yerine konu listesi (Brain-Eleven'da 2.301 → 581 karakter, 797 → 198
   token tahmini); istem anı hatırlama aynen. Varsayılan `normal` değişmedi,
   `recall-probe`'a dokunulmadı. Sınır: bu profilde sahip bildirimi satırı yok.
5. **Ölçüm.** Ertelendi (sahip kararı 2026-11-13). Oturum başı kısmı madde 4'te
   ölçüldü; ajanın not açınca toplam ne harcadığı gerçek kullanım ister.

## v1.2 maddeleri (kapandı 2026-11-11) — adaylar boşa gitmesin

1. ~~Onay yükünü azalt.~~ **Yapıldı.** Ölçüm: süresi dolan 1.172 adayın 828'i
   zaten gürültü/tekrar işaretliydi; gerçek kayıp "sahibi baksın" denip
   bakılmayan 164 (180'i hiç değerlendirilmemiş). `digest` vardı, eksik olan
   onay yoluydu: `decide --accept/--reject` sahibin sohbetteki sözünü uygular
   (`beyin` skill'i adayları sohbette gösterir). Bu yolla yazılan kayıt
   "Sohbetten onay" notunu taşır ve deneme süresinde kalır. Başarı ölçüsü: bir
   hafta sonra süresi dolan "sahibi baksın" adayı sayısı.
2. ~~Oturum başı hatırlamayı düzelt.~~ **Yapıldı.** Oturum başı yer sayısı 8 → 12
   (sahip kararı). `recall-probe` oturum başı 2/5 → 4/5, `--mode prompt` 5/5
   (değişmedi). Kalan tek yanıt (SRT-00) `stale_candidate` işaretli olduğu için
   bilerek arkada. Not: beş test sorusu eski döneme ait; yenilemek sahibin kararı.
3. **`/remember` ve `/study` kurulumu.** `install` artık iki komutu da
   `~/.claude/commands/` altına yazıyor; eski kurulumun kopyasını (manifestindeki
   özetle tanıyıp) devralıyor, sahibin değiştirdiği dosyaya dokunmuyor. Kalan:
   `install-cross-project-memory.py`, yalnız onun kullandığı hook şablonları ve
   testlerinin silinmesi (sahip onayı).
4. ~~Codex yakalaması.~~ **İncelendi, hata yok.** Son 40 Codex oturumunun hepsi
   kayıtlı olmayan klasörlerde açılmış; `CWD_NOT_REGISTERED` doğru sonuç
   (yakalanması istenen klasör için `project add`). Çift hook uyarısındaki
   `config.toml` girdisi Brain-Eleven'ın değil, başka bir aracın. `doctor`
   önerileri artık ikisini de böyle açıklıyor.

## v1.1 maddeleri (kapandı 2026-11-11) — yakalamayı güvenilir yap

1. ~~Sessiz hataları görünür yap.~~ **Yapıldı.** Ctrl+Alt+B (`yakala pano`)
   başarısız olunca içeriksiz bir kod kaydediliyor (`EMPTY`, `SECRET`,
   `TOO_LONG`, `FILE_TOO_LARGE` ya da hata sınıfının adı); `yakala liste`
   `son_deneme`, `doctor` `last_yakala` ve bir öneri satırı gösteriyor.
2. **Ölü mektup kuyruğu.** 18 `REVIEW_PERSIST_FAILED` işi gerçek kurulumda
   yeniden kuyruğa alındı (2026-11-11) ve yeni kodla işlendi. Kalan 25 `TRANSCRIPT_NOT_FOUND` ve
   7 `TRANSCRIPT_OWNERSHIP_UNVERIFIED` işinin dökümü artık diskte yok:
   kurtarılamaz, yalnız neden silindikleri (saklama süresi mi) anlaşılmalı.
3. ~~Alt ajan ölçümü.~~ **Yapıldı (2026-11-11).** Son 30 günde 403 alt ajan
   raporunun 37'si (%9) bulgular başlığıyla bitmiş; yalnız talimatın açıkça
   verildiği projelerde yazılıyor. Bu raporlardan çıkan 262 adayın hiçbiri
   onaylanmadı ya da reddedilmedi: 228'i bakılmadan süresi doldu, 34'ü bekliyor.
   Karar: `subagents/*.jsonl` dökümleri okunmayacak; darboğaz yakalama değil,
   adayların bakılmadan düşmesi (sonraki sürüm konusu).
4. **Durum satırı ve küçük temizlik.** Hiçbir yerden çağrılmayan
   `weekly_recall_check*.ps1` ve `post_session_maintenance.py` silindi (bakım
   testleri artık doğrudan `brain_eleven.runtime.maintenance`'ı sınıyor).
   `memory_backup.py` kaldı. `install-cross-project-memory.py` de kaldı:
   `/remember` ve `/study` komut dosyalarını kuran tek yol o. StateStore'daki
   "V2 SHADOW" satırı kod değil, kurulumdaki veriydi: `close-milestone` komutu
   açık kilometre taşını tamamlandı sayıyor, kapanan taş durum satırında
   görünmüyor. Gerçek kurulumda güncellemeden sonra bir kez çalıştırılmalı.
5. **Markdown'dan geri yazım.** Yapılmadı; bu sürümde ihtiyaç görülmedi.

## Açık konular

- `doctor`'daki `review_pending` gürültü işaretli adayları da sayıyor (2026-11-11:
  65'in 13'ü gerçekten sahibe kalan; 2026-11-13: 80, ayrımı ölçülmedi).
- `recall-probe` soruları var olan kayıtlardan seçildi (kolay); zor soru eklemek
  sahibin kararı.
- `map` profilinde ajanın doğru konu notunu kendiliğinden açıp açmadığı ölçülmedi.
- Canlı doğrulanmayanlar: alt klasörde gerçek oturum, fiziksel Ctrl+Alt+B.
- Luna (Hermes) kotası açılınca etiketli sette ölçülecek.
- Codex çift hook uyarısı sürüyor: `config.toml`'daki girdi başka bir aracın; taşımak sahibin kararı.
- `kur.ps1` yalnız Windows; başka sistemde üç adım elle.

## reconcile taraması önbelleği
`reconcile_completed` her 2 sn'de `capture/completed` içindeki tüm dosyaları
yeniden okuyup bir iş parçacığını %100 CPU'da tutuyordu. Kararı kesinleşmiş
dosya adları (SessionEnd değil ya da niyeti var) süreç içinde önbelleğe alınır;
yeni dosya yine yakalanır. Başlangıçtan sonraki ilk çağrı tam tarar.
