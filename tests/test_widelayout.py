"""본문 너비 (wide layout): four presets in 설정 › 화면, the 너비 head button and Ctrl+Shift+., applied through
:root[data-width] in layout.css, set before the first paint by layout.js. The browser check (7 widths x 3 presets,
screenshots and measured widths) is run by hand; these are the static and logic checks."""
import json
import re
import subprocess
from pathlib import Path

import pytest

from askdb import web, wiki_share

JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")
PRESETS = {  # preset -> the custom properties layout.css gives it
    "fit": {"--read": "9999px", "--measure": "none", "--column-max": "none", "--wl-page": "100cqw"},
    "wide": {"--read": "1500px", "--measure": "none", "--column-max": "1500px", "--wl-page": "1500px"},
    "normal": {"--read": "1100px", "--measure": "56em", "--column-max": "1200px", "--wl-page": "1100px"},
    "narrow": {"--read": "680px", "--measure": "42em", "--column-max": "960px", "--wl-page": "720px"},
}


def read(name: str) -> str:
    return (web.STATIC / name).read_text(encoding="utf-8")


def declarations(css: str, selector: str) -> dict[str, str]:
    """The custom properties of the rule whose selector list contains `selector`."""
    for found in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
        if selector in [part.strip() for part in found.group(1).split(",")]:
            return dict(re.findall(r"(--[\w-]+):([^;]+)", found.group(2)))
    raise AssertionError(selector)


def test_each_preset_sets_the_variables_the_existing_rules_read():
    css = read("layout.css")
    for preset, wanted in PRESETS.items():
        got = declarations(css, f":root[data-width={preset}]")
        assert {name: got.get(name) for name in wanted} == wanted, preset
    assert declarations(css, ":root")["--read"] == "9999px"  # no attribute yet: fit, the default
    assert ":root[data-measure=on]:is([data-width=fit],[data-width=wide]){--measure:100ch}" in css
    assert "--wl-gut:clamp(12px,2vw,40px)" in css
    # the rules that read them are the old ones, not copies
    assert "min(var(--read),100% - 2 * var(--gutter))" in read("chat.css")
    assert read("wiki.css").count("max-width:var(--measure)") == 1 and read("chat.css").count("max-width:var(--measure)") == 1
    assert "--wk-pad:max(var(--wk-gut),calc((100cqw - var(--wl-page)) / 2))" in css


def test_the_layout_rules_are_screen_only_and_animate_nothing():
    css = read("layout.css")
    assert css.split("*/", 1)[1].lstrip().startswith("@media screen{") and css.rstrip().endswith("}")
    assert "transition" not in css and "animation" not in css
    assert "style=" not in css and "url(" not in css


def test_no_fixed_reading_column_is_left_unoverridden():
    """Every 960 / 720 px (and the wiki's 720 px centring) rule of the chat, wiki and page columns is either pointed at a
    preset variable in layout.css or kept on purpose (설정 and its forms keep their own width)."""
    layout = read("layout.css")
    overridden = {".column": ".column{max-width:var(--column-max)}", "#banner>*": "#banner>*{max-width:var(--column-max)}",
                  ".src-page": ".column.src-page{max-width:var(--column-max)}", ".dv-scroll>*": ".dv-scroll>*{max-width:var(--column-max)}",
                  ".trust-main": ".trust-main{max-width:var(--column-max)}",
                  ".wk-page": ":root[data-width] .wk-page{--wk-gut:var(--wl-gut);--wk-pad:"}
    kept = {".column.narrow", ":root[data-view=settings] #banner>*", ".set-layout", ".welcome:has(.dl-first)", ".dl-setup"}
    found = set()
    for name in ("shell.css", "chat.css", "wiki.css", "wikiedit.css", "sources.css", "diff.css", "spectrust.css", "views.css", "data.css"):
        for rule in re.finditer(r"([^{}]+)\{([^{}]*(?:max-width:(?:960|720)px|- 720px)[^{}]*)\}", re.sub(r"/\*.*?\*/", "", read(name), flags=re.S)):
            for selector in rule.group(1).split(","):
                selector = selector.strip()
                if selector.startswith("@"):
                    continue
                found.add(selector)
    assert found, "the scan found nothing: the pattern is out of date"
    for selector in found:
        assert selector in kept or (selector in overridden and overridden[selector] in layout), selector
    assert read("board.css").count("max-width:1280px") == 1 and ".board-column.column{max-width:var(--column-max)}" in layout


def test_layout_css_loads_last_and_layout_js_before_the_first_paint():
    page = read("index.html")
    head = page[:page.index("</head>")]
    sheets = re.findall(r'<link rel="stylesheet" href="/static/([\w.]+)">', head)
    assert sheets[-2:] == ["layout.css", "keywords.css"]  # only the keyword colours (they must win) come after it
    # a classic, blocking script: it runs before the body is parsed, so the first paint already has data-width
    assert '<script src="/static/layout.js"></script>' in head
    assert head.index("/static/layout.js") < head.index("/static/app.js")
    assert 'id="i-width"' in page


def test_layout_js_and_width_js_agree_on_the_presets_and_the_pref():
    boot, width = read("layout.js"), read("width.js")
    order = '["fit", "wide", "normal", "narrow"]'
    assert f"const WIDTHS = {order};" in boot and f"export const WIDTHS = {order};" in width
    assert 'root.setAttribute("data-width", WIDTHS.includes(prefs.width) ? prefs.width : "fit");' in boot
    assert 'prefs.measure === true ? "on" : "off"' in boot and 'prefs.wkInfo === false' in boot
    assert 'app.setPref("width", next)' in width and 'app.setPref("measure", !!next)' in width
    assert 'app?.pref("width")' in width and 'app?.pref("measure") === true' in width
    assert "localStorage" not in width  # only app.js writes the prefs (test_static)


def test_the_hooks_in_the_existing_files_are_one_line_each():
    app, ask, wiki, settings = read("app.js"), read("ask.js"), read("wiki.js"), read("settings.js")
    for text in (app, ask, wiki, settings):
        assert text.count('import * as width from "./width.js";') == 1
    assert "  width.init(app);  // 본문 너비 (layout.css)\n" in app
    assert "  actions.push(width.button());  // 본문 너비 (width.js)\n" in ask
    assert 'fill(head.querySelector(".actions"), button, width.infoButton(), width.button());' in wiki
    assert "...width.settingRows(segment, switchControl)," in settings and "...width.choices()," in settings


def test_the_words_are_korean_and_plain():
    width = read("width.js")
    for word in ('fit: "화면에 맞춤", wide: "넓게", normal: "보통", narrow: "좁게"', '"본문 너비"', '"글줄 길이 제한"',
                 '"개요 패널"', 'SHORTCUT = "Ctrl+Shift+."', "`본문 너비: ${WIDTH_WORDS[next]}`"):
        assert word in width, word
    for name in ("width.js", "layout.js", "layout.css"):
        assert "회사" not in read(name)


def test_share_pages_get_a_responsive_width_and_print_is_unchanged():
    assert "body{max-width:min(100%,1400px);margin:0 auto;padding:1.5rem clamp(12px,2vw,40px) 3rem;" in wiki_share.STYLE
    assert "@media print{body{max-width:none;padding:0}" in wiki_share.STYLE
    assert "46rem" not in wiki_share.STYLE


STUB = """
const prefs = {}, attrs = {}, said = [];
globalThis.document = { documentElement: { setAttribute: (k, v) => { attrs[k] = v; }, removeAttribute: (k) => { delete attrs[k]; },
  getAttribute: (k) => attrs[k] ?? null }, querySelectorAll: () => [], getElementById: (id) => (id === "dlg" ? { open: false } : null) };
globalThis.addEventListener = () => {};
"""


@pytest.mark.skipif(not JSC.exists(), reason="no JavaScriptCore on this system")
def test_the_presets_cycle_persist_and_answer_the_shortcut(tmp_path):
    script = tmp_path / "t.mjs"
    script.write_text(STUB + f"""
const w = await import({json.dumps(str(web.STATIC / "width.js"))});
document.addEventListener = () => {{}};
w.init({{ pref: (n) => prefs[n], setPref: (n, v) => {{ prefs[n] = v; }} }});
const out = {{ start: attrs["data-width"], measure: attrs["data-measure"] }};
out.walk = ["fit", "wide", "normal", "narrow", "x"].map((v) => w.nextWidth(v));
w.choose("normal");
out.chosen = [prefs.width, attrs["data-width"], w.choices().width];
const key = (code, mods) => {{ let stopped = false; const e = {{ code, ctrlKey: !!mods.ctrl, metaKey: !!mods.meta, shiftKey: !!mods.shift,
  altKey: false, isComposing: false, preventDefault: () => {{ stopped = true; }} }}; let r; try {{ r = w.onKey(e); }} catch {{ r = "toast"; }}
  return [r, stopped, prefs.width]; }};
out.plain = key("Period", {{ ctrl: true }});
out.shift = key("Period", {{ ctrl: true, shift: true }});
out.mac = key("Period", {{ meta: true, shift: true }});
out.other = key("KeyB", {{ ctrl: true, shift: true }});
prefs.measure = true; prefs.wkInfo = false; w.apply();
out.after = [attrs["data-measure"], attrs["data-wkinfo"]];
print(JSON.stringify(out));
""", encoding="utf-8")
    out = json.loads(subprocess.run([str(JSC), "-m", str(script)], capture_output=True, text=True, encoding="utf-8", check=True, timeout=30).stdout)
    assert out["start"] == "fit" and out["measure"] == "off"  # nothing stored: 화면에 맞춤, no line limit
    assert out["walk"] == ["wide", "normal", "narrow", "fit", "wide"]
    assert out["chosen"] == ["normal", "normal", "normal"]
    assert out["plain"] == [False, False, "normal"]  # Ctrl+. alone is not the shortcut
    assert out["shift"][1:] == [True, "narrow"] and out["mac"][1:] == [True, "fit"]  # it walks on, Cmd on a Mac too
    assert out["other"] == [False, False, "fit"]
    assert out["after"] == ["on", "off"]


@pytest.mark.skipif(not JSC.exists(), reason="no JavaScriptCore on this system")
def test_the_boot_script_reads_the_stored_choice(tmp_path):
    cases = {None: ["fit", "off", None], '{"width":"narrow","measure":true}': ["narrow", "on", None],
             '{"width":"huge","wkInfo":false}': ["fit", "off", "off"], "not json": ["fit", "off", None], "null": ["fit", "off", None]}
    lines = []
    for stored in cases:
        lines.append("(() => { const attrs = {}; globalThis.document = { documentElement: { setAttribute: (k, v) => { attrs[k] = v; } } };"
                     f" globalThis.localStorage = {{ getItem: (k) => (k === 'askdb.ui' ? {json.dumps(stored)} : null) }};"
                     f" load({json.dumps(str(web.STATIC / 'layout.js'))});"
                     " print(JSON.stringify([attrs['data-width'], attrs['data-measure'], attrs['data-wkinfo'] ?? null])); })();")
    script = tmp_path / "boot.js"
    script.write_text("\n".join(lines), encoding="utf-8")
    out = subprocess.run([str(JSC), str(script)], capture_output=True, text=True, encoding="utf-8", check=True, timeout=30).stdout.splitlines()
    assert [json.loads(line) for line in out] == list(cases.values())


@pytest.mark.skipif(not JSC.exists(), reason="no JavaScriptCore on this system")
def test_custom_width_is_validated_before_first_paint_and_on_pref_changes(tmp_path):
    values = [320, 687, 3840, 319, 3841, 655.5, "920", "600; width:20%", None]
    script = tmp_path / "custom.mjs"
    script.write_text(STUB + f"""
document.documentElement.style = {{ setProperty: (k, v) => {{ attrs[k] = v; }} }};
document.addEventListener = () => {{}};
const w = await import({json.dumps(str(web.STATIC / "width.js"))});
globalThis.localStorage = {{ getItem: () => JSON.stringify(prefs) }};
prefs.width = "custom";
w.init({{ pref: (n) => prefs[n] }});
for (const width of {json.dumps(values)}) {{
  prefs.widthPx = width;
  load({json.dumps(str(web.STATIC / "layout.js"))});
  const initial = attrs["--wl-custom"];
  delete attrs["--wl-custom"];
  w.apply();
  print(JSON.stringify([attrs["data-width"], initial, attrs["--wl-custom"], w.nextWidth(w.choices().width)]));
}}
""", encoding="utf-8")
    out = subprocess.run([str(JSC), "-m", str(script)], capture_output=True, text=True, encoding="utf-8", check=True, timeout=30)
    expected = [320, 687, 3840] + [1100] * 6
    assert [json.loads(line) for line in out.stdout.splitlines()] == [
        ["custom", f"{px}px", f"{px}px", "fit"] for px in expected]
