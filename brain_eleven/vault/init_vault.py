"""Initialize a Brain-Eleven v2 Obsidian vault and out-of-vault state."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .index import sync_vault
from .paths import VAULT_DIRS, state_dir_for_vault, validate_vault_root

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
        "<!-- Aktif takipler ve açık işler. Kapananlar silinir veya Arşiv/'e taşınır. -->\n"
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
}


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
