"""B43: a project-scoped MCP server cannot move a note into another project's scope by editing it.

`brain_note_create` already refused a frontmatter naming another project, but `brain_note_edit`
only checked the note before the edit: a frontmatter update, a full-content rewrite or a text
replacement could set `project: <other>` and hand the note to another project's sessions.
"""

from __future__ import annotations

import io
import json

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


def test_context_pack_cannot_widen_or_switch_scope_and_skips_other_and_private_notes(vault):
    note_create(vault, "Projeler/Beta/Gizli.md", "# Gizli\n\nbeta ortakkelime\n", frontmatter={"title": "Gizli", "project": "Beta", "type": "note"})
    note_create(vault, "Bilgi/Kavramlar/Ozel.md", "# Ozel\n\nortakkelime özel\n", frontmatter={"title": "Ozel", "type": "note", "visibility": "private"})
    note_create(vault, "Projeler/Alpha/Ortak.md", "# Ortak\n\nalpha ortakkelime\n", frontmatter={"title": "Ortak", "project": "Alpha", "type": "note"})
    server = BrainMcpServer(vault, project="Alpha", client="t")
    with pytest.raises(PermissionError, match="all_projects"):
        server._call_tool("brain_context_pack", {"task": "ortakkelime", "all_projects": True})
    with pytest.raises(PermissionError, match="switch"):
        server._call_tool("brain_context_pack", {"task": "ortakkelime", "project": "Beta"})
    pack = server._call_tool("brain_context_pack", {"task": "ortakkelime", "project": "alpha"})
    paths = [item["rel_path"] for sec in pack["sections"] for item in sec["items"]]
    assert "Projeler/Alpha/Ortak.md" in paths
    assert "Projeler/Beta/Gizli.md" not in paths and "Bilgi/Kavramlar/Ozel.md" not in paths
    ctx = server._call_tool("brain_context", {"query": "ortakkelime"})
    hit_paths = [h["rel_path"] for h in ctx["hits"]]
    assert "Projeler/Alpha/Ortak.md" in hit_paths
    assert "Projeler/Beta/Gizli.md" not in hit_paths and "Bilgi/Kavramlar/Ozel.md" not in hit_paths


def test_global_server_cannot_read_or_edit_project_notes(vault):
    server = BrainMcpServer(vault, project=None, client="t", cwd=str(vault.parent))
    assert server.project is None
    with pytest.raises(PermissionError, match="outside server project scope"):
        server._call_tool("brain_note_read", {"path": "Projeler/Alpha/Not.md"})
    with pytest.raises(PermissionError):
        _edit(server, vault, "Bilgi/Kavramlar/Genel.md", frontmatter={"project": "Alpha"})


def test_standard_list_leaves_private_cards_out(vault):
    for slug, extra in (("acik", ""), ("ozel", "visibility: private\n")):
        path = vault / "Bilgi" / "Standartlar" / slug / "Kart.md"
        path.parent.mkdir(parents=True)
        path.write_text(f"---\ntitle: Kart {slug}\n{extra}---\n\n## Kontrol Listesi\n\n- x\n", encoding="utf-8")
    res = BrainMcpServer(vault, project="Alpha")._call_tool("brain_standard_list", {})
    assert [s["slug"] for s in res["standards"]] == ["acik"] and res["count"] == 1


def test_half_an_emoji_does_not_stop_the_server(vault):
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "brain_context", "arguments": {"query": "oyun \ud83d"}}}
    out = io.BytesIO()
    requests = json.dumps(call) + "\n" + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}) + "\n"
    BrainMcpServer(vault, project="Alpha").serve_stdio(io.BytesIO(requests.encode()), out)
    assert [json.loads(line)["id"] for line in out.getvalue().splitlines()] == [1, 2]


def test_create_with_description_keeps_the_given_frontmatter(vault):
    content = "---\ntitle: Kişiler\nsurum: 2.10\nkisiler:\n  - ad: Ali\n    tel: 0532\n---\n\ngövde\n"
    server = BrainMcpServer(vault, project="Alpha")
    server._call_tool("brain_note_create", {"path": "Bilgi/Kisiler.md", "content": content, "description": "liste"})
    text = (vault / "Bilgi/Kisiler.md").read_text(encoding="utf-8")
    assert text == content.replace("0532\n", "0532\ndescription: liste\n")
    with pytest.raises(PermissionError):
        args = {"path": "Bilgi/B.md", "content": "---\nproject: Beta\n---\nx", "description": "d"}
        server._call_tool("brain_note_create", args)
