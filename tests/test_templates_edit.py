"""Template edit: T.update / POST /api/templates/<name>/update, and the new built-in templates."""
import pytest

from herdr_ctl import templates as T
from test_templates import proj, login  # noqa: F401 (fixtures/helpers)
from test_ui import Client, client, herdr, server  # noqa: F401 (fixtures)


def doc(proj, **kw):
    c = T.build(proj, "X")
    return {"description": "d", "tab": c["tab"], "flows": c["flows"], "roles": c["roles"], **kw}


@pytest.mark.parametrize("name", ["review-team", "docs-team"])
def test_new_builtins_load_and_parse(name):
    t = T.load(name)
    assert t["builtin"] and t["description"] and t["flows"]
    d = T.parse_import(T.export_text(name)[0])
    assert d["name"] == name and set(d["roles"]) == {"@orch", *d["tab"]["agents"]}


def test_update_in_place_keeps_source(proj):
    T.save("x-team", T.build(proj, "X"), source={"project": "p", "tab": "X"}, scope="user")
    d = doc(proj, description="새 설명")
    d["roles"] = {**d["roles"], "@orch": "# 역할: 바뀜\n"}
    T.update("x-team", "user", d)
    t = T.load("x-team", scope="user")
    assert t["description"] == "새 설명" and t["roles"]["@orch"].startswith("# 역할: 바뀜") and t["source"] == {"project": "p", "tab": "X"}


def test_update_rename_moves_the_file_and_refuses_taken_names(proj):
    T.save("x-team", T.build(proj, "X"), scope="user")
    T.save("y-team", T.build(proj, "X"), scope="user")
    with pytest.raises(FileExistsError):
        T.update("x-team", "user", doc(proj), "y-team")
    with pytest.raises(FileExistsError):
        T.update("x-team", "user", doc(proj), "dev-team")  # a built-in of that name
    assert T.path_for("x-team").exists()
    T.update("x-team", "user", doc(proj), "z-team")
    assert not T.path_for("x-team").exists() and T.load("z-team", scope="user")["name"] == "z-team"


def test_update_rejects_builtin_bad_shape_and_missing(proj):
    with pytest.raises(T.TemplateError, match="기본 템플릿"):
        T.update("dev-team", "builtin", doc(proj))
    T.save("x-team", T.build(proj, "X"), scope="user")
    with pytest.raises(T.TemplateError):
        T.update("x-team", "user", {**doc(proj), "tab": None})
    with pytest.raises(T.TemplateError):
        T.update("nope", "user", doc(proj))


def test_api_update(client, proj):
    login(client, proj)
    client.json("POST", "/api/templates", {"project": "projA", "tab": "X", "name": "x-team"})
    client.json("POST", "/api/templates", {"project": "projA", "tab": "X", "name": "y-team"})
    d = doc(proj, description="편집")
    st, res = client.json("POST", "/api/templates/x-team/update", {**d, "project": "projA", "scope": "user"})
    assert st == 200 and res["name"] == "x-team" and T.load("x-team", scope="user")["description"] == "편집"
    st, res = client.json("POST", "/api/templates/x-team/update", {**d, "project": "projA", "scope": "user", "new_name": "z-team"})
    assert st == 200 and res["name"] == "z-team" and not T.path_for("x-team").exists()
    assert client.json("POST", "/api/templates/z-team/update", {**d, "project": "projA", "scope": "user", "new_name": "y-team"})[0] == 409
    assert client.json("POST", "/api/templates/dev-team/update", {**d, "project": "projA", "scope": "builtin"})[0] == 400
    assert client.json("POST", "/api/templates/z-team/update", {**d, "project": "projA", "scope": "project", "new_name": "../x"})[0] == 400


def test_page_has_the_editor_and_no_rename_button():
    from pathlib import Path
    page = (Path(T.__file__).parent / "ui_page.html").read_text()
    assert 'id="tplEditDialog"' in page and '}, "편집")' in page and "function editTplStart" in page
    assert '"이름 바꾸기")' not in page  # renaming lives inside the editor now
