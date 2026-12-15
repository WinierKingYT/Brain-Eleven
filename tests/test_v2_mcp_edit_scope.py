"""B43: a project-scoped MCP server cannot move a note into another project's scope by editing it.

`brain_note_create` already refused a frontmatter naming another project, but `brain_note_edit`
only checked the note before the edit: a frontmatter update, a full-content rewrite or a text
replacement could set `project: <other>` and hand the note to another project's sessions.
"""

from __future__ import annotations

import pytest

from brain_eleven.runtime.mcp_server import BrainMcpServer
from brain_eleven.vault import init_vault, note_create, note_read


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_ELEVEN_STATE_DIR", str(tmp_path / "state"))


@pytest.fixture
def vault(tmp_path):
    root = tmp_path / "Kasa"
    init_vault(root)
    note_create(root, "Projeler/Alpha/Not.md", "# Not\n\nalpha içerik\n", frontmatter={"title": "Not", "project": "Alpha", "type": "note"})
    note_create(root, "Bilgi/Kavramlar/Genel.md", "# Genel\n\ngenel içerik\n", frontmatter={"title": "Genel", "type": "note"})
    return root


def _edit(server, vault, rel, **kw):
    cur = note_read(vault, rel)
    return server._call_tool("brain_note_edit", {"path": rel, "expected_sha256": cur["sha256"], **kw})


@pytest.mark.parametrize(
    ("rel", "kw"),
    [
        ("Bilgi/Kavramlar/Genel.md", {"frontmatter": {"project": "Beta"}}),
        ("Projeler/Alpha/Not.md", {"frontmatter": {"project": "Beta"}}),
        ("Projeler/Alpha/Not.md", {"content": "---\ntitle: Not\nproject: Beta\n---\n# Not\n"}),
        ("Projeler/Alpha/Not.md", {"replace_old": "project: Alpha", "replace_new": "project: Beta"}),
    ],
)
def test_scoped_server_refuses_edit_that_moves_note_to_another_project(vault, rel, kw):
    server = BrainMcpServer(vault, project="Alpha", client="t")
    before = (vault / rel).read_bytes()
    with pytest.raises(PermissionError, match="another project"):
        _edit(server, vault, rel, **kw)
    assert (vault / rel).read_bytes() == before


def test_scoped_server_still_edits_inside_its_scope(vault):
    server = BrainMcpServer(vault, project="Alpha", client="t")
    res = _edit(server, vault, "Projeler/Alpha/Not.md", append="- yeni satır\n", frontmatter={"tags": ["deneme"]})
    assert res["status"] == "UPDATED"
    res = _edit(server, vault, "Bilgi/Kavramlar/Genel.md", frontmatter={"project": "Alpha"})
    assert res["status"] == "UPDATED"
    res = _edit(server, vault, "Bilgi/Kavramlar/Genel.md", frontmatter={"project": "Beta", "scope": "shared"})
    assert res["status"] == "UPDATED"


def test_all_projects_server_may_change_project(vault):
    server = BrainMcpServer(vault, project="Alpha", client="t", allow_all_projects=True)
    res = _edit(server, vault, "Projeler/Alpha/Not.md", frontmatter={"project": "Beta"})
    assert res["status"] == "UPDATED"
    assert note_read(vault, "Projeler/Alpha/Not.md")["frontmatter"]["project"] == "Beta"
