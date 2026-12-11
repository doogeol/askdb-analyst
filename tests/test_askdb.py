import asyncio
import fcntl
import io
import json
import os
import shutil
import sqlite3
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace as NS

import anthropic
import duckdb
import httpx2
import openpyxl
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from askdb import agent, cli, evals, sources
from askdb.agent import Answer, describe_error, mcp_session
from askdb.chart import chart_spec, write_report
from askdb.config import Project
from askdb.db import QueryError, run_query
from askdb.ingest import office_lines, redact, redact_sql, sensitive_column
from askdb.mcp_server import build_server
from askdb.model import sync

SHOP = Path(__file__).parent.parent / "examples" / "shop"


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    base = tmp_path_factory.mktemp("askdb")
    data = base / "data"
    shutil.copytree(SHOP / "data", data)
    db = sqlite3.connect(data / "app.sqlite3")
    db.execute("CREATE TABLE users (id INTEGER, name TEXT, password_hash TEXT)")
    db.execute("INSERT INTO users VALUES (1, '김', 'x')")
    db.commit()
    db.close()
    book = openpyxl.Workbook()
    book.active.title = "목표"
    book.active.append(["월", "목표 매출"])
    book.active.append(["2026-11", 200000])
    book.save(data / "계획.xlsx")
    (data / ".env").write_text("TOKEN=abc")
    (data / "leak.py").write_text('api_key = "abcdefgh12345678"\n')
    (data / "conf.yml").write_text("database: postgres://admin:s3cretpw@db/app\n"
                                   "password: hunter2hunter\n")
    (data / "accounts.csv").write_text(
        "id,token_count,businessname,note\n1,10,acme,DB_PASSWORD=hunter2hunter\n2,20,beta,ok\n")
    (data / "k.csv").write_bytes("이름,금액\n김철수,100\n".encode("cp949"))
    (data / "u16.csv").write_bytes("이름,금액\n김철수,100\n".encode("utf-16"))
    (data / "메모.txt").write_bytes("환불 규정\n".encode("cp949"))
    (base / "outside.csv").write_text("a\n1\n")
    (data / "link.csv").symlink_to(base / "outside.csv")

    p = Project(base / "project")
    p.init()
    sources.add(p, str(data), "shop")
    shutil.copy(SHOP / "overrides.yml", p.overrides)
    shutil.copy(SHOP / "evals.yml", p.evals)
    stats = sync(p)
    assert stats["broken_metrics"] == 0 and not stats["model_errors"], stats
    assert stats["problems"] == [], stats
    return p


def rows(project, sql):
    return run_query(project.warehouse, sql)["rows"]


def test_everything_lands_in_one_database(project):
    names = {r[0] for r in rows(project, "SELECT table_name FROM agents.tables")}
    assert {"model.shop__orders", "model.shop__app__users", "model.shop__계획__목표"} <= names
    assert rows(project, 'SELECT "목표_매출" FROM model."shop__계획__목표"') == [[200000]]


def test_secrets_and_symlinks_are_left_out(project):
    columns = [r[0] for r in rows(project, "SELECT column_name FROM agents.columns "
                                           "WHERE table_name='model.shop__app__users'")]
    assert columns == ["id", "name"]
    [[leak]] = rows(project, "SELECT content FROM docs.chunks WHERE path='leak.py'")
    assert "[REDACTED]" in leak and "abcdefgh12345678" not in leak
    assert rows(project, "SELECT count(*) FROM agents.skipped WHERE path='leak.py:1'") == [[1]]
    assert rows(project, "SELECT count(*) FROM docs.files WHERE path='.env'") == [[0]]
    assert not any("link" in r[0] for r in rows(project, "SELECT table_name FROM agents.tables"))


def test_secret_values_are_redacted_in_cells_and_documents(project):
    assert rows(project, "SELECT * FROM model.shop__accounts ORDER BY id") == [
        [1, 10, "acme", "DB_PASSWORD=[REDACTED]"], [2, 20, "beta", "ok"]]
    [[conf]] = rows(project, "SELECT content FROM docs.chunks WHERE path='conf.yml'")
    assert "s3cretpw" not in conf and "hunter2hunter" not in conf


@pytest.mark.parametrize("text, expected", [
    ('DB_PASSWORD="hunter2hunter"', 'DB_PASSWORD="[REDACTED]"'),
    ("SECRET_KEY='abcd1234efgh'", "SECRET_KEY='[REDACTED]'"),
    ('AWS_SECRET_ACCESS_KEY="abcd1234efgh"', 'AWS_SECRET_ACCESS_KEY="[REDACTED]"'),
    ("password: hunter2hunter", "password: [REDACTED]"),
    ('{"password": "hunter2hunter"}', '{"password": "[REDACTED]"}'),
    ("access_token=abcd1234efgh", "access_token=[REDACTED]"),
    ("GITHUB_TOKEN=abcd1234efgh", "GITHUB_TOKEN=[REDACTED]"),
    ("postgres://admin:s3cretpw@db/app", "postgres://admin:[REDACTED]@db/app"),
    ("a\nurl=redis://u:s3cretpw@h", "a\nurl=redis://u:[REDACTED]@h"),
    ("redis://:pass1234@h", "redis://:[REDACTED]@h"),
    ("x -----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY----- y", "x [REDACTED] y"),
    ("-----BEGIN PRIVATE KEY-----\nunterminated", "[REDACTED]"),
    ("key sk-abcdefghijklmnopqrstuvwx", "key [REDACTED]"),
    ('password = os.environ["X"]', 'password = [REDACTED]"X"]'),  # accepted false positive
    ("max_tokens = 16000", None),
    ("token_count: 1234567", None),
    ("tokens: 12345", None),
    ("password: str", None),
    ('if password == "x":', None),
    ("https://example.com/a@b", None),
    ("user@example.com", None),
])
def test_redaction_is_the_same_in_python_and_sql(text, expected):
    got = redact(text)[0]
    assert got == (text if expected is None else expected)
    assert duckdb.connect().execute(f"SELECT {redact_sql('?')}", [text]).fetchone()[0] == got


@pytest.mark.parametrize("text", ["secret" * 170_000, "pwd_" * 250_000])
def test_redaction_of_repeated_keywords_is_fast(text):
    started = time.perf_counter()
    redact(text)
    assert time.perf_counter() - started < 1


def test_line_numbers_refer_to_the_original_text():
    text = ("a\n-----BEGIN RSA PRIVATE KEY-----\nx\ny\nz\n-----END RSA PRIVATE KEY-----\n"
            "b\npassword: hunter2hunter\n")
    assert redact(text)[1] == [2, 8]


def test_commit_log_is_outside_max_tables(tmp_path):
    p = folder_project(tmp_path, {"a.csv": "n\n1\n", "b.csv": "n\n2\n"}, max_tables=1)
    data = tmp_path / "data"
    sources.git(["init", "-q"], cwd=data)
    sources.git(["add", "."], cwd=data)
    sources.git(["-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "c"],
                cwd=data)
    sync(p)
    names = [r[0] for r in rows(p, "SELECT table_name FROM agents.tables ORDER BY 1")]
    assert names == ["model.s__a", "model.s__git_commits"]


def test_redaction_line_numbers_and_long_tokens():
    assert redact("a\npostgres://u:s3cretpw@h\nb\npassword: hunter2")[1] == [2, 4]
    assert redact("a" * 1_000_000)[1] == []  # must finish quickly


def test_sensitive_column_names():
    for name in ["password_hash", "userPassword", "api_key", "apiKey", "ApiKey", "access_token",
                 "refreshToken", "client_secret", "ssn", "비밀번호"]:
        assert sensitive_column(name), name
    for name in ["token_count", "tokens", "businessname", "president", "passenger", "keyboard",
                 "secretary", "lesson"]:
        assert not sensitive_column(name), name


def folder_project(base, files: dict, **options) -> Project:
    """A project over one folder source named `s`, not yet synced."""
    data = base / "data"
    data.mkdir()
    for name, content in files.items():
        (data / name).write_bytes(content.encode() if isinstance(content, str) else content)
    p = Project(base / "project")
    p.init()
    p.save({"sources": [{"name": "s", "type": "folder", "path": str(data), **options}]})
    return p


def test_keep_and_drop_column_overrides(tmp_path):
    p = folder_project(tmp_path, {"u.csv": "id,password_hint,email\n1,pet,a@b.test\n"},
                       keep_columns=["password_hint"], drop_columns=["email"])
    sync(p)
    assert run_query(p.warehouse, "SELECT * FROM model.s__u")["columns"] == ["id", "password_hint"]


def test_nested_and_all_sensitive_columns(tmp_path):
    p = folder_project(tmp_path, {
        "n.json": '[{"id": 1, "meta": {"conf": "password: hunter2hunter"}}]',
        "only.csv": "password\nhunter2hunter\n"})
    sync(p)
    assert run_query(p.warehouse, "SELECT * FROM raw.s__n")["columns"] == ["id"]
    assert rows(p, "SELECT count(*) FROM information_schema.tables WHERE table_name='s__only'") == [[0]]


def test_cp949_and_utf16_are_read(project):
    for table in ["model.shop__k", "model.shop__u16"]:
        assert rows(project, f'SELECT "이름", "금액" FROM {table}') == [["김철수", 100]]
    assert rows(project, "SELECT path FROM docs.chunks WHERE content LIKE '%환불 규정%'") == [["메모.txt"]]


def test_undecodable_text_and_csv_are_reported(tmp_path):
    junk = b"a,b\n\xff\xff,1\n"
    p = folder_project(tmp_path, {"x.txt": junk, "x.csv": junk})
    sync(p)
    found = dict(rows(p, "SELECT path, reason FROM agents.skipped"))
    assert found["x.txt"].startswith("인코딩 불명")
    assert found["x.csv"].startswith("읽기 실패")


def test_agents_schema(project):
    assert rows(project, "SELECT count(*) FROM agents.root")[0][0] >= 6
    join = rows(project, "SELECT status FROM agents.joins WHERE left_table='model.shop__orders'")
    assert join == [["reviewed"]]
    assert rows(project, "SELECT count(*) FROM agents.metrics WHERE status='draft'") == [[2]]


def test_reviewed_tables_are_listed_in_root(project):
    [[content]] = rows(project, "SELECT content FROM agents.root WHERE content LIKE '검수된 테이블:%'")
    assert "model.shop__orders" in content


def test_max_tables(tmp_path):
    p = folder_project(tmp_path, {f"t{i}.json": '[{"n": 1}]' for i in range(5)}, max_tables=3)
    sync(p)
    assert rows(p, "SELECT count(*) FROM agents.tables") == [[3]]
    assert rows(p, "SELECT count(*) FROM agents.skipped WHERE reason LIKE '%max_tables=3%'") == [[2]]


def test_include_globs(tmp_path):
    p = folder_project(tmp_path, {"a.csv": "n\n1\n", "b.csv": "n\n2\n", "notes.md": "x\n"},
                       include=["a.*"])
    sync(p)
    assert rows(p, "SELECT table_name FROM agents.tables") == [["model.s__a"]]
    assert rows(p, "SELECT count(*) FROM docs.files") == [[0]]
    assert rows(p, "SELECT path, reason FROM agents.skipped") == [
        ["(include)", "include 에 맞지 않아 제외: 2개"]]


def test_korean_document_search(project):
    assert rows(project, "SELECT path FROM docs.search('환불 정책') LIMIT 1") == [["policy.md"]]


@pytest.mark.parametrize("sql", [
    "DELETE FROM raw.shop__orders",
    "CREATE TABLE x AS SELECT 1",
    "SELECT 1; DROP TABLE agents.root",
    "SELECT * FROM read_csv('/etc/passwd')",
    "SELECT * FROM '/etc/hosts'",
    "SELECT * FROM glob('/*')",
    "COPY agents.root TO '/tmp/askdb_leak.csv'",
    "ATTACH '/tmp/askdb_x.db'",
    "SET enable_external_access=true",
    "INSTALL httpfs",
])
def test_read_only_and_sandboxed(project, sql):
    with pytest.raises(QueryError):
        run_query(project.warehouse, sql)


def test_row_limit_and_timeout(project):
    assert run_query(project.warehouse, "SELECT * FROM range(10)", max_rows=3)["truncated"]
    with pytest.raises(QueryError, match="제한"):
        run_query(project.warehouse,
                  "SELECT count(*) FROM range(1000000000) a, range(1000000) b WHERE a.range+b.range=7",
                  timeout=0.5)


def test_gold_sql_matches_hand_computed_values(project):
    assert evals.check_gold(project)


def test_result_comparison():
    gold = {"columns": ["m", "v"], "rows": [["a", 1], ["b", 2]]}
    swapped = {"columns": ["v", "extra", "m"], "rows": [[2.0, 0, "b"], [1.0, 0, "a"]]}
    assert evals.same_result(gold, swapped)
    assert not evals.same_result(gold, swapped, ordered=True)
    assert not evals.same_result(gold, {"columns": ["m", "v"], "rows": [["a", 2], ["b", 1]]})


def use_claude_api(monkeypatch):
    monkeypatch.setenv("ASKDB_BACKEND", "claude_api")
    monkeypatch.setattr(agent, "credentials_ready", lambda: True)


def test_agent_loop_over_real_mcp_server(project, monkeypatch):
    """Scripted model, real MCP subprocess, real database."""
    import anthropic

    from askdb.agent import analyst

    sql = "SELECT strftime(order_date,'%Y-%m') AS month, sum(amount) AS revenue " \
          "FROM model.shop__orders WHERE status='paid' GROUP BY 1 ORDER BY 1"

    def call(name, args):
        return NS(type="tool_use", id=f"t_{name}", name=name, input=args)

    script = [
        [call("run_sql", {"sql": "SELECT * FROM agents.root ORDER BY ord"})],
        [call("run_sql", {"sql": "DROP TABLE agents.root"})],
        [call("report", {"answer": "<b>11월</b> 증가", "sql": sql, "chart": {
            "type": "bar", "title": "월 매출", "x": "month", "y": ["revenue"]}})],
    ]
    seen = []

    class Messages:
        async def create(self, **kwargs):
            seen.append(kwargs["messages"][-1])
            return NS(content=script.pop(0), stop_reason="tool_use", usage=NS(
                input_tokens=1, output_tokens=1, cache_read_input_tokens=0,
                cache_creation_input_tokens=0))

    use_claude_api(monkeypatch)
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda: NS(beta=NS(messages=Messages())))
    got = []
    asyncio.run(analyst(project, ["월 매출?"], lambda _, a: got.append(a)))
    answer = got[0]
    assert answer.result["rows"] == [["2026-10", 80000], ["2026-11", 155000]], answer.text
    assert seen[1]["content"][0]["is_error"] is False
    assert "overview" in seen[1]["content"][0]["content"]
    assert seen[2]["content"][0]["is_error"] is True
    assert "읽기 전용" in seen[2]["content"][0]["content"]
    page = Path(answer.artifact).read_text(encoding="utf-8")
    assert "<b>11월</b>" not in page and "&lt;b&gt;" in page


def test_tool_results_are_bounded(project):
    sql = "SELECT repeat('x', 1500) AS a FROM range(1000)"
    cut = run_query(project.warehouse, sql, max_rows=1000, max_bytes=60_000)
    assert cut["truncated"] and cut["note"] and len(json.dumps(cut)) < 62_000
    assert len(run_query(project.warehouse, sql, max_rows=1000)["rows"]) == 1000
    spill = rows(project, "SELECT current_setting('max_temp_directory_size')")[0][0]
    assert spill.startswith("1.8")


def test_chat_history_carries_only_a_digest(project, monkeypatch):
    import anthropic

    from askdb.agent import analyst

    def call(name, args):
        return NS(type="tool_use", id=f"t_{name}", name=name, input=args)

    script = [[call("run_sql", {"sql": "SELECT 1"})],
              [call("report", {"answer": "하나", "sql": "SELECT 1 AS one"})],
              [call("report", {"answer": "둘"})]]
    seen = []

    class Messages:
        async def create(self, **kwargs):
            seen.append(list(kwargs["messages"]))
            return NS(content=script.pop(0), stop_reason="tool_use", usage=NS(
                input_tokens=1, output_tokens=1, cache_read_input_tokens=0,
                cache_creation_input_tokens=0))

    use_claude_api(monkeypatch)
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda: NS(beta=NS(messages=Messages())))
    asyncio.run(analyst(project, ["질문1", "질문2"], lambda *_: None))
    second = seen[2]
    assert len(second) == 3
    assert isinstance(second[1]["content"], str) and "SELECT 1 AS one" in second[1]["content"]
    assert "tool_result" not in str(second)


BAD_VIEW = "CREATE VIEW model.bad AS SELECT 'abc'::INTEGER AS x"


def test_failed_source_does_not_stop_sync(tmp_path):
    p = folder_project(tmp_path, {"a.csv": "n\n1\n"})
    good = p.load()["sources"]
    gone = {"name": "gone", "type": "folder", "path": str(tmp_path / "nope")}
    p.save({"sources": good + [gone]})
    stats = sync(p)
    assert rows(p, "SELECT n FROM model.s__a") == [[1]]
    assert rows(p, "SELECT path FROM agents.skipped WHERE source='gone'") == [["(소스 전체)"]]
    assert rows(p, "SELECT content FROM agents.root WHERE section='problem'") == [["소스 실패: gone"]]
    assert stats["problems"] == ["소스 실패: gone"]

    before = p.warehouse.read_bytes()
    p.save({"sources": [gone]})
    with pytest.raises(SystemExit, match="모든 소스"):
        sync(p)
    assert p.warehouse.read_bytes() == before


def test_broken_view_is_dropped_and_strict_keeps_old_warehouse(tmp_path):
    p = folder_project(tmp_path, {"a.csv": "n\n1\n"})
    sync(p)
    (p.models / "bad.sql").write_text(BAD_VIEW)
    (tmp_path / "data" / "new.csv").write_text("m\n1\n")  # would change generated.yml
    before = p.warehouse.read_bytes()
    generated = p.generated.read_text(encoding="utf-8")
    with pytest.raises(SystemExit, match="model.bad"):
        sync(p, strict=True)
    assert p.warehouse.read_bytes() == before
    assert p.generated.read_text(encoding="utf-8") == generated
    assert rows(p, "SELECT n FROM model.s__a") == [[1]]

    stats = sync(p)
    assert "model.s__new" in p.generated.read_text(encoding="utf-8")
    assert any(x.startswith("model.bad: ") for x in stats["problems"]), stats
    assert rows(p, "SELECT count(*) FROM agents.tables WHERE table_name='model.bad'") == [[0]]
    assert rows(p, "SELECT count(*) FROM information_schema.tables WHERE table_name='bad'") == [[0]]


def test_add_validates_the_target(tmp_path, monkeypatch):
    p = Project(tmp_path / "project")
    p.init()
    (tmp_path / "data").mkdir()
    (tmp_path / "file.txt").write_text("x")
    monkeypatch.chdir(tmp_path)
    config = p.config_path.read_text()
    calls = []

    def failing(args, **kwargs):
        calls.append(args)
        raise RuntimeError("no access")

    monkeypatch.setattr(sources, "git", failing)
    for target, message in [("data/sales", "폴더가 없습니다"), ("./gone", "폴더가 없습니다"),
                            ("file.txt", "폴더가 아닙니다"), ("owner/repo", "--no-verify")]:
        with pytest.raises(SystemExit, match=message):
            sources.add(p, target)
    assert p.config_path.read_text() == config and len(calls) == 1
    assert sources.add(p, "owner/repo", verify=False)["url"] == "https://github.com/owner/repo.git"
    assert len(calls) == 1


def test_names_do_not_move_when_a_same_named_file_appears(tmp_path):
    p = folder_project(tmp_path, {"orders.json": '[{"n": 1}]'})
    sync(p)
    assert rows(p, "SELECT n FROM model.s__orders") == [[1]]
    (tmp_path / "data" / "orders.csv").write_text("n\n2\n")
    p.overrides.write_text("tables: {model.s__orders: {status: reviewed}}\n")
    stats = sync(p)
    names = [r[0] for r in rows(p, "SELECT table_name FROM agents.tables ORDER BY 1")]
    assert names == ["model.s__orders_csv", "model.s__orders_json"]
    assert rows(p, "SELECT n FROM model.s__orders_csv") == [[2]]
    assert rows(p, "SELECT n FROM model.s__orders_json") == [[1]]
    assert stats["problems"] == ["tables.model.s__orders: 없는 테이블"]


def test_override_mistakes_become_problem_rows(tmp_path):
    p = folder_project(tmp_path, {"a.csv": "id\n1\n2\n"})
    p.overrides.write_text("""\
tabels: {}
tables:
  model.s__ordrs: {status: reviewed}
  model.s__a: {staus: reviewed}
joins:
  - {left: model.s__a.id, right: model.nope.id}
metrics:
  - {name: empty}
  - {name: one, sql: SELECT 1}
  - {name: one, sql: SELECT 2}
""", encoding="utf-8")
    stats = sync(p)
    found = [r[0] for r in rows(p, "SELECT content FROM agents.root WHERE section='problem'")]
    assert found == stats["problems"]
    for part in ["tabels", "model.s__ordrs", "staus", "model.nope.id", "metrics.empty",
                 "metrics.one"]:
        assert any(part in x for x in found), (part, found)
    assert rows(p, "SELECT count(*) FROM agents.joins WHERE right_table='model.nope'") == [[0]]
    assert rows(p, "SELECT status, error FROM agents.metrics WHERE name='empty'") == [
        ["broken", "sql 없음"]]
    assert rows(p, "SELECT sql FROM agents.metrics WHERE name='one'") == [["SELECT 1"]]

    p.overrides.write_text("tables: [\n")
    with pytest.raises(SystemExit, match="형식 오류"):
        sync(p)


def test_api_errors_are_described_by_type():
    request = httpx2.Request("POST", "http://localhost/v1/messages")

    def status(cls, code):
        return cls("boom", response=httpx2.Response(code, request=request), body=None)

    assert "인증이 없습니다" in describe_error(status(anthropic.AuthenticationError, 401))
    assert "인증이 없습니다" in describe_error(TypeError("Could not resolve authentication method"))
    assert "한도 초과" in describe_error(status(anthropic.RateLimitError, 429))
    assert "연결할 수 없습니다" in describe_error(anthropic.APITimeoutError(request=request))
    assert "HTTP 500" in describe_error(status(anthropic.InternalServerError, 500))
    assert describe_error(ValueError("x")) == "ValueError: x"


def zipped(members: dict) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return out.getvalue()


def test_docx_and_pptx_text(tmp_path):
    docx = zipped({"word/document.xml": "<w:document><w:body><w:p><w:r><w:t>휴가 신청 &amp; 승인</w:t>"
                   "</w:r></w:p><w:p><w:r><w:t>password: hunter2hunter</w:t></w:r></w:p>"
                   "</w:body></w:document>"})
    slide = "<p:sld><a:p><a:r><a:t>{}</a:t></a:r></a:p></p:sld>"
    pptx = zipped({"ppt/slides/slide10.xml": slide.format("마지막 장"),
                   "ppt/slides/slide2.xml": slide.format("분기 계획")})
    bomb = zipped({"word/document.xml": " " * 50_000_001})
    p = folder_project(tmp_path, {"a.docx": docx, "b.pptx": pptx, "c.docx": bomb, "d.docx": b"no"})
    sync(p)
    content = dict(rows(p, "SELECT path, content FROM docs.chunks"))
    assert content["a.docx"] == "휴가 신청 & 승인\npassword: [REDACTED]"
    assert content["b.pptx"] == "## 슬라이드 2\n분기 계획\n## 슬라이드 10\n마지막 장"
    assert rows(p, "SELECT path FROM docs.search('분기 계획') LIMIT 1") == [["b.pptx"]]
    skipped = dict(rows(p, "SELECT path, reason FROM agents.skipped"))
    assert skipped["c.docx"] == "압축 해제 크기 초과" and skipped["d.docx"].startswith("읽기 실패")
    assert skipped["a.docx:2"] == "비밀값 가림 1줄"


def test_office_xml_is_linear():
    hostile = ["<" * 2_000_000, "<a:t " * 400_000, "<w:t>" * 400_000, "<" + "a" * 2_000_000,
               "<w:t>" + "&amp;" * 400_000]
    for xml in hostile:
        started = time.perf_counter()
        office_lines(xml)
        assert time.perf_counter() - started < 2, xml[:20]
    xml = ('<w:p><w:r><w:t>a</w:t><w:tab/><w:t xml:space="preserve">b</w:t><w:br/><w:t>c</w:t></w:r>'
           "<w:del><w:r><w:delText>gone</w:delText></w:r></w:del>"
           "<w:r><w:instrText>HYPERLINK x</w:instrText></w:r></w:p>")
    assert office_lines(xml) == ["a\tb\nc"]


def test_cloned_repository_and_odd_file_names(tmp_path):
    """The clone path is exercised against a local origin (no network)."""
    origin = tmp_path / "origin"
    origin.mkdir()
    (origin / "a[1].csv").write_text("n\n7\n")
    (origin / "a1.csv").write_text("n\n8\n")
    sources.git(["init", "-q"], cwd=origin)
    sources.git(["add", "."], cwd=origin)
    sources.git(["-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "첫 커밋"],
                cwd=origin)
    p = Project(tmp_path / "project")
    p.init()
    p.save({"sources": [{"name": "repo", "type": "github", "url": origin.as_uri(), "dir": "o__r"}]})
    sync(p)
    sync(p)  # second run goes through fetch + reset
    assert rows(p, "SELECT n FROM model.repo__a_1") == [[7]]  # a[1].csv read literally
    assert rows(p, "SELECT n FROM model.repo__a1") == [[8]]
    assert rows(p, "SELECT subject, files_changed FROM model.repo__git_commits") == [["첫 커밋", 2]]


def test_sync_reports_progress(tmp_path):
    p = folder_project(tmp_path, {f"t{i:02}.csv": "n\n1\n" for i in range(30)})
    events = []
    sync(p, progress=events.append)
    assert [e["stage"] for e in events] == ["pull", "load", "load", "load", "model", "swap"]
    assert events[0] == {"stage": "pull", "source": "s", "i": 1, "n": 1}
    assert [e["done"] for e in events[1:4]] == [0, 25, 30] and events[3]["total"] == 30


def test_only_one_sync_at_a_time(tmp_path):
    p = folder_project(tmp_path, {"a.csv": "n\n1\n"})
    sync(p)
    before = p.warehouse.read_bytes()
    with open(p.root / "warehouse.duckdb.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(SystemExit, match="다른 sync"):
            sync(p)
    assert p.warehouse.read_bytes() == before
    sync(p)


def test_rejected_metric_is_left_out(tmp_path):
    p = folder_project(tmp_path, {"a.csv": "n\n1\n"})
    p.overrides.write_text("metrics:\n  - {name: gone, status: rejected}\n"
                           "  - {name: kept, sql: SELECT 1}\n", encoding="utf-8")
    stats = sync(p)
    assert stats["problems"] == [] and stats["metrics"] == 1
    assert rows(p, "SELECT name FROM agents.metrics") == [["kept"]]


def test_remove_source_round_trips(tmp_path):
    p = folder_project(tmp_path, {"a.csv": "n\n1\n"})
    before = p.load()
    entry = sources.add(p, str(tmp_path / "data"), "second")
    assert sources.remove(p, "second") == entry and p.load() == before
    with pytest.raises(SystemExit, match="없는 대상"):
        sources.remove(p, "second")


def test_report_inlines_the_shared_chart_script(project):
    result = run_query(project.warehouse, "SELECT 'a' AS k, 1 AS v")
    spec = chart_spec(result, {"type": "bar", "title": "</script>", "x": "k", "y": ["v"]})
    answer = Answer(text="답", sql="SELECT 1", result=result, chart=spec)
    page = write_report(project, "질문", answer).read_text(encoding="utf-8")
    assert "function drawChart" in page and '"series": [{"name": "v"' in page
    assert page.count("</script>") == 1


def test_overlapping_queries_share_one_locked_instance(project):
    barrier = threading.Barrier(3)

    def work(_):
        barrier.wait()
        for _ in range(10):
            assert run_query(project.warehouse, "SELECT count(*) FROM range(30000000)")["rows"] == [[30000000]]
            with pytest.raises(QueryError):
                run_query(project.warehouse, "SET enable_external_access=true")

    with ThreadPoolExecutor(3) as pool:
        list(pool.map(work, range(3)))


def test_parallel_tool_calls_over_mcp(project):
    async def run():
        async with mcp_session(project) as session:
            return await asyncio.gather(*(session.call_tool(
                "run_sql", {"sql": "SELECT count(*) FROM range(300000000)"}) for _ in range(3)))

    for reply in asyncio.run(run()):
        assert not reply.is_error, reply.content[0].text


# --- the MCP server's two modes ---------------------------------------------------------------

def tools_of(server):
    return {t.name: t for t in asyncio.run(server.list_tools())}


def test_mcp_without_trace_is_one_tool(project):
    tools = tools_of(build_server(project))
    assert list(tools) == ["run_sql"]
    schema = tools["run_sql"].input_schema
    assert list(schema["properties"]) == ["sql", "max_rows"] and schema["required"] == ["sql"]
    assert schema["properties"]["max_rows"]["default"] == 200


def test_mcp_trace_records_queries_and_reports(project, tmp_path):
    trace = tmp_path / "trace.jsonl"
    trace.touch()
    server = build_server(project, trace)
    tools = tools_of(server)
    assert list(tools) == ["run_sql", "report"]
    assert tools["run_sql"].input_schema == tools_of(build_server(project))["run_sql"].input_schema
    schema = tools["report"].input_schema
    assert schema["required"] == ["answer"]
    chart = schema["$defs"]["Chart"]
    assert chart["properties"]["type"]["enum"] == ["bar", "line"]
    assert set(chart["required"]) == {"type", "title", "x", "y"}

    def call(name, args):
        return asyncio.run(server.call_tool(name, args))

    def lines():
        return [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]

    call("run_sql", {"sql": "SELECT '가' AS n"})
    assert lines() == [{"t": "query", "sql": "SELECT '가' AS n"}]
    for args in ({"answer": "a", "sql": "SELECT nope"},
                 {"answer": "a", "sql": "SELECT 1 AS v",
                  "chart": {"type": "bar", "title": "t", "x": "missing", "y": ["v"]}}):
        with pytest.raises(ToolError, match="report 실패"):
            call("report", args)
    assert len(lines()) == 1
    call("report", {"answer": "답", "sql": "SELECT 'k' AS k, 1 AS v",
                    "chart": {"type": "bar", "title": "t", "x": "k", "y": ["v"]}})
    assert [e["t"] for e in lines()] == ["query", "report"]
    assert lines()[1]["args"]["answer"] == "답" and "clarification" not in lines()[1]["args"]


def test_mcp_trace_file_must_exist(project, tmp_path):
    with pytest.raises(SystemExit, match="trace 파일이 없습니다"):
        cli.main(["mcp", str(project.root), "--trace", str(tmp_path / "nope")])
