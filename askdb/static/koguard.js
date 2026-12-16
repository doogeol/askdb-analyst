// 언어 점검 (Korean output guard, askdb/koguard.py): what the server changed in an answer and why, the
// parts it could not fix shown dimmed with a '?', its settings, a per-chat choice and the hint on models
// that often mix other scripts. Everything the model wrote reaches the page as text nodes.
import { h, btn, busy, openDialog, toast, summary } from "./ui.js";

// Mirrors koguard.py LANGUAGES / SENSITIVITIES (tests/test_static_koguard.py compares them).
export const LANGUAGES = { ko: "한국어 (기본)", follow: "질문 언어 따라가기", any: "제한 없음" };
export const SENSITIVITIES = { auto: "자동(Qwen 모델은 높음)", low: "낮음", normal: "보통", high: "높음" };
const HINT = "한글 외 문자가 자주 섞임";
const HINT_TITLE = "이 모델은 다른 문자를 자주 섞습니다. 다른 모델을 쓰거나 언어 점검의 다시 쓰기를 켜 두세요.";
const STRAY_TITLE = "수정하지 못한 다른 문자";

// Mirrors koguard.py SCRIPT_CLASSES (character-class bodies; astral planes as \u{...}).
const SCRIPTS = {
  han: "㐀-䶿一-鿿豈-﫿\u{20000}-\u{2EBEF}\u{30000}-\u{3134F}",
  kana: "぀-ゟ゠-ヿㇰ-ㇿｦ-ﾟ",
  cyrillic: "Ѐ-ԯ",
  thai: "฀-๿",
  arabic: "؀-ۿݐ-ݿ",
  devanagari: "ऀ-ॿ",
};
const HANGUL = /[가-힣ᄀ-ᇿ㄰-㆏]/u;
const runsOf = (names) => {
  const body = names.filter((name) => SCRIPTS[name]).map((name) => SCRIPTS[name]).join("");
  return body ? new RegExp(`[${body}]+`, "gu") : null;
};

let app = null;  // set by the first call that is given it (settings, chat picker, model list)
let cache = null, loading = null;  // the last GET /api/koguard: { settings, models }

async function fetchState(given) {
  if (given) app = given;
  if (!app) return cache;
  if (!loading) {
    loading = app.api("/api/koguard").then((reply) => { cache = reply; return reply; })
      .catch(() => cache).finally(() => { loading = null; });
  }
  return loading;
}

// --- the 근거 panel and the answer ---------------------------------------------------------------

// The notice (without its "언어 점검:" lead: the section heading says it) and, when the text was changed,
// the model's original behind '원문 보기', so nothing is hidden from the person.
export function noticeLine(entry) {
  const guard = entry?.koguard;
  if (!guard?.notice) return null;
  const text = h("p", { class: "kg-notice-text" }, String(guard.notice).replace(/^언어 점검:\s*/, ""));
  if (typeof guard.original !== "string" || !guard.original) return h("div", { class: "kg-notice" }, text);
  const id = `kg-orig-${entry.id}`;
  const original = h("pre", { class: "kg-original", id, translate: "no", hidden: true, tabindex: "0",
    "aria-label": "모델이 쓴 원문" }, guard.original);
  const toggle = btn("원문 보기", () => {
    original.hidden = !original.hidden;
    toggle.setAttribute("aria-expanded", String(!original.hidden));
    toggle.textContent = original.hidden ? "원문 보기" : "원문 접기";
  }, { kind: "quiet small", attrs: { "aria-expanded": "false", "aria-controls": id, "data-key": `${entry.id}-kg-orig` } });
  return h("div", { class: "kg-notice" }, text, h("div", { class: "row" }, toggle), original);
}

// What the backend marked as reasoning, folded shut. Tags are taken out: the text is shown, never markup.
export function reasoningSection(entry) {
  const raw = entry?.koguard?.reasoning;
  if (typeof raw !== "string" || !raw.trim()) return null;
  const text = raw.replace(/<\/?think(?:ing)?\s*>/gi, "").trim();
  return text && h("details", { class: "kg-reasoning" }, summary("생각 과정", { "data-key": `${entry.id}-kg-think` }),
    h("pre", { class: "kg-reasoning-text", translate: "no" }, text));
}

const SKIP = "pre, code, blockquote, a, kbd, samp, q, script, style, .kg-stray";

// After the answer's markdown is drawn: the runs of `scripts` (koguard.left_scripts) the server left in
// prose get a dimmed mark with a '?'. Code, quotes and links are left as they are. Returns `root`.
export function markStray(root, scripts) {
  const pattern = root && Array.isArray(scripts) && scripts.length ? runsOf(scripts) : null;
  if (!pattern) return root;
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
    acceptNode: (node) => (node.parentElement?.closest(SKIP) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT),
  });
  const found = [];
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    pattern.lastIndex = 0;
    if (pattern.test(node.data)) found.push(node);
  }
  for (const node of found) {
    const text = node.data, parts = [];
    let at = 0;
    pattern.lastIndex = 0;
    for (let match = pattern.exec(text); match; match = pattern.exec(text)) {
      if (match.index > at) parts.push(document.createTextNode(text.slice(at, match.index)));
      parts.push(h("span", { class: "kg-stray", title: STRAY_TITLE }, match[0], h("sup", { "aria-hidden": "true" }, "?")));
      at = match.index + match[0].length;
    }
    if (at < text.length) parts.push(document.createTextNode(text.slice(at)));
    node.replaceWith(...parts);
  }
  return root;
}

// --- streaming ---------------------------------------------------------------------------------

// For the streaming answer path: today chat answers are not streamed (the page polls the phases and draws the
// finished, server-checked text), so nothing calls this yet. It mirrors koguard.py StreamGuard: a sentence in
// which a stray script starts is held up to HOLD_MS or until it ends, fenced code passes untouched, and the
// browser does only the cheap fixes (controls out, full-width punctuation to ASCII in a Hangul line). What is
// still stray comes out as "stray" (draw it dimmed with a '?'); the server fixes it when the answer ends.
export const HOLD_MS = 600;
const JUNK = /[�​-‏‪-‮⁠-⁤⁦-⁩﻿­\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F-\u009F]/u;
const JUNK_ALL = new RegExp(JUNK.source, "gu");
const BOUNDARY = /[.!?。！？\n]/gu;
const FULLWIDTH = { "，": ",", "。": ".", "：": ":", "；": ";", "（": "(", "）": ")", "！": "!", "？": "?", "、": "," };
const FULLWIDTH_RE = /[，。：；（）！？、]/gu;
const INLINE_CODE = /`[^`\n]+`/gu;

function cheapFix(text) {
  return text.replace(JUNK_ALL, "").split("\n").map((line) => (!HANGUL.test(line) ? line
    : line.replace(FULLWIDTH_RE, (mark, at, whole) => {
      const ascii = FULLWIDTH[mark];
      if (ascii === "(") return at > 0 && !/\s/u.test(whole[at - 1]) ? ` (` : "(";
      const next = whole[at + 1];
      return next === undefined || /[\s，。：；（）！？、]/u.test(next) ? ascii : `${ascii} `;
    }))).join("\n");
}

export class StreamGuard {
  // allowed: script names koguard.py would allow here (the question's own script, 제한 없음: all of them)
  constructor({ allowed = [], holdMs = HOLD_MS } = {}) {
    this.holdMs = holdMs;
    this.stray = runsOf(Object.keys(SCRIPTS).filter((name) => !allowed.includes(name)));
    this.pending = "";
    this.heldSince = null;
    this.fence = false;
    this.scanned = 0;  // how far `pending` was searched for a boundary while held: each char is searched once
  }

  #firstStray(text) {
    let first = -1;
    if (this.stray) {
      this.stray.lastIndex = 0;
      const match = this.stray.exec(text);
      if (match) first = match.index;
    }
    const junk = JUNK.exec(text);
    if (junk && (first < 0 || junk.index < first)) first = junk.index;
    return first;
  }

  #trackFences(text) {
    for (const line of text.split("\n")) {
      const lead = line.trimStart();
      if (lead.startsWith("```") || lead.startsWith("~~~")) this.fence = !this.fence;
    }
  }

  #release(text) {
    if (!text) return [];
    if (this.fence) return [[text, "ok"]];
    const body = cheapFix(text);
    if (!this.stray) return [[body, "ok"]];
    const out = [];
    let at = 0;
    // inline code is never marked
    const code = [...body.matchAll(INLINE_CODE)].map((m) => [m.index, m.index + m[0].length]);
    this.stray.lastIndex = 0;
    for (let match = this.stray.exec(body); match; match = this.stray.exec(body)) {
      if (code.some(([from, to]) => match.index >= from && match.index < to)) continue;
      out.push([body.slice(at, match.index), "ok"], [match[0], "stray"]);
      at = match.index + match[0].length;
    }
    out.push([body.slice(at), "ok"]);
    return out.filter(([part]) => part);
  }

  // chunk: the next text of the answer; nowMs: a clock in ms. Returns [[text, "ok" | "stray"]].
  feed(chunk, nowMs = Date.now()) {
    const out = [];
    this.pending += chunk;
    while (this.pending) {
      if (this.heldSince === null) {
        const first = this.fence ? -1 : this.#firstStray(this.pending);
        if (first < 0) {
          const ready = this.pending;
          this.pending = "";
          this.#trackFences(ready);
          out.push([ready, "ok"]);
          return out;
        }
        // pass on what came before the sentence that holds the stray run
        let start = 0;
        BOUNDARY.lastIndex = 0;
        for (let m = BOUNDARY.exec(this.pending); m && m.index < first; m = BOUNDARY.exec(this.pending)) start = m.index + 1;
        if (start) {
          const before = this.pending.slice(0, start);
          this.#trackFences(before);
          out.push([before, "ok"]);
          this.pending = this.pending.slice(start);
          if (this.fence) continue;
        }
        this.heldSince = nowMs;
        this.scanned = 1;
      }
      BOUNDARY.lastIndex = Math.max(1, this.scanned);
      const boundary = BOUNDARY.exec(this.pending);
      if (!boundary && nowMs - this.heldSince < this.holdMs) {
        this.scanned = this.pending.length;
        return out;
      }
      const end = boundary ? boundary.index + 1 : this.pending.length;
      const sentence = this.pending.slice(0, end);
      this.pending = this.pending.slice(end);
      this.heldSince = null;
      this.scanned = 0;
      this.#trackFences(sentence);
      out.push(...this.#release(sentence));
    }
    return out;
  }

  flush() {
    const rest = this.pending;
    this.pending = "";
    this.heldSince = null;
    this.scanned = 0;
    return this.#release(rest);
  }
}

// --- 설정 › 답변 ---------------------------------------------------------------------------------

const choiceField = (id, label, options, onchange, help) => {
  const select = h("select", { id, "data-key": id, onchange: (e) => onchange(e.target.value) },
    Object.entries(options).map(([value, word]) => h("option", { value }, word)));
  return [h("div", { class: "field" }, h("label", { for: id }, label), select, help && h("p", { class: "help" }, help)), select];
};
const checkField = (key, label, help, onchange) => {
  const box = h("input", { type: "checkbox", id: key, "data-key": key, "aria-describedby": `${key}-help`,
    onchange: (e) => onchange(e.target.checked) });
  return [h("div", { class: "field" }, h("label", { class: "check" }, box, h("span", null, label)),
    h("p", { class: "help", id: `${key}-help` }, help)), box];
};

// One card, made once and kept (the 답변 card beside it is repainted): each change is saved at once.
let section = null;
export function settingsSection(given) {
  if (given) app = given;
  if (section) return section;
  const status = h("p", { class: "help kg-status", role: "status" });
  let now = null;
  const save = async (change) => {
    status.textContent = "";
    try {
      const reply = await app.api("/api/koguard", "PUT", change);
      now = reply.settings;
      cache = { ...(cache || {}), settings: now };
      status.textContent = "저장했습니다.";
    } catch (error) {
      toast(error.message || String(error), { ms: 8000 });
    }
    show();
  };
  const [language, languageBox] = choiceField("kg-language", "답변 언어", LANGUAGES, (value) => save({ language: value }),
    "질문에 답변 언어 규칙을 붙입니다. 대화마다 ⋯ 메뉴의 '답변 언어…'로 바꿀 수 있습니다.");
  const [sensitivity, sensitivityBox] = choiceField("kg-sensitivity", "점검 민감도", SENSITIVITIES,
    (value) => save({ sensitivity: value }));
  const [gloss, glossBox] = checkField("kg-gloss", "한자 병기 허용", "분석(分析)처럼 괄호 안 한자를 남깁니다",
    (on) => save({ gloss: on }));
  const [repair, repairBox] = checkField("kg-repair", "다시 쓰기 허용",
    "남은 부분이 많으면 같은 연결로 한 번 더 요청합니다. 모델 호출이 한 번 늘어납니다.", (on) => save({ repair: on }));
  const controls = [languageBox, sensitivityBox, glossBox, repairBox];
  function show() {
    for (const control of controls) control.disabled = !now;
    if (!now) return;
    languageBox.value = now.language;
    sensitivityBox.value = now.sensitivity;
    glossBox.checked = !!now.gloss;
    repairBox.checked = !!now.repair;
  }
  section = h("div", { class: "card set-card kg-set" }, h("h3", null, "언어 점검"),
    h("p", { class: "help" }, "답에 한자·일본어 같은 다른 문자가 섞이면 고치고, 고친 내용은 답의 근거에 남깁니다."),
    language, sensitivity, gloss, repair, status);
  show();
  // Read when the card is on screen (not at start, before a session exists), again each time it comes back.
  const load = async () => {
    if (section.contains(document.activeElement)) return;
    const reply = await fetchState(app);
    if (reply?.settings) { now = reply.settings; show(); } else if (!now) status.textContent = "언어 점검 설정을 불러오지 못했습니다.";
  };
  if (typeof IntersectionObserver === "function") {
    new IntersectionObserver((seen) => { if (seen.some((s) => s.isIntersecting)) load(); }).observe(section);
  } else {
    load();
  }
  return section;
}

// --- per chat ------------------------------------------------------------------------------------

const CHAT_CHOICES = { "": "기본값 따름", ko: "한국어", follow: "질문 언어 따라가기", any: "제한 없음" };

// The ⋯ menu's '답변 언어…': this conversation's language, or the default of 설정.
export async function chatLanguagePicker(projectId, chatId, given) {
  if (given) app = given;
  const path = `/api/projects/${encodeURIComponent(projectId)}/chats/${encodeURIComponent(chatId)}/koguard`;
  let now;
  try {
    now = await app.api(path);
  } catch (error) {
    toast(error.message || String(error));
    return;
  }
  const name = `kg-chat-${chatId}`;
  const radios = Object.entries(CHAT_CHOICES).map(([value, word]) => {
    const radio = h("input", { type: "radio", name, value, checked: value === (now.language ?? ""), "data-key": `kg-chat-${value || "default"}` });
    const extra = value === "" && LANGUAGES[now.effective] && !now.language ? ` (지금: ${LANGUAGES[now.effective]})` : "";
    return h("label", { class: "check" }, radio, h("span", null, word + extra));
  });
  const ok = h("button", { type: "submit", class: "btn primary", "data-key": "kg-chat-save" }, "저장");
  const dialog = openDialog({
    title: "이 대화의 답변 언어",
    body: [h("div", { role: "radiogroup", "aria-label": "답변 언어", class: "stack" }, radios),
      h("p", { class: "help" }, "다음 질문부터 적용됩니다. 기본값은 설정 › 답변에서 바꿉니다.")],
    footer: [btn("취소", () => dialog.close()), ok],
    onSubmit: () => busy(ok, async () => {
      const picked = dialog.form.querySelector(`input[name="${CSS.escape(name)}"]:checked`)?.value ?? "";
      try {
        await app.api(path, "PUT", { language: picked || null });
        dialog.close();
        toast("답변 언어를 바꿨습니다. 다음 질문부터 적용됩니다.");
      } catch (error) {
        dialog.setError(error);
      }
    }),
  });
}

// --- the model list ------------------------------------------------------------------------------

// The drift counters (GET /api/koguard `models`), fetched once and kept; {} until they arrive.
export function counts(given) {
  if (!cache && !loading) fetchState(given);
  return cache?.models || {};
}

// key: `${backend}|${model}`. Only by what was seen of the model, never by its name.
export function modelHint(key, models = cache?.models) {
  const seen = models?.[key];
  if (!seen?.often) return null;
  return h("span", { class: "chip warn kg-often", title: HINT_TITLE }, HINT);
}
