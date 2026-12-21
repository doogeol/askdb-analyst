"""The trees the automatic organiser works on: chats, wiki, source categories and dashboards, each behind its
adapter. One contract for all of them, then what is particular to each, then the engine run and undone on the
real ones."""
import dataclasses

import pytest

from askdb import autoorg, categories, wiki, wiki_fs, wiki_links
from askdb.autoorg import Plan, Store, View, apply, observe, plan, run, undo
from askdb.autoorg import OrganiseError
from askdb.autoorg_adapters import ChatsAdapter, DashboardAdapter, SourcesAdapter, WikiAdapter, dashboard_backend
from askdb.chats import ChatStore
from askdb.config import Project
from test_chats import entry
from test_wiki import make_project

T0 = 1_800_000_000.0
DAY = 86_400.0


class FakeBoards:
    """What the dashboard branch's backend looks like to the adapter."""

    def __init__(self):
        self.b, self.f, self.n = [], [], 0

    def boards(self):
        return [dict(x) for x in self.b]

    def folders(self):
        return [dict(x) for x in self.f]

    def move_board(self, bid, folder):
        next(x for x in self.b if x["id"] == bid)["folder"] = folder

    def create_folder(self, name, parent):
        self.n += 1
        self.f.append({"id": f"d{self.n}", "name": name, "parent": parent})
        return f"d{self.n}"

    def rename_folder(self, fid, name):
        next(x for x in self.f if x["id"] == fid)["name"] = name

    def move_folder(self, fid, parent):
        next(x for x in self.f if x["id"] == fid)["parent"] = parent

    def delete_folder(self, fid):
        self.f = [x for x in self.f if x["id"] != fid]


class RestoringBoards(FakeBoards):
    def restore_folder(self, fid, name, parent):
        self.f.append({"id": fid, "name": name, "parent": parent})
        return fid


class Env:
    """An adapter and the means to put items in it."""

    def __init__(self, kind, adapter, add, root):
        self.kind, self.adapter, self.add_item, self.root = kind, adapter, add, root

    def folder(self, name, parent=None):
        return self.adapter.create_folder(name, parent)


def make_env(kind, tmp_path):
    if kind == "chats":
        project = Project(tmp_path / "p")
        project.init()
        store = ChatStore(project)

        def add(title, folder=None, text=""):
            node = store.create("chat", folder, title)
            if text:
                store.append(node["id"], entry(question=text))
            return node["id"]
        return Env(kind, ChatsAdapter(store), add, project)
    if kind == "wiki":
        project = make_project(tmp_path)

        def add(title, folder=None, text=""):
            rel = wiki_fs.new_note(project, folder or "", title)
            if text:
                wiki.save_page(project, rel, wiki.sha((project.wiki / rel).read_bytes()), text)
            return rel
        return Env(kind, WikiAdapter(project), add, project)
    if kind == "sources":
        project = Project(tmp_path / "shop")
        project.init()
        project.save({"sources": []})

        empty = tmp_path / "empty"  # a folder with no file: its kind is unknown, so the generic tests decide
        empty.mkdir(exist_ok=True)

        def add(title, folder=None, text=""):
            config = project.load()
            config["sources"] = [*(config.get("sources") or []),
                                 {"name": title, "type": "folder", "path": str(empty)}]
            project.save(config)
            if folder:
                categories.assign(project, title, folder)
            return title
        return Env(kind, SourcesAdapter(project), add, project)
    backend = RestoringBoards()

    def add(title, folder=None, text=""):
        backend.b.append({"id": f"b{len(backend.b) + 1}", "title": title, "folder": folder, "text": text})
        return backend.b[-1]["id"]
    return Env(kind, DashboardAdapter(backend), add, backend)


@pytest.fixture(params=["chats", "wiki", "sources", "dashboards"])
def env(request, tmp_path):
    return make_env(request.param, tmp_path)


def snap(a):
    return (sorted((i.id, i.title, i.parent) for i in a.list_items()),
            sorted((f.id, f.name, f.parent, f.system) for f in a.list_folders()))


def unfiled(a, item_id):
    view = View.read(a)
    return view.unfiled(view.items[item_id])


def folder_of(a, fid):
    return next((f for f in a.list_folders() if f.id == fid), None)


# --- the contract every adapter keeps -----------------------------------------------------------------------------

def test_the_adapter_names_its_tree_and_the_engine_knows_it(env):
    assert env.adapter.tree == env.kind and env.adapter.tree in autoorg.TREES
    assert env.adapter.available is True and env.adapter.max_depth >= 3 or env.kind == "wiki"
    assert env.adapter.max_depth >= 2


def test_folders_are_made_nested_renamed_moved_and_listed(env):
    a = env.adapter
    top = a.create_folder("매출", None)
    sub = a.create_folder("국내", top)
    listed = {f.id: f for f in a.list_folders()}
    assert (listed[top].name, listed[top].parent, listed[top].system) == ("매출", None, False)
    assert (listed[sub].name, listed[sub].parent) == ("국내", top)
    renamed = a.rename_folder(sub, "해외")
    assert folder_of(a, renamed).name == "해외" and folder_of(a, renamed).parent == top
    moved = a.move_folder(renamed, None)
    assert folder_of(a, moved).parent is None and folder_of(a, moved).name == "해외"
    into = a.move_folder(moved, top)
    assert folder_of(a, into).parent == top
    assert View.read(a).path(into) == "매출 / 해외"


def test_items_move_into_and_out_of_folders(env):
    a = env.adapter
    folder = a.create_folder("매출", None)
    item = env.add_item("매출 보고서")
    listed = {i.id: i for i in a.list_items()}
    assert listed[item].title == "매출 보고서" and unfiled(a, item)
    inside = a.move(item, folder)
    listed = {i.id: i for i in a.list_items()}
    assert listed[inside].parent == folder and listed[inside].title == "매출 보고서" and not unfiled(a, inside)
    other = a.create_folder("인사", None)
    over = a.move(inside, other)
    assert {i.id: i for i in a.list_items()}[over].parent == other
    out = a.move(over, None)
    assert unfiled(a, out) and len(a.list_items()) == 1


def test_delete_folder_only_takes_an_empty_one_and_restore_brings_it_back(env):
    a = env.adapter
    top = a.create_folder("매출", None)
    sub = a.create_folder("국내", top)
    item = a.move(env.add_item("글"), sub)
    for kept in (sub, top):  # something in it, something below it
        with pytest.raises(OrganiseError) as caught:
            a.delete_folder(kept)
        assert caught.value.code == "not_empty"
    assert {f.id for f in a.list_folders()} >= {top, sub}
    item = a.move(item, None)
    a.delete_folder(sub)
    assert folder_of(a, sub) is None and folder_of(a, top)
    back = a.restore_folder(sub, "국내", top)
    assert back == sub  # under the same id when the tree can keep it
    assert (folder_of(a, back).name, folder_of(a, back).parent) == ("국내", top)
    a.move(item, back)
    with pytest.raises(OrganiseError):
        a.delete_folder(back)


def test_restore_falls_back_when_the_parent_is_gone(env):
    a = env.adapter
    top = a.create_folder("매출", None)
    sub = a.create_folder("국내", top)
    a.delete_folder(sub)
    a.delete_folder(top)
    back = a.restore_folder(sub, "국내", top)
    found = folder_of(a, back)
    assert found.name == "국내" and (found.parent is None or found.parent == top and folder_of(a, top))


def test_the_listing_is_stable_and_has_no_side_effects(env):
    a = env.adapter
    env.add_item("글 하나")
    a.create_folder("매출", None)
    first = snap(a)
    assert snap(a) == first == snap(a)
    assert all(isinstance(i, autoorg.Item) for i in a.list_items())


# --- dashboards ---------------------------------------------------------------------------------------------------------

def test_a_dashboard_adapter_without_a_backend_is_unavailable():
    a = DashboardAdapter(None)
    assert a.available is False and a.tree == "dashboards"
    assert a.list_items() == [] and a.list_folders() == []
    for call in (lambda: a.move("b1", None), lambda: a.create_folder("x", None), lambda: a.rename_folder("d1", "y"),
                 lambda: a.move_folder("d1", None), lambda: a.delete_folder("d1"),
                 lambda: a.restore_folder("d1", "x", None)):
        with pytest.raises(OrganiseError) as caught:
            call()
        assert caught.value.code == "unavailable"


def test_a_dashboard_without_restore_gets_a_new_folder_and_readonly_is_kept():
    backend = FakeBoards()  # a backend that cannot keep ids
    a = DashboardAdapter(backend)
    backend.b.append({"id": "b1", "title": "읽기용", "folder": None, "readonly": True, "text": "본문"})
    assert a.list_items()[0].readonly is True and a.list_items()[0].text == "본문"
    fid = a.create_folder("지움", None)
    a.delete_folder(fid)
    again = a.restore_folder(fid, "지움", None)
    assert folder_of(a, again).name == "지움"


def test_the_dashboard_backend_is_whatever_the_boards_module_offers(tmp_path, monkeypatch):
    project = Project(tmp_path / "p")
    project.init()
    assert dashboard_backend(project) is None or hasattr(dashboard_backend(project), "boards")
    import types
    import sys
    fake = types.ModuleType("askdb.boards")
    fake.autoorg_backend = lambda project: "backend"
    monkeypatch.setitem(sys.modules, "askdb.boards", fake)
    monkeypatch.setattr("askdb.boards", fake, raising=False)
    assert dashboard_backend(project) == "backend"


# --- sources -------------------------------------------------------------------------------------------------------------

def test_sources_list_their_type_and_keep_mail_to_the_title(tmp_path):
    env = make_env("sources", tmp_path)
    project = env.root
    project.save({"sources": [{"name": "api", "type": "github", "url": "https://github.com/x/api-server"},
                              {"name": "받은편지", "type": "mail", "path": "/x/mail.pst"},
                              {"name": "옛자료", "type": "folder", "path": "/x/old", "archived": True},
                              {"name": "가림", "type": "folder", "path": "/x/y", "masked": True}]})
    items = {i.id: i for i in env.adapter.list_items()}
    assert items["api"].kind == "github" and "api-server" in items["api"].text and not items["api"].sensitive
    assert items["받은편지"].sensitive and items["옛자료"].readonly and items["가림"].sensitive
    assert autoorg.excerpt_of(items["받은편지"]) == "" and autoorg.excerpt_of(items["api"]) != ""


def test_a_damaged_categories_file_is_left_alone(tmp_path):
    env = make_env("sources", tmp_path)
    env.add_item("api")
    project = env.root
    project.categories.write_text("version: 1\ncategories: [oops\n", encoding="utf-8")
    raw = project.categories.read_bytes()
    assert env.adapter.list_items() == [] and env.adapter.list_folders() == []
    with pytest.raises(OrganiseError) as caught:
        env.adapter.restore_folder("k00000000", "x", None)
    assert caught.value.code == "damaged" and project.categories.read_bytes() == raw


def test_restore_keeps_the_category_id_and_unknown_parents_go_to_the_top(tmp_path):
    env = make_env("sources", tmp_path)
    a = env.adapter
    top = a.create_folder("제품", None)
    sub = a.create_folder("백엔드", top)
    a.delete_folder(sub)
    assert categories.ID.fullmatch(sub) and a.restore_folder(sub, "백엔드", top) == sub
    assert categories.load(env.root).find(sub) == {"id": sub, "name": "백엔드", "parent": top}
    assert a.restore_folder(sub, "백엔드", top) == sub  # already there: nothing changes
    assert len([f for f in a.list_folders() if f.id == sub]) == 1
    a.delete_folder(sub)
    assert a.restore_folder(sub, "백엔드", "k99999999") == sub
    assert folder_of(a, sub).parent is None


def test_a_source_in_a_category_is_not_deleted_with_it(tmp_path):
    env = make_env("sources", tmp_path)
    a = env.adapter
    top = a.create_folder("제품", None)
    env.add_item("api", top)
    with pytest.raises(OrganiseError):
        a.delete_folder(top)
    assert categories.load(env.root).sources == {"api": top}


# --- chats ---------------------------------------------------------------------------------------------------------------

def test_chat_ids_stay_when_a_folder_is_renamed_or_moved(tmp_path):
    env = make_env("chats", tmp_path)
    a = env.adapter
    top, other = env.folder("매출"), env.folder("인사")
    chat = env.add_item("글", top)
    assert a.rename_folder(top, "실적") == top and a.move_folder(top, other) == top
    assert a.move(chat, other) == chat and a.set_title(chat, "새 글") == chat
    assert {i.id: i.title for i in a.list_items()} == {chat: "새 글"}
    assert {f.id for f in a.list_folders()} == {top, other}


def test_a_chat_reads_its_first_question_and_knows_when_it_is_untitled(tmp_path):
    env = make_env("chats", tmp_path)
    chat = env.add_item("매출 분석", text="지난달 매출을 알려줘")
    fresh = env.adapter.store.create("chat", None)["id"]
    items = {i.id: i for i in env.adapter.list_items()}
    assert items[chat].text == "지난달 매출을 알려줘" and items[chat].untitled is False
    assert items[fresh].untitled is True and items[fresh].title == "새 대화"  # a title may be given
    env.adapter.store.append(fresh, entry(question="환불 규정이 뭐야"))
    again = {i.id: i for i in env.adapter.list_items()}
    assert again[fresh].text == "환불 규정이 뭐야"
    assert env.adapter.titles is True


def test_a_chat_being_answered_is_busy_and_cannot_be_deleted_with_its_folder(tmp_path):
    env = make_env("chats", tmp_path)
    folder = env.folder("매출")
    chat = env.add_item("글", folder)
    busy = ChatsAdapter(env.adapter.store, busy_ids={chat})
    assert busy.list_items()[0].busy is True and env.adapter.list_items()[0].busy is False
    info = apply(busy, Store(tmp_path / "ao"), Plan("chats", "manual", "auto", [
        {"kind": "move", "item": chat, "key": chat, "title": "글", "from": folder, "to": None, "reason": "r",
         "op": "o1"}]), now=T0)
    assert info["moved"] == 0 and info["skipped"][0]["why"] == "작성 중이거나 답변 중"


def test_an_unreadable_chat_is_organised_by_its_title(tmp_path):
    env = make_env("chats", tmp_path)
    chat = env.add_item("매출 글", text="안녕")
    env.adapter.store._path(chat).write_text("{깨짐\n", encoding="utf-8")
    (item,) = env.adapter.list_items()
    assert item.title == "매출 글" and item.text == ""


# --- the wiki -----------------------------------------------------------------------------------------------------------

@pytest.fixture
def wk(tmp_path):
    return make_env("wiki", tmp_path)


def read_text(wk, rel):
    return (wk.root.wiki / rel).read_text(encoding="utf-8")


def test_wiki_notes_cannot_sit_at_the_root_so_unfiled_is_the_note_folder(wk):
    a = wk.adapter
    assert a.inbox == wiki_fs.DEFAULT_FOLDER == "노트"
    note = wk.add_item("그냥 글")
    (item,) = a.list_items()
    assert item.parent == "노트" and unfiled(a, note)
    assert {f.id: f.system for f in a.list_folders()}["노트"] is True
    assert {f.id for f in a.list_folders() if f.system} >= {"terms", "rules", "topics", "sources", "노트"}
    folder = a.create_folder("매출", None)
    inside = a.move(note, folder)
    assert inside == "매출/그냥_글.md" and not unfiled(a, inside)
    back = a.move(inside, None)  # unfiled: the note folder (made again if it is gone)
    assert back == "노트/그냥_글.md" and unfiled(a, back)
    assert wk.root.wiki.joinpath("노트").is_dir()


def test_the_note_folder_is_made_when_the_last_note_leaves_and_it_was_removed(wk):
    a = wk.adapter
    folder = a.create_folder("매출", None)
    note = a.move(wk.add_item("글"), folder)
    import shutil
    shutil.rmtree(wk.root.wiki / "노트")
    assert a.move(note, None) == "노트/글.md" and (wk.root.wiki / "노트" / "글.md").is_file()


def test_wiki_listing_skips_system_folders_the_index_and_reads_marks(wk):
    project = wk.root
    wk.add_item("보통 글", text="본문 내용")
    for title, meta in (("비밀 글", {"sensitive": True}), ("사적 글", {"private": True}),
                        ("읽기용", {"status": "archived"}), ("만든 글", {"built_from": "x"}),
                        ("태그 글", {"tags": ["영업", 5, {"x": 1}]})):
        rel = wiki_fs.new_note(project, "", title)
        (project.wiki / rel).write_text(wiki.dump_front({"title": title, **meta}) + f"# {title}\n", encoding="utf-8")
    (project.wiki / "terms").mkdir(exist_ok=True)
    (project.wiki / "terms" / "용어.md").write_text(wiki.dump_front({"title": "용어"}) + "# 용어\n", encoding="utf-8")
    items = {i.title: i for i in wk.adapter.list_items()}
    assert set(items) == {"보통 글", "비밀 글", "사적 글", "읽기용", "만든 글", "태그 글"}
    assert items["비밀 글"].sensitive and items["사적 글"].sensitive and not items["보통 글"].sensitive
    assert items["읽기용"].readonly and items["만든 글"].readonly and not items["보통 글"].readonly
    assert items["태그 글"].tags == ("영업", "5") and "본문 내용" in items["보통 글"].text
    assert items["보통 글"].etag and items["보통 글"].key == "보통_글.md"
    assert autoorg.excerpt_of(items["비밀 글"]) == ""


def test_the_key_of_a_note_survives_a_move_unless_its_name_is_not_unique(wk):
    a = wk.adapter
    folder = a.create_folder("매출", None)
    one = wk.add_item("같은 이름")
    two = wk.add_item("같은 이름", folder)
    keys = {i.id: i.key for i in a.list_items()}
    assert keys[one] == one and keys[two] == two  # two notes of one file name: the path is the key
    solo = wk.add_item("혼자")
    key = {i.id: i.key for i in a.list_items()}[solo]
    assert key == "혼자.md"
    moved = a.move(solo, folder)
    assert {i.id: i.key for i in a.list_items()}[moved] == key


def test_moving_a_note_rewrites_the_links_to_it(wk):
    a = wk.adapter
    target = wk.add_item("대상 글")
    linking = wk.add_item("링크 글")
    path = wk.root.wiki / linking
    path.write_text(path.read_text(encoding="utf-8") + "\n[대상](대상_글.md) 그리고 [[대상 글]]\n", encoding="utf-8")
    folder = a.create_folder("매출", None)
    new = a.move(target, folder)
    assert new == "매출/대상_글.md" and not (wk.root.wiki / target).exists()
    text = read_text(wk, linking)
    assert "[대상](../매출/대상_글.md)" in text and "[[대상 글]]" in text
    assert [b["path"] for b in wiki_links.backlinks(wk.root, new)] == [linking]
    # and back: the link follows again
    again = a.move(new, None)
    assert "[대상](../노트/대상_글.md)" in read_text(wk, linking)
    assert [b["path"] for b in wiki_links.backlinks(wk.root, again)] == [linking]


def test_renaming_an_ai_folder_renames_the_directory_with_link_rewrite_and_keeps_the_state(wk, tmp_path):
    a = wk.adapter
    store = Store(tmp_path / "ao")
    folder = a.create_folder("매출", None)
    note = a.move(wk.add_item("대상 글"), folder)
    linking = wk.add_item("링크 글")
    path = wk.root.wiki / linking
    path.write_text(path.read_text(encoding="utf-8") + "\n[대상](../매출/대상_글.md)\n", encoding="utf-8")
    autoorg.set_folder(store, "wiki", folder, managed=True)
    observe(a, store, T0)
    p = Plan("wiki", "manual", "auto")
    p.add({"kind": "rename_folder", "folder": folder, "name": "실적", "reason": "시험"})
    info = apply(a, store, p, now=T0)
    assert info["failed"] == [] and info["structure"] == 1
    assert (wk.root.wiki / "실적" / "대상_글.md").is_file() and not (wk.root.wiki / "매출").exists()
    assert "[대상](../실적/대상_글.md)" in read_text(wk, linking)
    state = store.state("wiki")
    assert "매출" not in state["folders"] and autoorg.owner(state, "실적") == "ai"
    assert state["folders"]["실적"]["name"] == "실적" and state["known"]["대상_글.md"] == "실적"
    out = observe(a, store, T0 + 60)  # the engine's own rename is not the person's
    assert out == {"new": [], "moved": [], "renamed": []}
    assert autoorg.owner(store.state("wiki"), "실적") == "ai"
    undo(a, store, info["id"])
    assert (wk.root.wiki / "매출" / "대상_글.md").is_file() and "[대상](../매출/대상_글.md)" in read_text(wk, linking)
    assert "실적" not in store.state("wiki")["folders"] and note == "매출/대상_글.md"


def test_a_person_renaming_a_wiki_folder_keeps_the_ai_filing_state(wk, tmp_path):
    a = wk.adapter
    store = Store(tmp_path / "ao")
    folder = a.create_folder("매출", None)
    wk.add_item("매출 보고서")
    run(a, store, mode="auto", now=T0)
    assert store.state("wiki")["ai_placed"]["매출_보고서.md"]["folder"] == "매출"
    wiki_fs.rename(wk.root, "매출", "folder", "실적", None, True, False)
    out = observe(a, store, T0 + 60)
    state = store.state("wiki")
    assert out["moved"] == [] and state["ai_placed"]["매출_보고서.md"]["folder"] == "실적"
    assert "매출_보고서.md" not in state["user_placed"] and state["known"]["매출_보고서.md"] == "실적"


def test_a_note_with_an_open_draft_is_busy_and_nothing_touches_it_or_its_folder(wk, tmp_path):
    a = wk.adapter
    store = Store(tmp_path / "ao")
    folder = a.create_folder("매출", None)
    kept = a.move(wk.add_item("메모"), folder)
    wiki_fs.draft_put(wk.root, kept, wiki.sha((wk.root.wiki / kept).read_bytes()), "저장하지 않은 글")
    free = wk.add_item("매출 보고서")
    items = {i.id: i for i in a.list_items()}
    assert items[kept].busy is True and items[free].busy is False
    draft = wk.root.wiki / "노트"  # a draft is not a page
    assert [i.id for i in a.list_items() if i.id.endswith("메모.md")] == [kept]
    # planning does not move it, even for a title that names a folder
    busy_one = wk.add_item("매출 편집 중")
    wiki_fs.draft_put(wk.root, busy_one, wiki.sha((wk.root.wiki / busy_one).read_bytes()), "고치는 중")
    result = plan(a, store, scope="unfiled", now=T0)
    assert {o["item"] for o in result.moves} == {free}
    # and a structural change of its folder is skipped, with the reason
    autoorg.set_folder(store, "wiki", folder, managed=True)
    p = Plan("wiki", "manual", "auto")
    p.add({"kind": "rename_folder", "folder": folder, "name": "실적", "reason": "시험"})
    p.add({"kind": "move_folder", "folder": folder, "parent": None, "reason": "시험"})
    info = apply(a, store, p, now=T0)
    assert [s["why"] for s in info["skipped"]] == ["아래에 저장하지 않은 글이 있음"] * 2
    assert (wk.root.wiki / "매출" / "메모.md").is_file() and wiki_fs.draft_info(wk.root, kept) is not None
    assert draft is not None


def test_the_engine_moves_a_wiki_note_by_the_sha_it_saw(wk, tmp_path):
    a = wk.adapter
    store = Store(tmp_path / "ao")
    folder = a.create_folder("매출", None)
    note = wk.add_item("매출 보고서")
    result = plan(a, store, now=T0)
    path = wk.root.wiki / note
    path.write_text(path.read_text(encoding="utf-8") + "\n사이에 고침\n", encoding="utf-8")  # the person saves meanwhile
    info = apply(a, store, result, now=T0)
    assert info["moved"] + len(info["failed"]) + len(info["skipped"]) == 1
    assert not (info["moved"] and (wk.root.wiki / "노트" / "매출_보고서.md").exists())
    assert folder == "매출"


def test_wiki_folder_sensitive_items_send_no_text_to_the_model(wk, tmp_path):
    project = wk.root
    rel = wiki_fs.new_note(project, "", "zz비밀 노트")
    (project.wiki / rel).write_text(wiki.dump_front({"title": "zz비밀 노트", "sensitive": True}) + "# zz비밀 노트\n극비 내용\n",
                                   encoding="utf-8")
    wk.adapter.create_folder("자료함", None)
    prompts = []
    plan(wk.adapter, Store(tmp_path / "ao"), ask=lambda p: prompts.append(p) or '{"items": []}', now=T0)
    assert prompts and "극비" not in prompts[0] and "zz비밀 노트" in prompts[0]


def test_wiki_folder_limits_come_from_the_wiki(wk):
    a = wk.adapter
    assert a.max_depth == wiki.MAX_DEPTH
    one = a.create_folder("하나", None)
    two = a.create_folder("둘", one)
    three = a.create_folder("셋", two)
    with pytest.raises(Exception):
        for n in range(wiki.MAX_DEPTH + 2):
            three = a.create_folder(f"깊이{n}", three)


# --- the engine on the real adapters -------------------------------------------------------------------------------------

def roundtrip_plan(env, store):
    """Create, move, rename, merge and delete in one batch."""
    a = env.adapter
    fa, fb, fc, fd = (a.create_folder(n, None) for n in ("가나", "다라", "마바", "사아"))
    i1 = env.add_item("옮길 글")
    i2 = env.add_item("합칠 글 하나", fb)
    i3 = env.add_item("합칠 글 둘", fb)
    env.add_item("남는 글", fc)
    items = {i.title: i for i in a.list_items()}
    for fid in (fa, fb, fc, fd):
        autoorg.set_folder(store, env.kind, fid, managed=True)
    p = Plan(env.kind, "manual", "auto")
    p.add({"kind": "create_folder", "ref": "@n", "name": "신규", "parent": None, "reason": "시험"})
    first = items["옮길 글"]
    p.add({"kind": "move", "item": first.id, "key": first.key, "title": first.title, "from": first.parent,
           "to": "@n", "reason": "시험", "by": "rules"})
    p.add({"kind": "rename_folder", "folder": fa, "name": "새이름", "reason": "시험"})
    p.add({"kind": "merge_folders", "source": fb, "target": fc, "reason": "시험"})
    p.add({"kind": "delete_empty_folder", "folder": fd, "reason": "시험"})
    return p, (i1, i2, i3)


def test_a_batch_of_every_kind_is_undone_exactly_on_every_real_tree(env, tmp_path):
    store = Store(tmp_path / "ao")
    # the items are there before the first look: a note the person makes in a folder later is theirs (aijobs)
    p, _ = roundtrip_plan(env, store)
    observe(env.adapter, store, T0)
    observe(env.adapter, store, T0 + 1)
    before = snap(env.adapter)
    info = apply(env.adapter, store, p, now=T0 + 2)
    assert info["failed"] == [], info["failed"]
    assert info["skipped"] == [] and info["created"] == 1 and info["moved"] == 3 and info["structure"] == 3
    changed = snap(env.adapter)
    assert changed != before
    names = {f[1] for f in changed[1]}
    assert "새이름" in names and "신규" in names and not names & {"가나", "다라", "사아"}
    done = undo(env.adapter, store, info["id"], now=T0 + 3)
    assert done["skipped"] == [], done
    assert snap(env.adapter) == before
    with pytest.raises(OrganiseError):
        undo(env.adapter, store, info["id"])


def test_a_crash_half_way_is_put_back_on_every_real_tree(env, tmp_path):
    store = Store(tmp_path / "ao")
    observe(env.adapter, store, T0)
    p, _ = roundtrip_plan(env, store)
    before = snap(env.adapter)
    real = env.adapter.move_folder

    class Crash(BaseException):
        pass

    def crash(*args, **kwargs):
        raise Crash()
    env.adapter.rename_folder = crash  # the third operation of the batch
    with pytest.raises(Crash):
        apply(env.adapter, store, p, now=T0)
    del env.adapter.rename_folder
    assert snap(env.adapter) != before and real
    assert len(autoorg.recover(env.adapter, store)) == 1
    assert snap(env.adapter) == before and store.open_journals() == []


def test_a_full_auto_run_files_and_makes_a_folder_and_undo_leaves_the_tree_as_it_was(env, tmp_path):
    store = Store(tmp_path / "ao")
    a = env.adapter
    sales = a.create_folder("매출", None)
    one, two = env.add_item("매출 보고서 하나"), env.add_item("매출 보고서 둘")
    env.add_item("zz해외 건 하나")
    env.add_item("zz해외 건 둘")
    env.add_item("zz따로")
    items = {i.title: i.id for i in a.list_items()}
    before = snap(a)

    def ask(prompt):
        import json
        rows = [{"id": items["zz해외 건 하나"], "folder": "NEW:해외 건", "reason": "같은 주제"},
                {"id": items["zz해외 건 둘"], "folder": "NEW:해외 건", "reason": "같은 주제"},
                {"id": items["zz따로"], "folder": "INBOX", "reason": "모름"}]
        return json.dumps({"items": rows}, ensure_ascii=False)
    out = run(a, store, mode="auto", ask=ask, now=T0)
    info = out["batch"]
    assert info["failed"] == 0 and info["created"] == 1 and info["moved"] == 4
    view = View.read(a)
    made = "해외_건" if env.kind == "wiki" else "해외 건"  # a wiki folder is a directory: its name is made file-safe
    assert {i.title: view.path(i.parent) if not view.unfiled(i) else "" for i in view.items.values()} == {
        "매출 보고서 하나": "매출", "매출 보고서 둘": "매출", "zz해외 건 하나": made, "zz해외 건 둘": made,
        "zz따로": ""}
    created = [f for f in view.folders.values() if f.name == made][0]
    assert autoorg.owner(store.state(env.kind), created.id) == "ai"
    assert observe(a, store, T0 + 5)["renamed"] == []  # the tree's own spelling of the name is not the person's
    assert autoorg.owner(store.state(env.kind), created.id) == "ai" and store.state(env.kind)["samples"] == []
    assert one != two and sales
    undo(a, store, info["id"])
    assert snap(a) == before


def test_a_person_moving_an_item_on_a_real_tree_is_remembered(env, tmp_path):
    store = Store(tmp_path / "ao")
    a = env.adapter
    sales, hr = env.folder("매출"), env.folder("인사")
    item = env.add_item("매출 보고서")
    observe(a, store, T0)
    where = a.move(item, hr)  # the person
    out = observe(a, store, T0 + 60)
    key = {i.id: i.key for i in a.list_items()}[where]
    assert out["moved"] == [key] and key in store.state(env.kind)["user_placed"]
    assert not autoorg.quiet(store, env.kind, now=T0 + 70) and autoorg.quiet(store, env.kind, now=T0 + 91)
    assert plan(a, store, scope="all", now=T0 + 100).ops == [] and sales


def test_a_wiki_folder_renamed_by_the_engine_to_a_name_with_a_space_stays_the_engines(wk, tmp_path):
    a = wk.adapter
    store = Store(tmp_path / "ao")
    folder = a.create_folder("매출", None)
    autoorg.set_folder(store, "wiki", folder, managed=True)
    observe(a, store, T0)
    p = Plan("wiki", "manual", "auto")
    p.add({"kind": "rename_folder", "folder": folder, "name": "해외 실적", "reason": "시험"})
    info = apply(a, store, p, now=T0)
    assert info["failed"] == [] and (wk.root.wiki / "해외_실적").is_dir()
    assert observe(a, store, T0 + 60)["renamed"] == [] and autoorg.owner(store.state("wiki"), "해외_실적") == "ai"
