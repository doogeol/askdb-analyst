// Numbered evidence (design 0.7b §4.3).
// marker(entry, n) -> Node | null   the chip of one number; null draws nothing
// section(entry) -> Node | null     the 근거 section; null keeps the old 참고한 자료 row
//
// markdown.js renders the answer text first (one marker() call per number) and ask.js calls
// section() afterwards, in the same entryNode() call. The numbers of that text pass here as a
// per-entry render state: marker() records the chips it drew and the numbers it refused, section()
// reads that state and consumes it. A state belongs to one entry object and one text: a marker()
// call for another object or a changed text starts a fresh one, so a re-render (or an aborted one)
// never leaks numbers into the next. A section() call without a matching state sees no markers.
import { h, btn, icon, num, dataTable, summary } from "./ui.js";
import * as files from "./files.js";
import { thumb, openPicture, openTable, stamp } from "./imgread.js";
import { stemOf } from "./wikipath.js";
// A snippet only 의미 검색 found: no word of the question is in it (설정 › 의미 검색).
export const MEANING_TITLE = "질문과 같은 단어는 없지만 뜻이 비슷해서 찾은 자료입니다.";
// How a snippet was found (item.found; an answer of 0.8.4 has only by: "meaning"): the chip's word and its title.
const FOUND = {
  words: ["키워드", "질문의 단어가 들어 있어 키워드 검색으로 찾은 자료입니다."],
  meaning: ["의미", MEANING_TITLE],
  both: ["둘 다", "키워드 검색과 의미 검색이 모두 찾은 자료입니다."],
};
const PARTIAL = "의미 검색은 아직 일부만 반영됨";
const scoreText = (value) => (Math.abs(value) >= 10 ? value.toFixed(1) : value.toFixed(2));

// The chip of how one snippet was found, with its score(s): '의미 0.86', '키워드 3.20', '둘 다'. null when not known.
export function foundChip(item) {
  const found = FOUND[item?.found] ? item.found : item?.by === "meaning" ? "meaning" : null;
  if (!found) return null;
  const scores = item.scores || {};
  const words = typeof scores.words === "number" ? `키워드 ${scoreText(scores.words)}` : "";
  const meaning = typeof scores.meaning === "number" ? `의미 ${scoreText(scores.meaning)}` : "";
  const own = found === "words" ? words : found === "meaning" ? meaning : "";
  const both = [words, meaning].filter(Boolean).join(" · ");
  return h("span", { class: `by-found found-${found}`, title: both ? `${FOUND[found][1]} (${both})` : FOUND[found][1],
    "data-found": found }, own || FOUND[found][0]);
}

// Under the list: how the answer's documents were found (entry.retrieval). Nothing for an answer that has none.
function retrievalNote(entry) {
  const r = entry.retrieval;
  if (!r || typeof r !== "object") return null;
  const lines = [r.line, r.why && r.why_text, !r.why && r.partial && PARTIAL].filter(Boolean);
  if (!lines.length) return null;
  return h("div", { class: "cite-how", "data-key": `${entry.id}-cite-how` }, icon("search", "s14"),
    h("div", null, lines.map((line) => h("p", null, line))));
}

const SHOWN_LINES = 6, SHOWN_ROWS = 5, SHOWN_COLUMNS = 6, KEPT_STATES = 100, OPEN_FIRST = 3;
const TITLE_CHARS = 120;
const renders = new Map();  // entry.id -> { entry, text, used, dropped, chips }
const openers = new WeakMap();  // item element -> function that shows all of it

function stateOf(entry) {
  let state = renders.get(entry.id);
  if (!state || state.entry !== entry || state.text !== entry.text) {
    state = { entry, text: entry.text, used: new Set(), dropped: new Set(), chips: new Map() };
    renders.delete(entry.id);
    renders.set(entry.id, state);
    if (renders.size > KEPT_STATES) renders.delete(renders.keys().next().value);
  }
  return state;
}

// The state of the render that just ended (or an empty one), consumed.
function take(entry) {
  const state = renders.get(entry.id);
  renders.delete(entry.id);
  if (state && state.entry === entry && state.text === entry.text) return state;
  return { used: new Set(), dropped: new Set() };
}

// A table inside a document (0.8.5): {kind: "table", table: N, source, path: "doc.docx#tables", spec, content}.
const isTable = (item) => Number.isInteger(item?.table) && String(item.path || "").endsWith("#tables");
const tableLabel = (item) => String(item.spec || "").trim() || `표 · ${String(item.path || "").replace(/#tables$/, "")}`;
const showTable = (entry, item) => openTable({ source: item.source, path: item.path, id: item.table, caption: tableLabel(item) },
  { openDoc: (source, path) => files.openPanel({ source, path, at: entry.at, n: item.n }) });
const itemOf = (entry, n) => (Array.isArray(entry.evidence) ? entry.evidence.find((e) => e.n === n) : null);
const usable = (entry, item) => !!item && (item.kind !== "sql" || !!entry.sql);

// --- words ---------------------------------------------------------------------------------------

function span(item) {
  const [from, to] = String(item.lines || "").split(/[-–]/).map((v) => Number(v) || null);
  return { from, to: from && (to || from) };
}

const rangeText = ({ from, to }) => (from ? `${from}${to && to !== from ? `–${to}` : ""}행` : "");
const wikiPage = (item) => stemOf(item.path);
// A page of a repository's own wiki (gitwiki.py): "repo › 위키 › Getting Started".
const REPO_WIKI = "(위키)/";
const repoWiki = (item) => item.source !== "wiki" && String(item.path || "").startsWith(REPO_WIKI);
const repoWikiPage = (item) => String(item.path).slice(REPO_WIKI.length).replace(/\.[^./]+$/, "").replace(/-/g, " ");
const pathLabel = (item) => (repoWiki(item) ? `${item.source} › 위키 › ${repoWikiPage(item)}` : `${item.source}/${item.path}`);
const total = (result) => `${num(result.rows.length)}${result.truncated ? "+" : ""}`;

// The kind of a source for the row: a word and a glyph (a table, code, a document, a web page).
const CODE = /\.(?:py|js|jsx|ts|tsx|java|kt|go|rs|rb|php|c|h|cc|cpp|hpp|cs|swift|sql|sh|ps1|bat|lua|scala|r|dart|vue|svelte|css|scss|html|xml|json|ya?ml|toml|ini|gradle|tf|proto)$/i;
function kindOf(item) {
  if (item.kind === "mail") return { word: "메일", glyph: "doc", code: false };
  if (item.image) return { word: "그림", glyph: "doc", code: false };
  if (isTable(item)) return { word: "표", glyph: "table", code: false };
  if (item.kind === "sql") return { word: "표", glyph: "table", code: false };
  if (item.source === "wiki") return { word: "문서", glyph: "doc", code: false };
  if (/^https?:\/\//i.test(String(item.path || ""))) return { word: "웹", glyph: "globe", code: false };
  return CODE.test(String(item.path || "")) ? { word: "코드", glyph: "code", code: true } : { word: "문서", glyph: "doc", code: false };
}

function plainLabel(entry, item) {
  if (item.kind === "sql") return "조회 결과";
  if (isTable(item)) return tableLabel(item);
  if (item.source === "wiki") return `위키 · ${wikiPage(item)}`;
  return [pathLabel(item), rangeText(span(item))].filter(Boolean).join(" ");
}

function sqlLabel(entry) {
  const result = entry.result;
  if (!result) return "조회 결과";
  return result.rows.length > SHOWN_ROWS ? `조회 결과 · ${total(result)}행 중 ${SHOWN_ROWS}행` : `조회 결과 · ${total(result)}행`;
}

// --- the chip ------------------------------------------------------------------------------------

export function marker(entry, n, { sql = true } = {}) {
  const state = stateOf(entry);
  const item = itemOf(entry, n);
  if (!usable(entry, item)) {
    state.dropped.add(n);
    return null;
  }
  state.used.add(n);
  const seen = (state.chips.get(n) || 0) + 1;
  state.chips.set(n, seen);
  const title = String(quotable(item, sql).text || "").trim().slice(0, TITLE_CHARS);
  return h("button", { type: "button", class: "cite", "data-key": `${entry.id}-cite-${n}-${seen}`,
    "aria-label": `근거 ${n}: ${plainLabel(entry, item)}`, title: title || null,
    onclick: (event) => {
      const chip = event.currentTarget;
      reveal(entry, n, chip);
      chip.focus({ preventScroll: true });  // where the focus returns to when the panel closes
      openSource(entry, item, chip);  // design §3.3: the source opens beside the claim
    } }, String(n));
}

const keyed = (root, key) => root.querySelector(`[data-key="${CSS.escape(key)}"]`);
const calm = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

// The item of this answer's 근거 section: open, scroll to, focus.
function reveal(entry, n, chip) {
  // The item may be in the 근거 panel of the turn, which may not be open (or built) yet.
  const turn = chip.closest(".entry") || document;
  turn.querySelector(".how")?.dispatchEvent(new Event("basis-open"));
  const item = keyed(turn, `${entry.id}-cite-item-${n}`);
  if (!item) return;
  for (let up = item.parentElement; up; up = up.parentElement) if (up.localName === "details") up.open = true;
  openers.get(item)?.();
  item.scrollIntoView({ block: "center", behavior: calm() ? "auto" : "smooth" });
  item.focus({ preventScroll: true });
  item.classList.add("hit");
  setTimeout(() => item.classList.remove("hit"), 1600);
}

// --- the sentences of the answer that carry a number --------------------------------------------------

const BLOCKS = "p, li, blockquote, td, th, dd, h1, h2, h3, h4, h5, h6";
const SENTENCE_CHARS = 160;
const END = /[.!?。…]["')\]”’」]*(?=\s|$)/g;

// The text of a block of the answer without the numbers, and where the marker stood in it.
function blockText(block, chip) {
  const walker = document.createTreeWalker(block, NodeFilter.SHOW_TEXT, {
    acceptNode: (node) => (node.parentElement?.closest(".cite") ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT) });
  let text = "", at = null;
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (at === null && chip.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING) at = text.length;
    text += node.nodeValue;
  }
  return { text, at: at ?? text.length };
}

// The sentence of a block that holds a position: one ends where the next begins, a marker right after the full
// stop belongs to the sentence before it.
function sentenceAt(text, at) {
  const ends = [];
  for (const match of text.matchAll(END)) ends.push(match.index + match[0].length);
  if (!ends.length || ends[ends.length - 1] < text.trimEnd().length) ends.push(text.trimEnd().length);
  const k = Math.max(0, ends.findIndex((end) => at <= end));
  const from = k > 0 ? ends[k - 1] : 0;
  const found = text.slice(from, ends[k]).replace(/\s+/g, " ").replace(/ ([.,!?。…])/g, "$1").trim();  // a number stood before the full stop
  return found.length > SENTENCE_CHARS ? `${found.slice(0, SENTENCE_CHARS - 1)}…` : found;
}

// [{text, jump}] for evidence n: one per distinct sentence that carries its marker. `jump()` brings that marker
// into view and focuses it. No request: the text is the answer on the page.
function sentencesOf(entry, n, from) {
  const answer = from.closest(".entry")?.querySelector(".answer");
  if (!answer) return [];
  const chips = [...answer.querySelectorAll(`[data-key^="${CSS.escape(`${entry.id}-cite-${n}-`)}"]`)];
  const found = new Map();
  for (const chip of chips) {
    const block = chip.closest(BLOCKS);
    if (!block || !answer.contains(block)) continue;
    const { text, at } = blockText(block, chip);
    const sentence = sentenceAt(text, at);
    if (sentence && !found.has(sentence)) {
      found.set(sentence, () => {
        chip.scrollIntoView({ block: "center", behavior: calm() ? "auto" : "smooth" });
        chip.focus({ preventScroll: true });
      });
    }
  }
  return [...found].slice(0, 4).map(([text, jump]) => ({ text, jump }));
}

// Opens the source panel for a file item: at its lines, with the number and the sentences that cite it.
export function openSource(entry, item, from) {
  if (item?.image) { openPicture(item, entry); return; }  // a picture opens large, with what was read of it
  if (isTable(item)) { showTable(entry, item); return; }  // a table opens large, its rows as a table
  if (!item || item.kind === "mail" || item.kind === "sql" || item.source === "wiki") return;
  const { from: a, to: b } = span(item);
  files.openPanel({ source: item.source, path: item.path, from: a, to: b, at: entry.at, n: item.n,
    sentences: sentencesOf(entry, item.n, from) });
}

// --- the section ---------------------------------------------------------------------------------

const wikiHash = (path) => {
  const id = /^#\/([^/]+)/.exec(location.hash)?.[1];
  const rest = path === "index.md" ? ["index", "index"] : path.split("/");
  return id && `#/${id}/wiki/${rest.map(encodeURIComponent).join("/")}`;
};

// What the name of a row does: the file opens in the source panel, the wiki page in the wiki (a query result is not
// a name to press: its calculation is in the SQL part of the 근거 panel). Returns {label, aria, run, popup}.
function actionOf(entry, item) {
  if (item.source === "wiki") {
    return { label: "위키에서 열기", aria: `위키 ${wikiPage(item)} 열기`,
      run: () => { const hash = wikiHash(item.path); if (hash) location.hash = hash; } };
  }
  if (item.image) {
    return { label: "그림 열기", aria: `${stamp(item)} 크게 보기`, popup: "dialog", run: () => openPicture(item, entry) };
  }
  if (isTable(item)) return { label: "표 열기", aria: `${tableLabel(item)} 크게 보기`, popup: "dialog", run: () => showTable(entry, item) };
  return { label: "원문 열기", aria: `${plainLabel(entry, item)} 원문 열기`, popup: "dialog",
    run: (e) => openSource(entry, item, e.currentTarget) };
}

// The first lines of a document piece, the rest behind 더 보기.
// Display only, for a document (not code): the heading marks and list bullets of Markdown go; the text stays.
const plain = (line) => line.replace(/^\s{0,3}#{1,6}[ \t]+/, "").replace(/^(\s*)[-*+][ \t]+/, "$1");

function excerptOf(text, key, expose, code = false) {
  // Display only: no blank line at the start or the end, and a run of blank lines is one.
  const lines = String(text || "").replace(/\s+$/, "").split("\n").map((line) => (line.trim() ? (code ? line : plain(line)) : ""))
    .filter((line, i, all) => line || (i > 0 && all[i - 1]));
  while (lines.length && !lines[0]) lines.shift();
  if (!lines.length) lines.push("");
  if (!lines[0] && lines.length === 1) return h("p", { class: "cite-empty" }, "저장된 내용이 없습니다.");
  const long = lines.length > SHOWN_LINES;
  const body = h("pre", { class: "cite-text", lang: "ko" }, long ? lines.slice(0, SHOWN_LINES).join("\n") : lines.join("\n"));
  if (!long) return body;
  let all = false;
  const word = h("span", null, "더 보기");
  const more = btn([word, icon("chev-down", "chev")], () => set(!all), { kind: "quiet small cite-more", attrs: { "aria-expanded": "false",
    "data-key": `${key}-more` } });
  const set = (value) => {
    all = value;
    body.textContent = (all ? lines : lines.slice(0, SHOWN_LINES)).join("\n");
    word.textContent = all ? "접기" : "더 보기";
    more.setAttribute("aria-expanded", String(all));
  };
  expose(() => { if (!all) set(true); });
  return h("div", null, body, more);
}

function tableOf(entry, key) {
  const result = entry.result;
  if (!result || !result.rows.length) return h("p", { class: "cite-empty" }, "결과가 없습니다.");
  const part = { columns: result.columns.slice(0, SHOWN_COLUMNS),
    rows: result.rows.slice(0, SHOWN_ROWS).map((row) => row.slice(0, SHOWN_COLUMNS)) };
  return h("div", null, dataTable(part, { footer: false, key, label: "조회 결과 일부", card: false }),
    result.columns.length > SHOWN_COLUMNS && h("p", { class: "cite-empty" },
      `열 ${num(result.columns.length)}개 중 ${SHOWN_COLUMNS}개만 보입니다.`));
}

// One row (design §5.6): number · kind · name (opens the source) · locator · what it holds at the right; the quoted
// text below. `numbered`: the number (or a dash) leads; `folded`: the excerpt waits behind 내용 보기.
function itemNode(entry, item, { number, folded }) {
  const key = `${entry.id}-cite-item-${item.n}`;
  const bodyId = `${key}-body`;
  const sql = item.kind === "sql";
  const kind = kindOf(item);
  let expandAll = null;
  const excerpt = sql ? tableOf(entry, key) : excerptOf(isTable(item) ? item.text || item.content : item.text, key, (open) => { expandAll = open; }, !!kind.code);
  const content = item.image ? h("div", { class: "cite-pic-row" }, thumb(item, entry), excerpt) : excerpt;
  const body = h("div", { class: "cite-body", id: bodyId, hidden: folded }, content);
  const fold = folded && btn("내용 보기", () => show(body.hidden), { kind: "quiet small",
    attrs: { "aria-expanded": "false", "aria-controls": bodyId, "data-key": `${key}-fold` } });
  const show = (value) => {
    body.hidden = !value;
    fold.textContent = value ? "접기" : "내용 보기";
    fold.setAttribute("aria-expanded", String(value));
  };
  const action = actionOf(entry, item);
  const opener = `${entry.id}-cite-open-${item.n}`;
  const name = item.kind === "mail" ? h("span", { class: "cite-name plain" }, item.path)
    : sql ? h("span", { class: "cite-name plain" }, sqlLabel(entry))
    : h("button", { type: "button", class: "cite-name", "data-key": opener, "aria-label": action.aria,
      "aria-haspopup": action.popup || null, onclick: action.run },
    item.source === "wiki" ? `위키 · ${wikiPage(item)}` : isTable(item) ? tableLabel(item) : pathLabel(item));
  const where = item.image ? stamp(item) : isTable(item) ? ""
    : !sql && item.source !== "wiki" ? [item.spec, rangeText(span(item))].filter(Boolean).join(" · ") : "";
  const node = h("li", { class: "cite-item", "data-key": key, "data-kind": kind.code ? "code" : sql ? "sql" : "doc", tabindex: "-1" },
    number === null ? h("span", { class: "cite-no", "aria-hidden": "true" }, "–")
      : h("span", { class: "cite-no" }, h("span", { class: "sr" }, "근거 "), String(number)),
    h("span", { class: "cite-kind" }, icon(kind.glyph, "s14"), kind.word),
    h("div", { class: "cite-main" }, name, where && h("span", { class: "cite-loc" }, where),
      foundChip(item)),
    sql && entry.result && h("span", { class: "cite-meta" }, `${total(entry.result)}행`),
    body,
    // The SQL of a query result is in the 근거 panel; the row does not offer it a second time.
    fold && h("div", { class: "cite-acts" }, fold));
  openers.set(node, () => { if (fold && body.hidden) show(true); expandAll?.(); });
  return node;
}

const list = (nodes) => h("ul", { class: "cite-list" }, nodes);

// A wiki page (a 정정 among them) may hold SQL blocks. With 고급 기능 표시 off they are not quoted: from a
// ```sql line to its closing fence, or to the end of the piece.
function withoutSql(text) {
  let fence = null;
  return String(text || "").split("\n").filter((line) => {
    if (fence) {
      if (line.trim().startsWith(fence)) fence = null;
      return false;
    }
    const open = /^\s*(`{3,}|~{3,})\s*sql\b/i.exec(line);
    if (open) { fence = open[1]; return false; }
    return !/^\s*#{1,6}\s*올바른 SQL\s*$/.test(line);
  }).join("\n");
}

const quotable = (item, sql) => (sql || item.source !== "wiki" ? item : { ...item, text: withoutSql(item.text) });

export function section(entry, { sql = true } = {}) {
  if (!Array.isArray(entry.evidence)) return null;
  const state = take(entry);
  const items = entry.evidence.filter((e) => usable(entry, e)).sort((a, b) => a.n - b.n)
    .map((e) => quotable(e, sql));
  const dropped = [...state.dropped].sort((a, b) => a - b);
  const note = dropped.length > 0 && h("p", { class: "cite-note" }, icon("info", "s14"),
    `답에 있던 근거 번호 ${dropped.map((n) => `[${n}]`).join(", ")} 은 제공된 자료에 없어 표시하지 않았습니다.`);
  const key = `${entry.id}-cite`;

  // Nothing but the query result behind the answer: one row, the table is right above.
  if (!items.some((e) => e.kind !== "sql")) {
    if (!entry.result && !entry.sql && !note) return null;
    if (!entry.result && !entry.sql) return h("section", { class: "cite-sec", "aria-label": "근거" }, note);
    return h("section", { class: "cite-sec", "aria-label": "근거", "data-key": key },
      h("div", { class: "cite-data" },
        h("span", null, entry.result ? `조회 결과 · ${total(entry.result)}행` : "조회 결과")),
      note);
  }

  const cited = items.filter((e) => state.used.has(e.n));
  if (cited.length) {
    const rest = items.filter((e) => !state.used.has(e.n));
    return h("section", { class: "cite-sec", "aria-label": "근거", "data-key": key },
      h("h4", { class: "cite-title" }, "답에서 번호로 가리킨 자료"),
      list(cited.map((e) => itemNode(entry, e, { number: e.n, folded: false }))),
      rest.length > 0 && h("details", { class: "cite-rest", "data-key": `${key}-rest` },
        summary(`인용하지 않은 참고 자료 ${num(rest.length)}개`, { "data-key": `${key}-rest-toggle` }),
        list(rest.map((e) => itemNode(entry, e, { number: null, folded: false })))),
      retrievalNote(entry), note);
  }

  // Supplied, but no number of the answer points at it.
  const silent = entry.cite === true && dropped.length === 0;
  return h("section", { class: "cite-sec", "aria-label": "근거", "data-key": key },
    h("h4", { class: "cite-title" }, `참고한 자료 ${num(items.length)}`),
    silent && h("p", { class: "cite-note" }, icon("info", "s14"), "모델이 근거 번호를 표시하지 않았습니다. 질문과 함께 제공된 자료입니다."),
    list(items.map((e, i) => itemNode(entry, e, { number: null, folded: i >= OPEN_FIRST }))),
    retrievalNote(entry), note);
}
