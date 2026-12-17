// 받은 제안 and 다른 PC가 고친 문서 (design-agent §2.3, §7.2, §7.3; docs/agent-contract.md "Phase 3"), two cards of
// 나의 작업 공유하기 (agentshare.js). Names, messages and texts of another PC are put on the page as text only.
import { h, fill, btn, busy, callout, errorCallout, openDialog, skeleton, toast, when } from "./ui.js";
import { drawDiff, field } from "./agentjobs.js";
import { openHistoryOf } from "./wiki.js";

const STATES = { waiting: "확인 전", applied: "적용함", declined: "거절함" };
const STALE = "보낸 뒤 문서가 바뀌었습니다";
const CHANGED_AFTER = "그 뒤에 고쳐져 되돌릴 수 없습니다. 기록을 엽니다";

let app = null, hooks = null;

export function init(given, given_hooks) {
  app = given;
  hooks = given_hooks;
}

const api = (path, method, body) => app.api(`${app.base()}${path}`, method, body);
const inboxPath = (pid) => `/peer/inbox/${encodeURIComponent(pid)}`;
const stamp = (value) => (typeof value === "number" ? when(new Date(value * 1000).toISOString()) : when(value));
// 이 or 가 after a Korean syllable; both when the last letter does not say.
function subject(name) {
  const code = String(name).charCodeAt(String(name).length - 1) - 0xAC00;
  if (code < 0 || code > 11171) return `${name}이(가)`;
  return `${name}${code % 28 ? "이" : "가"}`;
}

const nameOf = (p) => p.page || `새 노트: ${p.title}`;

// Both lists; a failure is shown in the card and never hides the rest of the tab.
export async function load() {
  try {
    const [inbox, edits] = await Promise.all([api("/peer/inbox"), api("/peer/edits")]);
    return { proposals: inbox.proposals, edits: edits.edits };
  } catch (error) {
    return { proposals: [], edits: [], problem: error.message || String(error) };
  }
}

const card = (id, title, ...children) => h("section", { class: "card pad stack ag-card", id }, h("h2", { class: "section-title" }, title), ...children);

export function cards(data) {
  if (!data) return null;
  return [proposalsCard(data), editsCard(data.edits)];
}

const historyButton = () => h("div", { class: "row" }, btn("기록 보기", () => hooks.audit(), { kind: "quiet small", glyph: "history",
  attrs: { "data-key": "in-audit" } }));

// --- 받은 제안 -------------------------------------------------------------------------------------

function proposalsCard({ proposals, problem }) {
  return card("sh-inbox-card", "받은 제안",
    problem && callout("warn", h("p", { class: "message" }, problem)),
    !proposals.length && h("p", { class: "help" }, "받은 제안이 없습니다."),
    h("ul", { class: "ag-list" }, proposals.map((p) => h("li", { class: "stack ag-pending" },
      h("div", { class: "ag-rowhead" }, h("b", null, p.name), h("span", null, nameOf(p)),
        h("span", { class: "chip" }, STATES[p.state] || p.state), h("span", { class: "small muted num" }, stamp(p.at))),
      p.message && h("p", { class: "small" }, p.message),
      p.stale && p.state === "waiting" && h("p", { class: "small ag-reason" }, STALE),
      p.state === "waiting" && h("div", { class: "row ag-actions" }, btn("열기", () => proposalDialog(p), { kind: "small",
        attrs: { "data-key": `in-open-${p.id}`, "aria-label": `${p.name} ${nameOf(p)} 열기` } }))))),
    historyButton());
}

// The difference from the text now, a box to adjust the proposed text before 적용, and 거절 with a reason.
function proposalDialog(p) {
  const body = h("div", { class: "stack" }, skeleton()), foot = h("div", { class: "row" });
  const text = h("textarea", { class: "input ag-write", id: "in-text", rows: "12", "data-key": "in-text" });
  const reason = h("input", { type: "text", class: "input", id: "in-reason", maxlength: "500", autocomplete: "off", "data-key": "in-reason" });
  const apply = h("button", { type: "submit", class: "btn primary", "data-key": "in-apply", disabled: true }, "적용");
  const decline = btn("거절", (e) => finish(e.currentTarget, () => api(`${inboxPath(p.id)}/decline`, "POST", { reason: reason.value.trim() }),
    "거절했습니다."), { attrs: { "data-key": "in-decline" } });
  let first = null;  // the proposed text as the box holds it
  let unlaid = false;  // the server could not lay it on the page (`note`): 적용 needs the box's text
  const dialog = openDialog({ title: `받은 제안 · ${nameOf(p)}`, wide: true, body, footer: [foot], onSubmit: () => finish(apply, async () => {
    try {
      await api(`${inboxPath(p.id)}/apply`, "POST", text.value === first && !unlaid ? {} : { text: text.value });
    } catch (error) {
      if (error.code === "changed") await show();  // the text moved since it was shown
      throw error;
    }
  }, "적용했습니다.") });
  fill(foot, btn("닫기", () => dialog.close(), { attrs: { autofocus: true } }), decline, apply);

  async function finish(button, work, words) {
    await busy(button, async () => {
      dialog.setError(null);
      await work();
      dialog.close();
      toast(words);
      hooks.changed();
    }).catch((error) => dialog.setError(error));
  }

  async function show() {
    const full = await api(inboxPath(p.id));
    const diff = await drawDiff({ before: full.current, after: full.proposed });
    unlaid = !!full.note;
    if (first === null || text.value === first) {  // an untouched box follows what would be written now
      text.value = full.proposed;
      first = text.value;
    }
    fill(body, h("p", { class: "small" }, `${full.name || p.name} · ${stamp(full.at || p.at)}`),
      full.message && h("p", null, full.message),
      full.current_sha && full.base_sha !== full.current_sha && callout("warn", h("p", { class: "message" }, STALE)),
      full.note && callout("warn", h("p", { class: "message" }, full.note)),
      h("div", { class: "ag-diff" }, diff),
      field("in-text", "적용할 글 (적용하기 전에 고칠 수 있습니다)", text),
      field("in-reason", "거절할 때 보낼 이유(선택)", reason));
    apply.disabled = false;
  }
  show().catch((error) => fill(body, errorCallout(error)));
}

// --- 다른 PC가 고친 문서 -----------------------------------------------------------------------------

async function undo(edit, button) {
  await busy(button, async () => {
    try {
      await api("/peer/edits/undo", "POST", { page: edit.page, sha: edit.sha });
    } catch (error) {
      if (error.code !== "changed") throw error;
      toast(CHANGED_AFTER, { ms: 6000 });
      openHistoryOf(edit.page);
      return;
    }
    toast("되돌렸습니다.");
    hooks.changed();
  }).catch(app.fail);
}

function editsCard(edits) {
  return card("sh-edits-card", "다른 PC가 고친 문서",
    !edits.length && h("p", { class: "help" }, "다른 PC가 고친 문서가 없습니다."),
    h("ul", { class: "ag-list" }, edits.map((edit) => h("li", { class: "row ag-actions" },
      h("span", { class: "grow small" }, `${edit.page} · ${subject(edit.name)} 고침`, h("span", { class: "muted num" }, ` · ${stamp(edit.at)}`)),
      edit.can_undo
        ? btn("되돌리기", (e) => undo(edit, e.currentTarget), { kind: "small", attrs: { "data-key": `in-undo-${edit.page}-${edit.sha}`,
          "aria-label": `${edit.page} ${subject(edit.name)} 고친 것 되돌리기` } })
        : btn("기록 보기", () => openHistoryOf(edit.page), { kind: "quiet small", attrs: { "data-key": `in-hist-${edit.page}-${edit.sha}`,
          "aria-label": `${edit.page} 기록 보기` } })))),
    historyButton());
}
