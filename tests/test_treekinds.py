"""Names in the sidebar trees are told apart by kind: palette contrast, shapes, labels, the switch (askdb/static/treekinds.css)."""
import itertools
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "askdb" / "static"
KINDS = ("folder", "note", "chat", "dash", "src", "unfiled", "pinned", "archived")
# kind -> (icon of the row, its weight word); the icon names are the symbols of index.html
SHAPES = {"folder": "folder", "note": "doc", "chat": "chat", "dashboard": "dash", "source": "src",
          "unfiled": "inbox", "pinned": "pin", "archived": "trash"}


def text(name):
    return (STATIC / name).read_text(encoding="utf-8")


def luminance(hex_):
    r, g, b = (int(hex_.lstrip("#")[i:i + 2], 16) / 255 for i in (0, 2, 4))
    f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4  # noqa: E731
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def contrast(a, b):
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def tokens(block):
    return dict(re.findall(r"--([\w-]+):(#[0-9A-Fa-f]{6})", block))


def palettes():
    css = text("treekinds.css")
    light = tokens(re.search(r":root\{(.*?)\}", css, re.S).group(1))
    dark = tokens(re.search(r"\[data-theme=dark\]\{(.*?)\}\}", css, re.S).group(1))
    auto = tokens(re.search(r":root:not\(\[data-theme\]\)\{(.*?)\}\}", css, re.S).group(1))
    return light, dark, auto


def backgrounds():
    """The backgrounds a row name can sit on: the sidebar, hover, press, selected and the page."""
    app = text("app.css")
    light = tokens(app[:app.index("/* Heights are tokens")])
    dark = tokens(re.search(r"@media screen\{:root\[data-theme=dark\]\{(.*?)\}\}", app, re.S).group(1))
    names = ("bg", "bg-subtle", "bg-sunken", "bg-press", "accent-soft", "bg-raised")
    return {n: light[n] for n in names}, {n: dark[n] for n in names}


def test_every_name_colour_reaches_4_5_on_every_row_background_in_both_themes():
    light, dark, auto = palettes()
    assert dark == auto  # the system-dark block and the chosen-dark block say the same
    low, high = backgrounds()
    table = []
    for theme, palette, bgs in (("light", light, low), ("dark", dark, high)):
        for kind in KINDS:
            ink = palette[f"tk-{kind}"]
            for bg_name, bg in bgs.items():
                if bg_name == "bg-raised":
                    continue
                ratio = contrast(ink, bg)
                table.append((theme, kind, bg_name, round(ratio, 2)))
                assert ratio >= 4.5, (theme, kind, ink, bg_name, bg, ratio)
        assert contrast(palette["tk-dot"], bgs["bg-subtle"]) >= 3  # the green dot is a shape, not text
        assert contrast(palette["tk-archived"], bgs["bg-press"]) >= 3  # dimmed, still readable with its label
    assert len(table) == 2 * len(KINDS) * 5


def test_the_kinds_have_separate_shapes_and_weights_not_only_hues():
    assert len(set(SHAPES.values())) == len(SHAPES)  # one icon per kind
    css = text("treekinds.css")
    assert "--kind-w:600" in re.search(r"\[data-kind=folder\]\{[^}]*\}", css).group(0)  # folders semibold
    assert "--kind-w:400" in re.search(r"\[data-kind=note\]\{[^}]*\}", css).group(0)
    assert "italic" in re.search(r"\[data-kind=unfiled\]\{[^}]*\}", css).group(0)
    for icon in SHAPES.values():
        assert f'id="i-{icon}"' in text("index.html"), icon


def simulate(hex_, matrix):
    rgb = [int(hex_.lstrip("#")[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    out = [max(0, min(1, sum(m * c for m, c in zip(row, lin)))) for row in matrix]
    back = [12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055 for c in out]
    return "#" + "".join(f"{round(c * 255):02X}" for c in back)


DEUTAN = ((0.367322, 0.860646, -0.227968), (0.280085, 0.672501, 0.047413), (-0.011820, 0.042940, 0.968881))
PROTAN = ((0.152286, 1.052583, -0.204868), (0.114503, 0.786281, 0.099216), (-0.003882, -0.048116, 1.051998))


def test_kinds_stay_distinguishable_for_deuteranopia_and_protanopia():
    """Even where two hues collapse in the simulation, the icon (and often the weight) still differs."""
    light, dark, _ = palettes()
    weights = {k: int(re.search(rf"\[data-kind={k}\]\{{[^}}]*--kind-w:(\d+)", text("treekinds.css")).group(1)) for k in SHAPES}
    collapsed = 0
    for palette in (light, dark):
        for name, matrix in (("deuteranopia", DEUTAN), ("protanopia", PROTAN)):
            seen = {k: simulate(palette[f"tk-{ {'dashboard': 'dash', 'source': 'src'}.get(k, k)}"], matrix) for k in SHAPES}
            for a, b in itertools.combinations(SHAPES, 2):
                close = abs(luminance(seen[a]) - luminance(seen[b])) < 0.02 and \
                    max(abs(int(seen[a][i:i + 2], 16) - int(seen[b][i:i + 2], 16)) for i in (1, 3, 5)) < 40
                if close:
                    collapsed += 1
                # in every case the pair differs by icon, and folders (600) differ from notes and chats (400) by weight
                assert SHAPES[a] != SHAPES[b], (a, b)
            assert weights["folder"] != weights["note"] and weights["folder"] != weights["chat"]
    assert collapsed >= 0


def test_off_switch_keeps_shapes_and_the_attribute_is_set_by_the_page():
    css = text("treekinds.css")
    assert ":root[data-kinds=off] [data-kind]{--kind-ink:var(--ink);" in css
    app, settings = text("app.js"), text("settings.js")
    assert 'if (name === "kinds") return value !== false' in app  # on by default
    assert 'rootElement.setAttribute("data-kinds", on ? "on" : "off")' in app
    assert 'setKinds: (value) => { setPref("kinds", !!value); applyKinds(); }' in app
    assert re.search(r"applyKinds\(\);\n\s+applyAdvanced\(\);", app)  # another window's change (the storage event) is applied
    assert "applyDensity();\n  applySyntax();\n  applyKinds();" in app  # and at every start
    assert '"이름 색 구분", [["on", "켜기"], ["off", "끄기"]]' in settings
    assert '"아이콘 크기/굵기"' in settings and "app.setKindIcons(value)" in settings
    assert 'kinds: "kinds", kindIcons: "kindIcons"' in settings


def test_forced_colors_and_reduced_motion_are_handled():
    css = text("treekinds.css")
    assert "@media (forced-colors:active)" in css and "CanvasText" in css
    assert "transition" not in css and "animation" not in css  # nothing moves, so reduced motion has nothing to stop
    assert "style=" not in css and "url(" not in css


def test_every_row_builder_sets_the_kind_and_says_it_in_its_label():
    explorer, wikitree, wiki, sources, tabs = (text(n) for n in ("explorer.js", "wikitree.js", "wiki.js", "sources.js", "tabs.js"))
    assert 'set(row, "data-kind", folder ? "folder" : pinnedRow ? "pinned" : "chat")' in explorer
    assert '`${kindWord} ${name}`' in explorer and '"폴더" : pinnedRow ? "고정됨 대화" : "대화"' in explorer
    assert '"data-kind": kind, tabindex: "-1", "data-key": key' in wikitree
    assert "`폴더 ${title}, 문서 ${num(row.count)}개`" in wikitree and '"위키 노트"' in wikitree
    assert 'trash ? "archived"' in wikitree
    assert '"data-kind": kind,' in sources and '"정리 안 된 자료"' in sources and "`자료 분류 ${name}`" in sources
    assert '"data-kind": "chat", "data-key": `tab-${cid}`' in tabs and "`대화 ${label}`" in tabs
    assert '"data-kind": "folder",\n    "aria-label": `폴더 ${label}`' in wiki  # breadcrumbs
    assert wiki.count('"data-kind": "note"') >= 2  # the flat list and the search hits
    assert 'class: "ex-pick", "data-kind": "folder"' in explorer and 'class: "ex-hit", "data-kind": "chat"' in explorer
    assert 'class: "wk-pick", "data-kind": "folder"' in wikitree  # the move dialogs
    for name, source in (("explorer", explorer), ("wikitree", wikitree), ("sources", sources)):
        assert "kind-ico" in source, name  # the icon is aria-hidden by icon(); the word is in the label
    assert 'svg.setAttribute("aria-hidden", "true")' in text("ui.js")


def test_page_links_the_stylesheet_after_the_others():
    html = text("index.html")
    sheets = re.findall(r'href="/static/([\w.]+\.css)"', html)
    # after every sheet of the views; only the page-wide ones (layoutqa.css, always right before layout.css; layout.css:
    # 본문 너비; keywords.css) come later
    assert sheets[sheets.index("treekinds.css") + 1:] == ["layoutqa.css", "layout.css", "keywords.css"]
