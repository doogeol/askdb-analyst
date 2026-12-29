// 중요 키워드 색 강조 (release-notes-0.8.6): one emphasis system for every text renderer.
//
// Two sources of marks, both drawn as <span class="kw kw-{kind}"> through h(), never as markup:
//   model marks  `{{k:핵심어}}` `{{n:12.5%}}` `{{w:주의}}` `{{d:결정}}` `{{t:orders}}` in the text itself;
//   auto marks   found here in plain prose when nothing else marked it (numbers with units, dates, versions,
//                warehouse names, acronyms, quoted terms, a short list of warning and conclusion words).
// The marker rule (markAt) and the auto rule (the *_SOURCE patterns, candidates, choose) are mirrored line by line
// in askdb/keywords.py; tests/test_keywords.py runs both on the same fixtures and compares the pattern sources.
//
// kinds  k 핵심어 · n 수치/지표 · w 경고/주의 · d 결정/결론 · t 용어/이름 (names, tables, columns, files, commands)
// Unknown kinds, unbalanced, nested, empty or over-long marks lose their markers and keep their words.

import { h } from "./ui.js";

export const KINDS = ["k", "n", "w", "d", "t"];
export const KIND_WORDS = { k: "핵심어", n: "수치", w: "경고", d: "결론", t: "이름" };
export const MAX_MARKS = 12;      // model marks in one paragraph; the rest are plain words
export const MAX_MARK_TEXT = 60;  // characters inside one mark
export const MAX_AUTO = 10;       // auto marks in one paragraph
export const AUTO_SHARE = 0.08;   // auto marks per word of the paragraph (at least one)
const SCAN = 200;                 // how far a closing `}}` is looked for

// --- preferences (설정 › 화면 › 중요 키워드 색 강조) -----------------------------------------------------

export const MODES = ["off", "model", "auto"];
export const STRENGTHS = ["low", "normal", "high"];
export const TOGGLED = ["n", "w", "d", "t"];  // 핵심어 is on whenever the feature is
export const DEFAULTS = Object.freeze({ mode: "auto", strength: "normal", kinds: { n: true, w: true, d: true, t: true }, cells: false });

export function normalize(value) {
  const given = value && typeof value === "object" && !Array.isArray(value) ? value : {};
  const kinds = given.kinds && typeof given.kinds === "object" ? given.kinds : {};
  return {
    mode: MODES.includes(given.mode) ? given.mode : DEFAULTS.mode,
    strength: STRENGTHS.includes(given.strength) ? given.strength : DEFAULTS.strength,
    kinds: Object.fromEntries(TOGGLED.map((kind) => [kind, kinds[kind] !== false])),
    cells: given.cells === true,
  };
}

let prefs = normalize(null);
let names = new Set();  // warehouse table and column names, lower case

export const setPrefs = (value) => { prefs = normalize(value); };
export const getPrefs = () => normalize(prefs);
export const kindOn = (kind, given = prefs) => kind === "k" || given.kinds[kind] !== false;
export const modelOn = (given = prefs) => given.mode !== "off";
export const autoOn = (given = prefs) => given.mode === "auto";
export const cellsOn = (given = prefs) => given.cells === true;

// Names known to the app (tables, columns): matched as whole tokens in prose, at most 5000 of 3 to 64 characters.
export function setNames(list) {
  const next = new Set();
  for (const name of Array.isArray(list) ? list : []) {
    if (typeof name !== "string" || name.length < 3 || name.length > 64 || !NAME_TOKEN.test(name)) continue;
    next.add(name.toLowerCase());
    if (next.size >= 5000) break;
  }
  names = next;
}
const NAME_TOKEN = /^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?$/;

// --- model marks --------------------------------------------------------------------------------

// The mark that starts at `i` (where `{{` stands), or null when `{{` there is not a marker at all.
//   {kind, text, end}   kind null: the markers go and the words stay as plain text
//   nested: true        a `{{` stood inside; the caller drops the next stray `}}` as well
// A marker is `{{` + one lower-case letter + `:`; nothing else after `{{` is ours (templates stay as typed).
export function markAt(src, i) {
  if (src[i] !== "{" || src[i + 1] !== "{") return null;
  const letter = src[i + 2] || "";
  if (!(letter >= "a" && letter <= "z") || src[i + 3] !== ":") return null;
  const kind = KINDS.includes(letter) ? letter : null;
  const from = i + 4;
  const stop = Math.min(src.length, from + SCAN);
  for (let j = from; j < stop; j++) {
    const c = src[j];
    if (c === "}" && src[j + 1] === "}") {
      const words = src.slice(from, j);
      const ok = kind && words.trim() && words.length <= MAX_MARK_TEXT;
      return { kind: ok ? kind : null, text: words, end: j + 2 };
    }
    if (c === "\n" || c === "`" || c === "{" || c === "}") {
      return { kind: null, text: "", end: from, nested: c === "{" && src[j + 1] === "{" };
    }
  }
  return { kind: null, text: "", end: from, open: stop === src.length };
}

// The text as parts: [{text}] and [{kind, text}]; the markers never reach a part.
// partial: the text is still arriving (an answer being written): an unclosed marker at the very end, or a lone
// `{`, `{{`, `{{k` there, is held back (`held`, not shown) until it closes or the text is final.
export function split(source, partial = false) {
  const src = String(source ?? "");
  const parts = [];
  let plain = "", marks = 0, orphans = 0, i = 0, held = "";
  const push = (part) => {
    if (plain) parts.push({ text: plain });
    plain = "";
    parts.push(part);
  };
  while (i < src.length) {
    const c = src[i];
    if (c === "\n") marks = 0;  // a new line, a new paragraph for the limit (markdown counts per block)
    if (c === "}" && src[i + 1] === "}" && orphans > 0) {
      orphans--;
      i += 2;
      continue;
    }
    if (c !== "{") {
      plain += c;
      i++;
      continue;
    }
    if (partial && tailOpen(src, i)) {
      held = src.slice(i);
      break;
    }
    const found = markAt(src, i);
    if (!found) {
      plain += c;
      i++;
      continue;
    }
    if (found.nested) orphans++;
    if (found.kind && marks < MAX_MARKS) {
      marks++;
      push({ kind: found.kind, text: found.text });
    } else plain += found.text;
    i = found.end;
  }
  if (plain) parts.push({ text: plain });
  return { parts, held };
}

// Whether the `{` at `i` may still become a marker once more text arrives.
function tailOpen(src, i) {
  const rest = src.slice(i);
  if (rest.length < 4) return /^\{(?:\{(?:[a-z]:?)?)?$/.test(rest);
  if (!/^\{\{[a-z]:/.test(rest)) return false;
  const found = markAt(src, i);
  return !!found?.open;
}

// The words alone: every marker taken out (search, embeddings, copy, titles).
export const strip = (source) => split(source).parts.map((part) => part.text).join("");

// The text with an unfinished marker at its end held back: what an answer being written shows for now.
export function settled(source) {
  const { held } = split(source, true);
  const value = String(source ?? "");
  return held ? value.slice(0, value.length - held.length) : value;
}

// --- auto marks ---------------------------------------------------------------------------------
// The same pattern sources as keywords.py (the test compares them as strings). [0-9], a plain space and the
// Hangul range are spelled out so the two regex engines read them alike.

const H = "가-힣";
export const NUM_SOURCE = "(?<![A-Za-z0-9_.,/])(?:"
  + "[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}"
  + "|[0-9]{4}\\. ?[0-9]{1,2}\\. ?[0-9]{1,2}\\.?"
  + "|[0-9]{4}년(?: ?[0-9]{1,2}월)?(?: ?[0-9]{1,2}일)?"
  + "|[0-9]{1,2}월 ?[0-9]{1,2}일"
  + "|[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?(?![0-9])"
  + "|[vV][0-9]+(?:\\.[0-9]+){1,3}"
  + "|[0-9]+\\.[0-9]+\\.[0-9]+(?:\\.[0-9]+)?"
  + "|[₩$€¥] ?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\\.[0-9]+)?(?: ?(?:조|천억|백억|십억|억|천만|백만|십만|만|천))?(?: ?원)?"
  + "|[-+−]?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\\.[0-9]+)?"
  + "(?:(?: ?(?:조|천억|백억|십억|억|천만|백만|십만|만|천))(?: ?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\\.[0-9]+)? ?(?:조|천억|백억|십억|억|천만|백만|십만|만|천))*(?: ?(?:원|달러|건|명|개))?"
  + "| ?(?:%p|%|퍼센트|원|달러|건|개월|개|명|배|시간|분기|분|초|일|주|년|월|회|위|점)"
  + "|(?:MB|GB|KB|TB|ms)(?![A-Za-z0-9]))"
  + ")";
export const WARN_SOURCE = "(?<![" + H + "A-Za-z0-9])(근거 확인 필요|미확인|반드시|주의|경고|위험|오류|실패|불가|금지|절대|한계|제한)";
export const DECIDE_SOURCE = "(?<![" + H + "A-Za-z0-9])(결과적으로|따라서|결론|요약|핵심)";
// After a warning or conclusion word: the end of the word, a verb ending (하 합 해 했 한 할 함 되 됩 됨 된 입) with
// anything after it, or a particle that ends the word (주의가, 절대로) — never the first syllable of a longer word
// (핵심이론, 주의의무, 결론도출).
export const TAIL_SOURCE = "(?=$|[^" + H + "]|하|합|해|했|한|할|함|되|됩|됨|된|입|(?:으로부터|으로는|으로도|으로|로부터|로서|로써|로는|로도|로|이라고|이라는|이라|이다|이며|이고|이나|이었다|이므로|이|에서는|에서도|에서|에게|에는|에도|에|과는|과|와는|와|만큼|만으로|만을|만이|만|도|가|은|는|을|를|의|라고|라는|라)(?:$|[^" + H + "]))";
export const ACRONYM_SOURCE = "(?<![A-Za-z0-9_./-])[A-Z]{3,}[0-9]*(?![A-Za-z0-9_/-])";
export const QUOTED_SOURCE = "「([^」\\n]{1,40})」|“([^”\\n]{1,40})”";
export const TOKEN_SOURCE = "(?<![A-Za-z0-9_.])[A-Za-z_][A-Za-z0-9_]*(?:\\.[A-Za-z_][A-Za-z0-9_]*)?(?![A-Za-z0-9_])";
export const GUARD_SOURCE = "https?://[^ \\n]+|(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\\.[A-Za-z]{2,}|(?<![A-Za-z0-9_.~:-])[A-Za-z0-9_.~:-]*[/\\\\][^ \\n]*|\\[[0-9]{1,2}(?:, ?[0-9]{1,2})*\\]|\\[S[0-9]{1,2}\\]";

// Extra cues for narrative text only. Never infer these from code, URLs or card labels.
const KEY_TERM = "(?<![가-힣A-Za-z0-9_])(?:펌웨어(?: 업데이트| 요구사항)?|소프트웨어 요구사항|디바이스 드라이버|장치 연결|상태 전이|인터럽트|우선순위|운영체제"
  + "|응답 (?:시간|속도)|처리 시간|병목 구간|근본 원인|해결 방안|검증 기준|변경 사항|배포 일정"
  + "|후속 조치|담당자|(?:회신|제출|검토|처리) 기한|마감일|목표 일정|위험 요소|의사 결정|요구사항|동기화|재시도|저장 위치|매출액|영업이익|전환율|재구매율)";
const ISSUE = "(?<![가-힣A-Za-z0-9_])(?:메모리 누수|데이터 손실|응답 지연|시간 초과|교착 상태|차단|누락|중단|미해결)";
const RESULT = "(?<![가-힣A-Za-z0-9_])(?:최종 결정|권고 사항|승인|보류|확정|권장|합의)";
const TOPIC = "(?:^|[.!?] +)([가-힣]{2,10})(?=[:：] |(?:은|는) )";
const PROSE = [[KEY_TERM, "k"], [ISSUE, "w"], [RESULT, "d"]]
  .map(([pattern, kind]) => [new RegExp(pattern + TAIL_SOURCE, "g"), kind]);
const TOPICS = new RegExp(TOPIC, "g");
const FOCUS = new RegExp("(?:핵심은|관건은|목표는|원인은|중요한 것은|필요한 것은) +([가-힣]{2,12}(?: [가-힣]{2,12})?)(?=입니다|이다|이며|이므로|이었습니다)", "g");

const NUM = new RegExp(NUM_SOURCE, "g");
const WARN = new RegExp(WARN_SOURCE + TAIL_SOURCE, "g");
const DECIDE = new RegExp(DECIDE_SOURCE + TAIL_SOURCE, "g");
const ACRONYM = new RegExp(ACRONYM_SOURCE, "g");
const QUOTED = new RegExp(QUOTED_SOURCE, "g");
const TOKEN = new RegExp(TOKEN_SOURCE, "g");
const GUARD = new RegExp(GUARD_SOURCE, "g");

// Which kind wins a place when two overlap or the paragraph has room for fewer: a warning first.
export const PRIORITY = { w: 0, d: 1, n: 2, k: 3, t: 4 };

// Every auto mark the text could carry: [{start, end, kind}], sorted, none overlapping, none in a guarded span
// (an address, a path, an e-mail address, an evidence number).
const UNBROKEN = /\S{300}/;  // no auto marks in words like this (data or an address), as md.py's _UNBROKEN

export function candidates(text, known = names, prose = false) {
  const value = String(text ?? "");
  if (UNBROKEN.test(value)) return [];  // the guard pattern is quadratic on one long unbroken word
  const guarded = [...value.matchAll(GUARD)].map((m) => [m.index, m.index + m[0].length]);
  const found = [];
  const add = (start, end, kind) => {
    if (end <= start || guarded.some(([a, b]) => start < b && end > a)) return;
    found.push({ start, end, kind });
  };
  for (const m of value.matchAll(NUM)) add(m.index, m.index + m[0].length, "n");
  for (const m of value.matchAll(WARN)) add(m.index, m.index + m[1].length, "w");
  for (const m of value.matchAll(DECIDE)) add(m.index, m.index + m[1].length, "d");
  for (const m of value.matchAll(ACRONYM)) add(m.index, m.index + m[0].length, "t");
  for (const m of value.matchAll(QUOTED)) {
    const inner = m[1] ?? m[2];
    add(m.index + 1, m.index + 1 + inner.length, "k");
  }
  if (known.size) {
    for (const m of value.matchAll(TOKEN)) {
      if (m[0].length >= 3 && known.has(m[0].toLowerCase())) add(m.index, m.index + m[0].length, "t");
    }
  }
  if (prose) {
    for (const [pattern, kind] of PROSE) {
      for (const m of value.matchAll(pattern)) add(m.index, m.index + m[0].length, kind);
    }
    for (const m of value.matchAll(FOCUS)) {
      const end = m.index + m[0].length;
      add(end - m[1].length, end, "k");
    }
    // A label or a repeated sentence subject can be specific to this document.
    const seen = new Map();
    for (const m of value.matchAll(TOPICS)) {
      const term = m[1], end = m.index + m[0].length;
      if (/[：:]/.test(value[end]) || seen.has(term)) {
        const start = seen.get(term) ?? end - term.length;
        add(start, start + term.length, "k");
      } else seen.set(term, end - term.length);
    }
  }
  found.sort((a, b) => a.start - b.start || PRIORITY[a.kind] - PRIORITY[b.kind] || b.end - a.end);
  const kept = [];
  for (const one of found) {
    const last = kept[kept.length - 1];
    if (last && one.start < last.end) {
      if (PRIORITY[one.kind] < PRIORITY[last.kind]) kept[kept.length - 1] = one;
      continue;
    }
    kept.push(one);
  }
  return kept;
}

// The words of a paragraph, as the density cap counts them.
export const wordCount = (text) => String(text ?? "").split(/[ \n\t]+/).filter(Boolean).length;
export const room = (words) => Math.min(MAX_AUTO, Math.max(1, Math.floor(words * AUTO_SHARE)));

// In prose, leave room for both the topic and its evidence. Prefer distinct
// terms, then vary their kinds before filling any remaining places.
export function chooseProse(found, words, explicit, given = prefs) {
  if (explicit || given.strength === "low") return choose(found, words, given);
  const kinds = new Set(), terms = new Set(), first = [], rest = [];
  for (const one of found) {
    if (!kindOn(one.kind, given) || terms.has(one.term)) continue;
    terms.add(one.term);
    (kinds.has(one.kind) ? rest : first).push(one);
    kinds.add(one.kind);
  }
  const rank = (a, b) => "wkntd".indexOf(a.kind) - "wkntd".indexOf(b.kind);
  // A short paragraph can carry a risk, a subject and an important figure.
  const distinct = Math.min(first.length, words >= 7 ? 3 : words >= 5 ? 2 : 1);
  const cap = Math.min(MAX_AUTO, Math.max(distinct, Math.ceil(words / (given.strength === "high" ? 4 : 6))));
  const kept = new Set([...first.sort(rank), ...rest].slice(0, cap));
  return found.filter((one) => kept.has(one));
}

// The compact density for labels, manually annotated paragraphs and the low strength.
export function choose(found, words, given = prefs) {
  const allowed = found.filter((one) => kindOn(one.kind, given));
  const order = [...allowed].sort((a, b) => PRIORITY[a.kind] - PRIORITY[b.kind]);
  const kept = new Set(order.slice(0, room(words)));
  return allowed.filter((one) => kept.has(one));
}

// --- drawing ------------------------------------------------------------------------------------

// One mark. No role and no extra words: a screen reader reads the words as they are.
export const span = (kind, text, auto = false) => h("span", { class: auto ? `kw kw-${kind} kw-auto` : `kw kw-${kind}` }, text);

// A string as strings and marks for the given ranges ([{start, end, kind}] in text order).
export function paint(text, ranges) {
  const out = [];
  let last = 0;
  for (const { start, end, kind } of ranges) {
    if (start > last) out.push(text.slice(last, start));
    out.push(span(kind, text.slice(start, end), true));
    last = end;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

// A short plain text outside markdown (a card's words, a KPI label, a summary): model marks and, when switched on,
// auto marks, as nodes for h(). With the feature off the words come back without markers.
export function decorate(source, { auto = true } = {}) {
  const { parts } = split(source);
  if (!modelOn()) return parts.map((part) => part.text).join("");
  const words = wordCount(parts.map((part) => part.text).join(""));
  const plainParts = parts.filter((part) => !part.kind);
  const all = [];
  if (auto && autoOn()) {
    plainParts.forEach((part, index) => {
      for (const one of candidates(part.text)) all.push({ ...one, index });
    });
  }
  const chosen = choose(all, words);
  let index = -1;
  return parts.flatMap((part) => {
    if (part.kind) return kindOn(part.kind) ? [span(part.kind, part.text)] : [part.text];
    index++;
    return paint(part.text, chosen.filter((one) => one.index === index));
  });
}

// The root's attributes the style sheet reads: data-kw (off | on) and data-kw-strength (low | normal | high).
export function applyRoot(root, given = prefs) {
  root.setAttribute("data-kw", given.mode === "off" ? "off" : "on");
  root.setAttribute("data-kw-strength", given.strength);
}
