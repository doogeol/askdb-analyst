"""Fit (docs/design-responsive.md §7.2): string checks of the sources, no browser. The browser half is
tests/browser/test_fit_browser.py (pytest -m browser)."""
import re

from askdb import web

STATIC = web.STATIC


def read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def css_rules(css: str):
    """(selector, body) of every innermost rule, comments removed."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
        yield m.group(1).strip(), m.group(2)


# --- wired in -----------------------------------------------------------------------------------------------------

def test_the_sheet_is_linked_once_before_the_page_wide_sheets():
    sheets = re.findall(r'<link rel="stylesheet" href="/static/([\w.]+)">', read("index.html"))
    assert sheets.count("fit.css") == 1
    # after the view sheets whose rules it adjusts, before the ones that must stay last (test_treekinds)
    for earlier in ("chat.css", "models.css", "research.css", "views.css", "board.css", "wikiedit.css"):
        assert sheets.index(earlier) < sheets.index("fit.css"), earlier
    assert sheets.index("fit.css") < sheets.index("treekinds.css")


def test_the_composer_row_is_an_action_row():
    ask = read("ask.js")
    assert 'import * as fit from "./fit.js";' in ask
    call = ask[ask.index("fit.actionRow(models.row"):]
    call = call[:call.index(");") + 2]
    for primary in ("[data-key=attach]", "[data-key=photo]", "[data-key=send]"):
        assert primary in call  # attach and 보내기 never fold
    assert "closeOn: send" in call
    assert 'class: "mp-row"' in read("models.js")


def test_the_fit_module_draws_no_markup_and_sets_no_style():
    js = read("fit.js")
    assert not re.search(r"^\s*import\b", js, re.M)  # any module may import it without a cycle
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", 'setAttribute("style"', ".cssText", "eval("):
        assert banned not in js, banned


# --- the action row pattern ---------------------------------------------------------------------------------------

def fold_bodies(css: str) -> list[str]:
    """The bodies of the three FOLD blocks of fit.css, without the app-mode prefix."""
    out = []
    for head in ("@container (max-width:359px){", "@container (max-width:479px){",
                 "@media (max-height:480px){@container (max-width:719px){"):
        start = css.index(head) + len(head)
        body = css[start:css.index("\n}", start)]
        out.append(body.replace(":root[data-mode=app] ", "").strip())
    return out


def test_the_three_fold_blocks_are_the_same():
    a, b, c = fold_bodies(read("fit.css"))
    assert a == b == c
    assert "data-pri=\"3\"" in a and ".arow-more{display:inline-flex}" in a


def test_the_action_row_wraps_and_never_hides_a_changed_control():
    css = read("fit.css")
    base = dict(css_rules(css))
    assert "flex-wrap:wrap" in base[".arow"]
    for rule in re.findall(r"\.arow:not\(\[data-open\]\)>\[data-pri=\"[23]\"\]([^{]*)\{display:none\}", css):
        for state in (".narrowed", ".plain", ".gone", "[aria-pressed=true]", "[aria-expanded=true]"):
            assert state in rule, (rule, state)


def test_composer_density_is_decided_by_its_box_not_the_window():
    # A dock or a panel makes the composer narrower than the window: width rules of its controls are container queries.
    for path in STATIC.glob("*.css"):
        css = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)
        for m in re.finditer(r"@media[^{]*(max|min)-width[^{]*\{", css):
            depth, at = 1, m.end()
            while depth and at < len(css):
                depth += {"{": 1, "}": -1}.get(css[at], 0)
                at += 1
            block = css[m.end():at]
            for name in (".cbtn", ".arow", ".mp-row", ".mp-btn", ".rs-toggle"):
                assert name not in block, (path.name, name)


def test_short_windows_use_dvh_twins():
    css = re.sub(r"/\*.*?\*/", "", read("fit.css"), flags=re.S)
    for selector, body in css_rules(css):
        for decl in body.split(";"):
            if re.search(r"\d+vh\b", decl) and not decl.strip().startswith("--"):
                prop = decl.split(":")[0].strip()
                assert re.search(rf"{re.escape(prop)}:[^;]*dvh", body), (selector, decl)


# Rows of controls that do not wrap. A new row of buttons must wrap (flex-wrap), stack (column), scroll on purpose
# (overflow-x), or be made an action row (fit.js actionRow / the adoption list of fit.css). The rows below were there
# before the pattern and are one line by design; each was checked in the browser at 320-1600 px (docs/layout-audit.md).
ROW_END = re.compile(r"(row|bar|acts|actions|tools|foot|footer|buttons|btns)$")
ADOPTED = {".composer-bar>.mp-row"}  # made an .arow by ask.js (test_the_composer_row_is_an_action_row)
ALLOW = {
    # a line of a tree or a list: one row with an ellipsis title, the actions sit at its end
    ".q-row", ".saved-row", ".cite-pic-row", ".pin-row", ".dv-row", ".ex-row", ".fv-row", ".cat-row", ".kindrow",
    ".tb-row", ".tree .trow", ".wk-row", ".wt-trow", ".wk-cm-row", ".wk-trow", ".wk-trashrow", ".wk-prow", ".aj-row",
    ".wk-pick-row", ".ch-tip-row", ".sc-tl-row", ":root[data-mode=app] .cat-narrow", ".cat-narrow",
    # one or two icon buttons, or a bar whose box scrolls or is wide enough at the narrowest width
    ".q-acts", ".evidence-acts", ".slide>.slide-foot", ".dc-diagram-foot", ".dc-foot-bar", ".dc-foot-actions",
    ".dap-version-acts", ".pick-dlg-foot", ".ex-acts", ".rp-tablefoot", ".repo-foot", ".viewhead .actions",
    ".acts)", ".side>.acts", ".wk-fig-bar", ".wk-main[data-info=open]>.wk-info .wk-ihead-bar", ".wk-tblacts", ".wk-tools",
}


def unwrapped_rows() -> set[str]:
    found = set()
    for path in sorted(STATIC.glob("*.css")):
        for selector, body in css_rules(path.read_text(encoding="utf-8")):
            if not re.search(r"display:\s*(inline-)?flex", body):
                continue
            if re.search(r"flex-wrap:\s*wrap|flex-direction:\s*column|flex-flow:[^;]*(wrap|column)"
                         r"|overflow(-x)?:\s*(auto|scroll|hidden)", body):
                continue
            for one in selector.split(","):
                one = one.strip()
                classes = re.findall(r"\.([\w-]+)", re.split(r"[\s>+~]+", one)[-1])
                if classes and ROW_END.search(classes[-1]):
                    found.add(one)
    return found


def test_new_rows_of_controls_use_the_shared_pattern():
    new = unwrapped_rows() - ALLOW - ADOPTED
    assert not new, f"rows that neither wrap nor use .arow/.fit-row: {sorted(new)}"
    assert ".composer-bar>.mp-row" not in ALLOW


def test_the_allow_list_has_no_dead_entries():
    assert ALLOW <= unwrapped_rows() | ADOPTED, sorted(ALLOW - unwrapped_rows())


def test_the_audit_fixes_stay():
    css = read("fit.css")
    assert "#menu .menu-sub{white-space:normal" in css  # a menu's second line wraps instead of being cut silently
    assert ".tf-bar{min-height:min-content}" in css  # the fold bar never shrinks to nothing on a short window
    assert ":root[data-mode=desktop]:not([data-rail]) #tabs .label{position:absolute" in css
    # the names of the icon-only menu are in its tooltips
    assert 'if (rail || shortSide.matches) link.setAttribute("data-tip", name);' in read("app.js")
