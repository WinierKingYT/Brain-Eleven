"""B34: parallel sessions in one project each keep their own fallback card."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from brain_eleven.vault import dispatch_hook, init_vault
from brain_eleven.vault.paths import state_dir_for_vault

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git yok")


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path / "ev"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "ev"))


def _git(*args: str) -> None:
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], check=True, capture_output=True)


def _setup(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A vault and an unregistered repo with a sibling worktree (both map to one project, B23/B27)."""
    vault = tmp_path / "kasa"
    init_vault(vault)
    repo = tmp_path / "kod" / "oyun"
    repo.mkdir(parents=True)
    _git("-C", str(repo), "init", "-q")
    (repo / "a.txt").write_text("a", encoding="utf-8")
    _git("-C", str(repo), "add", "a.txt")
    _git("-C", str(repo), "commit", "-q", "-m", "ilk")
    sibling = tmp_path / "kod" / "oyun-envanter"
    _git("-C", str(repo), "worktree", "add", "-q", str(sibling), "-b", "envanter")
    return vault, repo, sibling


def _transcript(path: Path, requests: list[str], files: list[str]) -> Path:
    rows = [{"type": "user", "message": {"role": "user", "content": req}} for req in requests]
    for fp in files:
        rows.append({"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "name": "Edit", "input": {"file_path": f"/repo/{fp}", "old_string": "a", "new_string": "b"}},
        ]}})
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return path


def _start(vault: Path, cwd: Path, sid: str, source: str = "startup") -> str:
    out = dispatch_hook(vault, "claude", "SessionStart", {"session_id": sid, "cwd": str(cwd), "source": source})
    return out.get("hookSpecificOutput", {}).get("additionalContext", "")


def _stop(vault: Path, cwd: Path, sid: str, t: Path) -> None:
    dispatch_hook(vault, "claude", "Stop", {"session_id": sid, "cwd": str(cwd), "hook_event_name": "Stop",
                                             "stop_hook_active": False, "transcript_path": str(t)})


def test_b34_new_session_sees_both_parallel_sessions(tmp_path):
    vault, repo, sibling = _setup(tmp_path)
    _start(vault, repo, "a")
    _start(vault, sibling, "b")
    _stop(vault, repo, "a", _transcript(tmp_path / "a.jsonl", ["Savaş sistemini yeniden yaz"], ["savas.py"]))
    _stop(vault, sibling, "b", _transcript(tmp_path / "b.jsonl", ["Envanter ekranını bitir"], ["envanter.py"]))
    ctx = _start(vault, repo, "c")
    assert "güncel olmayabilir:** Envanter ekranını bitir" in ctx
    assert "Paralel Oturumlar" in ctx
    line = next(ln for ln in ctx.splitlines() if "Savaş sistemini yeniden yaz" in ln)
    assert "**oyun**" in line and "savas.py" in line


def test_b34_resumed_session_gets_its_own_card(tmp_path):
    vault, repo, sibling = _setup(tmp_path)
    _start(vault, repo, "a")
    _start(vault, sibling, "b")
    _stop(vault, repo, "a", _transcript(tmp_path / "a.jsonl", ["Savaş sistemini yeniden yaz"], []))
    _stop(vault, sibling, "b", _transcript(tmp_path / "b.jsonl", ["Envanter ekranını bitir"], []))
    ctx = _start(vault, repo, "a", source="resume")
    assert "güncel olmayabilir:** Savaş sistemini yeniden yaz" in ctx
    line = next(ln for ln in ctx.splitlines() if "Envanter ekranını bitir" in ln)
    assert "**oyun-envanter**" in line


def test_b34_precompact_summary_survives_another_sessions_stop(tmp_path):
    vault, repo, sibling = _setup(tmp_path)
    _start(vault, repo, "a")
    _start(vault, sibling, "b")
    dispatch_hook(vault, "claude", "PreCompact", {"session_id": "a", "cwd": str(repo), "compact_summary": "Hasar formülü konuşuldu"})
    _stop(vault, sibling, "b", _transcript(tmp_path / "b.jsonl", ["Envanter ekranını bitir"], []))
    _stop(vault, repo, "a", _transcript(tmp_path / "a.jsonl", ["Savaş sistemini yeniden yaz"], []))
    ctx = _start(vault, repo, "c")
    assert "Hasar formülü konuşuldu" in ctx
    assert "güncel olmayabilir:** Savaş sistemini yeniden yaz" in ctx


def test_b34_sequential_sessions_output_is_unchanged(tmp_path):
    vault, repo, _sibling = _setup(tmp_path)
    _start(vault, repo, "a")
    _stop(vault, repo, "a", _transcript(tmp_path / "a.jsonl", ["Savaş sistemini yeniden yaz"], []))
    _start(vault, repo, "b")
    _stop(vault, repo, "b", _transcript(tmp_path / "b.jsonl", ["Envanter ekranını bitir"], []))
    ctx = _start(vault, repo, "c")
    assert "Paralel Oturumlar" not in ctx
    assert "Savaş sistemini" not in ctx
    cards = state_dir_for_vault(vault) / "fallback-cards"
    for d in cards.glob("*.sessions"):
        shutil.rmtree(d)
    assert _start(vault, repo, "d") == ctx


def test_b34_session_cards_are_capped(tmp_path):
    vault, repo, _sibling = _setup(tmp_path)
    for i in range(12):
        _start(vault, repo, f"s{i}")
        _stop(vault, repo, f"s{i}", _transcript(tmp_path / f"t{i}.jsonl", [f"İş numarası {i} bitir"], []))
    cards = state_dir_for_vault(vault) / "fallback-cards"
    files = [p for d in cards.glob("*.sessions") for p in d.glob("*.json")]
    assert 0 < len(files) <= 8
    ctx = _start(vault, repo, "son")
    assert ctx.count("İş numarası") == 1


def _compact(vault: Path, cwd: Path, sid: str, t: Path | None = None, client: str = "claude", **extra) -> str:
    """PreCompact, then the SessionStart both clients send after it."""
    path = {"transcript_path": str(t)} if t else {}
    dispatch_hook(vault, client, "PreCompact", {"session_id": sid, "cwd": str(cwd), "trigger": "auto", **path, **extra})
    return _after_compact(vault, cwd, sid, t, client)


def _after_compact(vault: Path, cwd: Path, sid: str | None, t: Path | None = None, client: str = "claude") -> str:
    payload = {"cwd": str(cwd), "source": "compact", **({"session_id": sid} if sid else {}), **({"transcript_path": str(t)} if t else {})}
    return dispatch_hook(vault, client, "SessionStart", payload)["hookSpecificOutput"]["additionalContext"]


def test_compacted_session_reads_only_its_own_card(tmp_path):
    vault, repo, sibling = _setup(tmp_path)
    own = _transcript(tmp_path / "a.jsonl", ["Savaş sistemini yeniden yaz"], ["savas.py"])
    _start(vault, repo, "a")
    _start(vault, sibling, "b")
    dispatch_hook(vault, "claude", "PreCompact", {"session_id": "a", "cwd": str(repo), "transcript_path": str(own)})
    _stop(vault, sibling, "b", _transcript(tmp_path / "b.jsonl", ["Envanter ekranını bitir"], []))
    # Another session rewrites the shared handoff: this session's own card still counts.
    handoff = vault / "Projeler" / "oyun" / "Last-Session.md"
    handoff.parent.mkdir(parents=True, exist_ok=True)
    handoff.write_text("---\ntype: session\n---\n# Son\n\nBaşkası yazdı.\n", encoding="utf-8")
    ctx = _after_compact(vault, repo, "a", own)
    assert "güncel olmayabilir:** Savaş sistemini yeniden yaz" in ctx and "savas.py" in ctx and str(own) in ctx
    assert "Envanter ekranını bitir" not in ctx and "UNKNOWN" not in ctx


def test_compact_without_an_own_card_says_unknown(tmp_path):
    vault, repo, _ = _setup(tmp_path)
    _start(vault, repo, "a")
    _stop(vault, repo, "b", _transcript(tmp_path / "b.jsonl", ["Envanter ekranını bitir"], []))
    # No card, no session id, an empty transcript, and the same id in the other client: none may show b's request.
    empty = tmp_path / "bos.jsonl"
    empty.write_text("", encoding="utf-8")
    for ctx in (
        _after_compact(vault, repo, "a", empty),
        _after_compact(vault, repo, None),
        _compact(vault, repo, "a", empty),
        _after_compact(vault, repo, "b", client="codex"),
    ):
        assert "UNKNOWN" in ctx and "Envanter ekranını bitir" not in ctx
    assert str(empty) in _after_compact(vault, repo, "a", empty)
    # The other client's card for that id is still its own.
    assert "Envanter ekranını bitir" in _after_compact(vault, repo, "b")


def test_long_request_keeps_its_limits_and_says_what_was_cut(tmp_path):
    vault, repo, _ = _setup(tmp_path)
    filler = "Bu ekranın bütün parçaları tek tek elden geçecek ve kayıt akışı da buna göre düzenlenecek. "
    long_request = "Ödeme ekranını düzelt. " + filler * 60 + "\n- Veritabanına asla dokunma.\n- En fazla 3 dosya değiştir."
    t = _transcript(tmp_path / "a.jsonl", ["Sadece ödeme klasöründe çalış.", long_request, "devam"], [])
    ctx = _compact(vault, repo, "a", t)
    for limit in ("Veritabanına asla dokunma.", "En fazla 3 dosya değiştir.", "Sadece ödeme klasöründe çalış."):
        assert limit in ctx
    many = [f"Parça {i}: {'uzun ' * 25}dosyasına asla dokunma." for i in range(30)]
    ctx = _compact(vault, repo, "m", _transcript(tmp_path / "m.jsonl", ["\n".join(many)], []))
    shown = sum(f"Parça {i}:" in ctx.split("son istek, güncel")[0] for i in range(30))
    assert 0 < shown < 30 and f"({30 - shown} sınır sığmadı" in ctx
    assert "karakter, başı gösterildi" in ctx and len(ctx) <= 9500


def test_card_takes_only_typed_safe_messages(tmp_path):
    vault, repo, _ = _setup(tmp_path)
    t = _transcript(tmp_path / "a.jsonl", [
        "Sadece ödeme klasöründe çalış.",
        "<task-notification>\nTestlere asla dokunma.\n</task-notification>",
        [{"type": "text", "text": "<system-reminder>\nGit'e asla dokunma.\n</system-reminder>"}, {"type": "text", "text": "Ödemeyi düzelt."}],
        "Günlüğe asla yazma, parola:\nhunter2Xy9! olacak.",
    ], [])
    side = {"type": "user", "isSidechain": True, "message": {"role": "user", "content": "Belgelere asla dokunma."}}
    t.write_text(t.read_text(encoding="utf-8") + json.dumps(side, ensure_ascii=False) + "\n", encoding="utf-8")
    ctx = _compact(vault, repo, "a", t)
    assert "Sadece ödeme klasöründe çalış." in ctx and "güncel olmayabilir:** Ödemeyi düzelt." in ctx
    assert not any(s in ctx for s in ("Testlere", "Git'e", "Belgelere", "hunter2", "Günlüğe"))
    assert "1 istek gizli bilgi içerdiği için" in ctx


def test_failed_compact_says_how_many_messages_the_card_missed(tmp_path):
    vault, repo, _ = _setup(tmp_path)
    t = _transcript(tmp_path / "a.jsonl", ["Savaş sistemini yeniden yaz"], [])
    _start(vault, repo, "a")
    say = lambda text, **kw: dispatch_hook(vault, "claude", "UserPromptSubmit", {"session_id": "a", "cwd": str(repo), "prompt": text, **kw})  # noqa: E731
    say("Savaş sistemini yeniden yaz")
    assert "UNKNOWN" not in _compact(vault, repo, "a", t)
    # Too short for a search, still counted; a sub-agent's prompt is not the user's.
    say("hayır")
    say("tamam")
    say("alt görev", agent_id="x")
    dispatch_hook(vault, "claude", "PreCompact", {"session_id": "a", "cwd": str(repo), "agent_id": "x", "last_prompt": "alt görevin isteği"})
    ctx = _after_compact(vault, repo, "a", t)
    assert "karttan sonra 2 kullanıcı mesajı" in ctx and "alt görevin isteği" not in ctx
    # A PreCompact that reads nothing leaves the filled card alone.
    assert "Savaş sistemini yeniden yaz" in _compact(vault, repo, "a", tmp_path / "yok.jsonl")


def test_codex_compact_gets_its_card_at_session_start(tmp_path):
    vault, repo, _ = _setup(tmp_path)
    t = _transcript(tmp_path / "a.jsonl", ["Savaş sistemini yeniden yaz"], [])
    ctx = _compact(vault, repo, "a", t, client="codex")
    assert "## Compact Öncesi Kart (bu oturum)" in ctx and "güncel olmayabilir:** Savaş sistemini yeniden yaz" in ctx


def test_limits_survive_a_long_transcript_and_commands_are_requests(tmp_path):
    vault, repo, _ = _setup(tmp_path)
    t = _transcript(tmp_path / "a.jsonl", ["Asla main dalına push yapma."], [])
    _stop(vault, repo, "a", t)
    log = "\n".join(f"2026-12-01 10:00:{i % 60:02d} only retry {i}, never mind" for i in range(100))
    rows = [{"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "x" * 300_000}]}},
            {"type": "user", "message": {"role": "user", "content": log + "\nBu kaydı incele."}},
            {"type": "user", "message": {"role": "user", "content": "<command-message>jane</command-message>\n<command-name>/jane</command-name>\n<command-args>sürümü hazırla, etiketi asla itme</command-args>"}}]
    with t.open("a", encoding="utf-8") as out:
        out.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    ctx = _compact(vault, repo, "a", t)
    assert "  - Asla main dalına push yapma." in ctx and "tamamı taranmadı" in ctx
    assert "güncel olmayabilir:** /jane sürümü hazırla, etiketi asla itme" in ctx and "  - 2026-12-01" not in ctx


def test_message_counted_while_stop_works_is_not_lost(tmp_path, monkeypatch):
    from brain_eleven.vault import hooks, mining

    vault, repo, _ = _setup(tmp_path)
    say = lambda: dispatch_hook(vault, "claude", "UserPromptSubmit", {"session_id": "a", "cwd": str(repo), "prompt": "tamam"})  # noqa: E731
    say()
    monkeypatch.setattr(mining, "enqueue_mining_job", lambda *a, **kw: say())
    _stop(vault, repo, "a", _transcript(tmp_path / "a.jsonl", ["Savaş sistemini yeniden yaz"], []))
    assert hooks._load_session_state(vault, "claude", "a", None)[1]["user_events"] == 2


def test_resume_finds_the_card_of_the_older_version(tmp_path):
    from brain_eleven.vault import hooks

    vault, repo, _ = _setup(tmp_path)
    for sid, text in (("a", "Savaş sistemini yeniden yaz"), ("b", "Envanter ekranını bitir")):
        _stop(vault, repo, sid, _transcript(tmp_path / f"{sid}.jsonl", [text], []))
    path = hooks._session_card_path(vault, "oyun", hooks._session_hash("claude", "a"))
    card = json.loads(path.read_text(encoding="utf-8"))
    del card["client"]
    card["session_hash"] = __import__("hashlib").sha256(b"a").hexdigest()[:16]
    path.unlink()
    hooks._session_card_path(vault, "oyun", card["session_hash"]).write_text(json.dumps(card), encoding="utf-8")
    assert "güncel olmayabilir:** Savaş sistemini yeniden yaz" in _start(vault, repo, "a", source="resume")


def test_commands_and_level_words_in_the_card(tmp_path):
    from brain_eleven.vault.corrections import constraint_sentences

    vault, repo, _ = _setup(tmp_path)
    command = "<command-message>x</command-message>\n<command-name>/{}</command-name>\n<command-args>{}</command-args>".format
    t = _transcript(tmp_path / "a.jsonl", ["Ödeme ekranını düzelt", command("jane", "main dalına push yapma"), command("model", "opus")], [])
    ctx = _compact(vault, repo, "a", t)
    assert "güncel olmayabilir:** /jane main dalına push yapma" in ctx and "  - main dalına push yapma" in ctx and "/model" not in ctx
    t = _transcript(tmp_path / "b.jsonl", ["Main dalına asla push yapma.", *[f"adım {i}" for i in range(22)], command("yayinla", "")], [])
    ctx = _compact(vault, repo, "b", t)
    assert "güncel olmayabilir:** /yayinla" in ctx and "tamamı taranmadı" in ctx
    assert constraint_sentences("DEBUG modunu asla açma.") and not constraint_sentences("DEBUG: never retry this one")


def _say(vault: Path, cwd: Path, sid: str, *texts: str, client: str = "claude") -> None:
    for text in texts:
        dispatch_hook(vault, client, "UserPromptSubmit", {"session_id": sid, "cwd": str(cwd), "prompt": text})


def test_parallel_processes_lose_no_message_count(tmp_path):
    from brain_eleven.vault import hooks

    vault, _repo, _ = _setup(tmp_path)
    code = (
        "import sys; from brain_eleven.vault import hooks\n"
        "for i in range(10): hooks._count_user_event(sys.argv[1], 'claude', 's', f'{sys.argv[2]}-{i}')"
    )
    root = str(Path(__file__).resolve().parents[1])
    runs = [subprocess.Popen([sys.executable, "-c", code, str(vault), str(n)], cwd=root) for n in range(6)]
    assert [run.wait(timeout=60) for run in runs] == [0] * 6
    sess = hooks._load_session_state(vault, "claude", "s", None)[1]
    assert sess["user_events"] == 60 and len(sess["recent_events"]) == hooks.RECENT_EVENTS_KEPT


@pytest.mark.parametrize("client", ["claude", "codex"])
def test_lagging_transcript_is_not_shown_as_the_current_request(tmp_path, client):
    vault, repo, _ = _setup(tmp_path)
    label = "Kayıtta görülen son istek, güncel olmayabilir:**"
    _say(vault, repo, "a", "Girişi düzelt", "devam", "devam", client=client)
    # The same text twice: once in the transcript is one short.
    ctx = _compact(vault, repo, "a", _transcript(tmp_path / "a.jsonl", ["Girişi düzelt", "devam"], []), client)
    assert "UNKNOWN: karttan sonra 1 kullanıcı mesajı" in ctx and f"{label} devam" in ctx and "**Son istek:**" not in ctx
    whole = _transcript(tmp_path / "a.jsonl", ["Girişi düzelt", "devam", "devam"], [])
    ctx = _compact(vault, repo, "a", whole, client)
    assert "UNKNOWN" not in ctx and "**Son istek:** devam" in ctx
    # An older copy read later (or a second compact) does not replace what was read further.
    _say(vault, repo, "a", "Rengi mavi yap", client=client)
    ctx = _compact(vault, repo, "a", _transcript(tmp_path / "eski.jsonl", ["Girişi düzelt"], []), client)
    assert "karttan sonra 1 kullanıcı mesajı" in ctx and f"{label} devam" in ctx
    assert label in dispatch_hook(vault, client, "SessionStart", {"session_id": "a", "cwd": str(repo), "source": "resume"})["hookSpecificOutput"]["additionalContext"]


def test_messages_of_another_session_id_stay_out(tmp_path):
    vault, repo, _ = _setup(tmp_path)

    def rows(*pairs):
        t = tmp_path / "f.jsonl"
        t.write_text("".join(json.dumps({"type": "user", "sessionId": sid, "message": {"role": "user", "content": text}}, ensure_ascii=False) + "\n" for sid, text in pairs), encoding="utf-8")
        return t

    forked = rows(("eski", "Envanteri bitir, veritabanına asla dokunma."), ("yeni", "Savaşı yaz"))
    ctx = _compact(vault, repo, "yeni", forked)
    assert "güncel olmayabilir:** Savaşı yaz" in ctx and "başka oturum kimliği taşıyan 1 mesaj" in ctx and "nvanter" not in ctx
    ctx = _compact(vault, repo, "baska", rows(("eski", "Envanteri bitir")))
    assert "UNKNOWN: bu oturumun kartı yok" in ctx and "nvanter" not in ctx
    # The host's own id differs, but the hook saw this very message.
    _say(vault, repo, "kimlik", "Haritayı çiz")
    assert "**Son istek:** Haritayı çiz" in _compact(vault, repo, "kimlik", rows(("ic", "Haritayı çiz")))


def test_message_typed_while_the_agent_works_is_read(tmp_path):
    vault, repo, _ = _setup(tmp_path)
    t = _transcript(tmp_path / "a.jsonl", ["Savaşı yaz"], [])
    queued = [("human", "Önce haritayı çiz"), ("peer", "Ajan raporu burada")]
    with t.open("a", encoding="utf-8") as out:
        for kind, text in queued:
            att = {"type": "queued_command", "commandMode": "prompt", "origin": {"kind": kind}, "prompt": text}
            out.write(json.dumps({"type": "attachment", "attachment": att}, ensure_ascii=False) + "\n")
    ctx = _compact(vault, repo, "a", t)
    assert "güncel olmayabilir:** Önce haritayı çiz" in ctx and "Ajan raporu" not in ctx


HELD, ENDED = "**Kullanıcının koyduğu sınırlar**", "**Kullanıcının kaldırdığı ya da değiştirdiği sınırlar**"


def _held(ctx: str) -> str:
    return ctx.split(HELD)[1].split("\n- ")[0] if HELD in ctx else ""


@pytest.mark.parametrize("client", ["claude", "codex"])
def test_short_turkish_limits_survive_compaction(tmp_path, client):
    vault, repo, _ = _setup(tmp_path)
    limits = [
        "Para harcama.", "main dalına push yok.", "Parlak renk olmasın.",
        "Oyunun adı değişmesin.", "Şu ayar dosyalarından uzak dur.",
    ]
    said = [*limits, "Harcama raporu hazır.", "Menüyü çiz.", "Testleri çalıştır."]
    ctx = _compact(vault, repo, "a", _transcript(tmp_path / "a.jsonl", said, []), client)
    assert all(f"  - {limit}" in _held(ctx) for limit in limits)
    assert "Harcama raporu hazır." not in _held(ctx)


@pytest.mark.parametrize("client", ["claude", "codex"])
def test_a_lifted_limit_does_not_come_back_after_compactions(tmp_path, client):
    vault, repo, _ = _setup(tmp_path)
    said = ["Veritabanına asla dokunma.\nBelgeleri silme.", "Veritabanına artık dokunabilirsin.", "Rengi mavi yap", "Başlığı büyüt", "Testleri çalıştır"]
    for more in ([], ["Menüyü ekle"], ["Kaydet düğmesini ekle"]):
        said += more
        ctx = _compact(vault, repo, "a", _transcript(tmp_path / "a.jsonl", said, []), client)
        assert "Veritabanı" not in _held(ctx) and "Belgeleri silme." in _held(ctx)
        assert ENDED in ctx and "«Veritabanına asla dokunma.» yerine: «Veritabanına artık dokunabilirsin.»" in ctx
    said.append("Veritabanına asla dokunma.")
    ctx = _compact(vault, repo, "a", _transcript(tmp_path / "a.jsonl", said, []), client)
    assert "Veritabanına asla dokunma." in _held(ctx) and ENDED not in ctx


def test_limits_are_unchecked_when_messages_between_two_cards_were_not_read(tmp_path):
    vault, repo, _ = _setup(tmp_path)
    _stop(vault, repo, "a", _transcript(tmp_path / "a.jsonl", ["Veritabanına asla dokunma."], []))
    # The permission lies in a part neither card has read.
    later = [f"iş {i}" for i in range(25)]
    ctx = _compact(vault, repo, "a", _transcript(tmp_path / "a.jsonl", ["Veritabanına asla dokunma.", "Veritabanına artık dokunabilirsin.", *later], []))
    assert "Veritabanına asla dokunma. (önceki karttan; arada kaldırılmış olabilir)" in _held(ctx)


def test_permission_in_one_session_or_client_leaves_the_others_alone(tmp_path):
    vault, repo, _ = _setup(tmp_path)
    ban, free = "Veritabanına asla dokunma.", "Veritabanına artık dokunabilirsin."
    texts = {("claude", "a"): [ban], ("codex", "a"): [ban, free], ("claude", "b"): [ban, free]}
    for _ in range(2):  # twice in turn: the second compact reads the cards of the first
        got = {
            (client, sid): _compact(vault, repo, sid, _transcript(tmp_path / f"{client}-{sid}.jsonl", said, []), client)
            for (client, sid), said in texts.items()
        }
    assert ban in _held(got["claude", "a"]) and free not in got["claude", "a"]
    assert not _held(got["codex", "a"]) and not _held(got["claude", "b"])


def test_unclear_words_are_shown_with_their_source(tmp_path):
    vault, repo, _ = _setup(tmp_path)
    ctx = _compact(vault, repo, "a", _transcript(tmp_path / "a.jsonl", ["Veritabanına asla dokunma.", "iptal et"], []))
    assert "Veritabanına asla dokunma." in _held(ctx) and "UNKNOWN: «iptal et» sözünün hangi sınır için" in ctx
    ctx = _compact(vault, repo, "b", _transcript(tmp_path / "b.jsonl", ["Veritabanına asla dokunma.", "Veritabanındaki test tablosuna dokunabilirsin."], []))
    assert "(sonradan kısmi ya da koşullu izin: «Veritabanındaki test tablosuna dokunabilirsin.»" in _held(ctx)


def test_a_damaged_card_does_not_cost_the_session_its_context(tmp_path):
    vault, repo, _ = _setup(tmp_path)
    t = _transcript(tmp_path / "a.jsonl", ["Veritabanına asla dokunma."], [])
    _compact(vault, repo, "a", t)
    (path,) = [p for p in Path(tmp_path).rglob("*.sessions/*.json")]
    broken = {"user_limits": [{"text": 5, "state": "active"}, 7], "unclear": ["iptal"], "marks": 3, "limits": 1, "user_events": "abc"}
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **broken}), encoding="utf-8")
    assert "Compact Öncesi Kart" in _after_compact(vault, repo, "a", t)
    assert "Veritabanına asla dokunma." in _held(_compact(vault, repo, "a", t))


def test_new_session_is_told_when_the_card_misses_later_messages(tmp_path):
    vault, repo, _ = _setup(tmp_path)
    _say(vault, repo, "a", "Girişi düzelt")
    _stop(vault, repo, "a", _transcript(tmp_path / "a.jsonl", ["Girişi düzelt"], []))
    assert "**Son istek:** Girişi düzelt" in _start(vault, repo, "b")
    _say(vault, repo, "a", "Rengi mavi yap")
    assert "güncel olmayabilir:** Girişi düzelt" in _start(vault, repo, "c")

def test_compact_card_keeps_source_and_uncertainty_in_brief_text():
    from brain_eleven.vault import hooks

    card = {
        "last_request": "Kuyruğu bitir",
        "summary": "Kuyruk tasarımı konuşuldu",
        "transcript": "a.jsonl",
        "user_events": 1,
        "user_limits": [
            {"text": "Yayınlama."},
            {"text": "Test etme.", "state": "lifted", "by": "Test et.", "by_at": "2"},
        ],
    }
    ctx = hooks._compact_card_text(card, {"user_events": 2}, None)
    assert len(ctx) < 550
    assert "UNKNOWN: karttan sonra 1 kullanıcı mesajı" in ctx
    assert "Güncel istek bilinmiyor" in ctx and "sınırlar değişmiş olabilir" in ctx
    assert "eksik olabilir" in ctx and "Yayınlama." in ctx
    assert "özette geçse de uyma" in ctx and "«Test etme.» yerine: «Test et.», 2" in ctx
    assert "güncel olmayabilir:** Kuyruğu bitir" in ctx
    assert "Kuyruk tasarımı konuşuldu" in ctx and "Kaynak (oturum kaydı): a.jsonl" in ctx
