"""무조건 다이얼로그 (the page side): picker.js opens the computer's own selection window, paths.js writes a path the
way its computer writes it, and every box on the page that takes a filesystem path has a 선택… button."""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from test_static import BANNED, SCRIPTS, call_text, static_files

CASES = Path(__file__).with_name("display_path_cases.json")
PATH_WORDS = re.compile(r"경로|폴더|파일 위치|\.pem|실행 파일|/Users/|C:\\\\")

# Text boxes whose words look like a path box but take no path of this computer, each with its reason (the launcher's
# and the old prefix are named here although the word scan does not reach them: they are left out on purpose).
NOT_A_LOCAL_PATH = {
    ("launcher.js", "c-askdb"): "askdb on the SSH server: a path on the other computer, which no local window can choose",
    ("launcher.js", "s-data"): "readonly: shows where this PC keeps its data (the 설정 › 저장 위치 card changes it)",
    ("gitview.js", '"git-path"'): "a path inside the repository's history, not on the disk",
    ("explorer.js", '"ex-search"'): "searches conversations (their folders are askdb's own, not the disk's)",
    ("explorerai.js", '"org-name"'): "the name of a new conversation folder",
    ("wikinotes.js", "`${id}-${name}`"): "a wiki folder name (the wiki's own tree)",
    ("research.js", '"rs-set-auto-folder"'): "the wiki folder a finished report is saved to (the wiki's own tree)",
    ("data.js", 'spellcheck: "false", "data-key": `${id}-new`'): "the name of a new folder inside askdb's folder browser, not a path",
    ("data.js", "id, autocomplete: \"off\", spellcheck: \"false\", \"data-key\": id,\n    oninput"): "typing the folder's name to confirm a delete",
    ("data.js", "`${id}-old`"): "the old prefix of folders that are not on this PC any more (nothing there to choose)",
    ("settings.js", '("base_url"'): "the AI server's web address (its API path is a URL, not a file)",
    ("sources.js", "...attrs })"): "the helper that makes the add dialog's boxes: its uses are checked one by one",
    ("agentjobs.js", "`${p}-chat`"): "the name of askdb's own chat folder a scheduled job writes into",
    ("agentjobs.js", "`${p}-folder`"): "the wiki folder a scheduled job writes into (the wiki's own tree)",
    ("picker.js", "`${id}-name`"): "the file name inside askdb's own browser (the folder is chosen above it)",
    ("picker.js", "`${id}-location`"): "navigates inside the open picker, which already contains the selection controls",
    ("dashobj.js", 'id: "op-new-title"'): "the name of a new dashboard (its folder is a dashboard folder, not the disk's)",
    ("dashobj.js", 'id: "op-name"'): "a card's name",
    ("extensions.js", '"data-key": key, value'): "one argument, variable name or header name of an external tool server",
    ("dashtree.js", '"dt-fname"'): "the name of a new dashboard folder (the dashboard tree's own)",
}
WIRED_INSIDE = {("data.js", "folderField"), ("picker.js", "pathField")}  # the field builders themselves


def read(name):
    return static_files()[name]


def test_the_new_scripts_are_served_and_checked():
    assert {"picker.js", "paths.js"} <= SCRIPTS
    for name in ("picker.js", "paths.js"):
        text = read(name)
        for banned in BANNED:
            assert banned not in text, (name, banned)
        assert not re.search(r"\bstyle\s*[:=.]", text), name  # no style attribute, no element.style
        assert "localStorage" not in text and "window.open" not in text
    assert "import" not in read("paths.js")  # pure: the parity test loads it alone


def test_pick_path_opens_the_window_at_once_and_is_never_silent():
    text = read("picker.js")
    assert 'const PICK = "/api/pick";' in text and 'const PICK_CANCEL = "/api/pick/cancel";' in text
    assert 'request(PICK, "POST", body)' in text and 'request(PICK_CANCEL, "POST", {})' in text
    assert 'export const WAITING = "선택 창이 열려 있습니다 (다른 창 뒤에 있으면 작업 표시줄을 확인하세요)";' in text
    panel = text[text.index("function waitingPanel("):text.index("// What the server or the shell answered")]
    assert 'role: "status"' in panel and "WAITING" in panel
    assert 'btn("다시 띄우기"' in panel and 'btn("취소"' in panel
    body = text[text.index("async function attempt("):text.index("function fallback(")]
    # the desktop app's shell first, unless the server is remote; a refusal goes on to the server
    assert 'shell.call("pick"' in body and "!isRemote()" in body
    assert 'got.status === "fallback"' in body and "return fallback(" in body
    assert 'first.error?.code === "busy"' in body  # a window already open is said, not swallowed
    assert body.index("request(PICK_CANCEL") < body.index("continue;  // 다시 띄우기")
    assert "이 PC에서 선택 창을 열 수 없어 askdb 안에서 고릅니다." in text
    for reason in ("no_dialog", "remote", "failed"):
        assert re.search(rf"\b{reason}: \"[^\"]+\"", text), reason
    # askdb's own browser lists files through /api/pick/list
    assert 'const PICK_LIST = "/api/pick/list";' in text and "request(PICK_LIST" in text
    # a path only ever in a request body
    assert not re.search(r"`/api/pick[^`]*\$\{", text) and not re.search(r"[\"']/api/pick[^\"']*[\"']\s*\+", text)


def test_the_path_field_checks_on_pick_blur_and_enter_only():
    text = read("picker.js")
    field = text[text.index("export function pathField("):text.index("// --- showing a path")]
    assert "request(PICK_CHECK" in field and "verify(true)" in field
    assert 'addEventListener("blur"' in field and 'e.key !== "Enter"' in field
    listener = field[field.index('box.addEventListener("input"'):field.index('box.addEventListener("blur"')]
    assert "request(" not in listener and "verify(" not in listener  # never per keystroke
    assert "이미 추가된 폴더입니다" in text and "report.duplicate" in field
    assert "cleanTyped(" in field  # a pasted path is tidied on blur
    assert '"폴더 선택…"' in text and '"파일 선택…"' in text


def test_paths_are_shown_the_way_their_computer_writes_them():
    text = read("picker.js")
    show = text[text.index("export function pathText("):text.index("// Best effort")]
    assert "middleEllipsis(" in show and "title: shown" in show and 'lang: "en", translate: "no"' in show and "경로 복사" in show
    reveal = text[text.index("export async function reveal("):text.index("// A path in a list")]
    assert "request(PICK_REVEAL" in reveal and "isRemote()" in reveal and "파일 위치 보기" in reveal and "폴더 열기" in reveal
    assert "displayPath: (path" in read("app.js")
    assert "pywebviewFullPath" in text and "Best effort" in text  # a dropped folder names its path only in the app


def test_the_add_dialog_and_the_folder_field_open_the_window():
    sources, data = read("sources.js"), read("data.js")
    assert "⌥⌘C" not in sources and "Shift+우클릭" not in sources
    assert re.search(r'pathField\(\{ input: folder, key: "add-folder", kind: "either",', sources)
    assert "filters: OUTLOOK" in sources and '"Outlook 데이터 파일"' in read("picker.js")
    assert "droppedPath(transfer)" in sources
    field = data[data.index("export function folderField("):data.index("// PUT /api/data, with the refusals")]
    assert 'btn("폴더 선택…"' in field and "`${id}-pick`" in field and "pickPath({" in field
    assert "onFallback:" in field and "`${id}-find`" in field  # askdb's browser only where no window opens


def enclosing(text, at):
    """The top-level function (or const) around `at`: its name and its source."""
    starts = [found for found in re.finditer(r"^(?:export )?(?:async )?(?:function (\w+)|const (\w+) =)", text, re.M) if found.start() <= at]
    begin = starts[-1] if starts else None
    after = re.compile(r"^(?:export )?(?:async )?(?:function \w+|const \w+ =)", re.M).search(text, at)
    return (begin and (begin.group(1) or begin.group(2))), text[begin.start() if begin else 0:after.start() if after else len(text)]


def path_boxes():
    """Every text box whose words (label, placeholder, the lines around it) say it takes a path."""
    found = []
    for name, text in sorted(static_files().items()):
        if not name.endswith(".js"):
            continue
        calls = list(re.finditer(r'\bh\(\s*"input"', text))
        helpers = {"sources.js": r"\btext\(\{", "settings.js": r'\btext\("', "launcher.js": r'\binput\("'}  # boxes made by a helper
        if name in helpers:
            calls += list(re.finditer(helpers[name], text))
        for match in calls:
            start = text.index("(", match.start())
            call = call_text(text, start)
            if match.group(0).startswith("h(") and 'type: "text"' not in call:
                continue
            end = start + len(call)
            ident = re.search(r'\bid: ((?:"[^"]*"|`[^`]*`|\w+))', call)
            label = ""
            if ident:
                said = re.search(r"for: " + re.escape(ident.group(1)) + r" \}, ([^)]*)\)", text)
                label = said.group(1) if said else ""
            around = call if not match.group(0).startswith("h(") else text[max(0, start - 250):end + 300] + label  # a helper's call has its words
            if not PATH_WORDS.search(around):
                continue
            found.append((name, text, start, call))
    return found


def test_every_path_box_has_a_choose_button():
    seen_allowed = set()
    wired = []
    for name, text, start, call in path_boxes():
        allowed = [key for key in NOT_A_LOCAL_PATH if key[0] == name and key[1] in call]
        if allowed:
            seen_allowed.update(allowed)
            continue
        function, region = enclosing(text, start)
        if (name, function) in WIRED_INSIDE:
            assert "선택…" in region and ("pickPath(" in region or "pickButtons(" in region), (name, function)
            wired.append((name, function))
            continue
        key = re.search(r'"data-key": ((?:"[^"]*"|`[^`]*`))', call) or re.search(r'^\("(\w+)"', call)
        assert key, (name, call[:120])  # a path box names itself, so that its button can be found
        literal = key.group(1) if key.re.pattern.startswith('"data-key"') else f'"direct-{key.group(1)}"'
        scope = region if literal.startswith("`") else text  # a template key is only unique in its own function
        assert re.search(r"(?:pathField|pickButtons)\(\{[^;]*?key: " + re.escape(literal), scope), (name, literal)
        wired.append((name, literal))
    assert seen_allowed <= set(NOT_A_LOCAL_PATH)
    # the boxes this change wired are all found (the test finds path boxes at all)
    names = {item[1] for item in wired}
    for expected in ('"welcome-scan"', '"app-bin"', '"export-folder"', '"backup-scan"', '"add-folder"', '"direct-ca_file"',
                     "`${id}-${n}`", "folderField"):
        assert expected in names, (expected, names)


def test_the_ssh_path_gets_no_local_window():
    launcher = read("launcher.js")
    assert 'input("c-askdb"' in launcher and "picker" not in launcher and "pickButtons" not in launcher


def test_the_repoint_rows_and_the_prefix_choose_a_folder():
    data = read("data.js")
    dialog = data[data.index("export function repointDialog("):]
    assert 'pickButtons({ kind: "folder", key: `${id}-${n}`' in dialog and 'pickButtons({ kind: "folder", key: `${id}-new`' in dialog


def run_js(script: str) -> str | None:
    """Runs plain JavaScript and answers its last value as text: node, else JavaScriptCore through osascript on a
    Mac; None where neither exists (node is not installed on every development computer)."""
    node = shutil.which("node")
    if node:
        out = subprocess.run([node, "-e", f"console.log(eval({json.dumps(script)}))"], capture_output=True, text=True,
                             encoding="utf-8", timeout=60)
        return out.stdout.strip() if out.returncode == 0 else pytest.fail(out.stderr)
    if sys.platform == "darwin" and shutil.which("osascript"):
        out = subprocess.run(["osascript", "-l", "JavaScript", "-e", script], capture_output=True, text=True,
                             encoding="utf-8", timeout=60)
        return out.stdout.strip() if out.returncode == 0 else pytest.fail(out.stderr)
    return None


def test_display_path_matches_the_server_case_for_case():
    source = re.sub(r"^export ", "", read("paths.js"), flags=re.M)
    cases = json.loads(CASES.read_text(encoding="utf-8"))
    script = (source + f"\nconst cases = {json.dumps(cases, ensure_ascii=False)};\n"
              "JSON.stringify(cases.map((c) => displayPath(c.in, c.kind, c.home || \"\", !!c.tilde)));")
    answer = run_js(script)
    if answer is None:
        pytest.skip("no JavaScript engine here (node is not installed); the static test below still holds")
    got = json.loads(answer)
    assert [(case["in"], value) for case, value in zip(cases, got) if value != case["out"]] == []


def test_display_path_handles_the_windows_forms_statically():
    text = read("paths.js")
    assert 'path.startsWith("\\\\\\\\?\\\\UNC\\\\")' in text  # \\?\UNC\server\share
    assert 'path.startsWith("\\\\\\\\?\\\\")' in text  # \\?\C:\long
    assert "const DRIVE = /^[A-Za-z]:$/;" in text and "DRIVE_ROOT" in text  # D: -> D:\, D:\ keeps its separator
    assert 'return "~";' in text and "`~${path.slice(base.length)}`" in text and "`${base}/`" in text  # the home ends at a separator
    assert 'kind === "windows" ? windowsPath(text)' in text  # never a tilde on Windows
