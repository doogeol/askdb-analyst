"""boards/dashboard.json becomes dashboards/대시보드.dash.json (design-dashboard-tree §1.1): no loss, twice is once."""
import json

import duckdb
import pytest

from askdb import basis, boards, chats, dash_fs, dashboard, reports
from askdb.config import Project

SQL = "SELECT region, sum(amount) AS total FROM sales GROUP BY region ORDER BY region"


def result(rows):
    return {"columns": ["region", "total"], "rows": rows, "truncated": False}


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / "ws" / "shop")
    p.init()
    con = duckdb.connect(str(p.warehouse))
    con.execute("CREATE TABLE sales AS SELECT * FROM (VALUES ('n', 1), ('n', 2), ('s', 4)) t(region, amount)")
    con.close()
    basis.mark_data_time(p)
    return p


def pinned(project, count):
    """`count` cards pinned the old way: (their ids in order)."""
    for n in range(count):
        entry = {"id": f"e{n}", "question": f"질문 {n}", "sql": SQL, "result": result([["n", 3], ["s", 4]]), "error": None,
                 "chart": {"type": "bar", "title": f"t{n}", "x": ["n", "s"], "series": [{"name": "total", "values": [3, 4]}]}}
        dashboard.add_card(project, entry, "c1", ("chart", "table", "number")[n % 3] if n % 3 != 2 else "table",
                           f"카드 {n}")
    cards = dashboard.load_cards(project)
    if len(cards) > 1:
        dashboard.change_card(project, cards[1]["id"], {"w": 2})
    return [c["id"] for c in dashboard.load_cards(project)]


def tree_files(project):
    top = project.root / "dashboards"
    return {p.relative_to(top).as_posix(): p.read_bytes() for p in sorted(top.rglob("*")) if p.is_file()}


def test_24_cards_in_24_cards_out_with_the_same_ids(project):
    ids = pinned(project, 24)
    old = (project.root / "boards" / "dashboard.json").read_bytes()
    dashboard.refresh(project)  # caches of the old cards
    assert all(dashboard.cached(project, c) for c in dashboard.load_cards(project))
    assert dash_fs.pending(project) and dash_fs.migrate(project) is None
    listed = dash_fs.listing(project)["dashboards"]
    assert [d["path"] for d in listed] == ["대시보드.dash.json"] and listed[0]["cards"] == 24
    doc = dash_fs.find(project, listed[0]["id"])["_doc"]
    assert [c["id"] for c in doc["cards"]] == ids and {c["type"] for c in doc["cards"]} == {"query"}
    assert doc["cards"][1]["w"] == 12 and doc["cards"][0]["w"] == 6 and doc["cards"][0]["h"] == 3
    assert (project.root / "boards" / "dashboard.v1.json").read_bytes() == old
    assert not (project.root / "boards" / "dashboard.json").exists() and not dash_fs.pending(project)
    # the caches are valid for the same ids: nothing needs computing, and the page holds no SQL
    page = dash_fs.page(project, dash_fs.find(project, doc["id"]))
    assert [c["state"] for c in page["cards"]] == ["ok"] * 24 and "SELECT" not in json.dumps(page)
    assert dash_fs.moved(project)


def test_a_second_run_changes_nothing(project):
    pinned(project, 3)
    dash_fs.migrate(project)
    before = tree_files(project)
    old = (project.root / "boards" / "dashboard.v1.json").read_bytes()
    assert dash_fs.migrate(project) is None
    assert tree_files(project) == before and (project.root / "boards" / "dashboard.v1.json").read_bytes() == old
    assert sorted(p.name for p in (project.root / "boards").iterdir() if p.name.startswith("dashboard")) == ["dashboard.v1.json"]


def test_a_crash_between_the_steps_is_repaired_by_running_again(project):
    ids = pinned(project, 3)
    reports.add(project, {"title": "주간", "every": "daily", "at": "08:00", "cards": ids[:2], "formats": ["html"]})
    reports.add(project, {"title": "전체", "every": "daily", "at": "09:00", "formats": ["html"]})
    # step 2 only: the file is there, the old one has not been moved and the reports have no dashboard
    top = project.root / "dashboards"
    top.mkdir()
    doc = {**dash_fs.new_doc("대시보드", [dash_fs._legacy_card(c) for c in dashboard.load_cards(project)])}
    dash_fs.write_entry(top / "대시보드.dash.json", doc)
    assert dash_fs.pending(project) and dash_fs.migrate(project) is None
    assert [d["id"] for d in dash_fs.listing(project)["dashboards"]] == [doc["id"]]  # not made twice
    assert {i["dashboard"] for i in reports.load(project)} == {doc["id"]}
    assert (project.root / "boards" / "dashboard.v1.json").is_file()
    # a taken name of another content does not lose either
    pinned_again = project.root / "boards" / "dashboard.json"
    pinned_again.write_text(json.dumps({"version": 1, "cards": []}), encoding="utf-8")
    assert dash_fs.migrate(project) is None
    assert sorted(d["path"] for d in dash_fs.listing(project)["dashboards"]) == ["대시보드 (이전).dash.json", "대시보드.dash.json"]
    assert len(list((project.root / "boards").glob("dashboard.v1*.json"))) == 2


def test_the_reports_follow_the_dashboard(project):
    ids = pinned(project, 3)
    item = reports.add(project, {"title": "주간", "every": "daily", "at": "08:00", "cards": ids[:2], "formats": ["html"]})
    dash_fs.migrate(project)
    made = dash_fs.listing(project)["dashboards"][0]["id"]
    assert reports.find(project, item["id"])["dashboard"] == made
    run = reports.build(project, reports.find(project, item["id"]), None)
    assert run["result"] != "failed", run["reason"]
    # a new report names its dashboard; an unknown one is refused
    again = reports.add(project, {"title": "새", "every": "daily", "at": "08:00", "formats": ["html"], "dashboard": made})
    assert again["dashboard"] == made
    with pytest.raises(boards.BoardError):
        reports.add(project, {"title": "새", "every": "daily", "at": "08:00", "formats": ["html"], "dashboard": "b0000000000"})


@pytest.mark.parametrize("damaged", ["{", '{"version": 1, "cards": [{"id": "../../x"}]}'])
def test_a_damaged_old_file_is_left_alone(project, damaged):
    boards.folder(project, make=True)
    path = project.root / "boards" / "dashboard.json"
    path.write_text(damaged, encoding="utf-8")
    assert "dashboard.json" in dash_fs.migrate(project)
    assert path.read_text(encoding="utf-8") == damaged and not (project.root / "dashboards").exists()
    assert not dash_fs.moved(project) and dash_fs.listing(project)["dashboards"] == []


def test_a_damaged_reports_file_is_left_alone_too(project):
    pinned(project, 1)
    boards.folder(project, make=True)
    (project.root / "boards" / "reports.json").write_text("{", encoding="utf-8")
    assert dash_fs.migrate(project) is None
    assert (project.root / "boards" / "reports.json").read_text(encoding="utf-8") == "{"
    assert len(dash_fs.listing(project)["dashboards"]) == 1


def test_no_file_and_no_dashboards_means_nothing_is_made(project):
    assert not dash_fs.pending(project) and dash_fs.migrate(project) is None
    assert not (project.root / "dashboards").exists() and not dash_fs.moved(project)
    assert dash_fs.listing(project) == {**dash_fs.listing(project), "folders": [], "dashboards": [], "trash": 0}
