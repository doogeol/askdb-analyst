"""The question view, the tab strip and their helpers can be made more than once (docs/design-dock.md 4.1, 4.2),
read as text. What the instances do is checked in a browser; these keep the shape that makes it safe."""
import re

from askdb import web

STATIC = web.STATIC
NAMES = ("ask", "tabs", "models", "saved", "research", "correct")


def text(name):
    return (STATIC / name).read_text(encoding="utf-8")


def body(source):
    """The text of ask.js between `export function create(` and its module-level tail."""
    start = source.index("export function create(")
    return source[start:source.index("\ninit();\nconst instance =")]


def test_ask_is_a_factory_and_names_no_fixed_element():
    ask = text("ask.js")
    inner = body(ask)
    assert "export function create(app, host) {" in ask
    assert 'getElementById("v-ask")' not in inner and "root = host;" in inner
    assert ask.count('getElementById("v-ask")') == 1  # only the module-level init, for the one view of the page
    assert 'id: "question"' not in ask and 'id: made.length === 0 ? "question" : `question-${made.length + 1}`' in ask
    assert '"suggest-repo-label"' not in ask and "suggest-repo-label-${++serial}" in ask
    assert not re.search(r"(?m)^export (?:async )?function (?!create\b|init\b)", inner)  # `export` is a syntax error inside


def test_ask_shares_only_what_is_shared_on_purpose():
    ask = text("ask.js")
    before = ask[:ask.index("export function create(")]
    assert re.findall(r"(?m)^let (\w+)", before) == ["serial"]
    assert re.findall(r"(?m)^const (\w+) = new (?:Set|Map|WeakMap|WeakSet|ResizeObserver|MutationObserver)\(", before) == ["working", "estimates"]
    inner = body(ask)
    for name in ("working", "estimates", "serial", "made"):
        assert not re.search(rf"(?m)^(?:let|const) {name}\b", inner), name
    assert "++keys" not in ask and "keys = 0" not in ask
    assert "export const APP_DATA_WARN" in before and "export const REDRAW" in before


def test_every_document_listener_of_ask_is_audited():
    ask = text("ask.js")
    found = re.findall(r'document\.addEventListener\("(\w+)", (\w+)', ask)
    assert found == [("paste", "paste"), ("visibilitychange", "seen"), ("keydown", "escape"), ("keydown", "onKey")], found
    for name in ("paste", "escape"):  # only the group in front answers a key or a paste
        start = ask.index(f"function {name}(e) {{")
        assert "app.front?.() === false" in ask[start:start + 700], name
    assert 'document.addEventListener("keydown", onKey)' in ask and "removeEventListener(\"keydown\", onKey)" in ask


def test_ask_module_exports_go_to_the_view_in_front():
    ask = text("ask.js")
    tail = ask[ask.index("\ninit();\nconst instance ="):]
    assert "front: () => app.front?.() !== false" in tail
    assert "made.find((view) => view.front()) || made[0]" in tail
    for name in ("paint", "enter", "reset", "advanced", "renameDialog", "runFrame", "webProgress", "aiFix", "stopChat", "stopAll"):
        assert f"export function {name}(" in tail, name
    assert "export function init(given) { wikisend.init(given); return create(given, document.getElementById(\"v-ask\")); }" in tail


def test_the_tab_strip_is_a_factory_with_group_ids():
    tabs = text("tabs.js")
    assert "export function create(app, { root, group = \"g1\", body = null } = {}) {" in tabs
    assert "id: `tab-${group}-${cid}`" in tabs and "id: `tab-${cid}`" not in tabs
    assert re.findall(r'document\.addEventListener\("(\w+)"', tabs) == ["keydown"]  # Esc while a tab is dragged: per strip
    assert tabs.count('getElementById("tabstrip")') == 1 and tabs.index('getElementById("tabstrip")') > tabs.index("export function init(")
    tail = tabs[tabs.index("const any = "):]
    for name in ("init", "paint", "reset", "appButton"):
        assert f"export function {name}(" in tail, name


def test_the_helpers_are_factories():
    for name in ("models", "saved", "research"):
        assert "export function create(app, " in text(f"{name}.js"), name
    models = text("models.js")
    for shared in ("stale", "isOpen", "hasLevels", "effortLabel", "savedToast"):
        assert re.search(rf"export (?:function|const) {shared}\b", models), shared
    assert not re.search(r"export (?:let|const|function) (?:bar|row)\b", models)
    assert "const redraws = new Set();" in text("correct.js") and "redraws.add(changed);" in text("correct.js")


def test_every_import_of_a_made_module_still_finds_its_name():
    exports = {}
    for name in NAMES:
        source = text(f"{name}.js")
        exports[name] = set(re.findall(r"(?m)^export (?:async )?(?:function|const|let|class) (\w+)", source))
    for path in sorted(STATIC.glob("*.js")):
        source = path.read_text(encoding="utf-8")
        for names, module in re.findall(r'import \{([^}]*)\} from "\./(\w+)\.js"', source):
            if module in exports:
                for found in (n.strip().split(" as ")[0] for n in names.split(",") if n.strip()):
                    assert found in exports[module], (path.name, module, found)
        for namespace, module in re.findall(r'import \* as (\w+) from "\./(\w+)\.js"', source):
            if module in exports:
                for used in set(re.findall(rf"(?<![\w.]){namespace}\.(?!js\b)(\w+)", source)):
                    assert used in exports[module], (path.name, module, used)


def test_app_js_holds_one_slot_per_shown_conversation():
    app = text("app.js")
    assert "const newSlot = () => ({ cid: null, chat: null, deleted: false, scrollTo: null, newParent: null, asked: 0, loading: 0 });" in app
    assert 'for (const key of ["cid", "chat", "deleted", "scrollTo", "newParent"])' in app
    for signature in ("async function syncChat(slot = frontSlot)", "async function loadChat(slot = frontSlot, skip = 0)",
                      "function lostChat(slot = frontSlot, strip = readTabs())", "function chatCreated(cid, slot = frontSlot)",
                      "function selectChat(cid, slot = frontSlot)"):
        assert signature in app, signature
    assert "slots: () => dock.slots().map((item) => item.slot)" in app and "app.slots()" in app
    assert "loadChat, syncChat, selectChat, newSlot" in app and "chatAsked" not in app and "chatLoading" not in app
