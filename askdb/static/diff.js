// Comparing two texts or revisions (design §5): the 비교 view, and the same drawing of a unified
// diff inside answers. Diff text is data from outside: it reaches the page as text nodes only.
import { h, icon, fill, btn, busy, callout, copyText, emptyState, errorCallout, num, openDialog, skeleton, tokenLines } from "./ui.js";
import { langOf } from "./code.js";
import { segHead } from "./sources.js";

import * as gitview from "./gitview.js";
const CHUNK = 5000;  // rows drawn at a time
const WORD_LIMIT = 500;  // longer lines are not compared word by word
const HUNK = /^@@(?: -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@)?/;
const QUESTION = "이 변경이 무엇을 바꾸는지, 위험한 점이 있는지 설명해 줘.";
const KINDS = [["file", "파일"], ["text", "붙여넣기"], ["git", "Git"]];
const CONTEXTS = [["3", "3줄"], ["10", "10줄"], ["all", "전체"]];
const STATUS = { A: "추가", D: "삭제", M: "수정" };
const SIDE_NAMES = ["왼쪽", "오른쪽"];

// Side by side needs 900 px of the main area itself (a docked panel or a wide sidebar takes room): it is measured there.
const ROOM = 900;
let roomy = innerWidth >= ROOM;
const canSplit = () => roomy && document.documentElement.getAttribute("data-mode") !== "app";
// The big window has the whole screen, whatever the main area measures.
const canSplitBig = () => innerWidth >= ROOM && document.documentElement.getAttribute("data-mode") !== "app";
const NARROW = "좁은 화면에서는 한 줄로 보여 줍니다. 나란히 보기는 넓은 화면에서 고를 수 있습니다.";
const narrowNote = () => h("span", { class: "help dv-narrow", title: NARROW }, "한 줄로만 표시 · 좁은 화면");

// How a diff is drawn is remembered by the person (the app keeps it with its other preferences):
// side by side unless they chose one line.
const preferred = () => (app?.pref?.("diffMode") === "unified" ? "unified" : "split");
const prefer = (value) => app?.setPref?.("diffMode", value === "unified" ? "unified" : "split");

// --- what was already fetched or drawn ----------------------------------------------------------
// A file of a comparison is asked for once per page: switching files, closing and reopening the big
// window and coming back all find it here. Keyed by the two sides, the context and the path.
const KEEP_FETCHED = 300, KEEP_VIEWS = 40;
const fetched = new Map();  // key -> {data, promise}
const views = new Map();  // key + mode -> drawing
const patchKey = (sides, context, path) => JSON.stringify([sides, context, path]);

function lastly(map, key, limit) {
  const found = map.get(key);
  if (found !== undefined) {
    map.delete(key);
    map.set(key, found);
  }
  while (map.size > limit) map.delete(map.keys().next().value);
  return found;
}

// The answer of POST …/diff for one file: from here when it was asked for before.
export function patchOf(api, base, sides, context, path) {
  const key = patchKey(sides, context, path);
  let entry = lastly(fetched, key, KEEP_FETCHED);
  if (!entry) {
    entry = {};
    entry.promise = api(`${base}/diff`, "POST", { ...sides, context, path }).then((data) => {
      entry.data = data;
      return data;
    }, (error) => {
      fetched.delete(key);
      throw error;
    });
    fetched.set(key, entry);
    lastly(fetched, key, KEEP_FETCHED);
  }
  return entry;
}
const peekPatch = (sides, context, path) => fetched.get(patchKey(sides, context, path))?.data?.patch;

function drawing(id, mode, patch, options) {
  const key = `${id}\n${mode}`;
  let node = lastly(views, key, KEEP_VIEWS);
  if (!node) {
    node = view(patch, { ...options, mode });
    views.set(key, node);
    lastly(views, key, KEEP_VIEWS);
  }
  return node;
}

const later = (work) => (typeof requestIdleCallback === "function" ? requestIdleCallback(work, { timeout: 2000 })
  : setTimeout(work, 200));

// --- parsing -----------------------------------------------------------------------------------

const fileName = (line) => line.slice(4).split("\t")[0].trim();

// One pass over the lines. Inside a hunk the first character decides; while the counts of the
// header are not used up, a line such as "--- x" is a removed line, not the next file.
export function parse(unified) {
  const lines = String(unified ?? "").split("\n");
  if (lines[lines.length - 1] === "") lines.pop();
  const files = [];
  let file = null, hunk = null, oldLeft = 0, newLeft = 0, oldNo = null, newNo = null;
  const open = (oldName = "", newName = "") => {
    file = { oldName, newName, hunks: [] };
    files.push(file);
    hunk = null;
  };
  const add = (type, text) => {
    const line = { type, text, old: null, new: null };
    if (type === " " || type === "-") {
      if (oldNo !== null) line.old = oldNo++;
      oldLeft--;
    }
    if (type === " " || type === "+") {
      if (newNo !== null) line.new = newNo++;
      newLeft--;
    }
    hunk.lines.push(line);
  };
  const isHeader = (at) => lines[at].startsWith("--- ") && !!lines[at + 1]?.startsWith("+++ ");

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i], first = line.charAt(0);
    const counting = !!hunk && (oldLeft > 0 || newLeft > 0);
    if (line.startsWith("@@")) {
      if (!file) open();
      const found = HUNK.exec(line);
      const numbered = found[1] !== undefined;
      oldNo = numbered ? Number(found[1]) : null;
      newNo = numbered ? Number(found[3]) : null;
      oldLeft = numbered ? Number(found[2] ?? 1) : 0;
      newLeft = numbered ? Number(found[4] ?? 1) : 0;
      hunk = { header: line, lines: [] };
      file.hunks.push(hunk);
    } else if (isHeader(i) && (!counting || (/^--- (a\/|\/dev\/null)/.test(line)
        && /^\+\+\+ (b\/|\/dev\/null)/.test(lines[i + 1]) && lines[i + 2]?.startsWith("@@")))) {
      open(fileName(line), fileName(lines[++i]));
    } else if (line.startsWith("diff --git ")) {
      file = hunk = null;
    } else if (hunk && (first === " " || first === "+" || first === "-" || first === "\\")) {
      add(first, line.slice(1));
    } else if (hunk && line === "" && counting) {
      add(" ", "");  // a blank context line that lost its space
    } else {
      hunk = null;
    }
  }
  return files;
}

// A file that exists on one side only: git writes /dev/null there and a hunk of "-0,0" or "+0,0".
function wholly(files) {
  const one = files.length === 1 ? files[0] : null;
  if (!one || !one.hunks.length) return "";
  const first = one.hunks[0].header, only = one.hunks.length === 1;
  if (one.oldName === "/dev/null" || (only && /^@@ -0,0 /.test(first))) return "A";
  if (one.newName === "/dev/null" || (only && / \+0,0 @@/.test(first))) return "D";
  return "";
}

// A fence in an answer may hold only "-" and "+" lines, with no hunk header at all.
function loose(text) {
  const lines = text.replace(/\n$/, "").split("\n")
    .filter((line) => !/^(--- |\+\+\+ |diff --git |index )/.test(line))
    .map((line) => (/^[ +\-\\]/.test(line) ? { type: line[0], text: line.slice(1), old: null, new: null }
      : { type: " ", text: line, old: null, new: null }));
  return [{ oldName: "", newName: "", hunks: [{ header: "", lines }] }];
}

function read(text) {
  const files = parse(text);
  return files.some((file) => file.hunks.length) || !text.trim() ? files : loose(text);
}

const named = (file) => (file.newName && file.newName !== "/dev/null" ? file.newName : file.oldName);

// --- changed words -----------------------------------------------------------------------------

function middles(a, b) {
  if (a.length > WORD_LIMIT || b.length > WORD_LIMIT) return null;
  const most = Math.min(a.length, b.length);
  let head = 0, tail = 0;
  while (head < most && a[head] === b[head]) head++;
  if (head && /[\ud800-\udbff]/.test(a[head - 1])) head--;  // never half a character
  while (tail < most - head && a[a.length - 1 - tail] === b[b.length - 1 - tail]) tail++;
  if (tail && /[\udc00-\udfff]/.test(a[a.length - tail])) tail--;
  return [[head, a.length - tail], [head, b.length - tail]];
}

// Wraps characters `from`…`to` of a highlighted line, keeping the colour of each piece.
function marked(parts, [from, to]) {
  if (to <= from) return parts;
  const out = [];
  let at = 0;
  for (const part of parts) {
    const plain = typeof part === "string";
    const text = plain ? part : part.textContent;
    const start = Math.max(from - at, 0), end = Math.min(to - at, text.length);
    at += text.length;
    if (end <= start) {
      out.push(part);
      continue;
    }
    const cls = plain ? "" : part.className;
    const piece = (value) => value && (cls ? h("span", { class: cls }, value) : value);
    out.push(piece(text.slice(0, start)), h("span", { class: `${cls} diff-word`.trim() }, text.slice(start, end)),
      piece(text.slice(end)));
  }
  return out.filter(Boolean);
}

// --- rows --------------------------------------------------------------------------------------

// A flat list of what will be drawn; nothing here touches the page.
function rowsOf(files, split) {
  const rows = [];
  for (const file of files) {
    if (files.length > 1) rows.push({ file: named(file) });
    for (const hunk of file.hunks) {
      rows.push({ header: hunk.header, hunk });
      const lines = hunk.lines;
      for (let i = 0; i < lines.length;) {
        if (lines[i].type !== "-" && lines[i].type !== "+") {
          const line = lines[i++];
          // "\ No newline at end of file" after a removed or added line belongs to that side
          const before = line.type === "\\" ? lines[i - 2]?.type : null;
          if (!split) rows.push({ of: file, hunk, line });
          else rows.push({ of: file, hunk, left: before === "+" ? null : line, right: before === "-" ? null : line });
          continue;
        }
        const dels = [], adds = [], run = [];
        for (; i < lines.length && lines[i].type !== " "; i++) {
          const line = lines[i];
          run.push(line);
          if (line.type === "-") dels.push(line);
          else if (line.type === "+") adds.push(line);
          else (lines[i - 1]?.type === "+" ? adds : dels).push(line);
        }
        const removed = dels.filter((l) => l.type === "-"), added = adds.filter((l) => l.type === "+");
        for (let at = 0; at < Math.min(removed.length, added.length); at++) {
          const found = middles(removed[at].text, added[at].text);
          if (found) [removed[at].mark, added[at].mark] = found;
        }
        if (!split) {
          for (const line of run) rows.push({ of: file, hunk, line });
        } else {
          for (let at = 0; at < Math.max(dels.length, adds.length); at++) {
            rows.push({ of: file, hunk, left: dels[at] || null, right: adds[at] || null });
          }
        }
      }
    }
  }
  return rows;
}

// Syntax colour per hunk and side, worked out when the first row of the hunk is drawn.
function colour(hunk, lang) {
  if (hunk.coloured) return;
  hunk.coloured = true;
  for (const [side, key] of [["-", "oldParts"], ["+", "newParts"]]) {
    const lines = hunk.lines.filter((l) => l.type === " " || l.type === side);
    const parts = tokenLines(lang, lines.map((l) => l.text));
    lines.forEach((line, i) => { line[key] = parts[i]; });
  }
}

const CLASS = { "+": "dv-line add", "-": "dv-line del", " ": "dv-line", "\\": "dv-line note" };
const SIGN = { "+": "+", "-": "−", " ": " " };

const number = (value) => h("span", { class: "dv-no" }, value === null ? "" : String(value));

function code(line, parts) {
  return h("span", { class: "dv-code" }, line.mark ? marked(parts, line.mark) : parts);
}

function lineRow(line, numbers, parts) {
  if (!line) return h("div", { class: "dv-line none", "aria-hidden": "true" });
  if (line.type === "\\") {
    return h("div", { class: CLASS["\\"] }, numbers.map(() => number(null)), h("span", { class: "dv-sign" }),
      h("span", { class: "dv-code" }, "\\" + line.text));
  }
  return h("div", { class: CLASS[line.type] }, numbers.map(number),
    h("span", { class: "dv-sign" }, SIGN[line.type]), code(line, parts));
}

// --- the drawing -------------------------------------------------------------------------------

const shownRows = new Map();  // key of an answer's block -> rows the reader has asked for

// `patch`: unified text, or {text, path}. Returns a node with `jump(±1)` between hunks.
export function view(patch, { mode = "unified", lang = "", key = "", chunk = CHUNK, state = "" } = {}) {
  const text = typeof patch === "string" ? patch : patch?.text || "";
  const files = read(text);
  const split = mode === "split";
  const rows = rowsOf(files, split);
  const languages = new Map(files.map((file) => [file, lang || langOf(named(file))]));
  const last = Math.max(0, ...files.flatMap((f) => f.hunks.map((x) => x.lines.reduce(
    (most, l) => Math.max(most, l.old || 0, l.new || 0), 0))));
  const whole = state === "A" || state === "D" ? state : wholly(files);  // a file that is new or gone
  const wide = !last ? " nonum" : last > 99999 ? " w7" : last > 9999 ? " w5" : "";

  const labels = split ? ["왼쪽 (이전)", "오른쪽 (이후)"] : ["비교 결과"];
  const lists = labels.map((_, i) => h("div", { class: "dv-rows" },
    split && whole && (whole === "A" ? i === 0 : i === 1)
      ? h("div", { class: "dv-emptynote" }, whole === "A" ? "없음 · 새 파일" : "없음 · 삭제된 파일") : null));
  const panes = labels.map((label, i) => h("div", { class: "dv-pane", tabindex: "0", role: "region",
    "aria-label": label, lang: "en", translate: "no", "data-scroll": key ? `${key}-${mode}-${i}` : null }, lists[i]));
  const anchors = [];  // [index in rows, element once drawn]
  rows.forEach((row, i) => { if (row.header !== undefined) anchors.push({ at: i, node: null }); });

  let drawn = 0, anchor = 0;
  const more = btn("더 보기", () => draw(drawn + chunk), { kind: "quiet small dv-more",
    attrs: { "data-key": key ? `${key}-more` : "dv-more" } });

  function draw(until) {
    const end = Math.min(rows.length, until);
    const parts = lists.map(() => document.createDocumentFragment());
    for (; drawn < end; drawn++) {
      const row = rows[drawn];
      if (row.header !== undefined) {
        const nodes = parts.map((_, i) => h("div", { class: "dv-hunk", "aria-hidden": i ? "true" : null },
          row.header || "@@"));
        anchors[anchor++].node = nodes[0];
        nodes.forEach((node, i) => parts[i].append(node));
      } else if (row.file !== undefined) {
        parts.forEach((part, i) => part.append(h("div", { class: "dv-file", "aria-hidden": i ? "true" : null },
          row.file)));
      } else {
        colour(row.hunk, languages.get(row.of));
        if (split) {
          parts[0].append(lineRow(row.left, [row.left?.old ?? null], row.left?.oldParts));
          parts[1].append(lineRow(row.right, [row.right?.new ?? null], row.right?.newParts));
        } else {
          const line = row.line;
          parts[0].append(lineRow(line, [line.old, line.new], line.type === "-" ? line.oldParts : line.newParts));
        }
      }
    }
    lists.forEach((list, i) => list.append(parts[i]));
    more.hidden = drawn >= rows.length;
    if (!more.hidden) more.textContent = `더 보기 (${num(rows.length - drawn)}줄 남음)`;
    if (key && drawn > chunk) shownRows.set(key, drawn);
  }
  draw(Math.max(chunk, shownRows.get(key) || 0));

  const banner = whole && h("div", { class: `dv-banner ${whole === "A" ? "add" : "del"}`, role: "note" },
    whole === "A" ? "+ 새 파일 · 모든 줄이 추가되었습니다 (이전 내용 없음)" : "− 삭제된 파일 · 모든 줄이 삭제되었습니다 (이후 내용 없음)");
  const node = h("div", { class: `dv${split ? " dv-split" : ""}${wide}${whole ? ` dv-${whole === "A" ? "new" : "gone"}` : ""}` },
    banner, h("div", { class: "dv-panes" }, panes), more);

  // Side by side: one vertical position for both, each its own horizontal one.
  if (split) {
    panes.forEach((pane, i) => pane.addEventListener("scroll", () => {
      const other = panes[1 - i];
      if (Math.abs(other.scrollTop - pane.scrollTop) >= 1) other.scrollTop = pane.scrollTop;
    }, { passive: true }));
  }

  let current = -1, left = null;  // the hunk jumped to, and where that left the pane
  node.jump = (step) => {
    if (!anchors.length) return;
    const pane = panes[0];
    let next = current + step;
    if (left === null || Math.abs(pane.scrollTop - left) > 1) {  // the reader has scrolled since
      const top = pane.scrollTop;
      const reached = anchors.filter((a) => a.node && a.node.offsetTop < top + (step > 0 ? 2 : -1)).length;
      if (top > 0) next = step > 0 ? reached : reached - 1;
    }
    next = Math.max(0, Math.min(anchors.length - 1, next));
    while (!anchors[next].node) draw(drawn + chunk);
    anchors[current]?.node?.classList.remove("cur");
    current = next;
    anchors[current].node.classList.add("cur");
    for (const each of panes) each.scrollTop = anchors[current].node.offsetTop;
    left = pane.scrollTop;
  };
  node.addEventListener("keydown", (e) => {
    const step = hunkKey(e);
    if (!step) return;
    e.preventDefault();
    e.stopPropagation();
    node.jump(step);
  });
  return node;
}

// `code`, not `key`: also while a Korean keyboard is on.
function hunkKey(e) {
  if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey || e.isComposing) return 0;
  return e.code === "KeyN" ? 1 : e.code === "KeyP" ? -1 : 0;
}

// 나란히 | 한 줄로
let groups = 0;

function modeSeg(mode, key, choose) {
  const name = `dv-mode-${++groups}`;
  return h("div", { class: "seg dv-mode", role: "radiogroup", "aria-label": "보기" },
    [["split", "나란히"], ["unified", "한 줄로"]].map(([value, label]) => h("label", null,
      h("input", { type: "radio", name, value, checked: value === mode, "data-key": `${key}-${value}`,
        onchange: () => choose(value) }),
      h("span", null, label))));
}

// --- diffs inside answers ------------------------------------------------------------------------

function hash(text) {
  let value = 5381;
  for (let i = 0; i < text.length; i++) value = (value * 33 + text.charCodeAt(i)) | 0;
  return `diff-${(value >>> 0).toString(36)}-${text.length}`;
}

export const CHIP_MODEL = "모델이 적은 diff · 원본과 다를 수 있습니다";
export const CHIP_RESOLVED = "askdb가 계산한 diff";

// Where the text came from: what askdb calculated is a plain line; what a model typed is a warning.
const provenance = (text) => (text === CHIP_RESOLVED ? h("p", { class: "dv-prov" }, text)
  : callout("warn", h("p", null, text), { head: "추정한 비교입니다" }));

// The compact drawing for ```diff and ```patch fences and for a diff attached to a question.
// `chip`: where the text came from; a fence the model typed says so (design 0.7b §1.5).
export function block(text, { chip = CHIP_MODEL } = {}) {
  const source = String(text ?? "");
  const key = hash(source);
  const box = h("div", { class: "diffblock" });
  const names = [...new Set(parse(source).map((file) => named(file).replace(/^[ab]\//, "")).filter(Boolean))];
  box.repaint = () => {
    const mode = canSplit() && preferred() === "split" ? "split" : "unified";
    const body = view(source, { mode, key });
    fill(box,
      chip && provenance(chip),
      h("div", { class: "codehead" },
        h("span", { class: "codelang" }, "diff"),
        h("span", { class: "dv-names mono", title: names.join("\n") }, names.join(", ")),
        canSplit() ? modeSeg(mode, key, (value) => { prefer(value); box.repaint(); }) : narrowNote(),
        btn("큰 창", () => openBig({ title: names.join(", ") || "diff", id: key,
          files: [{ path: names.join(", ") || "diff", status: "M", added: null, deleted: null }],
          peek: () => ({ text: source, path: names[0] || "" }), load: async () => ({ text: source, path: names[0] || "" }) }),
        { kind: "quiet small", glyph: "diff", attrs: { "data-key": `${key}-big`, "aria-label": "큰 창으로 보기" } }),
        btn("복사", () => copyText(source, body), { kind: "quiet small", glyph: "copy",
          attrs: { "data-key": `${key}-copy` } })),
      body);
  };
  box.repaint();
  return box;
}

// A diff askdb calculated for an answer (a `show` item, design 0.7b §1.3/§1.5): the file list when
// there are several, one patch at a time, "나머지 n개" and a way into the 비교 view.
export function answer(item, key) {
  const files = item.files || [];
  const patches = new Map((item.patches || []).map((p) => [p.path, p]));
  const box = h("div", { class: "diffblock dv-answer" });
  const sidesId = JSON.stringify(item.sides);
  let selected = (files.find((f) => !f.hidden && patches.has(f.path)) || files[0])?.path ?? null;
  let problem = null;
  const failed = new Map(), asking = new Set();
  const peek = (path) => patches.get(path) || (item.by === "git" ? peekPatch(item.sides, 3, path) : null);
  // A file the answer did not carry is asked for when it is chosen, so that every change can be read.
  const fetchPatch = async (path) => {
    if (asking.has(path)) return;
    asking.add(path);
    try {
      const data = await patchOf(app.api, app.base(), item.sides, 3, path).promise;
      patches.set(path, data.patch);
    } catch (error) {
      failed.set(path, error);
    }
    asking.delete(path);
    box.repaint();
  };

  const body = (file, patch, mode) => {
    if (!file) return callout("info", h("p", null, "바뀐 파일이 없습니다."));
    if (file.hidden) {
      return callout("info", h("p", null, `${typeof file.hidden === "string" ? file.hidden : "비밀값 파일"}: 내용을 보여 주지 않습니다.`));
    }
    if (!patch) {
      if (item.by !== "git") return callout("info", h("p", null, "이 파일의 변경은 여기에 싣지 않았습니다. 비교 화면에서 열어 보세요."));
      if (failed.has(file.path)) return errorCallout(failed.get(file.path));
      fetchPatch(file.path);
      return skeleton();
    }
    const notes = [patch.note, patch.truncated && "너무 길어 앞부분만 표시합니다."].filter(Boolean)
      .map((note) => callout("info", h("p", null, note)));
    if (!patch.text) {
      return [notes, !patch.note && callout("info", h("p", null, "두 내용이 같습니다."))];
    }
    return [notes, drawing(`${sidesId}\n${patch.path}`, mode, patch,
      { lang: langOf(patch.path) || patch.lang, key: `${key}-${files.indexOf(file)}-${mode}`, state: file.status })];
  };

  const explain = async (button) => {
    const file = files.find((f) => f.path === selected);
    problem = null;
    try {
      await busy(button, async () => {
        const data = await app.api(`${app.base()}/diff`, "POST",
          { ...item.sides, context: 3, ...(item.by === "git" && file ? { path: file.path } : {}) });
        if (!data.id) throw new Error("이 파일은 설명을 요청할 수 있는 내용이 없습니다.");
        app.askNew(QUESTION, { diff: { id: data.id, title: data.title } });
      });
    } catch (error) {
      problem = error;
      box.repaint();
    }
  };

  const big = () => openBig({
    title: item.title, id: sidesId, files, start: selected,
    peek, onClose: () => box.isConnected && box.repaint(),
    load: async (path) => {
      if (peek(path)) return peek(path);
      if (item.by !== "git") throw new Error("이 파일의 변경은 여기에 싣지 않았습니다. 비교 화면에서 열어 보세요.");
      const data = await patchOf(app.api, app.base(), item.sides, 3, path).promise;
      patches.set(path, data.patch);
      return data.patch;
    },
  });

  box.repaint = () => {
    const file = files.find((f) => f.path === selected);
    const patch = file && !file.hidden ? peek(file.path) : null;
    const mode = canSplit() && preferred() === "split" ? "split" : "unified";
    const list = files.length > 1 && h("ul", { class: "dv-files dv-afiles", "aria-label": "바뀐 파일",
      "data-scroll": `${key}-files`,
      onkeydown: (e) => {
        const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
        if (!step) return;
        e.preventDefault();
        const buttons = [...e.currentTarget.querySelectorAll("button")];
        buttons[buttons.indexOf(e.target.closest("button")) + step]?.focus();
      } },
    files.map((f, i) => h("li", null, h("button", { type: "button", "data-key": `${key}-file-${i}`,
      "aria-current": f.path === selected ? "true" : null,
      onclick: () => { selected = f.path; box.repaint(); } },
    h("span", { class: `dv-status ${f.status}`, title: STATUS[f.status] || f.status }, f.status),
    h("span", { class: "dv-path mono" }, f.path),
    h("span", { class: "dv-counts num" }, h("span", { class: "plus" }, `+${f.added ?? 0}`), " ",
      h("span", { class: "minus" }, `−${f.deleted ?? 0}`)),
    h("span", { class: `dv-state ${STATES[fileState(f, null)][1]} small` }, STATES[fileState(f, null)][0]),
    f.hidden && h("span", { class: "dv-reason" }, typeof f.hidden === "string" ? f.hidden : "비밀값 파일")))));
    const rest = [item.left > 0 && `나머지 ${item.left}개 파일은 고르면 가져옵니다`,
      item.more > 0 && `목록에 없는 파일 ${item.more}개`].filter(Boolean);
    fill(box,
      provenance(CHIP_RESOLVED),
      h("div", { class: "codehead dv-ahead" },
        h("span", { class: "dv-names mono", title: item.title }, item.title),
        legend(),
        canSplit() ? modeSeg(mode, `${key}-mode`, (value) => { prefer(value); box.repaint(); }) : narrowNote(),
        btn("큰 창", () => big(), { kind: "quiet small", glyph: "diff",
          attrs: { "data-key": `${key}-big`, "aria-label": "큰 창으로 보기", disabled: !files.length } }),
        btn("복사", () => copyText(patch?.text || ""), { kind: "quiet small", glyph: "copy",
          attrs: { "data-key": `${key}-copy`, disabled: !patch?.text } })),
      item.note && callout("info", h("p", null, item.note)),
      list,
      h("div", { class: "dv-abody" }, body(file, patch, mode)),
      problem && errorCallout(problem),
      h("div", { class: "row dv-foot" },
        rest.length > 0 && h("span", { class: "help dv-rest" }, rest.join(" · ")),
        btn("비교 화면에서 열기", () => open(item.sides), { kind: "small", glyph: "diff",
          attrs: { "data-key": `${key}-open` } }),
        btn("이 diff 설명 요청", (e) => explain(e.currentTarget), { kind: "small", glyph: "chat",
          attrs: { "data-key": `${key}-explain`, disabled: !file || !!file.hidden } })));
  };
  // The next and the previous file are fetched while the page is idle, so that choosing one is instant.
  const warm = () => {
    if (item.by !== "git") return;
    const at = files.findIndex((f) => f.path === selected);
    for (const near of [files[at + 1], files[at - 1]]) {
      if (near && !near.hidden && !peek(near.path)) later(() => box.isConnected && patchOf(app.api, app.base(), item.sides, 3, near.path).promise.catch(() => {}));
    }
  };
  const paint = box.repaint;
  box.repaint = () => { paint(); warm(); };
  box.repaint();
  return box;
}

// --- the big window ----------------------------------------------------------------------------
// One file or a list of files in nearly the whole screen (a full screen sheet on a phone). `peek(path)`
// gives a patch already known, `load(path)` fetches one. j/k and the arrows move between files.
const BIG_CHUNK = 1500;

export function openBig({ title, id, files, peek, load, start = null, onClose = null }) {
  const usable = (f) => !f.hidden;
  let selected = (files.find((f) => f.path === start && usable(f)) || files.find(usable) || files[0])?.path ?? null;
  let turn = 0;
  const main = h("section", { class: "dvb-main", "aria-label": "비교 결과", "aria-live": "polite" });
  const many = files.length > 1;
  const sum = (key) => files.reduce((n, f) => n + (f[key] || 0), 0);
  const buttons = new Map();
  const list = many && h("ul", { class: "dv-files dvb-files", "aria-label": "바뀐 파일", "data-scroll": "dvb-files" },
    files.map((f) => h("li", null, (() => {
      const b = fileButton(f, f.path === selected, () => show(f.path));
      buttons.set(f.path, b);
      return b;
    })())));

  const paint = (file, patch) => {
    const mode = canSplitBig() && preferred() === "split" ? "split" : "unified";
    const notes = patch && [patch.note, patch.truncated && "너무 길어 앞부분만 표시합니다."].filter(Boolean)
      .map((note) => callout("info", h("p", null, note)));
    const state = fileState(file, patch);
    const same = patch && !patch.text && !patch.note;
    fill(main,
      h("div", { class: "dv-head" },
        h("h2", { class: "mono", title: patch?.path || file?.path || title }, patch?.path || file?.path || title),
        stateBadge(state, file),
        legend(),
        file && file.added !== null && file.added !== undefined && counts(file),
        canSplitBig() ? modeSeg(mode, "dvb-mode", (value) => { prefer(value); paint(file, patch); }) : narrowNote(),
        btn("복사", () => copyText(patch?.text || ""), { kind: "quiet small", glyph: "copy",
          attrs: { "data-key": "dvb-copy", disabled: !patch?.text } })),
      notes,
      same && callout("info", h("p", null, "두 내용이 같습니다."), { head: "바뀐 것 없음" }),
      patch?.text && drawing(`${id}\nbig\n${patch.path}`, mode, patch,
        { lang: langOf(patch.path || file?.path || ""), key: `dvb-${patch.path}`, chunk: BIG_CHUNK, state }));
  };

  const show = async (path, focus = false) => {
    selected = path;
    const mine = ++turn;
    for (const [p, b] of buttons) b.setAttribute("aria-current", p === path ? "true" : "false");
    if (focus) buttons.get(path)?.focus({ preventScroll: true });
    buttons.get(path)?.scrollIntoView?.({ block: "nearest" });
    const file = files.find((f) => f.path === path);
    if (!file) return;
    if (file.hidden) {
      fill(main, h("div", { class: "dv-head" }, h("h2", { class: "mono" }, file.path)),
        callout("info", h("p", null, `${typeof file.hidden === "string" ? file.hidden : "비밀값 파일"}: 내용을 보여 주지 않습니다.`)));
      return;
    }
    const known = peek(path);
    if (known) paint(file, known);
    else {
      fill(main, h("div", { class: "dv-head" }, h("h2", { class: "mono" }, file.path)), skeleton());
      try {
        const patch = await load(path);
        if (mine === turn) paint(file, patch);
      } catch (problem) {
        if (mine === turn) fill(main, h("div", { class: "dv-head" }, h("h2", { class: "mono" }, file.path)), errorCallout(problem));
      }
    }
    const at = files.findIndex((f) => f.path === path);  // the next and the previous, while idle
    for (const near of [files[at + 1], files[at - 1]]) {
      if (near && usable(near) && !peek(near.path)) later(() => load(near.path).catch(() => {}));
    }
  };
  const step = (by) => {
    const order = files.filter(usable);
    const at = order.findIndex((f) => f.path === selected);
    const next = order[Math.max(0, Math.min(order.length - 1, at + by))];
    if (next && next.path !== selected) show(next.path, true);
  };
  const body = h("div", { class: `dvb${many ? " many" : ""}`, onkeydown: (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey || e.isComposing || !many) return;
    if (e.target.closest?.("input, textarea, select")) return;
    const by = e.code === "KeyJ" ? 1 : e.code === "KeyK" ? -1
      : e.target.closest?.(".dvb-files") ? { ArrowDown: 1, ArrowUp: -1 }[e.key] : 0;
    if (!by) return;
    e.preventDefault();
    step(by);
  } },
  many && h("div", { class: "dvb-side" },
    h("h3", { class: "dv-cap" }, `바뀐 파일 ${files.length}개`),
    h("p", { class: "dv-counts num dvb-total" }, h("span", { class: "plus" }, `+${sum("added")}`), " ",
      h("span", { class: "minus" }, `−${sum("deleted")}`)),
    list,
    h("p", { class: "help dvb-keys" }, "↑↓ 또는 j k: 파일 이동 · Esc: 닫기")),
  main);
  const dialog = openDialog({ title: title || "diff", body, cls: "dv-big", onClose });
  show(selected, many);
  return dialog;
}

// What happened to a file, in words: never by colour alone.
const STATES = { A: ["추가됨", "add"], D: ["삭제됨", "del"], M: ["수정됨", "mod"], R: ["이름 바뀜", "ren"], same: ["바뀐 것 없음", "same"] };

export function fileState(file, patch) {
  if (patch && !patch.text && !patch.note && !(file?.added || file?.deleted)) return "same";
  if (file?.oldPath && file.oldPath !== file.path) return "R";
  return STATES[file?.status] ? file.status : "M";
}

function stateBadge(state, file) {
  const [word, kind] = STATES[state] || STATES.M;
  return h("span", { class: `dv-state ${kind}`, title: word },
    word, state === "R" && file?.oldPath ? h("span", { class: "mono dv-was" }, ` ${file.oldPath} → ${file.path}`) : null);
}

const legend = () => h("span", { class: "dv-legend", "aria-label": "범례: 더하기는 추가, 빼기는 삭제" },
  h("span", { class: "plus" }, "+ 추가"), " ", h("span", { class: "minus" }, "− 삭제"));

const counts = (f) => h("span", { class: "dv-counts num" }, h("span", { class: "plus" }, `+${f.added ?? 0}`), " ",
  h("span", { class: "minus" }, `−${f.deleted ?? 0}`));

function fileButton(f, current, onclick) {
  const state = fileState(f, null);
  const [word, kind] = STATES[state];
  return h("button", { type: "button", "aria-current": current ? "true" : "false", onclick },
    h("span", { class: `dv-status ${f.status}`, title: STATUS[f.status] || f.status }, f.status),
    h("span", { class: "dv-path mono" }, f.path),
    h("span", { class: "dv-counts num" }, h("span", { class: "plus" }, `+${f.added ?? 0}`), " ",
      h("span", { class: "minus" }, `−${f.deleted ?? 0}`)),
    h("span", { class: `dv-state ${kind} small` }, word),
    f.hidden && h("span", { class: "dv-reason" }, typeof f.hidden === "string" ? f.hidden : "비밀값 파일"));
}

// --- the 비교 view -----------------------------------------------------------------------------

let repoBox = null;
let presets, presetHome;
let app, root, introBox, formBox, resultBox, headFor = "", asked = 0, turn = 0;
let sides, context, gitSource, taken, result, error, pending, shown;
const gitData = new Map();  // source -> {loading, error, refs, commits, remote, branches, stamp}

const blankSide = () => ({ kind: "file", file: null, name: "", text: "", rev: "", branch: "", fetching: false });

function clear() {
  turn += 1;
  asked += 1;
  headFor = "";
  sides = [blankSide(), blankSide()];
  context = "3";
  gitSource = "";
  taken = { a: null, b: null };
  result = error = shown = null;
  pending = false;
  gitData.clear();
}

export function init(given) {
  app = given;
  root = document.getElementById("v-diff");
  presets = h("div", { class: "dv-presets", role: "group", "aria-label": "비교 방식" });
  presetHome = h("div", { class: "dv-preset-home" }, presets);
  app.pane("sources", presets, presetHome, { view: "diff", rail: false });
  clear();
  const reshape = () => {
    for (const node of document.querySelectorAll(".diffblock")) node.repaint?.();
    if (app.state.view === "diff" && resultBox) drawResult();
  };
  const main = document.getElementById("main");
  if (typeof ResizeObserver === "function" && main) {
    new ResizeObserver(([entry]) => {
      const next = entry.contentRect.width >= ROOM;
      if (next === roomy || !entry.contentRect.width) return;
      roomy = next;
      reshape();
    }).observe(main, { box: "content-box" });
  }
  new MutationObserver(reshape).observe(document.documentElement, { attributeFilter: ["data-mode"] });
  document.addEventListener("keydown", (e) => {
    const step = hunkKey(e);
    if (!step || app.state.view !== "diff" || !shown?.node.isConnected || document.querySelector("dialog[open]")) return;
    if (e.target.closest?.("input, textarea, select, [contenteditable], #menu")) return;
    e.preventDefault();
    shown.node.jump(step);
    shown.node.scrollIntoView({ block: "nearest" });
  });
}

// 자료 › 비교 with both sides filled in (`{a, b}` as the body of POST …/diff). Nothing is compared yet.
export function open({ a, b }) {
  clear();
  [a, b].forEach((given, i) => {
    const side = sides[i], key = i ? "b" : "a";
    app.state.compare[key] = taken[key] = null;
    if (given?.kind === "git") {
      Object.assign(side, { kind: "git", rev: given.rev || "" });
      gitSource = given.source || gitSource;
    } else if (given?.kind === "text") {
      Object.assign(side, { kind: "text", text: given.text || "", name: given.name || "" });
    } else if (given?.kind === "file") {
      side.file = { source: given.source, path: given.path };
      app.state.compare[key] = taken[key] = { kind: "file", source: given.source, path: given.path };
    }
  });
  app.go("diff");
  if (formBox) { drawForm(); drawResult(); }
}

export function reset() {
  clear();
  introBox = formBox = resultBox = null;
  fill(root);
}

export function enter() {
  adopt();
  if (formBox) drawForm();
}

export function leave() {}

const sources = () => app.state.project?.sources || [];
const gitSources = () => sources().filter((s) => s.git).map((s) => s.name);
const stamp = () => app.state.project?.warehouse?.synced_at || "";

// The page's own block: the title, and one sentence that says what is on screen (design §6.3: summary first).
function intro() {
  let text = "자료의 파일, 붙여 넣은 글, Git 버전 가운데 두 쪽의 차이를 줄 단위로 보여 줍니다.";
  if (pending) text = "비교하는 중입니다.";
  else if (error) text = "비교하지 못했습니다.";
  else if (result && !result.files.length) text = "두 버전 사이에 바뀐 파일이 없습니다.";
  else if (result) {
    const sum = (key) => result.files.reduce((total, f) => total + (f[key] || 0), 0);
    text = `${result.range || result.title}: 파일 ${num(result.files.length)}개, 추가 ${num(sum("added"))}줄, 삭제 ${num(sum("deleted"))}줄.`;
  }
  return [h("h1", null, "비교"), h("p", { class: "help dv-sentence", role: "status" }, text)];
}

export function paint() {
  const wanted = JSON.stringify([app.state.mode, app.state.id, !!app.state.project, stamp(), sources().map((s) => [s.name, !!s.git])]);
  if (wanted === headFor) return;
  headFor = wanted;
  for (const [name, data] of gitData) if (data.stamp !== stamp()) gitData.delete(name);  // a sync brings commits
  introBox = h("div", { class: "dv-intro" });
  formBox = h("div", { class: "dv-formbox" });
  repoBox = gitSources().length ? gitview.browser(app, gitSources()) : null;
  resultBox = h("div", { class: "dv-resultbox" });
  fill(root,
    segHead(app, "diff", "dv-seg"),
    h("div", { class: "scroll dv-scroll", role: "region", "aria-label": "비교 내용", "data-scroll": "dv-view" }, app.state.project ? [introBox, formBox, repoBox, resultBox] : skeleton()));
  fill(introBox, intro());
  if (!app.state.project) return;
  drawForm();
  drawResult();
}

// 비교 A / 비교 B of the file viewer.
function adopt() {
  ["a", "b"].forEach((key, i) => {
    const wanted = app.state.compare[key];
    if (!wanted || wanted === taken[key]) return;
    taken[key] = wanted;
    Object.assign(sides[i], { kind: "file", file: { source: wanted.source, path: wanted.path } });
    if (sides[1 - i].kind === "git") sides[1 - i].kind = "file";
  });
}

function remember(i, file) {
  const key = i ? "b" : "a";
  const value = file && { kind: "file", source: file.source, path: file.path };
  app.state.compare[key] = taken[key] = value;
  sides[i].file = file;
}

// Git compares two revisions of one source, so both sides take and leave it together.
function setKind(i, kind) {
  const other = sides[1 - i];
  if (kind === "git") other.kind = "git";
  else if (other.kind === "git") other.kind = kind;
  sides[i].kind = kind;
  drawForm();
}

function contextSelect(key) {
  return h("label", { class: "dv-context" }, h("span", null, "문맥"),
    h("select", { class: "input", "data-key": key, onchange: (e) => {
      context = e.target.value;
      drawForm();
      if (result?.git && result.selected) select(result.selected);  // a hidden file stays unasked
      else if (result) load(result.request, null);
    } }, CONTEXTS.map(([value, label]) => h("option", { value, selected: value === context }, label))));
}

// Switch both columns together without discarding either draft or starting a comparison.
function drawPresets() {
  const pair = (a, b, label, glyph) => btn(label, () => {
    sides[0].kind = a;
    sides[1].kind = b;
    drawForm();
    const field = a === "text" ? "text" : a === "git" ? "source" : "pick";
    formBox.querySelector(`[data-key=dv-${field}-0]`)?.focus();
  }, { kind: "quiet", glyph, attrs: { "data-key": `dv-pair-${a}-${b}`,
    "aria-pressed": String(sides[0].kind === a && sides[1].kind === b) } });
  fill(presets, h("p", { class: "pn-cap", "aria-hidden": "true" }, "비교 방식"),
    pair("file", "file", "파일 두 개", "folder"), pair("text", "text", "글 두 개", "edit"),
    pair("file", "text", "파일과 글", "doc"),
    gitSources().length > 0 && pair("git", "git", "Git 버전", "git"));
}

function drawForm() {
  if (!formBox) return;
  drawPresets();
  fill(formBox, h("form", { class: "dv-form", novalidate: true, onsubmit: (e) => { e.preventDefault(); compare(); } },
    sideFields(0),
    btn(null, swap, { kind: "iconbtn dv-swap", glyph: "swap",
      attrs: { "data-key": "dv-swap", "aria-label": "좌우 바꾸기", "data-tip": "좌우 바꾸기" } }),
    sideFields(1),
    h("div", { class: "dv-run" },
      contextSelect("dv-context-form"),
      h("button", { type: "submit", class: "btn primary", "data-key": "dv-run" }, "비교"))));
}

function sideFields(i) {
  const side = sides[i], name = SIDE_NAMES[i];
  const kinds = h("div", { class: "seg", role: "radiogroup", "aria-label": `${name} 종류` }, KINDS.map(([value, label]) =>
    h("label", null, h("input", { type: "radio", name: `dv-kind-${i}`, value, checked: side.kind === value,
      "data-key": `dv-kind-${i}-${value}`, onchange: () => setKind(i, value) }), h("span", null, label))));
  const body = side.kind === "file" ? fileFields(i) : side.kind === "text" ? textFields(i) : gitFields(i);
  return h("div", { class: "dv-side", role: "group", "aria-labelledby": `dv-side-${i}` },
    h("span", { class: "dv-label", id: `dv-side-${i}` }, name), kinds, body);
}

function fileFields(i) {
  const file = sides[i].file;
  const shown = file ? `${file.source}/${file.path}` : "";
  // One 36 px field that shows the chosen file (its name end stays visible) or the invitation; a click opens the picker.
  return h("div", { class: "dv-body dv-chosen" },
    h("button", { type: "button", class: "input dv-pick", title: shown || null, onclick: () => pickFile(i),
      "data-key": `dv-pick-${i}`, "aria-label": file ? `${SIDE_NAMES[i]} 파일 ${shown}, 바꾸기` : `${SIDE_NAMES[i]} 파일 고르기` },
    icon("search", "s16"),
    file ? h("span", { class: "dv-pickname mono" }, h("bdi", { dir: "ltr" }, shown)) : h("span", { class: "dv-pickname" }, "파일 고르기")));
}

function textFields(i) {
  const side = sides[i];
  return h("div", { class: "dv-body dv-texts" },
    h("input", { type: "text", class: "input", maxlength: "80", value: side.name, placeholder: "이름 (예: query.sql)",
      "aria-label": `${SIDE_NAMES[i]} 이름`, "data-key": `dv-name-${i}`, oninput: (e) => { side.name = e.target.value; } }),
    h("textarea", { class: "input mono dv-text", rows: "8", spellcheck: "false", autocomplete: "off",
      autocapitalize: "off", translate: "no", placeholder: "비교할 글을 붙여 넣으세요", "aria-label": `${SIDE_NAMES[i]} 내용`,
      "data-key": `dv-text-${i}`, "data-scroll": `dv-text-${i}`, oninput: (e) => { side.text = e.target.value; } },
    side.text));
}

function gitFields(i) {
  const names = gitSources();
  if (!names.length) return h("div", { class: "dv-body" }, h("p", { class: "help" }, "Git 저장소인 자료가 없습니다."));
  if (!names.includes(gitSource)) gitSource = names[0];
  const side = sides[i], data = gitData.get(gitSource) || loadGit(gitSource);
  const source = h("select", { class: "input", "aria-label": `${SIDE_NAMES[i]} 자료`, "data-key": `dv-source-${i}`,
    onchange: (e) => {
      gitSource = e.target.value;
      for (const each of sides) each.rev = each.branch = "";
      drawForm();
    } }, names.map((n) => h("option", { value: n, selected: n === gitSource }, n)));
  if (data.loading) return h("div", { class: "dv-body" }, source, h("p", { class: "help dv-wide" }, "버전 목록을 불러오는 중"));
  if (data.error) {
    return h("div", { class: "dv-body" }, source, errorCallout(data.error), btn("다시 시도", () => { gitData.delete(gitSource); drawForm(); },
      { attrs: { "data-key": `dv-retry-${i}` } }));
  }
  const option = (value, label) => h("option", { value, selected: value === side.rev }, label);
  const group = (label, items) => items.length > 0 && h("optgroup", { label }, items);
  const refsOf = (kind) => data.refs.filter((r) => r.kind === kind).map((r) => option(r.name, r.name));
  const rev = h("select", { class: "input", "aria-label": `${SIDE_NAMES[i]} 버전`, "data-key": `dv-rev-${i}`,
    onchange: (e) => { side.rev = e.target.value; } },
  h("option", { value: "" }, "버전 선택"),
  group("브랜치", refsOf("branch")), group("원격 브랜치", refsOf("remote")), group("태그", refsOf("tag")),
  group("커밋", data.commits.map((c) => option(c.sha,
    `${c.sha.slice(0, 7)} ${c.subject} · ${String(c.committed_at).slice(0, 10)}`))));
  return h("div", { class: "dv-body" }, source, rev, data.remote && remoteFields(i, data));
}

function remoteFields(i, data) {
  const side = sides[i], name = gitSource;
  if (!data.branches) {
    return btn(data.asking ? "불러오는 중" : "원격 브랜치 불러오기", () => loadBranches(name),
      { kind: "small dv-wide", glyph: "git", attrs: { "data-key": `dv-remote-${i}`, disabled: data.asking } });
  }
  return h("div", { class: "row dv-remote dv-wide" },
    h("select", { class: "input grow", "aria-label": `${SIDE_NAMES[i]} 가져올 원격 브랜치`, "data-key": `dv-branch-${i}`,
      onchange: (e) => { side.branch = e.target.value; } },
    h("option", { value: "" }, data.branches.length ? "원격 브랜치 선택" : "원격 브랜치가 없습니다"),
    data.branches.map((b) => h("option", { value: b, selected: b === side.branch }, b))),
    btn(side.fetching ? "가져오는 중" : "가져오기", () => fetchBranch(i, name), { kind: "small",
      attrs: { "data-key": `dv-fetch-${i}`, disabled: side.fetching } }),
    data.fetchError && errorCallout(data.fetchError));
}

const gitUrl = (name) => `${app.base()}/sources/${encodeURIComponent(name)}/git`;

function loadGit(name) {
  const data = { loading: true, stamp: stamp() };
  gitData.set(name, data);
  app.api(gitUrl(name)).then(
    (found) => Object.assign(data, found, { loading: false }),
    (problem) => Object.assign(data, { loading: false, error: problem }),
  ).then(() => { if (gitData.get(name) === data) drawForm(); });
  return data;
}

async function loadBranches(name) {
  const data = gitData.get(name);
  if (!data || data.asking) return;
  data.asking = true;
  data.fetchError = null;
  drawForm();
  try {
    const found = await app.api(`${gitUrl(name)}?remote=1`);
    Object.assign(data, { refs: found.refs, commits: found.commits, branches: found.branches || [] });
  } catch (problem) {
    app.fail(problem);
  }
  data.asking = false;
  if (gitData.get(name) === data) drawForm();
}

async function fetchBranch(i, name) {
  const side = sides[i], data = gitData.get(name), at = turn;
  if (!data || !side.branch || side.fetching) return;
  side.fetching = true;
  data.fetchError = null;
  drawForm();
  try {
    const branch = side.branch;
    const found = await app.api(`${gitUrl(name)}/fetch`, "POST", { branch });
    data.refs = found.refs;
    side.rev = `origin/${branch}`;
  } catch (problem) {
    data.fetchError = problem;
  }
  side.fetching = false;
  if (at === turn) drawForm();
}

function swap() {
  sides.reverse();
  const { a, b } = app.state.compare;
  app.state.compare.a = taken.a = b;
  app.state.compare.b = taken.b = a;
  drawForm();
}

// The request of the form, or what is missing.
function sideRequest(side, name) {
  if (side.kind === "file") {
    if (!side.file) throw new Error(`${name} 파일을 고르세요.`);
    return { kind: "file", source: side.file.source, path: side.file.path };
  }
  if (side.kind === "text") {
    return { kind: "text", text: side.text, ...(side.name.trim() ? { name: side.name.trim() } : {}) };
  }
  if (!side.rev) throw new Error(`${name} 버전을 고르세요.`);
  return { kind: "git", source: gitSource, rev: side.rev };
}

function compare() {
  let request;
  try {
    request = { a: sideRequest(sides[0], SIDE_NAMES[0]), b: sideRequest(sides[1], SIDE_NAMES[1]) };
  } catch (problem) {
    asked += 1;
    result = shown = null;
    error = problem;
    pending = false;
    drawResult();
    return;
  }
  result = shown = null;
  load(request, null);
}

// A Git comparison first gives the list of files; with `path` it gives that file's patch.
async function load(request, path) {
  const git = request.a.kind === "git";
  const mine = ++asked;
  pending = true;
  error = null;
  if (result) Object.assign(result, { selected: path ?? result.selected, patch: null, id: null });
  if (result?.git && path) result.title = `${result.range} · ${path}`;
  shown = null;
  drawResult();
  let data;
  const wanted = context === "all" ? "all" : Number(context);
  try {
    data = git && path ? await patchOf(app.api, app.base(), request, wanted, path).promise
      : await app.api(`${app.base()}/diff`, "POST", { ...request, context: wanted, ...(path ? { path } : {}) });
  } catch (problem) {
    if (mine !== asked) return;
    pending = false;
    error = problem;
    drawResult();
    return;
  }
  if (mine !== asked) return;
  pending = false;
  const selected = git ? path : data.files[0]?.path ?? null;
  const range = git && !path ? data.title : result?.range;  // the heading without a file
  result = { request, git, range, files: data.files, title: data.title, id: data.id, patch: data.patch, selected };
  const first = git && !path ? data.files.find((f) => !f.hidden) || data.files[0] : null;
  if (first) {
    select(first.path);
    return;
  }
  drawResult();
  if (git && path) {  // the next and the previous file, while idle
    const at = result.files.findIndex((f) => f.path === path);
    for (const near of [result.files[at + 1], result.files[at - 1]]) {
      if (near && !near.hidden && !peekPatch(request, wanted, near.path)) later(() => patchOf(app.api, app.base(), request, wanted, near.path).promise.catch(() => {}));
    }
  }
}

// Selecting in the list of a Git comparison. A hidden file is not asked for.
function select(path) {
  const file = result.files.find((f) => f.path === path);
  if (!result.git || !file) return;
  if (file.hidden) {
    asked += 1;
    pending = false;
    error = null;
    Object.assign(result, { selected: path, patch: null, id: null, title: `${result.range} · ${path}` });
    drawResult();
  } else {
    load(result.request, path);
  }
}

function fileList() {
  const move = (e) => {
    const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
    if (!step) return;
    e.preventDefault();
    const buttons = [...e.currentTarget.querySelectorAll("button")];
    buttons[buttons.indexOf(e.target.closest("button")) + step]?.focus();
  };
  return h("ul", { class: "dv-files", "aria-label": "바뀐 파일", "data-scroll": "dv-files", onkeydown: move },
    result.files.map((f, i) => h("li", null, h("button", { type: "button", "data-key": `dv-file-${i}`,
      "aria-current": f.path === result.selected ? "true" : null, onclick: () => select(f.path) },
    h("span", { class: `dv-status ${f.status}`, title: STATUS[f.status] || f.status }, f.status),
    h("span", { class: "dv-path mono" }, f.path),
    h("span", { class: "dv-counts num" }, h("span", { class: "plus" }, `+${f.added}`), " ",
      h("span", { class: "minus" }, `−${f.deleted}`)),
    h("span", { class: `dv-state ${STATES[fileState(f, null)][1]} small` }, STATES[fileState(f, null)][0]),
    f.hidden && h("span", { class: "dv-reason" }, f.hidden)))));
}

function patchArea(mode) {
  if (pending) return skeleton();
  if (error) return errorCallout(error);
  const file = result.files.find((f) => f.path === result.selected);
  if (file?.hidden) return callout("info", h("p", null, `${file.hidden}: 내용을 보여 주지 않습니다.`));
  const patch = result.patch, current = file;
  if (!patch) return null;
  const notes = [patch.note, patch.truncated && "너무 길어 앞부분만 표시합니다."].filter(Boolean)
    .map((note) => callout("info", h("p", null, note)));
  if (!patch.text) {
    const same = !patch.note && file && !file.added && !file.deleted;
    return [notes, same && callout("info", h("p", null, "두 내용이 같습니다."))];
  }
  if (shown?.patch !== patch || shown.mode !== mode) {
    const id = JSON.stringify([result.request, context, patch.path]);
    shown = { patch, mode, node: drawing(id, mode, patch, { lang: langOf(patch.path), key: `dv-main-${id.length}-${patch.path}`, state: current?.status }) };
  }
  return [notes, shown.node];
}

// A comparison id older than the twenty the server keeps is gone: ask again (the server has it computed).
async function explainMain(button) {
  const { request, git, selected } = result, wanted = context === "all" ? "all" : Number(context);
  try {
    await busy(button, async () => {
      const data = await app.api(`${app.base()}/diff`, "POST", { ...request, context: wanted, ...(git && selected ? { path: selected } : {}) });
      if (!data.id) throw new Error("이 파일은 설명을 요청할 수 있는 내용이 없습니다.");
      app.askNew(QUESTION, { diff: { id: data.id, title: data.title } });
    });
  } catch (problem) {
    error = problem;
    drawResult();
  }
}

function bigOfResult() {
  const { request, git, files, selected } = result, wanted = context === "all" ? "all" : Number(context);
  const own = new Map(result.patch && !git ? [[result.patch.path, result.patch]] : []);
  const had = result.patch ? result.patch : null;
  if (git && had) own.set(had.path, had);
  openBig({
    title: result.range || result.title, id: JSON.stringify([request, wanted]), files, start: selected,
    peek: (path) => own.get(path) || (git ? peekPatch(request, wanted, path) : null),
    load: async (path) => {
      if (own.has(path)) return own.get(path);
      const data = await patchOf(app.api, app.base(), request, wanted, path).promise;
      return data.patch;
    },
  });
}

function drawResult() {
  if (!resultBox) return;
  fill(introBox, intro());
  if (!result) {
    fill(resultBox, pending ? skeleton() : error ? errorCallout(error) : emptyState({ glyph: "diff",
      title: "두 쪽을 고르고 비교하세요", text: "비교를 누르면 바뀐 파일과 줄이 여기에 표시됩니다.", extra: presetHome }));
    return;
  }
  if (!result.files.length) {
    fill(resultBox, callout("good", h("p", null, "두 버전 사이에 바뀐 파일이 없습니다."), { head: "차이가 없습니다." }));
    return;
  }
  const mode = canSplit() && preferred() === "split" ? "split" : "unified";
  const text = result.patch?.text || "";
  const current = result.files.find((f) => f.path === result.selected);
  fill(resultBox, h("div", { class: "dv-result" },
    h("div", { class: "dv-listbox" }, h("h2", { class: "dv-cap" }, "바뀐 파일"), fileList()),
    h("section", { class: "dv-main", "aria-label": "비교 결과" },
      h("div", { class: "dv-box" },
        h("div", { class: "dv-head" },
          h("h2", { class: "mono", title: result.title }, result.title),
          current && stateBadge(fileState(current, result.patch), current),
          current && h("span", { class: "dv-counts num" }, h("span", { class: "plus" }, `+${current.added ?? 0}`), " ",
            h("span", { class: "minus" }, `−${current.deleted ?? 0}`)),
          legend(),
          canSplit() ? modeSeg(mode, "dv-main", (value) => { prefer(value); drawResult(); }) : narrowNote(),
          btn("큰 창", () => bigOfResult(), { kind: "quiet small", glyph: "diff",
            attrs: { "data-key": "dv-big", "aria-label": "큰 창으로 보기", disabled: pending || !result.files.length } }),
          btn("복사", () => copyText(text), { kind: "quiet small", glyph: "copy", attrs: { "data-key": "dv-copy", disabled: !text } }),
          btn("이 diff 설명 요청", (e) => explainMain(e.currentTarget),
            { kind: "small", glyph: "chat", attrs: { "data-key": "dv-explain", disabled: !text || !result.id || pending } })),
        patchArea(mode)))));
}

// --- the file picker ---------------------------------------------------------------------------

function pickFile(i) {
  const base = app.base();
  const folders = new Map();  // "source\ndir" -> {open, data, error}
  const list = h("div", { class: "dv-tree", "data-scroll": "dv-tree" });
  let found = null, term = "", wait = null, query = 0;

  const choose = (file) => {
    dialog.close();
    remember(i, { source: file.source, path: file.path });
    drawForm();
    document.querySelector(`[data-key="dv-pick-${i}"]`)?.focus();
  };
  const row = (key, glyph, label, onclick, attrs = {}) => h("button", { type: "button", class: "dv-row", "data-key": key,
    onclick, ...attrs }, icon(glyph), h("span", null, label));
  const fileRow = (file, label) => h("li", null, row(`pick ${file.source}/${file.path}`, "doc", label, () => choose(file)));

  async function toggle(source, dir) {
    const key = `${source}\n${dir}`;
    const folder = folders.get(key) || { open: false };
    folders.set(key, folder);
    folder.open = !folder.open;
    if (folder.open && !folder.data) {
      folder.error = null;
      draw();
      try {
        folder.data = await app.api(
          `${base}/files?source=${encodeURIComponent(source)}&dir=${encodeURIComponent(dir)}`);
      } catch (problem) {
        folder.error = problem;
      }
    }
    draw();
  }

  function level(source, dir, label) {
    const folder = folders.get(`${source}\n${dir}`);
    const open = !!folder?.open;
    const data = folder?.data;
    return h("li", null,
      row(`dir ${source}/${dir}`, open ? "folder-open" : "folder", label, () => toggle(source, dir),
        { "aria-expanded": String(open) }),
      open && h("ul", null,
        folder.error && h("li", null, h("p", { class: "error" }, folder.error.message)),
        !data && !folder.error && h("li", { class: "help" }, "불러오는 중"),
        data && [
          data.dirs.map((name) => level(source, dir ? `${dir}/${name}` : name, name)),
          data.files.map((file) => fileRow(file, file.path.split("/").pop())),
          !data.dirs.length && !data.files.length && h("li", { class: "help" }, "파일이 없습니다"),
          data.truncated && h("li", { class: "help" }, "일부만 표시합니다. 이름으로 찾으세요."),
        ]));
  }

  function draw() {
    if (term.length < 2) {
      fill(list, h("ul", null, sources().map((s) => level(s.name, "", s.name))),
        !sources().length && h("p", { class: "help" }, "등록한 자료가 없습니다."));
    } else if (!found) {
      fill(list, h("p", { class: "help" }, "찾는 중"));
    } else if (found.error) {
      fill(list, errorCallout(found.error));
    } else {
      fill(list, h("ul", null, found.files.map((file) => fileRow(file, `${file.source}/${file.path}`))),
        !found.files.length && h("p", { class: "help" }, "맞는 파일이 없습니다."),
        found.truncated && h("p", { class: "help" }, "일부만 표시합니다. 이름을 더 입력하세요."));
    }
  }

  const input = h("input", { type: "search", class: "input", maxlength: "100", placeholder: "파일 이름 (2자 이상)",
    "aria-label": "파일 이름으로 찾기", autocomplete: "off", autofocus: true, oninput: () => {
      term = input.value.trim();
      found = null;
      const mine = ++query;
      clearTimeout(wait);
      draw();
      if (term.length < 2) return;
      wait = setTimeout(async () => {
        let data;
        try {
          data = await app.api(`${base}/files?q=${encodeURIComponent(term)}`);
        } catch (problem) {
          data = { error: problem };
        }
        if (mine !== query) return;
        found = data;
        draw();
      }, 250);
    } });
  const dialog = openDialog({ title: `${SIDE_NAMES[i]} 파일 고르기`, body: [input, list], onClose: () => clearTimeout(wait) });
  draw();
  if (sources().length === 1) toggle(sources()[0].name, "");
}
