"""Initialize a Brain-Eleven v2 Obsidian vault and out-of-vault state."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .index import sync_vault
from .paths import VAULT_DIRS, is_safe_vault_file, state_dir_for_vault, validate_vault_root

STARTER_NOTES: dict[str, str] = {
    "Companion/Core.md": (
        "---\n"
        "title: Core\n"
        "type: companion\n"
        "visibility: public\n"
        "---\n\n"
        "# Core\n\n"
        "<!-- Sahibin kendisi ve birlikte çalışma biçimi. Oturum başında bağlama girer. -->\n"
    ),
    "Companion/Kurallar.md": (
        "---\n"
        "title: Kurallar\n"
        "type: rules\n"
        "visibility: public\n"
        "---\n\n"
        "# Kurallar\n\n"
        "<!-- Sahibin düzeltmeleri. Biçim: - **kural:** ... **neden:** ... -->\n"
    ),
    "Companion/Last-Session.md": (
        "---\n"
        "title: Son Oturumlar\n"
        "type: session_card\n"
        "visibility: public\n"
        "---\n\n"
        "# Son Oturumlar\n\n"
        "<!-- Ajanlar oturum/sıkıştırma sonunda buraya kısa devir kartı yazar. -->\n"
    ),
    "Companion/Threads.md": (
        "---\n"
        "title: Açık Konular\n"
        "type: threads\n"
        "visibility: public\n"
        "---\n\n"
        "# Açık Konular\n\n"
        "<!-- Aktif takipler ve açık işler. Kapananın durumunu kapandı yap (**Durum:** kapandı); Arşiv/'e kendiliğinden taşınır. -->\n"
    ),
    "Bilgi/index.md": (
        "---\n"
        "title: Bilgi Dizini\n"
        "type: knowledge_index\n"
        "visibility: public\n"
        "---\n\n"
        "# Bilgi Dizini\n\n"
        "Projelerden bağımsız öğrenilen genel kavramlar (`Bilgi/Kavramlar/`), "
        "bağlantılar (`Bilgi/Bağlantılar/`) ve standartlar (`Bilgi/Standartlar/`).\n"
    ),
    "Bilgi/Etiketler.md": (
        "---\n"
        "title: Etiket Sözlüğü\n"
        "type: tag_dictionary\n"
        "visibility: public\n"
        "---\n\n"
        "# Etiket Sözlüğü\n\n"
        "<!-- Örnek biçim (her satırda bir kanonik etiket): - oyun ← game, games, oyunlar -->\n"
    ),
    "Bilgi/Eşanlamlılar.md": (
        "---\n"
        "title: Arama Eşanlamlıları\n"
        "type: synonyms\n"
        "visibility: public\n"
        "---\n\n"
        "# Arama Eşanlamlıları\n\n"
        "Arama sorgularını genişletmek için sahip tarafından düzenlenebilen eşanlamlı sözlük. "
        "Etiket sözlüğünden (`Bilgi/Etiketler.md`) bağımsızdır.\n\n"
        "<!-- Her satırda bir grup: önbellek | cache | caching | onbellek\n"
        "     Yerleşik grubu geçersiz kılmak için satır başına ! koyun: !cache | ramcache -->\n"
    ),
}


def ensure_project_companion_files(vault_path: str | Path, project: str) -> dict[str, Any]:
    """Ensure ``Projeler/<project>/Last-Session.md`` and ``Threads.md`` exist from v2 templates."""
    from .writer import NoteExistsError, note_create

    clean = (project or "").strip()
    if not clean or "/" in clean or "\\" in clean or ".." in clean or ":" in clean or any(ord(c) < 32 for c in clean):
        raise ValueError(f"Invalid project name: {project}")

    root = validate_vault_root(vault_path)
    templates: dict[str, tuple[dict[str, Any], str]] = {
        f"Projeler/{clean}/Last-Session.md": (
            {"title": f"{clean} — Son Oturumlar", "type": "session_card", "project": clean, "visibility": "public"},
            f"# {clean} — Son Oturumlar\n\n<!-- Ajanlar bu proje için devir kartını en alta ekler. -->\n",
        ),
        f"Projeler/{clean}/Threads.md": (
            {"title": f"{clean} — Açık Konular", "type": "threads", "project": clean, "visibility": "public"},
            f"# {clean} — Açık Konular\n\n<!-- Bu projeye özel aktif takipler ve açık işler. -->\n",
        ),
    }

    created: list[str] = []
    skipped: list[str] = []
    for rel, (fm, body) in templates.items():
        try:
            note_create(root, rel, body, frontmatter=fm, allow_similar=True, log_daily=False)
            created.append(rel)
        except NoteExistsError:
            skipped.append(rel)

    return {"status": "OK", "project": clean, "created": created, "skipped_existing": skipped}


def init_vault(vault_path: str | Path) -> dict[str, Any]:
    """Create the v2 folder layout, missing starter notes, and initial SQLite index."""
    root = validate_vault_root(vault_path)
    root.mkdir(parents=True, exist_ok=True)

    created_dirs: list[str] = []
    for rel_dir in VAULT_DIRS:
        target = root / rel_dir
        if not target.exists():
            target.mkdir(parents=True, exist_ok=True)
            created_dirs.append(rel_dir)

    created_notes: list[str] = []
    skipped_existing: list[str] = []
    for rel_note, content in STARTER_NOTES.items():
        target = root / rel_note
        if target.exists():
            skipped_existing.append(rel_note)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            created_notes.append(rel_note)

    proj_root = root / "Projeler"
    if proj_root.is_dir() and is_safe_vault_file(root, proj_root):
        for sub in sorted(proj_root.iterdir()):
            if not sub.name.startswith(".") and sub.is_dir() and is_safe_vault_file(root, sub):
                res = ensure_project_companion_files(root, sub.name)
                created_notes.extend(res["created"])
                skipped_existing.extend(res["skipped_existing"])

    state_dir = state_dir_for_vault(root)
    state_dir.mkdir(parents=True, exist_ok=True)
    sync_result = sync_vault(root)

    return {
        "status": "INITIALIZED",
        "vault": str(root),
        "state_dir": str(state_dir),
        "created_dirs": created_dirs,
        "created_notes": created_notes,
        "skipped_existing": skipped_existing,
        "index": sync_result,
    }
