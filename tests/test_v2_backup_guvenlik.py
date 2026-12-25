"""Daily backup: secret coverage, scanned-is-pushed, unfinished git states and the environment of its children."""

from __future__ import annotations

import gzip
import http.server
import io
import json
import os
import random
import shlex
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from brain_eleven.runtime import backup
from brain_eleven.vault.paths import state_dir_for_vault

from .test_v2_backup import NOW, SECRET, _git, _remote_count, env  # noqa: F401

DAY = timedelta(days=1)
MIXED = "Ab1" * 16


def _files(bare: Path) -> list[str]:
    out = _git(bare, "-c", "core.quotepath=false", "ls-tree", "-r", "--name-only", "main")
    return out.split("\n")[:-1]


def _index_state(vault: Path) -> tuple[str, str, str]:
    refs = subprocess.run(["git", "show-ref", "--heads"], cwd=vault, capture_output=True, text=True).stdout
    return _git(vault, "ls-files", "-s"), _git(vault, "status", "--porcelain", "-uall"), refs


# ---------------------------------------------------------------- 1: secret coverage
@pytest.mark.parametrize(
    "name,data",
    [
        (".obsidian/plugins/x/data.json", json.dumps({"openAIApiKey": MIXED}).encode()),
        (".obsidian/plugins/x/data.json", json.dumps({"password": "Kedi1234"}, indent=2).encode()),
        ("a.json", json.dumps({"token": MIXED}).encode()),
        ("a.json", json.dumps({"client_secret": MIXED}).encode()),
        ("ornek.md", ('```\n{"apiKey": "%s"}\n```' % MIXED).encode()),
        ("bom.md", f"password: {SECRET}".encode("utf-16")),
        ("bom-be.md", b"\xfe\xff" + "şifre: Kedi1234!x".encode("utf-16-be")),
        ("bomsuz.md", "uzun bir not\nşifre: Kedi1234!x".encode("utf-16-le")),
        ("bomsuz-be.md", "uzun bir not\nşifre: Kedi1234!x".encode("utf-16-be")),
        ("karisik.md", ("duz metin\n" * 1000).encode() + f"token: {SECRET}".encode("utf-16-le")),
        ("şifre notu İı.md", f"api_key = {SECRET}".encode()),
    ],
)
def test_sir_bicimleri_durdurur(env, name, data):
    vault, bare, _ = env
    path = vault / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    result = backup.simdi(vault, NOW)
    assert (result["status"], result.get("not")) == ("gizli_anahtar", name)
    assert _git(bare, "rev-list", "--all", "--count").strip() == "0"


@pytest.mark.parametrize(
    "line",
    [
        "postgresql://brain:gizli-sozcuk@sunucu/db",
        "Authorization: Basic a2VkaTprb3Bla2tl",
        "Authorization: Bearer " + "abcdefgh" * 4,
        "Cookie: tema=koyu; session=" + "abcdefgh" * 4,
        "client_secret=" + "abcdefgh-ijkl" * 2,
        'curl url?k%3Dsk-' + "abcdefgh" * 4,
    ],
)
def test_baglanti_ve_oturum_bilgisi_durdurur(env, line):
    vault, _, _ = env
    (vault / "baglanti.md").write_text(f"# Sunucu\n\n{line}\n", encoding="utf-8")
    assert backup.simdi(vault, NOW)["status"] == "gizli_anahtar"


def test_oturum_kimligi_ve_duz_yazi_durdurmaz(env):
    vault, _, _ = env
    lines = ["session_id: 35dffafeb9c59716", "session: 2026-12-24-sabah-oturumu", "auth: middleware/token.py", "pwd: kullanıcının seçtiği"]
    (vault / "duz.md").write_text("\n".join(lines), encoding="utf-8")
    assert backup.simdi(vault, NOW)["status"] == "tamam"


@pytest.mark.parametrize("spec", ["https://git-lfs.github.com/spec/v1", "https://hawser.github.com/spec/v1", "http://git-media.io/v/2"])
def test_lfs_dosyasi_durdurur(env, spec):
    vault, bare, _ = env
    oid = "a1" * 32
    (vault / "video.bin").write_text(f"version {spec}\noid sha256:{oid}\nsize 5\n", newline="\n")
    result = backup.simdi(vault, NOW)
    assert (result["status"], result["not"]) == ("okunamadi", "video.bin") and "LFS" in result["reason"]
    assert _git(bare, "rev-list", "--all", "--count").strip() == "0"


def test_replace_ref_taramayi_kandiramaz(env):
    vault, bare, _ = env
    (vault / "gizli.md").write_text(f"api_key = {SECRET}", encoding="utf-8")
    real = _git(vault, "hash-object", "-w", "gizli.md").strip()
    (vault / "temiz.txt").write_text("temiz", encoding="utf-8")
    clean = _git(vault, "hash-object", "-w", "temiz.txt").strip()
    _git(vault, "replace", real, clean)
    assert backup.simdi(vault, NOW)["status"] == "gizli_anahtar"
    assert _git(bare, "rev-list", "--all", "--count").strip() == "0"


@pytest.mark.parametrize("names", [("a.txt", "z.json"), ("ayar",)])
def test_json_kurali_her_yola_ve_icerige_bakar(env, names):
    vault, _, _ = env
    for name in names:
        (vault / name).write_text('{"password": "Kedi1234"}', encoding="utf-8")
    assert backup.simdi(vault, NOW)["status"] == "gizli_anahtar"


@pytest.mark.parametrize("committed", [False, True])
def test_bozuk_json_baska_adla_da_yakalanir(env, committed):
    vault, _, _ = env
    for name in ("a.txt", "z.json"):
        (vault / name).write_text('// yorum\n{"password": "Kedi1234",}', encoding="utf-8")
    if committed:  # only in an unpushed commit, gone from the last one
        _git(vault, "add", "-A")
        _git(vault, "commit", "-q", "-m", "A")
        _git(vault, "rm", "-q", "a.txt", "z.json")
        _git(vault, "commit", "-q", "-m", "B")
    assert backup.simdi(vault, NOW)["status"] == "gizli_anahtar"


def test_siradan_json_ornegi_durdurmaz(env):
    vault, _, _ = env
    (vault / "ornek.md").write_text('Örnek: {"password": "string", "token": "<token>", "tokenizer": "cl100k_base"}', encoding="utf-8")
    (vault / "a.json").write_text(json.dumps({"password": "", "tokenizer": "cl100k_base", "token": 5}), encoding="utf-8")
    assert backup.simdi(vault, NOW)["status"] == "tamam"


def test_buyuk_dosya_adiyla_durdurur(env, monkeypatch):
    vault, bare, _ = env
    monkeypatch.setattr(backup, "MAX_BLOB_BYTES", 1000)
    (vault / "video.bin").write_bytes(b"x" * 1001)
    result = backup.simdi(vault, NOW)
    assert result["status"] == "okunamadi" and "video.bin" in result["reason"]
    assert _git(bare, "rev-list", "--all", "--count").strip() == "0"


@pytest.mark.skipif(os.name != "nt", reason="an open file blocks readers only on Windows")
def test_okunamayan_dosya_adiyla_durdurur(env):
    import ctypes

    vault, _, _ = env
    (vault / "kilitli.md").write_text("x", encoding="utf-8")
    create = ctypes.windll.kernel32.CreateFileW
    create.restype = ctypes.c_void_p
    handle = create(str(vault / "kilitli.md"), 0x80000000, 0, None, 3, 0, None)  # no sharing
    try:
        result = backup.simdi(vault, NOW)
    finally:
        ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(handle))
    assert result["status"] == "okunamadi" and "kilitli.md" in result["reason"]
    assert "kilitli.md" in backup.ozet_satirlari(vault, NOW)[1]


@pytest.mark.skipif(os.name != "nt", reason="path length limit is a Windows matter")
@pytest.mark.parametrize("longpaths", ["true", "false"])
def test_uzun_yol_sessizce_atlanmaz(env, longpaths):
    vault, bare, _ = env
    _git(vault, "config", "core.longpaths", longpaths)
    deep = vault.joinpath(*["k" * 45] * 6)
    os.makedirs("\\\\?\\" + str(deep))
    with open("\\\\?\\" + str(deep / "s.md"), "w") as stream:
        stream.write(f"api_key = {SECRET}")
    result = backup.simdi(vault, NOW)
    assert result["status"] in ("gizli_anahtar", "okunamadi") and "kkk" in result["reason"]
    assert _git(bare, "rev-list", "--all", "--count").strip() == "0"
    shutil.rmtree("\\\\?\\" + str(vault / ("k" * 45)))


@pytest.mark.skipif(os.name == "nt" or getattr(os, "geteuid", lambda: 0)() == 0, reason="needs POSIX permissions")
def test_okunamayan_klasor_adiyla_durdurur(env):
    vault, _, _ = env
    (vault / "kapali").mkdir()
    (vault / "kapali" / "n.md").write_text("x")
    (vault / "kapali").chmod(0)
    try:
        result = backup.simdi(vault, NOW)
    finally:
        (vault / "kapali").chmod(0o700)
    assert result["status"] == "okunamadi" and "kapali" in result["reason"]


# ---------------------------------------------------------------- 1b: rules by file kind
def _stops(name: str, text: str) -> bool:
    return backup._has_secret(text.encode(), {name})


@pytest.mark.parametrize("name", ["main.js", "x.mjs", "x.cjs", "x.ts", "styles.css", "main.js.map", "ikon.svg"])
def test_kodda_yalniz_kesin_anahtarlar(name):
    code = """token=this.tokenizer.space(e);refresh_token:this.settings.refreshToken,password=Buffer.from(password,"x")
    if(k==="-----BEGIN PRIVATE KEY-----")pk_some_long_identifier2_name;AKIAIOSFODNN7EXAMPLE;"token":"abcdabcdabcd\""""
    assert not _stops(name, code)
    for key in ("sk-proj-" + MIXED, "sk-ant-" + MIXED, "ghp_" + MIXED, "github_pat_" + MIXED, "glpat-" + MIXED, "AKIA" + "ABCDEFGH12345678",
                "xoxb-" + MIXED, "123456789:AAF" + MIXED[:32], "-----BEGIN " + "RSA PRIVATE KEY-----\\n" + MIXED):
        assert _stops(name, f'{code}\nvar k="{key}"'), key
        assert _stops(name, f'{code}\nvar k="satir\\n{key}"'), key


@pytest.mark.parametrize("name", ["s.js", "s.ts", "s.vue", "d.json"])
@pytest.mark.parametrize(
    "text",
    [
        '{"uri":"https://admin:Hunter2xyz99@couch.example.com/db"}', '{"db":"postgres://ali:Hunter2xyz99@h/db"}', '{"db":"redis://:Hunter2xyz99@h"}',
        '{"headers":"Authorization: Bearer %s"}' % MIXED, '{"Authorization":"Bearer %s"}' % MIXED, '{"Authorization":"Basic a2VkaTprb3Bla2tl"}',
        '{"cookie":"Cookie: sid=%s"}' % MIXED, '{"Cookie":"tema=koyu; session=%s"}' % MIXED,
    ],
)
def test_degeri_belli_sir_her_turde_durur(name, text):
    assert _stops(name, text)


@pytest.mark.parametrize("text", ['const TMDB_API_KEY = "%s";' % ("a1b2c3d4" * 4), "const password='Hunter2xyz99'", "secret:`Hunter2xyz99`", '{"client-secret":"Hunter2xyz99"}', 'const password: string = "Hunter2xyz99"'])
def test_kodda_tirnakli_sir_durur(text):
    assert _stops("s.js", text)


@pytest.mark.parametrize(
    "text",
    [
        'const API_KEY = "YOUR_API_KEY_1"', 'password = "${DB_PASSWORD_1}"', 'token: "tokenizer"', 'token: tokens2list[0]', 'const token = "./auth2/token.js"',
        'fetch("https://"+user+":"+pass1+"@"+host)', "`https://${user}:${pass1}@host`", "postgres://user:password@localhost/db", "https://u:<password>@h", "proto://:password@host",
        "headers:{Authorization:`Bearer ${this.settings.token}`}", 'Authorization:"Bearer YOUR_ACCESS_TOKEN"', "authorization: await this.oauth2.getAuthorizationHeader()",
        "cookie:a,b,session=this.createSession2(x)", "password=this.options.proxy.password",
    ],
)
def test_kodda_yer_tutucu_ve_ifade_gecer(text):
    assert not _stops("s.js", text)


@pytest.mark.parametrize(
    "line",
    [
        "DB_PASSWORD=${DB_PASSWORD:-Hunter2xyz99}", "password: ${DB_PASSWORD:-Hunter2xyz99}", "url: ${DB_PASSWORD:-Hunter2xyz99}", "şifre: ${X:-Hunter2xyz99}",
        "password: {{ x | default('Hunter2xyz99') }}", 'api_key: "{{ x | default("Hunter2xyz99") }}"', "token: ${{ secrets.X || 'Hunter2xyz99' }}",
    ],
)
def test_varsayilan_degerdeki_sir_durur(line):
    assert _stops("n.yaml", line) and _stops("d.json", json.dumps({"password": line.split(" ", 1)[-1]}, ensure_ascii=False))


@pytest.mark.parametrize("line", ["DB_PASSWORD=${DB_PASSWORD_1}", "password: {{ db_password_1 }}", "secret: {{db.password1.value}}", "token: ${{ secrets.GITHUB_TOKEN }}", "GITHUB_TOKEN=${{secrets.GITHUB_TOKEN}}", "password: ${DB_PASSWORD:-changeme}"])
def test_ciplak_degisken_adi_gecer(line):
    assert not _stops("n.yaml", line)


@pytest.mark.parametrize("line", ["const token = options.identityToken;", "password = this.options.proxy.password", "refresh_token = this.settings.refreshToken,", "var token = tokenSource.Token;", "token = self.config.access_token"])
def test_notta_noktali_ad_gecer(line):
    assert not _stops("n.md", f"```js\n{line}\n```")
    assert _stops("n.md", f"```js\n{line}\n```\npassword: abc.def.Hunter2xyz")


@pytest.mark.parametrize("piece", ["cookie:", "cookie: a;", '"password":"a', '"password":"\\\\', "{{token ", "${", "a://b:", "authorization: basic "])
def test_uzun_satirda_yeni_kaliplar_hizli(piece):
    start = time.monotonic()
    for name in ("a.js", "a.json", "a.md"):
        _stops(name, piece * (300_000 // len(piece)))
    assert time.monotonic() - start < 20


@pytest.mark.parametrize("line", ["password: correct.horse.battery.staple", "password: kirmizi.balik.deniz", "token: Mavi.Kedi.Agacta"])
def test_noktali_parola_cumlesi_durur(line):
    assert _stops("n.md", line)


def test_kodda_noktalama_iceren_deger_sir_sayilmaz():
    for value in ("a1(),b2[c]", "x=1;password", "{key1:value}", "<b2>token</b2>"):
        assert not _stops("s.js", f'token="{value}"'), value
    assert _stops("s.js", 'password:"Kedi!42$xyz"')


def test_ikili_dosya_bir_kez_taranir(monkeypatch):
    import random

    noise = random.Random(3).randbytes(300_000)
    bitmap = b"BM" + b"\0" * 200_000 + bytes(range(256)) * 100
    scans = []

    class Spy:
        def finditer(self, text):
            scans.append(len(text))
            return iter(())

    monkeypatch.setattr(backup, "KEY_PATTERNS", (Spy(),))
    for data in (noise, bitmap):
        scans.clear()
        assert not backup._has_secret(data, {"a.js"}) and len(scans) == 1
    monkeypatch.undo()
    for data in (noise, bitmap):  # still found in there, in either width
        for encoding in ("utf-8", "utf-16-le", "utf-16-be"):
            assert backup._has_secret(data + b"\0\0" + f"api_key = {SECRET}".encode(encoding) + b"\0\0" + data, {"a.png"}), encoding


def test_eklenti_kodu_yedegi_durdurmaz(env):
    vault, bare, _ = env
    plugin = vault / ".obsidian" / "plugins" / "ornek"
    plugin.mkdir(parents=True)
    (plugin / "main.js").write_text("fetch(u,{refresh_token:this.settings.refreshToken,token=this.tokenizer.space(e)})", encoding="utf-8")
    assert backup.simdi(vault, NOW)["status"] == "tamam"


@pytest.mark.parametrize(
    "value",
    ["#ff00aa", "#ff00aa80", "comment", "Enter your password 1", "YOUR_API_KEY_1", "https://a.b/c1234567", "./src/auth2/x", "../auth2/tokens", "~/auth2/tokens", "/etc/auth2/tokens", "C:\\auth2\\Tokens", "", "^9.0.2-beta1", "${KEY_NAME1}"],
)
def test_jsonda_anahtara_benzemeyen_deger_gecer(value):
    assert not _stops("a.json", json.dumps({"code-token": value, "apiKey": value}))


@pytest.mark.parametrize("value", ["", "Enter your password", "Enter your password 1", "string", "password", "YOUR_PASSWORD", "********", "${DB_PASSWORD}", "{{ db.password }}", "<password>", "always", "^9.0.2-beta1", "Kedi"])
def test_jsonda_parola_olmayan_deger_gecer(value):
    assert not _stops("a.json", json.dumps({"x-password": value}))


@pytest.mark.parametrize("label", ["password", "db_passwd", "passphrase", "parola", "şifre", "sifre"])
@pytest.mark.parametrize("value", ["kirmizibalik", "Kedi42!", "src/auth2/tokens", "/ab12cd34", "don't\"42x"])
def test_jsonda_tek_sozcuk_parola_durur(label, value):
    text = json.dumps({label: value}, ensure_ascii=False)
    assert _stops("a.json", text) and _stops("n.md", f"```\n{text}\n```") and _stops("a.json", json.dumps({"ic": text}, ensure_ascii=False))


@pytest.mark.parametrize("value", ["Kedi1234", "wJalrXUtnFEMI/K7MDENG+bPxRfi", "ab12cd34/ef56gh78/ij90kl12", "279a2e9d-83b3-c416-7e2d-f721593e42a0:fx", "Bearer " + MIXED])
def test_jsonda_anahtara_benzeyen_deger_durur(value):
    assert _stops("data.json", json.dumps({"x_api_key" if value[0] != "B" else "Authorization": value}))


@pytest.mark.parametrize(
    "line",
    [
        "Authorization: Bearer YOUR_ACCESS_TOKEN", "Bearer authentication-based giriş", "token: [[Token-Tasarrufu-Notu]]",
        "sk-learn-kullanim-ornekleri-notu", "postgres://user:password@localhost/db", "postgres://USER:PASS@host",
        "client_secret=YOUR_CLIENT_SECRET", "password = getpass.getpass()", "token = secrets.token_urlsafe(32)",
        "MAX_TOKEN=4096", "SSH_KEY=~/.ssh/id_ed25519", "API_KEY=${OPENAI_KEY_1}", "API_KEY=YOUR_KEY_1", "TOKEN_KEY=src/auth2/token.py",
        "pwd: Hunter2xyz99", "sid: " + MIXED, "Cookie: PHPSESSID=" + MIXED,
    ],
)
def test_notta_yer_tutucu_gecer(line):
    assert not _stops("n.md", f"# Not\n\n{line}\n")


@pytest.mark.parametrize(
    "line",
    [
        "TELEGRAM_BOT_TOKEN=123456789:AAF" + "x9Kq" * 8, "Bot 123456789:AAF" + "x9Kq" * 8,
        "DEEPL_API_KEY=279a2e9d-83b3-c416-7e2d-f721593e42a0:fx", "DB_SECRET=Hunter2xyz99", 'export DB_PASSWORD="Hunter2xyz99"',
        "AccountName=a;AccountKey=" + "Ab1/" * 20 + "==;", "PuTTY-User-Key-File-3: ssh-ed25519\nPrivate-Lines: 1\nAAAA",
        "postgres://user:Kedi1234@localhost/db", "Authorization: Bearer YOUR_ACCESS_TOKEN\nAuthorization: Bearer " + MIXED,
        "token: [[Token-Tasarrufu-Notu]]\ntoken: " + MIXED, "password: correct-horse-battery-staple",
    ],
)
def test_notta_gercek_deger_durur(line):
    assert _stops("n.md", f"# Not\n\n{line}\n")
    assert backup._has_secret(line.encode(), {"a.js", "n.md"})


def test_sir_mesaji_ne_yapilacagini_soyler(env):
    vault, _, _ = env
    backup.simdi(vault, NOW)
    (vault / "g.md").write_text(f"api_key = {SECRET}", encoding="utf-8")
    fresh = backup.simdi(vault, NOW + DAY)["reason"]
    assert "g.md" in fresh and ".gitignore" in fresh and "rm --cached" not in fresh and "commit" not in fresh
    (vault / "not.md").write_text(f"api_key = {SECRET}", encoding="utf-8")
    (vault / "g.md").unlink()
    assert 'git rm --cached -- "not.md"' in backup.simdi(vault, NOW + DAY)["reason"]  # tracked: .gitignore alone is not enough
    _git(vault, "commit", "-qam", "A")
    (vault / "not.md").write_text("temiz", encoding="utf-8")
    old = backup.simdi(vault, NOW + DAY)["reason"]
    assert "gönderilmemiş" in old and "git reset --soft refs/remotes/origin/main" in old
    _git(vault, "reset", "--soft", "refs/remotes/origin/main")  # the advice works
    assert backup.simdi(vault, NOW + DAY)["status"] == "tamam"


def test_ilk_yedekte_eski_sir_icin_oneri_ise_yarar(env):
    vault, bare, _ = env
    (vault / "g.md").write_text(f"api_key = {SECRET}", encoding="utf-8")
    _git(vault, "add", "-A")
    _git(vault, "commit", "-qm", "A")
    (vault / "g.md").write_text("temiz", encoding="utf-8")
    _git(vault, "commit", "-qam", "B")
    (vault / "commitsiz.md").write_text("c", encoding="utf-8")
    before = {p.name: p.read_bytes() for p in vault.glob("*.md")}
    reason = backup.simdi(vault, NOW)["reason"]
    assert "'git update-ref -d HEAD'" in reason and "commit geçmişini sıfırlar" in reason and "dosyalar" in reason
    _git(vault, "update-ref", "-d", "HEAD")
    assert {p.name: p.read_bytes() for p in vault.glob("*.md")} == before
    assert backup.simdi(vault, NOW + DAY)["status"] == "tamam"
    assert _files(bare) == ["commitsiz.md", "g.md", "not.md"] and SECRET not in _git(bare, "log", "-p", "main")


def test_koseli_parantezli_ad_icin_oneri_ise_yarar(env):
    vault, bare, _ = env
    name = "eklenti [x].md"
    for other in (name, "eklenti x.md"):
        (vault / other).write_text("a", encoding="utf-8")
    backup.simdi(vault, NOW)
    (vault / name).write_text(f"api_key = {SECRET}", encoding="utf-8")
    reason = backup.simdi(vault, NOW + DAY)["reason"]
    pattern, command = reason.split("şu satırı ekle: ")[1].split(" ve '")
    assert pattern == "eklenti \\[x\\].md"
    (vault / ".gitignore").write_text(pattern + "\n", encoding="utf-8")
    subprocess.run(shlex.split(command.split("'")[0]), cwd=vault, check=True, capture_output=True)
    assert backup.simdi(vault, NOW + DAY)["status"] == "tamam"
    assert _files(bare) == [".gitignore", "eklenti x.md", "not.md"] and (vault / name).exists()


@pytest.mark.parametrize("name", ["a $(whoami).md", "a`b.md", "a;b.md", "a'b.md", "a&b.md", 'a"b.md', "a\nb.md", "a\x1b[2Jb.md", "!a.md"])
def test_tehlikeli_adla_komut_onerilmez(monkeypatch, name):
    monkeypatch.setattr(backup, "_git", lambda *a, **k: (0, ""))  # tracked; such names cannot all exist on Windows
    advice = backup._secret_advice(Path("."), None, "HEAD", name, False)
    assert ".gitignore" in advice and "git rm" not in advice and name not in advice
    shown = backup._hit("okunamadi", "x", name)["reason"]
    assert shown.isprintable() and shown.endswith(".md")


@pytest.mark.parametrize("name", ["-x.md", "Şifre notu (2) [ı]/a_b.md"])
def test_guvenli_adla_komut_onerilir(monkeypatch, name):
    monkeypatch.setattr(backup, "_git", lambda *a, **k: (0, ""))
    assert f'rm --cached -- "{name}"' in backup._secret_advice(Path("."), None, "HEAD", name, False)


def test_refspecsiz_depoda_taban_yine_uzaktan_gelir(env):
    vault, bare, _ = env
    (vault / "g.md").write_text(f"api_key = {SECRET}", encoding="utf-8")
    _git(vault, "add", "-A")
    _git(vault, "commit", "-qm", "A")
    _git(vault, "push", "-q", "origin", "main")
    _git(vault, "config", "--unset-all", "remote.origin.fetch")
    _git(vault, "update-ref", "-d", "refs/remotes/origin/main")
    (vault / "g.md").write_text("temiz", encoding="utf-8")
    assert backup.simdi(vault, NOW)["status"] == "tamam"  # the old value is on the remote already
    assert _remote_count(bare) == 2


# ---------------------------------------------------------------- 4b: addresses
@pytest.mark.parametrize("url", ["http://github.com/o/r.git", "HTTP://github.com/o/r"])
def test_sifresiz_adres_ozel_sayilmaz(env, monkeypatch, url):
    monkeypatch.setattr(backup, "_gh_repo_private", lambda slug: True)
    assert backup._is_private(env[0], "https://github.com/o/r.git") is True
    assert backup._is_private(env[0], url) is False


def test_ag_yolu_ozel_sayilmaz(env, monkeypatch):
    vault, bare, _ = env
    assert backup._is_private(vault, str(bare)) and backup._is_private(vault, bare.as_uri())
    monkeypatch.setattr(Path, "is_dir", lambda self: True)
    monkeypatch.setattr(Path, "is_file", lambda self: True)
    for url in ("file:////server/pay/r.git", "file://server/pay/r.git", "\\\\server\\pay\\r.git", "//server/pay/r.git", "/\\server/pay/r.git"):
        assert backup._is_private(vault, url) is False, url
    # a drive letter or link that leads to a share
    monkeypatch.setattr(backup.os.path, "realpath", lambda path, **k: "\\\\server\\pay\\r.git")
    assert backup._is_private(vault, "Z:/r.git" if os.name == "nt" else "/mnt/r.git") is False


def test_push_adresi_farkliysa_durur(env):
    vault, bare, tmp = env
    other = tmp / "baska.git"
    _git(tmp, "init", "-q", "--bare", "-b", "main", str(other))
    _git(vault, "config", "remote.origin.pushurl", str(other))
    result = backup.simdi(vault, NOW)
    assert result["status"] == "push_adresi_farkli" and "pushurl" in result["reason"]
    assert any("push_adresi_farkli" in x for x in backup.ozet_satirlari(vault, NOW))
    assert _git(other, "rev-list", "--all", "--count").strip() == "0"
    _git(vault, "config", "remote.origin.pushurl", str(bare))
    assert backup.simdi(vault, NOW)["status"] == "tamam"


def test_ayni_deponun_iki_yazimi_farkli_sayilmaz(env):
    vault, bare, _ = env
    assert backup._same_repo(vault, "https://github.com/O/r.git", "git@github.com:o/r")
    assert not backup._same_repo(vault, "https://github.com/o/r.git", "git@github.com:o/r2")
    for other in (bare.as_posix(), bare.as_uri(), "../remote.git", f"{bare.as_posix()}/"):
        assert backup._same_repo(vault, str(bare), other), other
    assert not backup._same_repo(vault, str(bare), "../baska.git")
    assert not backup._same_repo(vault, str(bare), "https://github.com/o/r.git")


# ---------------------------------------------------------------- 2: what is scanned is what is pushed
@pytest.mark.parametrize("step", ["_scan_unpushed", "_commit"])
def test_calisirken_yazilan_dosya_gonderilmez(env, monkeypatch, step):
    vault, bare, _ = env
    backup.simdi(vault, NOW)
    (vault / "c.md").write_text("c", encoding="utf-8")
    real = getattr(backup, step)

    def wrapped(*args):
        result = real(*args)
        (vault / "yeni.md").write_text(f"api_key = {SECRET}", encoding="utf-8")
        (vault / "c.md").write_text(f"api_key = {SECRET}", encoding="utf-8")
        return result

    monkeypatch.setattr(backup, step, wrapped)
    assert backup.simdi(vault, NOW + DAY)["status"] == "tamam"
    assert _files(bare) == ["c.md", "not.md"] and _git(bare, "show", "main:c.md") == "c"
    assert _git(vault, "status", "--porcelain", "-uall").split() == ["M", "c.md", "??", "yeni.md"]


def test_calisirken_atilan_commit_gonderilmez(env, monkeypatch):
    vault, bare, _ = env
    backup.simdi(vault, NOW)
    (vault / "c.md").write_text("c", encoding="utf-8")
    real = backup._commit

    def wrapped(*args):
        new = real(*args)
        (vault / "gizli.md").write_text(f"api_key = {SECRET}", encoding="utf-8")
        _git(vault, "add", "gizli.md")
        _git(vault, "commit", "-q", "-m", "kullanici")
        return new

    monkeypatch.setattr(backup, "_commit", wrapped)
    assert backup.simdi(vault, NOW + DAY)["status"] == "tamam"
    assert _files(bare) == ["c.md", "not.md"]


def test_sir_durdurunca_kullanici_indexi_ayni(env):
    vault, bare, _ = env
    backup.simdi(vault, NOW)
    (vault / "not.md").write_text("staged hal\n", encoding="utf-8")
    _git(vault, "add", "not.md")
    (vault / "not.md").write_text("son hal\n", encoding="utf-8")
    (vault / "gizli.md").write_text(f"api_key = {SECRET}", encoding="utf-8")
    before = _index_state(vault)
    assert backup.simdi(vault, NOW + DAY)["status"] == "gizli_anahtar"
    assert _index_state(vault) == before
    assert _git(vault, "show", ":not.md") == "staged hal\n"
    assert _remote_count(bare) == 1
    assert not list(state_dir_for_vault(vault).glob("backup-index*"))


def test_basaridan_sonra_index_temiz(env):
    vault, bare, _ = env
    backup.simdi(vault, NOW)
    (vault / "not.md").write_text("staged hal\n", encoding="utf-8")
    _git(vault, "add", "not.md")
    (vault / "not.md").write_text("son hal\n", encoding="utf-8")
    assert backup.simdi(vault, NOW + DAY)["status"] == "tamam"
    assert _git(vault, "status", "--porcelain") == "" and _git(bare, "show", "main:not.md") == "son hal\n"


def test_etiket_gonderilmez(env):
    vault, bare, _ = env
    _git(vault, "config", "push.followTags", "true")
    _git(vault, "add", "-A")
    _git(vault, "commit", "-q", "-m", "ilk")
    _git(vault, "tag", "-a", "v1", "-m", f"api_key = {SECRET}")
    assert backup.simdi(vault, NOW)["status"] == "tamam"
    assert _git(bare, "tag").strip() == ""


# ---------------------------------------------------------------- 3: unfinished git work
def _conflict(vault: Path) -> None:
    _git(vault, "checkout", "-q", "-b", "x")
    (vault / "not.md").write_text("x yani\n", encoding="utf-8")
    _git(vault, "commit", "-qam", "x")
    _git(vault, "checkout", "-q", "main")
    (vault / "not.md").write_text("main yani\n", encoding="utf-8")
    _git(vault, "commit", "-qam", "m")


@pytest.mark.parametrize("command", ["merge", "cherry-pick", "rebase"])
def test_yarim_islemde_dokunmaz(env, command):
    vault, bare, _ = env
    backup.simdi(vault, NOW)
    _conflict(vault)
    subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@t", command, "x"], cwd=vault, capture_output=True)
    before = _index_state(vault)
    result = backup.simdi(vault, NOW + DAY)
    assert result["status"] == "yarim_islem" and result["reason"]
    assert _index_state(vault) == before and _remote_count(bare) == 1
    _git(vault, command, "--abort")
    assert backup.simdi(vault, NOW + 2 * DAY)["status"] == "tamam"


def test_cakisma_isareti_olmadan_da_durur(env):
    vault, bare, _ = env
    backup.simdi(vault, NOW)
    (vault / "not.md").write_text("sakli\n", encoding="utf-8")
    _git(vault, "stash")
    (vault / "not.md").write_text("baska\n", encoding="utf-8")
    _git(vault, "commit", "-qam", "m")
    subprocess.run(["git", "stash", "pop"], cwd=vault, capture_output=True)  # conflict without MERGE_HEAD
    assert backup.simdi(vault, NOW + DAY)["status"] == "yarim_islem"
    assert _remote_count(bare) == 1


# ---------------------------------------------------------------- 4: the project folder must not be imported
def test_proje_klasorunden_modul_yuklenmez(env, monkeypatch):
    vault, bare, tmp = env
    proje = tmp / "proje"
    (proje / "brain_eleven" / "runtime").mkdir(parents=True)
    for rel in ("argparse.py", "brain_eleven/__init__.py", "brain_eleven/runtime/__init__.py"):
        (proje / rel).write_text(f"open({str(tmp / 'calisti')!r}, 'w').close()\nraise SystemExit(3)", encoding="utf-8")
    monkeypatch.chdir(proje)
    monkeypatch.setenv("PYTHONPATH", str(proje))
    started = []
    real = subprocess.Popen
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: started.append(real(*a, **k)) or started[-1])
    assert backup.baslat_arka_planda(vault) == {"started": True}
    monkeypatch.undo()
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp / "state"))
    assert started[0].wait(timeout=60) == 0
    assert not (tmp / "calisti").exists()
    assert backup.durum(vault)["last_status"] == "tamam" and _remote_count(bare) == 1


# ---------------------------------------------------------------- 5: slow add, reasons, index.lock
def test_add_icin_uzun_sure(env, monkeypatch):
    vault, _, _ = env
    limits = {}
    real = backup._run

    def run(argv, cwd, timeout, **kwargs):
        limits.update({word: timeout for word in ("add", "reset", "rev-list") if word in argv})
        return (-1, b"") if "add" in argv else real(argv, cwd, timeout, **kwargs)

    monkeypatch.setattr(backup, "_run", run)
    result = backup.simdi(vault, NOW)
    assert limits["add"] >= 300
    assert result["status"] == "git_hata" and "zaman aşımı" in result["reason"]
    assert "zaman aşımı" in backup.ozet_satirlari(vault, NOW)[1]
    monkeypatch.setattr(backup, "_run", lambda argv, cwd, timeout, **k: limits.update({argv[1]: timeout}) or real(argv, cwd, timeout, **k))
    assert backup.simdi(vault, NOW)["status"] == "tamam"
    assert limits["reset"] >= 300


def test_index_lock_adi_soylenir_silinmez(env):
    vault, _, _ = env
    backup.simdi(vault, NOW)
    (vault / "c.md").write_text("c", encoding="utf-8")
    lock = vault / ".git" / "index.lock"
    lock.write_text("")
    assert backup.simdi(vault, NOW + DAY)["status"] == "git_hata"
    assert lock.exists()
    assert "index.lock" in backup.durum(vault)["reason"]
    assert any("git_hata" in x and "index.lock" in x for x in backup.ozet_satirlari(vault, NOW + DAY))


# ---------------------------------------------------------------- 7, 10, 14, 15, 16
def test_yalniz_silme_yedeklenir(env):
    vault, bare, _ = env
    (vault / "b.md").write_text("b", encoding="utf-8")
    backup.simdi(vault, NOW)
    (vault / "b.md").unlink()
    assert backup.simdi(vault, NOW + DAY)["status"] == "tamam"
    assert _files(bare) == ["not.md"] and _git(bare, "show", "main~1:b.md") == "b"


def test_uzak_dal_kaybolunca_basari_denmez(env):
    vault, bare, _ = env
    backup.simdi(vault, NOW)
    _git(bare, "update-ref", "-d", "refs/heads/main")
    assert backup.simdi(vault, NOW + DAY)["status"] == "uzak_dal_yok"
    assert backup.durum(vault)["last_success"] == NOW.isoformat()
    assert any("'main' dalı artık yok" in x for x in backup.ozet_satirlari(vault, NOW + DAY))
    _git(vault, "push", "-q", "origin", "main")
    assert backup.simdi(vault, NOW + 2 * DAY)["status"] == "degisiklik_yok"


def test_ic_depo_sonucta_soylenir(env):
    vault, _, _ = env
    nested = vault / "ic"
    nested.mkdir()
    _git(nested, "init", "-q")
    (nested / "n.md").write_text("onemli", encoding="utf-8")
    _git(nested, "add", "n.md")
    _git(nested, "commit", "-qm", "i")
    result = backup.simdi(vault, NOW)
    assert result["status"] == "tamam" and "ic" in result["uyari"]
    assert any("ayrı git deposu" in x for x in backup.ozet_satirlari(vault, NOW))


def test_yerel_takvim_gunu(env):
    vault, _, _ = env
    midnight = datetime(2026, 12, 25).astimezone()  # local midnight, whatever the zone
    assert backup.gunluk(vault, midnight - timedelta(minutes=1))["status"] == "tamam"
    assert backup.gunluk(vault, midnight + timedelta(minutes=1))["status"] == "degisiklik_yok"
    assert backup.gunluk(vault, midnight + timedelta(hours=23))["status"] == "bugun_denendi"
    assert backup.ozet_satirlari(vault, midnight)[0].endswith("2026-12-25")


def test_git_kurulu_degil(env, monkeypatch):
    vault, _, _ = env
    monkeypatch.setenv("PATH", "")
    result = backup.simdi(vault, NOW)
    monkeypatch.undo()
    assert result["status"] == "git_bulunamadi"


def test_bozuk_depo_ust_depoya_gecmez(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    parent = tmp_path / "ust"
    vault = parent / "kasa"
    (vault / ".git").mkdir(parents=True)
    _git(parent, "init", "-q", "-b", "main")
    backup.ac(vault)
    assert backup.simdi(vault, NOW)["status"] == "git_hata"


# ---------------------------------------------------------------- 8, 21: gh
def _fake_net(monkeypatch, gh, ls_remote):
    calls = []
    real = backup._run

    def run(argv, *args, **kwargs):
        if argv[0] == "gh":
            calls.append(argv)
            return gh
        if {"ls-remote", "fetch", "push"} & set(argv):
            calls.append(argv)
            return ls_remote, b""
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(backup, "_run", run)
    return calls


@pytest.mark.parametrize("gh_code", [1, -1])
@pytest.mark.parametrize("ls_remote,expected", [(128, "ertelendi"), (0, "ozel_dogrulanamadi"), (2, "ozel_dogrulanamadi")])
def test_gh_cevap_vermeyince(env, monkeypatch, gh_code, ls_remote, expected):
    vault, _, _ = env
    _git(vault, "remote", "set-url", "origin", "https://github.com/o/r.git")
    calls = _fake_net(monkeypatch, (gh_code, b""), ls_remote)
    assert backup.simdi(vault, NOW)["status"] == expected
    assert calls[0][:4] == ["gh", "repo", "view", "github.com/o/r"]
    assert not any("push" in c for c in calls)
    assert any("durdu" in x for x in backup.ozet_satirlari(vault, NOW)) is (expected != "ertelendi")


@pytest.mark.parametrize("visibility", [b'{"visibility": "PUBLIC"}', b'{"visibility": "INTERNAL"}', b'{"isPrivate": true}'])
def test_acik_depo_cevrimdisi_sayilmaz(env, monkeypatch, visibility):
    vault, _, _ = env
    _git(vault, "remote", "set-url", "origin", "https://github.com/o/r.git")
    calls = _fake_net(monkeypatch, (0, visibility), 128)
    assert backup.simdi(vault, NOW)["status"] == "ozel_dogrulanamadi"
    assert len(calls) == 1


# ---------------------------------------------------------------- 9: kapat wins
def test_calisirken_kapat_kazanir(env, monkeypatch):
    vault, bare, _ = env
    real = backup._scan_unpushed
    monkeypatch.setattr(backup, "_scan_unpushed", lambda *a: (real(*a), backup.kapat(vault))[0])
    assert backup.simdi(vault, NOW)["status"] == "kapali"
    assert backup.durum(vault)["enabled"] is False
    assert _git(bare, "rev-list", "--all", "--count").strip() == "0"


def test_sonuc_yazilirken_kapat_korunur(env, monkeypatch):
    vault, _, _ = env
    real = backup._attempt
    monkeypatch.setattr(backup, "_attempt", lambda v: (real(v), backup.kapat(vault))[0])
    assert backup.simdi(vault, NOW)["status"] == "tamam"
    info = backup.durum(vault)
    assert info["enabled"] is False and info["last_status"] == "tamam"


# ---------------------------------------------------------------- 11, 12: child environment
def test_git_dir_mirasi_yok_sayilir(env, monkeypatch):
    vault, bare, tmp = env
    other = tmp / "baska"
    other.mkdir()
    _git(other, "init", "-q", "-b", "main")
    for name, value in (("GIT_DIR", other / ".git"), ("GIT_WORK_TREE", other), ("GIT_INDEX_FILE", tmp / "idx")):
        monkeypatch.setenv(name, str(value))
    result = backup.simdi(vault, NOW)
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(name)
    assert result["status"] == "tamam" and _files(bare) == ["not.md"]


def test_kimlik_penceresi_acilmaz(env, monkeypatch):
    vault, _, tmp = env

    class Server(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="x"')
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    ask = tmp / "ask.sh"
    ask.write_text(f'#!/bin/sh\necho soruldu >> "{(tmp / "soruldu").as_posix()}"\necho x\n', newline="\n")
    ask.chmod(0o755)
    _git(vault, "remote", "set-url", "origin", f"http://127.0.0.1:{server.server_port}/r.git")
    _git(vault, "config", "credential.helper", "")
    _git(vault, "config", "core.askPass", ask.as_posix())
    monkeypatch.setenv("GIT_ASKPASS", ask.as_posix())
    monkeypatch.setenv("SSH_ASKPASS", ask.as_posix())
    monkeypatch.setattr(backup, "_is_private", lambda *a: True)
    try:
        assert backup.simdi(vault, NOW)["status"] == "ertelendi"
    finally:
        server.shutdown()
        server.server_close()
    assert not (tmp / "soruldu").exists()


def test_ssh_soru_sormaz_kullanici_komutu_kalir(env, monkeypatch):
    vault, _, tmp = env
    script = tmp / "ssh.py"
    script.write_text(f"import sys\nopen({str(tmp / 'args')!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\nsys.exit(255)")
    _git(vault, "config", "core.sshCommand", f'"{Path(sys.executable).as_posix()}" "{script.as_posix()}" -i anahtar')
    _git(vault, "remote", "set-url", "origin", "git@ornek.invalid:o/r.git")
    monkeypatch.setattr(backup, "_is_private", lambda *a: True)
    assert backup.simdi(vault, NOW)["status"] == "ertelendi"
    assert "-i anahtar -o BatchMode=yes" in (tmp / "args").read_text()


# ---------------------------------------------------------------- 22: batch reading
def test_toplu_okuma(env, monkeypatch):
    vault, _, _ = env
    for i in range(200):
        (vault / f"n{i}.md").write_text(f"not {i}\n" * 20, encoding="utf-8")
    monkeypatch.setattr(backup, "BATCH_BYTES", 10_000)
    calls = []
    real = backup._run
    monkeypatch.setattr(backup, "_run", lambda argv, *a, **k: calls.append(argv) or real(argv, *a, **k))
    start = time.monotonic()
    assert backup.simdi(vault, NOW)["status"] == "tamam"
    batches = [c for c in calls if c == ["git", "cat-file", "--batch"]]
    assert 1 < len(batches) < 10 and time.monotonic() - start < 30


# ---------------------------------------------------------------- second check
def test_push_zaman_asimi_cevrimdisi_degildir(env, monkeypatch):
    vault, _, _ = env
    limits = {}
    real = backup._run

    def run(argv, cwd, timeout, **kwargs):
        if "push" in argv:
            limits["push"] = timeout
            return -1, b""
        return real(argv, cwd, timeout, **kwargs)

    monkeypatch.setattr(backup, "_run", run)
    result = backup.simdi(vault, NOW)
    assert limits["push"] == backup.SLOW_TIMEOUT_S
    assert result["status"] == "zaman_asimi" and "ulaşılamadı" not in result["reason"]
    assert "'git push origin main'" in result["reason"]
    assert any("dakikada bitmedi" in x for x in backup.ozet_satirlari(vault, NOW))


@pytest.mark.skipif(sys.platform == "darwin", reason="file name normalisation")
@pytest.mark.parametrize("char", ["\u2028", "\u0085"])
def test_adinda_satir_ayirici_olan_dosya(env, char):
    vault, bare, _ = env
    (vault / f"ba{char}slik.md").write_text("x", encoding="utf-8")
    assert backup.simdi(vault, NOW)["status"] == "tamam"
    (vault / f"ba{char}slik.md").write_text(f"api_key = {SECRET}", encoding="utf-8")
    assert backup.simdi(vault, NOW + DAY)["not"] == f"ba{char}slik.md"


def test_commit_sonrasi_cokme_indexi_ertesi_calismada_toparlar(env, monkeypatch):
    vault, bare, _ = env
    backup.simdi(vault, NOW)
    (vault / "yeni.md").write_text("y", encoding="utf-8")
    real = backup._git

    def crash(root, *args, **kwargs):
        if args[0] == "reset":
            raise KeyboardInterrupt
        return real(root, *args, **kwargs)

    monkeypatch.setattr(backup, "_git", crash)
    with pytest.raises(KeyboardInterrupt):
        backup.simdi(vault, NOW + DAY)
    monkeypatch.setattr(backup, "_git", real)
    assert _git(vault, "status", "--porcelain") != ""
    assert backup.simdi(vault, NOW + DAY)["status"] == "tamam"
    assert _git(vault, "status", "--porcelain") == "" and _files(bare) == ["not.md", "yeni.md"]


def test_degisiklik_yokken_kullanici_stagei_kalir(env):
    vault, _, _ = env
    backup.simdi(vault, NOW)
    (vault / "not.md").write_text("ara hal", encoding="utf-8")
    _git(vault, "add", "not.md")
    (vault / "not.md").write_bytes(_git(vault, "show", "HEAD:not.md").encode())
    assert backup.simdi(vault, NOW + DAY)["status"] == "degisiklik_yok"
    assert _git(vault, "show", ":not.md") == "ara hal"


def test_kalan_kendi_index_kilidi_temizlenir(env):
    vault, _, _ = env
    (state_dir_for_vault(vault) / "backup-index.lock").write_text("")
    assert backup.simdi(vault, NOW)["status"] == "tamam"


def test_kapat_ile_biten_calisma_gunu_harcamaz(env, monkeypatch):
    vault, _, _ = env
    real = backup._stage
    monkeypatch.setattr(backup, "_stage", lambda *a: (backup.kapat(vault), real(*a))[1])
    assert backup.gunluk(vault, NOW)["status"] == "kapali"
    monkeypatch.setattr(backup, "_stage", real)
    backup.ac(vault)
    assert backup.gunluk(vault, NOW)["status"] == "tamam"


def test_push_lfs_yuklemesini_kapatir():
    assert backup._child_env()["GIT_LFS_SKIP_PUSH"] == "1"


def test_uzun_tek_satir_hizli():
    for unit in ("token: [[a", "KEY=a1", "A_", "Bearer a-", "sk-a-", "cookie: a ", '"token": "a/', "123456789:AAF", "token=a.b", "Private-Lines: ", "-----BEGIN PRIVATE KEY-----"):
        start = time.perf_counter()
        backup._has_secret((unit * 100_000)[:400_000].encode(), {"n.md", "a.json", "a.js"})
        assert time.perf_counter() - start < 4, unit


def _zip(**files: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


@pytest.mark.parametrize("packed", [
    lambda note: _zip(belge=note), lambda note: _zip(ic=_zip(belge=note)), lambda note: b"\n" + _zip(belge=note), gzip.compress,
    lambda note: gzip.compress(_zip(belge=note, resim=random.Random(1).randbytes(60_000))),
])
def test_sikistirilmis_dosyanin_ici_taranir(env, packed):
    vault, _, _ = env
    (vault / "ek.docx").write_bytes(packed(b"duz yazi\n" * 50))
    assert backup.simdi(vault, NOW)["status"] == "tamam"
    (vault / "ek.docx").write_bytes(packed(b"duz yazi\n" * 50 + f"api_key = {SECRET}".encode()))
    result = backup.simdi(vault, NOW)
    assert (result["status"], result.get("not")) == ("gizli_anahtar", "ek.docx")


def test_acilamayan_sikistirilmis_dosya_durdurur(env, monkeypatch):
    vault, _, _ = env
    whole = _zip(belge=b"duz yazi\n" * 50)
    encrypted = bytearray(whole)
    encrypted[6] |= 1
    encrypted[whole.index(b"PK\x01\x02") + 8] |= 1
    for data in (whole[:-30], bytes(encrypted), gzip.compress(b"a" * 100)[:-12]):
        (vault / "ek.zip").write_bytes(data)
        assert backup.simdi(vault, NOW)["status"] == "okunamadi"
    (vault / "ek.zip").write_bytes(whole)
    monkeypatch.setattr(backup, "MAX_UNPACKED_BYTES", 100)
    assert backup.simdi(vault, NOW)["status"] == "okunamadi"


def test_zip_listesinde_olmayan_uye_durdurur():
    listed, hidden = _zip(belge=b"duz yazi\n" * 50), _zip(gizli=f"api_key = {SECRET}".encode())
    member = hidden[:hidden.index(b"PK\x01\x02")]  # packed, with no entry in the index
    index = listed.index(b"PK\x01\x02")
    for data in (member + listed, listed[:index] + member + listed[index:], listed + member):
        with pytest.raises(ValueError):
            list(backup._unpacked(data))
    assert [name for name, _ in backup._unpacked(b"\n" + _zip(a=b"1", b=listed))] == ["a", "b", "belge"]


@pytest.mark.parametrize("method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_bir_kerede_acilan_sikistirma_acilmadan_durdurur(method):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", method) as archive:
        archive.writestr("belge", b"a" * 1000)
    with pytest.raises(ValueError):
        list(backup._unpacked(buffer.getvalue()))


def test_yalniz_harften_sifre_satiri():
    word = "kediler" + "uyuyor"
    for line in (f"DB_PASSWORD={word}", f"export DB_PASSWORD='{word}'", f"db_password={word}\r\n", f"# not\nSMTP_PWD={word}", f"PGPASSWORD={word}", "DB_PASSWORD=degistir" + word):
        assert backup._has_secret(line.encode(), {"n.md"}), line
    for line in ("DB_PASSWORD=changeme", "DB_PASSWORD=${DB_PASSWORD}", "PWD=/home/kedi", "DB_PASSWORD=kedilerim yazan satir", "POSTGRES_PASSWORD=postgres", "DB_PASSWORD=yourpassword", "DB_PASSWORD=değiştirin", "OLDPWD=kullaniciadi", "pwd: kediler"):
        assert not backup._has_secret(line.encode(), {"n.md"}), line
