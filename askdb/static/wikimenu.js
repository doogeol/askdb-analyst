// The comforts of the wiki editor: the menu of a right click (a long press on touch, Shift+F10 and the menu key) in
// the block view and in the text box. Everything it does is a command of the editor (wikiedit.js, `ed.cmd`) or of the
// block view (wikiblocks.js): one change each, through the editor's history.
import { h, btn, openMenu, openDialog, toast } from "./ui.js";
import * as tables from "./wikitable.js";

const HOLD_MS = 500;
const SLACK = 10;   // how far a finger may move and still be a long press
const PICK_ROWS = 8, PICK_COLS = 10;

// --- a table's size, chosen on a grid ------------------------------------------------------------------

let shutPicker = null;

function askSize(done) {
  const field = (label, value, max, key) => h("input", { class: "input", type: "number", min: "1", max: String(max),
    value: String(value), inputmode: "numeric", "aria-label": label, "data-key": key });
  const rows = field("행 수", 3, tables.MAX_ROWS, "wk-size-rows"), cols = field("열 수", 3, tables.MAX_COLS, "wk-size-cols");
  const clamp = (input, max) => Math.max(1, Math.min(Math.round(Number(input.value)) || 1, max));
  const dialog = openDialog({ title: "표 크기",
    body: [h("p", { class: "help" }, `머리글 줄까지 셉니다. ${tables.MAX_ROWS}행 ${tables.MAX_COLS}열까지.`),
      h("label", { class: "field" }, h("span", null, "행"), rows), h("label", { class: "field" }, h("span", null, "열"), cols)],
    footer: [btn("취소", () => dialog.close()), h("button", { type: "submit", class: "btn primary", "data-key": "wk-size-ok" }, "넣기")],
    onSubmit: () => { dialog.close(); done(clamp(rows, tables.MAX_ROWS), clamp(cols, tables.MAX_COLS)); } });
  rows.focus();
}

// Under `anchor` (a button) or at a point. `done(rows, cols)` once; Esc or a press outside gives it up.
export function openTablePicker(anchor, done, back) {
  shutPicker?.(false);
  let at = { r: 3, c: 3 };
  const said = h("div", { class: "wk-pick-said", role: "status", "aria-live": "polite" });
  const cells = [];
  const grid = h("div", { class: "wk-pick-grid", role: "grid", "aria-label": "표 크기" },
    Array.from({ length: PICK_ROWS }, (_, r) => h("div", { class: "wk-pick-row", role: "row" },
      Array.from({ length: PICK_COLS }, (_, c) => {
        const cell = h("button", { type: "button", class: "wk-pick-cell", role: "gridcell", tabindex: "-1",
          "aria-label": `${r + 1} × ${c + 1} 표`, "data-r": String(r + 1), "data-c": String(c + 1),
          onclick: () => pick(r + 1, c + 1) });
        cells.push(cell);
        return cell;
      }))));
  const own = btn("직접 입력…", () => { close(false); askSize(done); }, { kind: "quiet small", attrs: { "data-key": "wk-size-own" } });
  const box = h("div", { class: "wk-picker-pop", role: "dialog", "aria-label": "표 넣기" }, said, grid, own);
  const off = new AbortController();

  function set(r, c, focus) {
    at = { r: Math.max(1, Math.min(r, PICK_ROWS)), c: Math.max(1, Math.min(c, PICK_COLS)) };
    for (const cell of cells) {
      const inside = Number(cell.dataset.r) <= at.r && Number(cell.dataset.c) <= at.c;
      cell.classList.toggle("on", inside);
      const corner = Number(cell.dataset.r) === at.r && Number(cell.dataset.c) === at.c;
      cell.setAttribute("tabindex", corner ? "0" : "-1");
      if (corner && focus) cell.focus({ preventScroll: true });
    }
    said.textContent = `${at.r} × ${at.c} 표`;
  }
  function close(refocus = true) {
    if (shutPicker !== close) return;
    shutPicker = null;
    off.abort();
    box.remove();
    if (refocus) back?.();
  }
  function pick(r, c) { close(); done(r, c); }

  const cellAt = (e) => document.elementFromPoint(e.clientX, e.clientY)?.closest(".wk-pick-cell");
  const over = (cell) => { if (cell && grid.contains(cell)) set(Number(cell.dataset.r), Number(cell.dataset.c), false); };
  let pressed = null;
  grid.addEventListener("pointerdown", (e) => { pressed = cellAt(e); over(pressed); });
  grid.addEventListener("pointermove", (e) => over(cellAt(e)));
  // A drag that ends on another cell picks there (a plain tap or click is the cell's own).
  grid.addEventListener("pointerup", (e) => {
    const cell = cellAt(e);
    if (pressed && cell && cell !== pressed && grid.contains(cell)) pick(Number(cell.dataset.r), Number(cell.dataset.c));
    pressed = null;
  });
  box.addEventListener("keydown", (e) => {
    if (e.isComposing) return;
    const move = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] }[e.key];
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); }
    else if (move && e.target !== own) { e.preventDefault(); set(at.r + move[0], at.c + move[1], true); }
    else if (e.key === "Home") { e.preventDefault(); set(1, 1, true); }
  });
  document.addEventListener("pointerdown", (e) => { if (!box.contains(e.target)) close(false); }, { signal: off.signal, capture: true });
  addEventListener("resize", () => close(false), { signal: off.signal });

  document.body.append(box);
  shutPicker = close;
  set(at.r, at.c, false);   // its words are there before it is measured
  const rect = anchor?.getBoundingClientRect?.();
  const x = rect ? rect.left : anchor?.x ?? innerWidth / 2, y = rect ? rect.bottom + 4 : anchor?.y ?? innerHeight / 3;
  box.style.setProperty("left", `${Math.max(8, Math.min(x, innerWidth - box.offsetWidth - 8))}px`);
  box.style.setProperty("top", `${Math.max(8, Math.min(y, innerHeight - box.offsetHeight - 8))}px`);
  set(at.r, at.c, true);
}

export function createComfort({ ed, blocks }) {
  const box = ed.box, cmd = ed.cmd, stage = blocks.el;
  const inCell = () => ed.scope() === "cell";
  const selected = () => box.selectionStart !== box.selectionEnd;
  const later = (work) => () => ed.core.later(work);
  const then = (work) => () => ed.core.later(() => { work(); ed.focus(); });

  // Where the menu that offered the table stood; else under the caret.
  let lastAt = null;
  ed.onPick = (anchor, insert) => openTablePicker(anchor || lastAt || keyboardPoint(box), insert,
    () => ed.focus());

  // --- the menus ------------------------------------------------------------------------------------

  function show(items, at, anchor = box) {
    const list = items.filter(Boolean);
    lastAt = at;
    openMenu(anchor, list, { at });
  }

  // A second menu at the same place: ui.js menus have one level.
  const more = (label, icon, items, at) => ({ label: `${label} ›`, icon, key: `wk-ctx-${icon}`,
    onSelect: () => show(items(), at) });

  // `place`: puts the thing where it goes (on the empty page a new block is made first).
  const inserts = (place) => [
    { label: "표", icon: "table", key: "wk-ins-table", onSelect: place(cmd.table) },
    { label: "그림", icon: "image", key: "wk-ins-image", onSelect: place(cmd.image) },
    { label: "링크", icon: "link", key: "wk-ins-weblink", onSelect: place(cmd.weblink) },
    { label: "위키 링크", icon: "doc", key: "wk-ins-link", onSelect: place(cmd.link) },
    { label: "구분선", icon: "rule", key: "wk-ins-rule", onSelect: place(cmd.rule) },
    { label: "코드 블록", icon: "codeblock", key: "wk-ins-code", onSelect: place(cmd.codeblock) },
    { label: "콜아웃", icon: "help", key: "wk-ins-callout", onSelect: place(cmd.callout) },
    { label: "순서도", icon: "diagram", key: "wk-ins-flow", onSelect: place(() => cmd.diagram("flow")) },
    { label: "순서 다이어그램", icon: "diagram", key: "wk-ins-seq", onSelect: place(() => cmd.diagram("sequence")) },
    { label: "구조도", icon: "diagram", key: "wk-ins-boxes", onSelect: place(() => cmd.diagram("boxes")) },
    { label: "날짜", icon: "plus", key: "wk-ins-date", onSelect: place(cmd.date) },
  ];

  const shapes = () => [
    ...[1, 2, 3].map((n) => ({ label: `제목 ${n}`, icon: "heading", key: `wk-ctx-h${n}`, onSelect: then(() => cmd.heading(n)) })),
    { label: "본문", icon: "doc", key: "wk-ctx-h0", onSelect: then(() => cmd.heading(0)) },
    { label: "글머리 목록", icon: "list", key: "wk-ctx-ul", onSelect: then(() => cmd.list("ul")) },
    { label: "번호 목록", icon: "list-ol", key: "wk-ctx-ol", onSelect: then(() => cmd.list("ol")) },
    { label: "체크 목록", icon: "list-check", key: "wk-ctx-task", onSelect: then(() => cmd.list("task")) },
    { label: "인용", icon: "quote", key: "wk-ctx-quote", onSelect: then(cmd.quote) },
  ];

  const marks = () => [["bold", "**", "굵게"], ["italic", "*", "기울임"], ["strike", "~~", "취소선"], ["mark", "==", "형광펜"], ["code", "`", "코드"]]
    .map(([name, mark, label]) => ({ label, icon: name === "mark" ? "edit" : name, key: `wk-ctx-${name}`,
      check: true, checked: cmd.marked(mark), onSelect: then(cmd[name]) }));

  const rowsAndColumns = () => {
    const item = (label, kind, icon) => ({ label, icon, key: `wk-ctx-${kind}`, onSelect: later(() => ed.tableChange(kind)) });
    return [item("위에 행 넣기", "rowAbove", "plus"), item("아래에 행 넣기", "rowBelow", "plus"),
      item("왼쪽에 열 넣기", "colLeft", "plus"), item("오른쪽에 열 넣기", "colRight", "plus"),
      item("행 지우기", "rowDelete", "trash"), item("열 지우기", "colDelete", "trash"),
      "sep",
      item("왼쪽 정렬", "left"), item("가운데 정렬", "center"), item("오른쪽 정렬", "right"),
      "sep",
      item("행을 위로", "rowUp"), item("행을 아래로", "rowDown"), item("열을 왼쪽으로", "colMoveLeft"), item("열을 오른쪽으로", "colMoveRight")];
  };

  const clipboard = () => [
    { label: "잘라내기", key: "wk-ctx-cut", disabled: !selected(), onSelect: () => cmd.cut() },
    { label: "복사", icon: "copy", key: "wk-ctx-copy", disabled: !selected(), onSelect: () => cmd.copy() },
    { label: "붙여넣기", icon: "doc", key: "wk-ctx-paste", onSelect: () => cmd.paste() },
  ];

  const dropTable = (line) => ({ label: "표 지우기", icon: "trash", danger: true, key: "wk-ctx-droptable",
    onSelect: later(() => {
      if (line !== undefined) { blocks.dropBlock(line); return; }
      const open = blocks.opened();
      if (open?.kind === "cell") { blocks.dropBlock(open.table); return; }
      const found = tables.find(box.value, box.selectionStart);
      if (!found) return;
      ed.core.apply({ at: found.from, del: box.value.slice(found.from, found.to), ins: "",
        before: [box.selectionStart, box.selectionEnd], after: [found.from, found.from] });
      toast("표를 지웠습니다", { action: { label: "되돌리기", onclick: () => ed.core.later(() => ed.core.undo()) } });
    }) });

  // What is done with a block as a whole (its handle; the menu of an open block).
  const blockItems = (line, at) => [
    more("다른 종류로", "heading", () => [["p", "본문"], ["h1", "제목 1"], ["h2", "제목 2"], ["h3", "제목 3"], ["ul", "글머리 목록"], ["ol", "번호 목록"],
      ["task", "체크 목록"], ["quote", "인용"], ["callout", "콜아웃"], ["code", "코드 블록"]]
      .map(([kind, label]) => ({ label, key: `wk-turn-${kind}`, onSelect: () => blocks.turn(line, kind) })), at),
    { label: "블록 복제", icon: "copy", key: "wk-blk-dup", onSelect: () => blocks.duplicate(line) },
    { label: "블록 위로", icon: "up", hint: "Alt+Shift+↑", key: "wk-blk-up", onSelect: () => blocks.moveBlock(line, (i) => i - 1) },
    { label: "블록 아래로", icon: "chev-down", hint: "Alt+Shift+↓", key: "wk-blk-down", onSelect: () => blocks.moveBlock(line, (i) => i + 1) },
    { label: "블록 지우기", icon: "trash", danger: true, key: "wk-blk-drop", onSelect: () => blocks.dropBlock(line) },
  ];
  blocks.onHandle = (line, at) => show(blockItems(line, at), at, stage);

  // The menu of the text box.
  function textMenu(at) {
    const cell = inCell(), table = cell || !!tables.find(box.value, box.selectionStart);
    const open = blocks.opened(), whole = ed.scope() === "block" && open?.kind === "block";
    const insert = () => (cell ? inserts(then).filter((item) => ["wk-ins-image", "wk-ins-link", "wk-ins-weblink", "wk-ins-date"].includes(item.key))
      : inserts(then));
    show([
      ...clipboard(),
      "sep",
      ...(selected() ? [...marks(),
        { label: "링크", icon: "link", key: "wk-ctx-weblink", onSelect: then(cmd.weblink) },
        { label: "위키 링크", icon: "doc", key: "wk-ctx-link", onSelect: then(cmd.link) }] : []),
      !cell && more("문단 모양", "heading", shapes, at),
      !cell && { label: "들여쓰기", icon: "indent", hint: "Tab", key: "wk-ctx-indent", onSelect: then(cmd.indent) },
      !cell && { label: "내어쓰기", icon: "outdent", hint: "Shift+Tab", key: "wk-ctx-outdent", onSelect: then(cmd.outdent) },
      more("넣기", "plus", insert, at),
      whole && more("블록", "move", () => blockItems(open.line, at), at),
      table && "sep",
      ...(table ? [...rowsAndColumns(), "sep", { label: "칸으로 고치기…", icon: "edit", key: "wk-ctx-grid",
        onSelect: later(() => {
          const open = blocks.opened();
          if (open?.kind === "cell") blocks.editTable(open.table, { row: open.row, col: open.col });
          else ed.tableAt(box.selectionStart);
        }) }, dropTable()] : []),
    ], at);
  }

  // The menu of the empty page: what is chosen goes into a new block at the end.
  function pageMenu(at) {
    const place = (work) => () => blocks.withWindow(() => { work(); ed.focus(); });
    show([
      { label: "붙여넣기", icon: "doc", key: "wk-ctx-paste", onSelect: place(cmd.paste) },
      "sep", ...inserts(place),
    ], at, stage);
  }

  // What was asked for at `target` (a press at `at`): true when a menu of ours came up.
  function ask(target, at) {
    if (ed.core.composing()) return false;
    if (target === box) { textMenu(at); return true; }
    if (!stage.contains(target) || target.closest("button, input, select, img, iframe, .wk-html-bar")) return false;
    const picked = getSelection(), words = picked && !picked.isCollapsed && stage.contains(picked.anchorNode) ? String(picked) : "";
    const found = blocks.openFor(target, { clientX: at.x, clientY: at.y }, words);
    if (!found) return false;
    if (found.kind === "page") pageMenu(at);
    else if (found.kind === "table") show([{ label: "칸으로 고치기…", icon: "edit", key: "wk-ctx-grid", onSelect: () => blocks.editTable(found.line) },
      dropTable(found.line)], at, stage);
    else {
      // words that could not be found in the source (marks stand between them) can still be copied as drawn
      if (found.missed) {
        show([{ label: "고른 글 복사", icon: "copy", key: "wk-ctx-copy",
          onSelect: () => navigator.clipboard?.writeText(words).then(() => toast("복사했습니다"), () => toast("복사하지 못했습니다. 키로 복사하세요.")) }], at);
      } else textMenu(at);
    }
    return true;
  }

  // Where a menu asked for by the keyboard stands.
  function keyboardPoint(target) {
    if (target === box) {
      const p = ed.pointOf(box.selectionEnd);
      return { x: Math.round(p.x), y: Math.round(p.y + p.height + 4) };
    }
    const rect = target.getBoundingClientRect();
    return { x: Math.round(rect.left + 8), y: Math.round(rect.top + 8) };
  }

  let touched = false;   // the last press was a finger's
  function onContext(e) {
    const held = !!start;
    cancel();   // a phone that asks for the menu itself: the long press is answered once
    if (e.shiftKey && !touched) return;   // Shift + right click: the browser's own menu (spelling)
    // A finger held on words is the phone's own (picking, magnifying): ours only on an empty line.
    if (touched && (e.target === box || e.target.isContentEditable) && !emptyLine()) return;
    const at = e.clientX || e.clientY ? { x: e.clientX, y: e.clientY } : keyboardPoint(e.target);
    if (ask(e.target, at)) {
      e.preventDefault();
      if (held) swallowClick();
    }
  }

  const emptyLine = () => {
    const v = box.value, s = box.selectionStart;
    if (s !== box.selectionEnd) return false;
    const from = v.lastIndexOf("\n", s - 1) + 1, to = v.indexOf("\n", s);
    return !v.slice(s ? from : 0, to < 0 ? v.length : to).trim();
  };

  function onMenuKey(e) {
    if (e.isComposing || e.keyCode === 229) return;
    if (!(e.key === "ContextMenu" || (e.key === "F10" && e.shiftKey))) return;
    if (ask(e.target, keyboardPoint(e.target))) { e.preventDefault(); e.stopPropagation(); }
  }

  // --- a long press (iOS fires no contextmenu) ----------------------------------------------------------

  let timer = 0, start = null;
  const cancel = () => { clearTimeout(timer); start = null; };
  function onDown(e) {
    touched = e.pointerType === "touch";
    cancel();
    if (!touched || !e.isPrimary) return;
    const target = e.target;
    start = { x: e.clientX, y: e.clientY };
    timer = setTimeout(() => {
      const at = start;
      start = null;
      if (!at || ((target === box || target.isContentEditable) && !emptyLine()) || !target.isConnected) return;
      if (ask(target, at)) swallowClick();
    }, HOLD_MS);
  }
  const onMove = (e) => { if (start && Math.hypot(e.clientX - start.x, e.clientY - start.y) > SLACK) cancel(); };

  // The finger coming up after a long press is not a tap: not on the page, and not on a row of the menu that has
  // just come up under it.
  function swallowClick() {
    const swallow = (click) => { click.preventDefault(); click.stopPropagation(); };
    document.addEventListener("click", swallow, { capture: true, once: true });
    addEventListener("pointerup", () => setTimeout(() => document.removeEventListener("click", swallow, { capture: true }), 100), { once: true });
  }

  for (const node of [stage, ed.el]) {
    node.addEventListener("contextmenu", (e) => { if (node === stage || !stage.contains(e.target)) onContext(e); });
    node.addEventListener("keydown", (e) => { if (node === stage || !stage.contains(e.target)) onMenuKey(e); });
    node.addEventListener("pointerdown", (e) => { if (node === stage || !stage.contains(e.target)) onDown(e); });
    node.addEventListener("pointermove", onMove);
    for (const name of ["pointerup", "pointercancel"]) node.addEventListener(name, cancel);
    node.addEventListener("scroll", cancel, true);
  }

  // --- a small bar over words that are picked --------------------------------------------------------------

  const tool = (label, glyph, key, run, text = null) => btn(text, () => ed.core.later(run), { kind: "quiet small", glyph,
    attrs: { "aria-label": label, "data-tip": label, "data-key": key, tabindex: "-1" } });
  const mini = h("div", { class: "wk-mini", role: "toolbar", "aria-label": "고른 글 서식", hidden: true },
    tool("굵게", "bold", "wk-mini-bold", cmd.bold), tool("기울임", "italic", "wk-mini-italic", cmd.italic),
    tool("취소선", "strike", "wk-mini-strike", cmd.strike), tool("형광펜", null, "wk-mini-mark", cmd.mark, "형광"),
    tool("코드", "code", "wk-mini-code", cmd.code), tool("링크", "link", "wk-mini-link", cmd.weblink),
    tool("더 보기", "more", "wk-mini-more", () => { hideMini(); textMenu(keyboardPoint(box)); }));
  mini.addEventListener("pointerdown", (e) => e.preventDefault());   // the words stay picked
  const hideMini = () => { mini.hidden = true; };
  let frame = 0;
  function placeMini() {
    frame = 0;
    if (!box.isConnected || (document.activeElement !== box && document.activeElement !== ed.visual()) || !selected() || ed.core.composing()
      || !document.getElementById("menu").hidden) { hideMini(); return; }
    if (!mini.isConnected) ed.el.append(mini);
    mini.hidden = false;
    for (const [i, mark] of ["**", "*", "~~", "==", "`"].entries()) {
      mini.children[i].setAttribute("aria-pressed", String(cmd.marked(mark)));
    }
    const finger = matchMedia("(pointer:coarse)").matches;
    const start = ed.pointOf(box.selectionStart), end = ed.pointOf(box.selectionEnd);
    const above = start.y - mini.offsetHeight - 6, below = end.y + end.height + 6;
    // Leave both the selection and the preceding heading legible. Prefer the lower
    // edge on touch screens, reserving the upper edge for the native selection menu.
    const visual = ed.visual(), previous = visual?.parentElement?.previousElementSibling;
    const heading = previous?.matches("h1,h2,h3,h4,h5,h6") && previous.getBoundingClientRect().bottom > above;
    const under = above < 8 || ((finger || heading) && below + mini.offsetHeight + 8 <= innerHeight);
    let y = under ? below : above;
    let x = (under && finger ? end.x : start.x) - 16;
    if (under && visual) {
      // A short paragraph can wrap onto a second line on a phone. Clear that
      // line too, but keep the menu near the selection in a long paragraph.
      const bottom = visual.getBoundingClientRect().bottom + 3;
      if (bottom - below < 48 && bottom + mini.offsetHeight + 8 <= innerHeight) y = Math.max(y, bottom);
      const next = visual.parentElement.nextElementSibling;
      if (next?.matches("h1,h2,h3,h4,h5,h6") && next.getBoundingClientRect().top < y + mini.offsetHeight + 6) {
        const range = document.createRange();
        range.selectNodeContents(next);
        x = Math.max(x, range.getBoundingClientRect().right + 12);
      }
    }
    mini.style.setProperty("left", `${Math.max(8, Math.min(x, innerWidth - mini.offsetWidth - 8))}px`);
    mini.style.setProperty("top", `${Math.max(8, Math.min(y, innerHeight - mini.offsetHeight - 8))}px`);
  }
  const soon = () => { frame ||= requestAnimationFrame(placeMini); };
  mini.addEventListener("click", soon);
  for (const name of ["select", "keyup", "pointerup", "input"]) box.addEventListener(name, soon);
  box.addEventListener("blur", hideMini);
  stage.addEventListener("focusout", hideMini);
  for (const name of ["pointerup", "keyup", "input"]) stage.addEventListener(name, soon);
  box.addEventListener("keydown", (e) => { if (e.key === "Escape") hideMini(); });
  for (const node of [stage, box]) node.addEventListener("scroll", hideMini, { passive: true });

  return { ask };
}
