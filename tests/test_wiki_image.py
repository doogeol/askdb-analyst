"""Editing pictures of the wiki (design wiki image edit): what is left where after an original is erased.

The one permanent delete of a picture: it must happen only once the page that replaced it is saved, and never while
anything still names the picture."""
import json
import os

import pytest

from askdb import backup, web, wiki, wiki_assets as assets, wiki_fs, wiki_history
from askdb.config import Project
from test_web import BASE
from test_wiki_assets import API, age, client, gif, listing, png, project  # noqa: F401 (the fixture)

ORIGIN = {"Origin": BASE}


def write(project, rel, body):
    wiki.folder_for(project, "index")
    path = project.wiki / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(f"---\ntitle: {path.stem}\n---\n{body}\n".encode())
    return path


def show(name, up="../"):
    return f"![a]({up}assets/{name})"


def save(project, rel, body):
    page = wiki.find(project, rel)
    return wiki.save_page(project, rel, wiki.sha(page.raw), body)


@pytest.fixture
def made(project):
    """(project, original, edited): a page `n/a.md` that shows the original."""
    old, new = assets.store(project, png(1, 1))["name"], assets.store(project, png(2, 2))["name"]
    write(project, "n/a.md", show(old))
    return project, old, new


def stored(project, text):
    """The list of retired originals, written by hand."""
    project.local.mkdir(exist_ok=True)
    (project.local / assets.RETIRED).write_text(text, encoding="utf-8")


def retired(project):
    return {item["name"]: item["armed"] for item in assets.retired(project)}


def test_nothing_is_erased_until_the_page_is_saved_with_the_new_picture(made):
    project, old, new = made
    assets.retire(project, old, new, "n/a.md")
    assert assets.reap(project) == {"erased": [], "held": [], "waiting": [old]}
    assert old in listing(project) and retired(project) == {old: False}
    save(project, "n/a.md", show(new))
    assert assets.reap(project)["erased"] == [old]
    assert listing(project) == [new] and assets.retired(project) == []
    assert not (project.wiki / ".trash").exists()  # not moved: gone


def test_a_change_that_is_given_up_never_arms_the_erase(made):
    """The person discards the unsaved edit, and much later takes the picture out by hand: it is only unused then."""
    project, old, new = made
    assets.retire(project, old, new, "n/a.md")
    save(project, "n/a.md", "no picture")
    age(project)
    assert assets.reap(project)["erased"] == []
    assert old in listing(project)


def test_a_change_waiting_too_long_is_forgotten(made):
    project, old, new = made
    assets.retire(project, old, new, "n/a.md")
    path = project.local / assets.RETIRED
    data = json.loads(path.read_text(encoding="utf-8"))
    data["items"][0]["at"] = "2000-01-01T00:00:00"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert assets.reap(project)["waiting"] == [] and assets.retired(project) == []
    assert old in listing(project)


@pytest.mark.parametrize("body", ["undo", "both", "elsewhere"])
def test_bringing_the_original_back_takes_the_wish_back(made, body):
    project, old, new = made
    write(project, "n/b.md", "b")
    assets.retire(project, old, new, "n/a.md")
    if body == "elsewhere":  # pasted into a page that did not have it
        save(project, "n/b.md", show(old))
    else:
        save(project, "n/a.md", show(old) + ("\n\n" + show(new) if body == "both" else "\n\nmore"))
    assert assets.retired(project) == []


def test_pasting_the_same_bytes_again_takes_the_wish_back(made):
    project, old, new = made
    assets.retire(project, old, new, "n/a.md")
    assets.store(project, png(1, 1))
    assert assets.retired(project) == []


@pytest.mark.parametrize("holder", ["page", "plain text", "trash", "draft", "deep", "unlisted", "escaped dot"])
def test_a_named_original_is_held_and_left_whole(made, holder):
    project, old, new = made
    if holder == "page":
        write(project, "n/b.md", show(old))
    elif holder == "plain text":
        write(project, "n/b.md", f"the file assets/{old}")
    elif holder == "escaped dot":  # markdown shows `![a](../assets/<hash>\\.png)` as the picture
        write(project, "n/b.md", show(old.replace(".", "\\.")))
    elif holder == "deep":
        write(project, "n/x/y/z/w/b.md", show(old, "../../../../../"))
    elif holder == "unlisted":
        write(project, "n/.hidden/b.md", show(old))
    elif holder == "trash":
        write(project, "n/b.md", show(old))
        wiki_fs.delete(project, "n/b.md", "page", wiki.sha((project.wiki / "n/b.md").read_bytes()))
    else:
        write(project, "n/b.md", "b")
        wiki_fs.draft_put(project, "n/b.md", "0" * 64, show(old))
    save(project, "n/a.md", show(new))
    assets.retire(project, old, new, "n/a.md")
    result = assets.reap(project)
    assert result["erased"] == [] and result["held"][0]["name"] == old
    assert assets.opened(project, old)[0] == png(1, 1)
    where = result["held"][0]
    assert (where["trash"], where["drafts"]) == (holder == "trash", holder == "draft")


def test_the_page_itself_naming_it_with_an_escaped_dot_never_arms(made):
    project, old, new = made
    save(project, "n/a.md", show(new) + "\n" + show(old.replace(".", "\\.")))
    assets.retire(project, old, new, "n/a.md")
    assert assets.reap(project) == {"erased": [], "held": [], "waiting": [old]}
    age(project)
    assert old in listing(project) and old not in assets.unused(project)


def test_what_cannot_be_read_holds_the_original(made, monkeypatch):
    project, old, new = made
    write(project, "n/big.md", "x" * 200)
    save(project, "n/a.md", show(new))
    assets.retire(project, old, new, "n/a.md")
    monkeypatch.setattr(assets, "MAX_READ", 150)
    assert assets.reap(project)["erased"] == [] and old in listing(project)


def test_purging_the_trashed_page_that_held_it_erases(made):
    project, old, new = made
    write(project, "n/b.md", show(old))
    item = wiki_fs.delete(project, "n/b.md", "page", wiki.sha((project.wiki / "n/b.md").read_bytes()))
    save(project, "n/a.md", show(new))
    assets.retire(project, old, new, "n/a.md")
    assert assets.reap(project)["held"]
    wiki_fs.purge(project, item)
    assert old not in listing(project) and assets.retired(project) == []


def test_a_copy_swept_into_the_trash_goes_too(made):
    project, old, new = made
    write(project, "n/a.md", "nothing")
    age(project)
    wiki_fs.sweep(project)
    held = list((project.wiki / ".trash").glob(f"*/payload/{old}"))
    assert held
    item = {"name": old, "by": new, "path": "n/a.md", "at": "2030-01-01T00:00:00", "armed": True}
    stored(project, json.dumps({"version": 1, "items": [item]}))
    assert assets.reap(project)["erased"] == [old]
    assert not held[0].exists() and not list(project.root.rglob(old))


def test_the_sweep_erases_what_was_asked_and_does_not_move_it(made):
    project, old, new = made
    save(project, "n/a.md", show(new))
    assets.retire(project, old, new, "n/a.md")
    age(project)
    assert wiki_fs.sweep(project)["count"] == 0
    assert not list(project.root.rglob(old))


def test_history_keeps_no_copy_and_a_backup_made_before_still_holds_it(made, tmp_path):
    """The limits the screen states."""
    project, old, new = made
    archive = backup.create(project, "manual", False)
    save(project, "n/a.md", show(new))
    wiki_history.keep_text(project, "n/a.md", show(old))
    assets.retire(project, old, new, "n/a.md")
    assert assets.reap(project)["erased"] == [old]
    assert not [p for p in project.root.rglob("*") if p.is_file() and png(1, 1) in p.read_bytes()]
    backup.restore(tmp_path / "ws", archive.name, "copy")
    assert assets.opened(Project(tmp_path / "ws" / "copy"), old)[0] == png(1, 1)


def test_retire_refuses_what_is_not_there(made):
    project, old, new = made
    for name, by in ((old, old), ("x.png", new), (old, "0" * 20 + ".png"), ("0" * 20 + ".png", new), (None, new)):
        with pytest.raises(wiki.WikiError):
            assets.retire(project, name, by, "n/a.md")
    with pytest.raises(wiki.WikiError):
        assets.retire(project, old, new, "n/none.md")
    assert assets.retired(project) == []


def test_an_edit_of_an_edit_waits_for_the_newest(made):
    project, old, new = made
    third = assets.store(project, png(3, 3))["name"]
    assets.retire(project, old, new, "n/a.md")
    assets.retire(project, new, third, "n/a.md")
    save(project, "n/a.md", show(third))
    assert sorted(assets.reap(project)["erased"]) == sorted([old, new])


def test_a_renamed_page_is_still_the_one_that_replaced(made):
    project, old, new = made
    assets.retire(project, old, new, "n/a.md")
    wiki_fs.rename(project, "n/a.md", "page", "c", wiki.sha((project.wiki / "n/a.md").read_bytes()))
    save(project, "n/c.md", show(new))
    assert assets.reap(project)["erased"] == [old]


@pytest.mark.parametrize("text", ["not json", "[]", '{"version": 2, "items": []}',
                                  '{"version": 1, "items": [{"name": "../../x", "by": "y", "path": "p", "at": "a"}]}'])
def test_a_damaged_list_erases_nothing(made, text):
    project, old, new = made
    stored(project, text)
    write(project, "n/a.md", show(new))
    assert assets.reap(project) == {"erased": [], "held": [], "waiting": []}
    assert listing(project) == sorted([old, new])


def test_uses_names_the_other_places(made):
    project, old, new = made
    write(project, "n/b.md", show(old))
    write(project, "n/x/y/c.md", show(old, "../../../"))
    write(project, "n/t.md", show(old))
    wiki_fs.delete(project, "n/t.md", "page", wiki.sha((project.wiki / "n/t.md").read_bytes()))
    wiki_fs.draft_put(project, "n/a.md", "0" * 64, show(old))  # the page's own draft does not count
    wiki_fs.draft_put(project, "n/b.md", "0" * 64, show(old))
    found = assets.uses(project, old, "n/a.md")
    assert [p["path"] for p in found["pages"]] == ["n/b.md", "n/x/y/c.md"]
    assert (found["more"], found["trash"], found["drafts"]) == (0, 1, 1)
    assert assets.uses(project, new, "n/a.md") == {"pages": [], "more": 0, "trash": 0, "drafts": 0}


def test_swapping_changes_pictures_only(made):
    project, old, new = made
    code = f"`{show(old)}`\n\n```\n{show(old)}\n```\n\nassets/{old}"
    b = write(project, "n/b.md", f"{show(old)} ![b\\|300](../assets/{old})\n\n{code}")
    c = write(project, "n/x/y/c.md", show(old, "../../../"))
    t = write(project, "n/t.md", show(old))
    b.write_bytes(b.read_bytes().replace(b"\n", b"\r\n"))
    before = b.read_bytes()
    wiki_fs.delete(project, "n/t.md", "page", wiki.sha(t.read_bytes()))
    mine = (project.wiki / "n/a.md").read_bytes()
    assert sorted(wiki_fs.swap_picture(project, old, new, "n/a.md")) == ["n/b.md", "n/x/y/c.md"]
    assert b.read_bytes() == before.replace(f"![a](../assets/{old}) ![b\\|300](../assets/{old})".encode(),
                                            f"![a](../assets/{new}) ![b\\|300](../assets/{new})".encode())
    assert new in c.read_text(encoding="utf-8")
    assert (project.wiki / "n/a.md").read_bytes() == mine
    assert old in next((project.wiki / ".trash").glob("*/payload/t.md")).read_text(encoding="utf-8")
    kept = wiki_history.listing(project, "n/b.md")
    assert [v["why"] for v in kept] == ["picture"]  # the text as it was is kept first


def test_the_routes(made):
    project, old, new = made
    write(project, "n/b.md", show(old))
    with client(project) as c:
        found = c.get(f"{API}/assets/{old}/uses", params={"path": "n/a.md"})
        assert found.status_code == 200 and [p["path"] for p in found.json()["pages"]] == ["n/b.md"]
        assert found.headers["cache-control"] == "no-store"
        reply = c.post(f"{API}/assets/{old}/retire", json={"by": new, "path": "n/a.md", "others": True}, headers=ORIGIN)
        assert reply.status_code == 200 and reply.json() == {"changed": ["n/b.md"]}
        assert c.post(f"{API}/assets/reap", json={}, headers=ORIGIN).json()["waiting"] == [old]
        assert c.get(f"{API}/trash").json()["retired"] == 1
        page = c.get(f"{API}/pages/n/a.md").json()
        saved = c.post(f"{API}/pages/n/a.md", json={"action": "save", "sha": page["sha"], "text": show(new)}, headers=ORIGIN)
        assert saved.status_code == 200
        assert c.get(f"{API}/assets/{old}").headers["content-security-policy"] == assets.SERVE_HEADERS["Content-Security-Policy"]
        assert c.post(f"{API}/assets/reap", json={}, headers=ORIGIN).json()["erased"] == [old]
        assert c.get(f"{API}/assets/{old}").status_code == 404
        assert c.post(f"{API}/assets/{new}/keep", json={}, headers=ORIGIN).status_code == 200


def test_keeping_the_original_after_all(made):
    project, old, new = made
    write(project, "n/b.md", show(old))
    save(project, "n/a.md", show(new))
    assets.retire(project, old, new, "n/a.md")
    assets.cancel(project, old)
    write(project, "n/b.md", "gone")
    assert assets.reap(project)["erased"] == [] and old in listing(project)


def test_others_are_not_rewritten_while_a_build_runs(made):
    project, old, new = made
    with client(project) as c:
        c.app.state.hubs["shop"].wiki = {"running": True}
        reply = c.post(f"{API}/assets/{old}/retire", json={"by": new, "path": "n/a.md", "others": True}, headers=ORIGIN)
        assert reply.status_code == 409 and assets.retired(project) == []
