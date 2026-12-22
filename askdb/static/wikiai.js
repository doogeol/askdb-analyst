// "AI에게 시키기" (design wiki ai §3-§4, §13): the request, the job that runs while the person does anything else, its
// indicator, and the review of the proposal. The model only proposes: this file sends the request, shows what came
// back and hands it to the hooks of `wiki.js`. It calls no page, draft or tree route and touches no editor. The
// proposal is data: it becomes text nodes only.
import { h, btn, callout, copyText, fill, num, openDialog, scopeList, summary, switchControl, toast } from "./ui.js";
import { added, discardJob, jobById, jobList, onJobs, refreshJobs, registerKind, stateOf } from "./aijobs.js";
import { effortLabel } from "./models.js";
import { view as diffView } from "./diff.js";

// The answer mode of a request: 자동 decides by the request; 가벼운 is one call, 보통 writes several sections at once
// and checks them against each other, 깊은 also checks each section once.
const MODES = [["auto", "자동"], ["light", "가벼운"], ["normal", "보통"], ["deep", "깊은"]];
let nextMode = "";   // chosen with '바꾸기' on a finished request: the next request starts with it
const AUTO = "알아서 다하기";
const AUTO_HELP = "새 문서는 확인 없이 바로 만듭니다. 기존 문서 고치기는 제안으로 남아 검토를 기다립니다";
const PROMISE = "AI는 제안만 합니다. 적용을 눌러도 저장하기 전에는 문서가 바뀌지 않습니다.";
const COMPARED = "askdb가 계산한 비교입니다. 모델이 쓴 diff가 아닙니다.";
const EMPTY_NAME = "이름을 입력하세요.";
const EXAMPLES = {
  edit: "예: 이 내용을 표로 바꿔 줘 · 문장을 짧게 다듬어 줘 · 예외 조건을 목록으로 추가해 줘",
  new: "예: 환불 규칙을 정리한 문서를 만들어 줘",
};


const SENT = "AI에게 시켰습니다. 기다리는 동안 다른 일을 해도 됩니다.";
const GONE = "이미 처리했거나 없는 AI 제안입니다.";
const STALE = "시킨 뒤에 글이 바뀌어 적용할 수 없습니다. 제안을 복사하거나 다시 시키세요.";
const DELETED = "그 사이 문서가 없어져 적용할 수 없습니다. 휴지통에서 되살리거나 제안을 복사하세요.";

const CHAT_WORD = /대화|채팅|chat/i;   // a request about a conversation: it is offered to pick one before it is sent
const MERGE = "고른 참고 노트를 정리해 문서 하나를 새로 만들어 줘.";
let carry = null;  // {project, refs, chats, scope} of the request that is asked again

// --- the jobs: several at once, kept by the server (aijobs.js); one per page --------------------------------

let app = null, hooks = null, marked = "";
const drafts = new Map();   // "project|mode|path" -> the request typed in a dialog that was closed without sending

const jobUrl = (project, tail = "") => `${app.base(project)}/wiki/ai${tail}`;
const nameOf = (job) => job.title || (job.ask ? `새 노트 · ${job.ask.slice(0, 24)}${job.ask.length > 24 ? "…" : ""}` : "새 노트 초안");
const draftKey = (project, mode, path) => `${project}|${mode}|${path || ""}`;

export function initAssist(given, host) {
  app = given;
  hooks = host;
  registerKind("wiki", { name: nameOf, open: (job) => openJob(job),
    // a new note is saved by the server the moment it is written: the list shows it at once, in every window
    seen: (job) => { if (job.result?.saved) hooks.savedNote(job.project, job.result.saved.path); },
    arrived: (job) => {
      const saved = job.result?.saved;
      if (!saved) return false;
      toast(`새 노트를 저장했습니다: ${saved.title}`, { ms: 12000, action: { label: "열기", onclick: () => openJob(job) } });
      return true;
    } });
  onJobs(() => {
    const marks = JSON.stringify(jobList(app.state.id, "wiki").map((j) => [j.path, stateOf(j)]));
    if (marks !== marked) { marked = marks; hooks.changed(); }
  });
}

// A project was opened (or the page was loaded): its jobs, if it has any, are found again.
export function syncAssist(project) {
  if (project) refreshJobs(project);
}

export const refresh = (project) => refreshJobs(project);

const jobAt = (path) => jobList(app?.state.id, "wiki").find((j) => j.path && j.path === path) || null;

// What the tree and the page bar mark: "running", "ready", "failed" or "".
export function assistAt(path) {
  const job = jobAt(path);
  return job ? stateOf(job) : "";
}

// The page's own job (its proposal, or why it failed).
export function openJobAt(path) {
  const job = jobAt(path);
  if (job) openJob(job);
}

// The jobs of this project as the sidebar marks need them: [{path, state, since}], the note of a job being the page it
// works on or, for a new note, the page that was saved the moment it was written (until the person has seen it).
export function assistJobs() {
  return jobList(app?.state.id, "wiki").map((job) => ({ path: job.path || job.result?.saved?.path || "", state: stateOf(job),
    since: job.started_at || null })).filter((job) => job.path);
}

// '자동 → 깊게 · 바꾸기': what was chosen for the request, and another way for the next one.
function pickLine(job) {
  if (!job.pick) return null;
  const line = h("p", { class: "help wa-pick-line", title: job.pick.reason }, `답 방식: ${job.pick.label} · `);
  const choose = () => MODES.map(([value, word]) => btn(word, () => {
    nextMode = value;
    toast(`다음 요청은 '${word}' 방식으로 시킵니다`);
  }, { kind: "quiet small", attrs: { "data-key": `wa-mode-next-${value}` } }));
  const change = btn("바꾸기", () => { change.replaceWith(...choose()); }, { kind: "quiet small", attrs: { "data-key": "wa-mode-change" } });
  line.append(change);
  return line;
}

// The project of the job is opened first: its notes and its pages are what the review is drawn from.
async function reach(project) {
  if (app.state.id !== project) app.go("wiki", project);
  for (let n = 0; n < 200 && !(app.state.id === project && app.state.project); n++) {
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  return app.state.id === project;
}

export async function openJob(job) {
  if (!(await reach(job.project))) return;
  if (app.state.view !== "wiki") {   // the review is the wiki's: its page (or the wiki) is shown first
    if (job.path) hooks.open(job.path);
    else app.go("wiki", job.project);
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  await refreshJobs(job.project);
  const now = jobById(job.id);
  if (!now) { toast(GONE); return; }
  const state = stateOf(now);
  if (state === "ready" && now.result?.made) { madeNote(now); return; }  // 알아서 다하기: what it decided is read first
  if (state === "ready" && now.result?.saved) {   // already saved: opening it is seeing it
    hooks.open(now.result.saved.path);
    discardJob(now);
    return;
  }
  if (state === "ready") review(now);
  else if (state === "failed") failure(now);
  else if (now.path) hooks.open(now.path);
  else toast(`AI가 '${nameOf(now)}'을(를) 쓰는 중입니다. 끝나면 알려 드립니다.`);
}

function failure(job) {
  const dialog = openDialog({ title: "AI에게 시키기",
    body: callout("warn", h("p", { class: "message" }, job.error || "답을 받지 못했습니다.")),
    footer: [btn("지우기", () => { dialog.close(); discardJob(job); }, { attrs: { "data-key": "wa-drop" } }),
      job.code === "ai_not_ready" && btn("설정 열기", () => { dialog.close(); app.go("settings"); }),
      btn("다시 시키기", () => { dialog.close(); retry(job); }, { kind: "primary", attrs: { "data-key": "wa-again" } })] });
}

async function retry(job) {
  await discardJob(job);
  carry = { project: job.project, refs: job.refs || [], chats: job.chats || [], scope: job.scope || [] };
  if (app.state.id === job.project) await hooks.again(job);
}

// --- asking ------------------------------------------------------------------------------------------------

// opts: {app, mode: "edit"|"new", path, title, scopes: [{key, label, from, to}], base() -> the text now,
//        folders: [{value, text}], folder, ask}
export async function openAssist(opts) {
  const { mode } = opts;
  const project = app.state.id, turn = app.state.turn;
  const scopes = (opts.scopes || []).map((s) => ({ ...s, chars: s.to - s.from }));
  let chosen = scopes[0]?.key || "";          // the part, when there is one: it is offered first
  // what was typed in a dialog closed without sending comes back (a draft of the request)
  const keyOfDraft = draftKey(project, mode, opts.path);
  let ask = opts.ask || drafts.get(keyOfDraft) || "", folder = opts.folder ?? "";
  let evidence = mode === "new" && !!app.state.project?.warehouse.exists;
  let state = "opening", replace = false, closed = false, delivered = false, delegate = false;
  // the model, the sources and the reference notes of this request; nothing chosen is sent as nothing
  const again = carry?.project === project ? carry : null;
  carry = null;
  let catalog = null, cats = null, listed = null, talks = null, skipChat = false;
  let scope = again?.scope || [];
  const refs = new Set(again?.refs || []);
  const chatIds = new Set(again?.chats || []);
  let answerMode = nextMode || "auto";
  nextMode = "";
  const stored = app.pref("aiModel") || {};
  let model = stored.model || "", effort = stored.effort || "";

  const holder = h("div", { class: "wa" });
  const dialog = openDialog({ title: "AI에게 시키기", wide: true, body: [holder], footer: [h("span")],
    onSubmit: () => { if (state === "ask") start(); },
    onClose: () => {
      closed = true;
      if (!delivered && ask.trim()) drafts.set(keyOfDraft, ask);   // closable at any time: the request is kept
      else if (delivered) drafts.delete(keyOfDraft);
    } });
  const footer = dialog.form.querySelector("footer");
  const here = () => !closed && turn === app.state.turn;

  function show(next, body, buttons) {
    state = next;
    dialog.setError(null);
    fill(holder, body);
    fill(footer, buttons);
  }

  const shutButton = (word = "닫기") => btn(word, () => dialog.close(), { attrs: { "data-key": "wa-cancel" } });

  function settings() {
    return btn("설정 열기", () => { dialog.close(); app.go("settings"); }, { kind: "small", attrs: { "data-key": "wa-settings" } });
  }

  const scopeNow = () => scopes.find((s) => s.key === chosen) || null;

  const picks = () => (listed?.notes || []).filter((n) => refs.has(n.path) && n.path !== opts.path);
  const refChars = () => picks().reduce((sum, n) => sum + n.chars, 0);
  const talked = () => (talks?.chats || []).filter((c) => chatIds.has(c.id));
  const talkChars = () => talked().reduce((sum, c) => sum + c.chars, 0);
  // no limit on their size (long ones are read in chunks); only how many may be picked
  const tooMuch = () => (!!listed && picks().length > listed.most) || (!!talks && talked().length > talks.most);
  const request = () => ask.trim() || (mode === "new" && (picks().length || talked().length) ? MERGE : "");
  // the conversation the person came from: the one last open in the ask view, when it is still there
  const openChat = () => (talks?.chats || []).find((c) => c.id === app.state.cid) || null;

  // The models a question can choose from; one that has not passed the connection test is listed and cannot be taken.
  function modelFields(check) {
    if (!catalog?.supported || !catalog.models.length || catalog.backend === "claude_api" || (catalog.app && !catalog.app_efforts?.length)) {
      model = effort = "";
      return null;
    }
    const found = (id) => catalog.models.find((m) => m.id === id);
    const usable = (item) => item && (catalog.app || item.proven);
    if (model && !usable(found(model))) model = effort = "";
    const levels = h("select", { id: "wa-effort", "data-key": "wa-effort" });
    const keep = () => app.setPref("aiModel", { backend: catalog.backend, model, effort });
    const paint = () => {
      const variants = catalog.app_efforts || found(model || catalog.default.resolved)?.variants || [];
      if (!variants.includes(effort)) effort = "";
      fill(levels, h("option", { value: "", selected: !effort }, catalog.default_effort ? `설정 따르기 · ${effortLabel(catalog.default_effort)}` : "설정 따르기"),
        variants.map((v) => h("option", { value: v, selected: v === effort }, effortLabel(v))));
      levels.disabled = !variants.length;
    };
    levels.addEventListener("change", () => { effort = levels.value; keep(); });
    const usual = catalog.default.resolved ? `현재 설정 · ${catalog.default.resolved}` : "현재 설정";
    const select = h("select", { id: "wa-model", "data-key": "wa-model",
      onchange: (e) => { model = e.currentTarget.value; paint(); keep(); check(); } },
    h("option", { value: "", selected: !model }, usual),
    catalog.models.map((m) => h("option", { value: m.id, selected: m.id === model, disabled: !usable(m) },
      usable(m) ? m.id : `${m.id} — 확인 전`)));
    paint();
    return h("div", { class: "row wa-model" }, h("div", { class: "field" }, h("label", { for: "wa-model" }, "모델"), select),
      h("div", { class: "field" }, h("label", { for: "wa-effort" }, "추론 강도"), levels));
  }

  function modeField() {
    return h("fieldset", { class: "wa-scope" }, h("legend", null, "답 방식"),
      h("div", { class: "seg" }, MODES.map(([value, word]) => h("label", null,
        h("input", { type: "radio", name: "wa-mode", value, checked: value === answerMode, "data-key": `wa-mode-${value}`,
          onchange: () => { answerMode = value; } }), h("span", null, word)))));
  }

  function scopeField(check) {
    const names = [...(cats?.names || []), ...(cats?.wiki ? ["wiki"] : [])];
    if (!names.length) return null;
    const word = h("summary", null);
    const paint = () => { word.textContent = `자료 범위: ${scope.length ? `${num(scope.length)}개 고름` : "전체"}`; };
    const picker = scopeList(cats.categories, names, scope, { onchange: (ids) => { scope = ids; paint(); check(); } });
    scope = picker.ids();   // what was carried and is gone is dropped
    paint();
    return h("details", { class: "wa-pick", "data-key": "wa-scope-pick" }, word, picker.nodes,
      h("p", { class: "help" }, "고르면 고른 자료만 담은 사본에서 근거를 찾습니다. 다른 자료의 조각은 모델에게 가지 않습니다. "
        + "요청, 고칠 글, 참고 노트는 범위와 상관없이 보냅니다."));
  }

  // Other notes the model may read: by folder, with a search, a folder's box for all that is shown under it.
  function refField(check) {
    const notes = (listed?.notes || []).filter((n) => n.path !== opts.path);
    if (!notes.length) return null;
    const folderOf = (path) => path.slice(0, path.lastIndexOf("/"));
    const folders = [...new Set(notes.map((n) => folderOf(n.path)))].sort((a, b) => a.localeCompare(b));
    const rows = [], heads = [];
    const list = h("div", { class: "scope-list", role: "group", "aria-label": "참고 노트" });
    const word = h("summary", null), total = h("p", { class: "help", role: "status" });
    const under = (folder) => rows.filter((r) => !r.label.hidden && `${r.folder}/`.startsWith(`${folder}/`));
    const paint = () => {
      for (const r of rows) r.box.checked = refs.has(r.path);
      for (const head of heads) {
        const inside = under(head.folder), on = inside.filter((r) => refs.has(r.path)).length;
        head.box.checked = inside.length > 0 && on === inside.length;
        head.box.indeterminate = on > 0 && on < inside.length;
        head.label.hidden = !inside.length;
      }
      word.textContent = `참고 노트: ${picks().length ? `${num(picks().length)}개 · ${num(refChars())}자` : "없음"}`;
      total.textContent = `고른 노트 ${num(picks().length)}개 · ${num(refChars())}자`
        + (picks().length > listed.most ? ` — ${num(listed.most)}개까지 고를 수 있습니다. 몇 개를 빼세요.`
          : ". 길면 나눠 읽고 요청에 쓸 내용만 줄여 보내며, 자료 몇 개를 썼는지 결과에 적습니다. 비밀값은 가려서 보내며 참고 노트는 바뀌지 않습니다.");
      total.classList.toggle("wa-over", tooMuch());
      check();
    };
    const take = (path, on) => (on ? refs.add(path) : refs.delete(path));
    for (const folder of folders) {
      const box = h("input", { type: "checkbox", onchange: (e) => {
        for (const r of under(folder)) take(r.path, e.currentTarget.checked);
        paint();
      } });
      const head = { folder, box, label: h("label", { class: "check scope-head" }, box, h("span", null, folder || "위키")) };
      heads.push(head);
      list.append(head.label);
      for (const note of notes.filter((n) => folderOf(n.path) === folder)) {
        const tick = h("input", { type: "checkbox", value: note.path,
          onchange: (e) => { take(note.path, e.currentTarget.checked); paint(); } });
        const row = { folder, path: note.path, box: tick, text: `${note.title} ${note.path}`.toLowerCase(),
          label: h("label", { class: "check scope-d1" }, tick, h("span", null, `${note.title} · ${num(note.chars)}자`)) };
        rows.push(row);
        list.append(row.label);
      }
    }
    const search = h("input", { type: "search", class: "input", placeholder: "이름이나 폴더로 찾기",
      "aria-label": "참고 노트 찾기", autocomplete: "off", "data-key": "wa-ref-search" });
    search.addEventListener("input", () => {
      const wanted = search.value.trim().toLowerCase();
      for (const r of rows) r.label.hidden = !r.text.includes(wanted);
      paint();
    });
    search.addEventListener("keydown", (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === "Enter") e.preventDefault();
    });
    const node = h("details", { class: "wa-pick", "data-key": "wa-ref-pick", open: refs.size > 0 }, word, search, list, total);
    return { node, paint };
  }

  // Conversations the model may read: the one that was open first, then the others newest first.
  function chatField(check) {
    const all = talks?.chats || [];
    if (!all.length) return null;
    const rows = [];
    const list = h("div", { class: "scope-list", role: "group", "aria-label": "참고 대화" });
    const word = h("summary", null), total = h("p", { class: "help", role: "status" });
    const paint = () => {
      for (const r of rows) r.box.checked = chatIds.has(r.id);
      word.textContent = `참고 대화: ${talked().length ? `${num(talked().length)}개 · ${num(talkChars())}자` : "없음"}`;
      total.textContent = `고른 대화 ${num(talked().length)}개 · ${num(talkChars())}자`
        + (talked().length > talks.most ? ` — ${num(talks.most)}개까지 고를 수 있습니다. 몇 개를 빼세요.`
          : ". 긴 대화도 잘림 없이 나눠 읽고 요청에 쓸 내용만 줄여 보냅니다. 사진 내용과 키는 보내지 않습니다.");
      total.classList.toggle("wa-over", tooMuch());
      check();
    };
    const now = openChat();
    const ordered = now ? [now, ...all.filter((c) => c.id !== now.id)] : all;
    for (const chat of ordered) {
      const tick = h("input", { type: "checkbox", value: chat.id, "data-key": chat === now ? "wa-chat-now" : undefined,
        onchange: (e) => { if (e.currentTarget.checked) chatIds.add(chat.id); else chatIds.delete(chat.id); paint(); } });
      const label = `${chat === now ? "지금 열려 있는 대화 · " : ""}${chat.title}${chat.folder ? ` (${chat.folder})` : ""} · ${num(chat.chars)}자`;
      rows.push({ id: chat.id, box: tick });
      list.append(h("label", { class: "check scope-d1" }, tick, h("span", null, label)));
    }
    const node = h("details", { class: "wa-pick", "data-key": "wa-chat-pick", open: chatIds.size > 0 }, word, list, total);
    return { node, paint };
  }

  // A request about a conversation with none chosen: pick one (the open one, else the newest) or go on without.
  function chatOffer() {
    const all = talks?.chats || [];
    const first = openChat() || all[0];
    const select = h("select", { id: "wa-offer", "data-key": "wa-offer" },
      all.map((c) => h("option", { value: c.id, selected: c.id === first.id }, `${c.title} · ${num(c.chars)}자`)));
    show("offer", [callout("info", h("p", { class: "message" },
      "요청이 대화를 가리키는데 고른 대화가 없습니다. AI는 대화를 볼 수 없어 고르지 않으면 요약할 수 없다고 답합니다.")),
    h("div", { class: "field" }, h("label", { for: "wa-offer" }, "요약할 대화"), select)],
    [btn("돌아가기", () => asking(), { attrs: { "data-key": "wa-offer-back" } }),
      btn("대화 없이 시키기", () => { skipChat = true; start(); }, { attrs: { "data-key": "wa-offer-skip" } }),
      btn("이 대화로 시키기", () => { chatIds.add(select.value); start(); }, { kind: "primary", attrs: { "data-key": "wa-offer-go" } })]);
  }

  function sentence() {
    const found = evidence ? `, 요청으로 ${scope.length ? "고른 자료에서 " : ""}찾은 자료 조각(최대 5개)` : "";
    const part = scopeNow();
    const notes = (picks().length ? `, 참고 노트 ${num(picks().length)}개 ${num(refChars())}자` : "")
      + (talked().length ? `, 참고 대화 ${num(talked().length)}개 ${num(talkChars())}자(질문·답·SQL·참고한 파일 이름, 비밀값은 가림)` : "");
    const what = mode === "edit" ? `요청, 문서 제목, 고칠 글${part ? ` ${num(part.chars)}자` : ""}${found}${notes}`
      : `요청${found}${notes}`;
    const where = app.state.status?.ai?.destination;
    return `보내는 것: ${what}. 비밀값이 든 줄은 보내지 않습니다. ${where ? `${where} ` : ""}${PROMISE}`;
  }

  function asking(problem = "", code = "") {
    const ai = app.state.status?.ai;
    const close = shutButton("취소");
    if (!ai?.ready) {
      show("ask", [callout("warn", h("p", { class: "message" }, ai?.reason || "AI 연결을 확인하는 중입니다. 잠시 뒤에 다시 여세요.")),
        h("div", { class: "row" }, settings())], [close]);
      return;
    }
    const box = h("textarea", { class: "input wa-ask", id: "wa-ask", rows: "4", maxlength: "2000", "data-key": "wa-ask",
      placeholder: EXAMPLES[mode], "aria-describedby": "wa-sent" }, ask);
    const sent = h("p", { class: "help", id: "wa-sent" }, sentence());
    const go = h("button", { type: "submit", class: "btn primary", "data-key": "wa-go" }, "시키기");
    let sources = null;
    const check = () => {
      go.disabled = !request() || tooMuch();
      if (sources) sources.hidden = !evidence;
      sent.textContent = sentence();
    };
    const models = modelFields(check);
    sources = scopeField(check);
    const referred = refField(check);
    const talking = chatField(check);
    if (referred && mode === "new") box.placeholder = `${EXAMPLES.new} · 참고 노트를 고르고 비워 두면 하나로 정리합니다`;
    box.addEventListener("input", () => { ask = box.value; check(); });
    box.addEventListener("keydown", (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); if (!go.disabled) start(); }
    });
    const range = mode === "edit" && h("fieldset", { class: "wa-scope" }, h("legend", null, "범위"),
      h("div", { class: "seg" }, scopes.map((s) => h("label", null,
        h("input", { type: "radio", name: "wa-scope", value: s.key, checked: s.key === chosen, "data-key": `wa-scope-${s.key}`,
          onchange: () => { chosen = s.key; check(); } }),
        h("span", null, `${s.label} · ${num(s.chars)}자`)))));
    const where = mode === "new" && h("div", { class: "field" }, h("label", { for: "wa-where" }, "위치"),
      h("select", { id: "wa-where", "data-key": "wa-where", onchange: (e) => { folder = e.currentTarget.value; } },
        opts.folders.map((o) => h("option", { value: o.value, selected: o.value === folder }, o.text))));
    const warehouse = !!app.state.project?.warehouse.exists;
    const toggle = switchControl({ label: "자료에서 찾아 근거로 쓰기", key: "wa-evidence", checked: evidence, disabled: !warehouse,
      onchange: (next) => { evidence = next; check(); } });
    const autopilot = h("div", { class: "field" }, h("label", { class: "check" },
      h("input", { type: "checkbox", checked: delegate, "aria-describedby": "wa-auto-help", "data-key": "wa-autopilot",
        onchange: (e) => {
          delegate = e.currentTarget.checked;
          app.api("/api/autopilot", "PUT", { wiki: delegate }).catch(() => {});
        } }), AUTO), h("p", { class: "help", id: "wa-auto-help" }, AUTO_HELP));
    show("ask", [h("div", { class: "field" }, h("label", { for: "wa-ask" }, "무엇을 할까요?"), box), range, where, autopilot,
      toggle, !warehouse && h("p", { class: "help" }, "먼저 동기화하세요."), sources, referred?.node, talking?.node, modeField(),
      models, sent,
      code === "ai_not_ready" && h("div", { class: "row" }, settings())], [close, go]);
    if (problem) dialog.setError(new Error(problem));
    if (referred) referred.paint();
    if (talking) talking.paint();
    check();
    box.focus({ preventScroll: true });
  }

  // One job for a page: what runs, or waits for its review, on this same page is said before another is asked for.
  // New notes and other pages are never held back.
  function taken(job) {
    const name = `'${nameOf(job)}' ${job.mode === "new" ? "초안" : "문서"}`;
    if (job.running) {
      show("taken", [callout("info", h("p", { class: "message" },
        `AI가 지금 ${name} 작업을 하는 중입니다. 한 문서에는 한 번에 하나만 시킬 수 있습니다. `
        + "다른 문서나 새 노트는 지금 시킬 수 있고, 기다리는 동안 다른 일을 해도 됩니다.")), workerList(job)],
      [shutButton(), btn("중지", async () => { await stopJob(job); if (here()) asking(); },
        { glyph: "stop", attrs: { "data-key": "wa-stop" } })]);
    } else {
      show("taken", callout("info", h("p", { class: "message" },
        `${name}의 AI 제안이 아직 있습니다. 먼저 적용하거나 버리세요.`)),
      [shutButton(), btn("버리고 새로 시키기", () => { replace = true; asking(); }, { attrs: { "data-key": "wa-replace" } }),
        btn("제안 보기", () => { dialog.close(); openJob(job); }, { kind: "primary", attrs: { "data-key": "wa-see" } })]);
    }
  }

  function workerList(job) {
    const crew = job.progress?.workers;
    if (!crew) return null;
    return h("div", null, h("p", { class: "help", role: "status" }, crew.line),
      h("ul", { class: "wa-notices" }, (crew.items || []).map((item) => h("li", null,
        [item.label, item.state === "running" && item.role_word, item.state_word].filter(Boolean).join(" · ")))));
  }

  async function stopJob(job) {
    await discardJob(job);
    toast("AI를 중지했습니다.");
  }

  async function start() {
    if ((state !== "ask" && state !== "offer") || !request() || tooMuch()) return;
    const part = scopeNow();
    if (mode === "edit" && !part) return;
    const wanted = request();
    if (!talked().length && !skipChat && CHAT_WORD.test(wanted) && talks?.chats?.length) { chatOffer(); return; }
    const given = { mode, ask: wanted, evidence, autopilot: delegate, answer_mode: answerMode, ...(replace ? { replace: true } : {}),
      ...(model ? { model } : {}), ...(effort ? { effort } : {}), ...(evidence && scope.length ? { scope } : {}),
      ...(picks().length ? { refs: picks().map((n) => n.path) } : {}),
      ...(talked().length ? { chats: talked().map((c) => c.id) } : {}),
      ...(mode === "edit" ? { path: opts.path, base: opts.base(), from: part.from, to: part.to }
        : { folder, ...(opts.type === "mdx" ? { type: "mdx" } : {}) }) };
    show("sending", h("p", { class: "wa-wait" }, h("span", { class: "spin", "aria-hidden": "true" }),
      h("span", { role: "status" }, "보내는 중")), [shutButton()]);
    let reply;
    try {
      reply = await app.api(jobUrl(project), "POST", given);
    } catch (error) {
      if (!here()) { drafts.set(keyOfDraft, ask); toast(error.message, { ms: 8000 }); return; }
      if (error.code === "busy" || error.code === "waiting") {
        await refreshJobs(project);
        const job = (opts.path && jobAt(opts.path)) || null;
        if (here() && job && (job.running || job.result)) { taken(job); return; }
      }
      if (here()) asking(error.message, error.code);
      return;
    }
    // Closing the dialog now cancels nothing: the job is the indicator's.
    delivered = true;
    drafts.delete(keyOfDraft);
    added(project, { id: reply.id, kind: "wiki", autopilot: delegate, stage: evidence ? "search" : "model", mode,
      path: mode === "edit" ? opts.path : null, title: mode === "edit" ? opts.title : "", ask: wanted, folder,
      refs: given.refs || [], chats: given.chats || [], scope: given.scope || [], type: given.type || "md", target: mode === "edit" ? `wiki:${opts.path}` : null });
    dialog.close();
    toast(SENT);
  }

  show("opening", h("p", { class: "wa-wait" }, h("span", { class: "spin", "aria-hidden": "true" }),
    h("span", { role: "status" }, "연결을 확인하는 중")), [shutButton("취소")]);
  const quiet = (url) => app.api(url).catch(() => null);
  let pilot;
  [, , catalog, cats, listed, talks, pilot] = await Promise.all([refreshJobs(project), app.loadStatus().catch(() => {}),
    quiet("/api/models?purpose=wiki"), quiet(`${app.base(project)}/categories`), quiet(jobUrl(project, "/notes")), quiet(jobUrl(project, "/chats")),
    quiet("/api/autopilot")]);
  if (catalog && (stored.backend || catalog.app) && stored.backend !== catalog.backend) model = effort = "";
  delegate = pilot?.wiki === true;
  if (!here()) return;
  const job = mode === "edit" ? jobAt(opts.path) : null;
  if (job && (job.running || job.result)) taken(job);
  else asking();
}

// --- the proposal ---------------------------------------------------------------------------------------------

// The text the proposal was made for, against the text now. Only what changes no word of the person's is carried over:
// the line breaks at the end, and the `# title` line of a rename. Anything else is not applied.
function fitted(result, now) {
  if (now === result.base) return result;
  const bare = (v) => v.replace(/\n+$/, "");
  if (bare(now) === bare(result.base)) return { ...result, base: now, text: bare(result.text) + now.slice(bare(now).length) };
  const was = result.base.split("\n"), is = now.split("\n"), made = result.text.split("\n");
  const at = was.findIndex((line) => line.trim());
  if (at < 0 || was.length !== is.length || !was[at].startsWith("# ") || !is[at].startsWith("# ") || made[at] !== was[at]) return null;
  if (was.some((line, n) => n !== at && line !== is[n])) return null;
  made[at] = is[at];
  return { ...result, base: now, text: made.join("\n") };
}

// 알아서 다하기 made the note already: it is said so, and opened from here; its steps are folded.
function madeNote(job) {
  const made = job.result.made, log = Array.isArray(job.result.log) ? job.result.log : [];
  const dialog = openDialog({ title: "AI 작업 결과", wide: true, onClose: () => discardJob(job),
    body: [h("div", { class: "wa" }, callout("good", h("p", { class: "message" }, `새 문서를 만들었습니다: ${made.title || made.path}`)),
      log.length > 0 && h("details", { class: "ap-log" }, summary("단계 기록"), h("ol", null, log.map((line) => h("li", null, line)))))],
    footer: [btn("닫기", () => dialog.close(), { attrs: { "data-key": "wa-close" } }),
      btn("열기", () => { dialog.close(); hooks.open(made.path); }, { kind: "primary", attrs: { "data-key": "wa-open-made" } })] });
}

async function review(job) {
  if (job.result?.made) { madeNote(job); return; }
  const { project } = job, turn = app.state.turn;
  let result = job.result, problem = "", folders = null, title = result.title, folder = job.folder || "";
  const mode = result.mode;
  try {
    if (mode === "edit") {
      const now = await hooks.textNow(job.path);
      const made = fitted(result, now);
      if (made) result = made;
      else problem = STALE;
    } else {
      folders = await hooks.folders(job.folder);
      folder = folders.start;
    }
  } catch (error) {
    if (error.status !== 404) { toast(error.message); return; }
    problem = DELETED;
  }
  if (turn !== app.state.turn) return;

  const holder = h("div", { class: "wa" });
  const dialog = openDialog({ title: mode === "edit" ? `AI 제안 — ${nameOf(job)}` : "AI 제안 — 새 노트", wide: true,
    body: [holder], footer: [h("span")] });
  const footer = dialog.form.querySelector("footer");
  const show = (body, buttons) => { fill(holder, body); fill(footer, buttons); };
  const drop = () => { dialog.close(); discardJob(job); };

  function preview() {
    const node = h("div", { class: "wa-preview wk-prose", tabindex: "0", role: "region", "aria-label": "AI 제안 미리보기",
      "data-key": "wa-preview" }, hooks.render(job.path || "", result.text));
    for (const inner of node.querySelectorAll("button, a, input")) inner.setAttribute("tabindex", "-1");
    // read only: a link or a box in it leads nowhere
    node.addEventListener("click", (e) => {
      if (e.target.closest("button, a, input, label")) { e.preventDefault(); e.stopPropagation(); }
    }, true);
    return node;
  }

  function compared() {
    const patch = result.patch;
    if (!patch?.text) return [h("p", { class: "help" }, "차이가 커서 비교를 그리지 못했습니다."), preview()];
    return [h("p", { class: "help dv-prov" }, COMPARED),
      patch.note && h("p", { class: "help" }, patch.note),
      patch.truncated && h("p", { class: "help" }, "비교가 길어 앞부분만 보여 줍니다."),
      h("div", { class: "wa-diff", tabindex: "0", role: "region", "aria-label": "바뀐 곳" },
        diffView(patch.text, { mode: "unified", key: "wa-diff" }))];
  }

  function sentLine() {
    const sent = result.sent;
    const found = sent.snippets.map((s) => `${s.source}/${s.path} ${s.lines.replace("-", "–")}행${s.by === "meaning" ? " (뜻으로 찾음)" : ""}`);
    const parts = [`요청 ${num(sent.ask)}자`, mode === "edit" && `고칠 글 ${num(sent.scope)}자`,
      sent.refs && `참고 노트 ${num(sent.refs.length)}개 ${num(sent.ref_chars)}자: ${sent.refs.join(", ")}`,
      sent.chats && `참고 대화 ${num(sent.chats.length)}개 ${num(sent.chat_chars)}자: ${sent.chats.join(", ")}`,
      sent.material && `자료 ${num(sent.material.total)}개 중 ${num(sent.material.used)}개 사용`
        + (sent.material.digested ? " (길어서 나눠 읽고 줄여 보냄)" : ""),
      sent.sections && (mode === "edit" ? `${num(sent.sections)}부분으로 나눠 고침` : `${num(sent.sections)}개 섹션으로 나눠 씀`),
      sent.continued && `끊긴 답을 ${num(sent.continued)}번 이어 받음`,
      sent.sources && `자료 범위 ${sent.sources.join(", ")}`, sent.model && `모델 ${sent.model}`,
      found.length > 0 && `자료 조각 ${num(found.length)}개: ${found.join(", ")}`].filter(Boolean);
    return `보낸 것: ${parts.join(" · ")}${sent.destination ? `. ${sent.destination}` : ""}`;
  }

  function again() {
    dialog.close();
    retry(job);
  }

  function proposal() {
    const dropIt = btn("버리기", drop, { attrs: { "data-key": "wa-drop" } });
    const more = btn("다시 시키기", again, { attrs: { "data-key": "wa-again" } });
    const head = h("p", { class: "wa-head" }, h("span", null, result.summary || "요약 없음"),
      !result.unchanged && result.patch && h("span", { class: "wa-count mono" }, `+${num(result.patch.added)} −${num(result.patch.deleted)}`));
    const way = pickLine(job);
    if (result.unchanged) {
      show([head, way, callout("info", h("p", { class: "message" }, "바꿀 것이 없다고 답했습니다."))],
        [btn("닫기", drop, { attrs: { "data-key": "wa-close" } }), more]);
      more.focus({ preventScroll: true });
      return;
    }
    const notices = result.notices.length > 0 && callout("warn", h("ul", { class: "wa-notices" }, result.notices.map((n) =>
      h("li", null, n.text, n.code === "exists" && [" ", btn("버리고 그 문서 열기", () => { dialog.close(); hooks.open(n.path); },
        { kind: "quiet small", attrs: { "data-key": "wa-open" } })]))));
    const shown = h("div", { class: "wa-shown" });
    let tabs = null;
    if (mode === "edit") {
      const pick = (value) => fill(shown, value === "diff" ? compared() : preview());
      tabs = h("fieldset", { class: "wa-tabs" }, h("legend", { class: "sr" }, "제안 보기"),
        h("div", { class: "seg" }, [["diff", "바뀐 곳"], ["view", "미리보기"]].map(([value, word]) => h("label", null,
          h("input", { type: "radio", name: "wa-tab", value, checked: value === "diff", "data-key": `wa-tab-${value}`,
            onchange: () => pick(value) }), h("span", null, word)))));
      pick("diff");
    } else {
      fill(shown, preview());
    }
    const where = mode === "new" && folders && h("div", { class: "field" }, h("label", { for: "wa-where" }, "위치"),
      h("select", { id: "wa-where", "data-key": "wa-where", onchange: (e) => { folder = e.currentTarget.value; } },
        folders.options.map((o) => h("option", { value: o.value, selected: o.value === folder }, o.text))));
    const name = mode === "new" && h("div", { class: "field" }, h("label", { for: "wa-title" }, "제목"),
      h("input", { type: "text", id: "wa-title", maxlength: "120", autocomplete: "off", value: title, "data-key": "wa-title",
        oninput: (e) => { title = e.currentTarget.value; } }));
    const copy = btn("제안 복사", () => copyText(mode === "edit" ? result.now : result.text), { kind: "quiet",
      attrs: { "data-key": "wa-copy" } });
    const apply = btn("적용", async () => {
      if (mode === "new" && !title.trim()) { dialog.setError(new Error(EMPTY_NAME)); return; }
      apply.disabled = true;
      dialog.setError(null);
      const done = () => { dialog.close(); discardJob(job); };
      try {
        if (mode === "new") await hooks.create(result, { title, folder, type: job.type === "mdx" ? "mdx" : "md", close: done });
        else await hooks.apply(result, job.path, { close: done });
      } catch (error) {
        apply.disabled = false;
        dialog.setError(error);
      }
    }, { kind: "primary", attrs: { "data-key": "wa-apply" } });
    if (problem) apply.disabled = true;
    show([problem && callout("warn", h("p", { class: "message", role: "alert" }, problem)), head, way, notices, where, name,
      tabs, shown, h("p", { class: "help" }, sentLine()),
      mode === "edit" && h("p", { class: "help" }, "적용 전 글은 '이전 버전'에 남습니다.")], [dropIt, more, copy, apply]);
    // not on 적용: an Enter pressed for something else must not apply
    shown.querySelector("[tabindex]")?.focus({ preventScroll: true });
  }

  proposal();
}

// The next dialog of `openAssist` for this project starts with these references ticked (a note conversation's
// 이 답으로 노트 고치기 제안 ticks the conversation under 참고 대화).
export const carryOver = (project, given) => { carry = { project, refs: [], scope: [], chats: [], ...given }; };
