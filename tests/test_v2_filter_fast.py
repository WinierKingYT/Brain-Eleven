"""B20: the faster project/scope filter decides exactly like the old one."""

from __future__ import annotations

import itertools
import json
from pathlib import Path

from brain_eleven.vault import index as index_mod
from brain_eleven.vault.search_text import normalize_turkish


def _old_decision(row, *, project_norm, all_projects):
    """The pre-B20 project/scope branch of _filter_row_eligible, kept as the reference."""
    note_project = (row["project"] or "").strip()
    try:
        fm = json.loads(row["frontmatter_json"] or "{}")
        note_scope = str(fm.get("scope") or "").strip().lower() if isinstance(fm, dict) else ""
    except json.JSONDecodeError:
        note_scope = ""
    if not all_projects:
        is_shared = note_scope == "shared"
        is_global = not note_project and not index_mod._norm_rel_fold(row["rel_path"]).startswith("projeler/")
        if project_norm:
            if normalize_turkish(note_project) != project_norm and not is_global and not is_shared:
                return False, note_project
        elif not is_global and not is_shared:
            return False, note_project
    return True, note_project


def test_new_filter_matches_old_on_every_combination():
    frontmatters = [
        "",
        "{}",
        json.dumps({"scope": "shared"}),
        json.dumps({"scope": " Shared "}),
        json.dumps({"scope": "private"}),
        json.dumps({"title": "scope değil", "note": "\"scope\" geçen metin"}, ensure_ascii=False),
        json.dumps(["liste"]),
        "{bozuk",
    ]
    projects = ["", "Demo", "Örnek Proje", "  demo  "]
    paths = ["Bilgi/a.md", "Projeler/Demo/a.md", "Projeler/Örnek Proje/b.md", "Kararlar/c.md"]
    wanted = ["", "demo", normalize_turkish("Örnek Proje"), "baska"]
    checked = 0
    for fm, proj, rel, want, all_projects in itertools.product(frontmatters, projects, paths, wanted, (False, True)):
        row = {
            "rel_path": rel,
            "project": proj,
            "frontmatter_json": fm,
            "visibility": "public",
            "validity": "valid",
            "note_type": "decision",
            "tags_json": "[]",
        }
        new = index_mod._filter_row_eligible(
            row,
            vault_root=Path("."),
            project_norm=want,
            all_projects=all_projects,
            include_archive=True,
            allow_daily=True,
            allow_synonyms=True,
            wanted_types=set(),
            wanted_tags=set(),
            tag_dict_data=None,
        )
        assert new == _old_decision(row, project_norm=want, all_projects=all_projects), (fm, proj, rel, want)
        checked += 1
    assert checked == len(frontmatters) * len(projects) * len(paths) * len(wanted) * 2
