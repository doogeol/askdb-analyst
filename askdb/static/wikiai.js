// "AI에게 시키기" (design wiki ai §3-§4, §13): the request, the job that runs while the person does anything else, its
// indicator, and the review of the proposal. The model only proposes: this file sends the request, shows what came
// back and hands it to the hooks of `wiki.js`. It calls no page, draft or tree route and touches no editor. The
// proposal is data: it becomes text nodes only.
import { h, btn, callout, copyText, fill, icon, iconButton, num, openDialog, openMenu, scopeList, switchControl, toast } from "./ui.js";
import { effortLabel } from "./models.js";
import { view as diffView } from "./diff.js";

const POLL = 1500;
// What a running job says it is doing (the server's `stage`), and how far a long one is (`progress`: {sources, section,
// rest} as [done, of], each only while it applies): a long note is read in chunks, written section by section and a
// reply cut at the model's length is continued.
const STAGES = { queued: "AI 차례 대기", search: "AI 자료 찾는 중", sources: "AI 자료 읽는 중", outline: "AI 개요 쓰는 중",
  retry: "AI 다시 시도 중", rest: "AI 이어 받는 중" };
const PROMISE = "AI는 제안만 합니다. 적용을 눌러도 저장하기 전에는 문서가 바뀌지 않습니다.";
const COMPARED = "askdb가 계산한 비교입니다. 모델이 쓴 diff가 아닙니다.";
const EMPTY_NAME = "이름을 입력하세요.";
const EXAMPLES = {
  edit: "예: 이 내용을 표로 바꿔 줘 · 문장을 짧게 다듬어 줘 · 예외 조건을 목록으로 추가해 줘",
  new: "예: 환불 규칙을 정리한 문서를 만들어 줘",
};


const LOST_JOB = "앱이 다시 시작되어 AI 작업의 결과가 없습니다. 다시 시키세요.";
const SENT = "AI에게 시켰습니다. 기다리는 동안 다른 일을 해도 됩니다.";
const GONE = "이미 처리했거나 없는 AI 제안입니다.";
const STALE = "시킨 뒤에 글이 바뀌어 적용할 수 없습니다. 제안을 복사하거나 다시 시키세요.";
const DELETED = "그 사이 문서가 없어져 적용할 수 없습니다. 휴지통에서 되살리거나 제안을 복사하세요.";

const CHAT_WORD = /대화|채팅|chat/i;   // a request about a conversation: it is offered to pick one before it is sent
const MERGE = "고른 참고 노트를 정리해 문서 하나를 새로 만들어 줘.";
let carry = null;  // {project, refs, chats, scope} of the request that is asked again

// --- the jobs: one for a project, kept by the server; here is what it last said -----------------------------

let app = null, hooks = null, box = null, poller = null, ticker = null, drawn = "", swept = false, marked = "";
const jobs = new Map();   // project id -> {project, id, running, ..., lost}
const asked = new Map();  // project id -> how many times it was asked about: an older answer is dropped

const jobUrl = (project, tail = "") => `${app.base(project)}/wiki/ai${tail}`;
const nameOf = (job) => job.title || "새 노트 초안";
const reasonOf = (job) => (job.error || "이유를 알 수 없습니다.").split("\n")[0];
const stateOf = (job) => (job.lost ? "lost" : job.running ? "running" : job.result ? "ready" : "failed");
const bump = (project) => { asked.set(project, (asked.get(project) || 0) + 1); return asked.get(project); };

// Which job this browser is waiting for, per project: after a restart of askdb the server no longer knows it.
const known = () => ({ ...(app.pref("aiJobs") || {}) });
function remember(project, id) {
  const all = known();
  if ((all[project] || null) === (id || null)) return;
  if (id) all[project] = id;
  else delete all[project];
  app.setPref("aiJobs", all);
}

export function initAssist(given, host) {
  app = given;
  hooks = host;
  box = h("div", { id: "aijob", role: "region", "aria-label": "AI 작업", hidden: true });
  document.body.append(box);
  const back = () => { if (!document.hidden) for (const project of new Set([...jobs.keys(), app.state.id])) refresh(project); };
  document.addEventListener("visibilitychange", back);
  addEventListener("focus", back);
  new MutationObserver(() => { place(); }).observe(document.documentElement, { attributes: true, attributeFilter: ["data-mode"] });
}

// A project was opened (or the page was loaded): its job, if it has one, is found again.
export function syncAssist(project) {
  if (!project) return;
  if (!swept && app.state.status?.projects) {
    swept = true;
    for (const other of app.state.status.projects) if (other.id !== project) refresh(other.id);
  }
  paint();
  refresh(project);
}

export async function refresh(project) {
  if (!project || app.state.ended) return;
  const mine = bump(project);
  let now;
  try {
    now = await app.api(jobUrl(project));
  } catch (error) {
    if (error.status === 404 && asked.get(project) === mine) { jobs.delete(project); paint(); }
    schedule();
    return;
  }
  if (asked.get(project) !== mine) return;
  const before = jobs.get(project);
  if (!now.id) {
    const expected = before?.id || known()[project];
    remember(project, null);
    if (before?.lost) { /* said already, and kept until it is closed */ }
    else if (expected && !(now.gone || []).includes(expected)) {
      jobs.set(project, { project, id: expected, lost: true, title: before?.title || "" });
      toast(LOST_JOB, { ms: 8000 });
    } else jobs.delete(project);
  } else if (now.code === "stopped") {
    jobs.delete(project);
    remember(project, null);
  } else {
    const job = { ...now, project };
    jobs.set(project, job);
    remember(project, now.id);
    if (before?.running && before.id === now.id && !now.running) arrived(job);
  }
  paint();
  schedule();
}

function arrived(job) {
  const ready = !!job.result;
  toast(ready ? `AI 제안 도착: ${nameOf(job)}` : `AI 답을 받지 못했습니다: ${nameOf(job)} — ${reasonOf(job)}`,
    { ms: ready ? 8000 : 20000, action: { label: "보기", onclick: () => openJob(job.project) } });
}

function schedule() {
  clearTimeout(poller);
  const running = [...jobs.values()].filter((job) => job.running);
  if (running.length && !app.state.ended) poller = setTimeout(() => running.forEach((job) => refresh(job.project)), POLL);
}

async function discard(project, id) {
  bump(project);
  if (jobs.get(project)?.id === id) jobs.delete(project);
  remember(project, null);
  paint();
  try {
    await app.api(jobUrl(project, "/cancel"), "POST", { id });
  } catch (error) {
    toast(error.message);
  }
  app.announceJob(project);
  refresh(project);
}

async function stopJob(job) {
  await discard(job.project, job.id);
  toast("AI를 중지했습니다.");
}

// What the tree and the page bar mark: "running", "ready" or "".
export function assistAt(path) {
  const job = jobs.get(app?.state.id);
  if (!job || !job.path || job.path !== path) return "";
  return job.running ? "running" : job.result ? "ready" : "failed";
}

// --- the indicator ------------------------------------------------------------------------------------------

function place() {
  if (!box) return;
  const foot = app.state.mode === "app" ? null : document.getElementById("statusbar");
  if (foot) { if (box.parentNode !== foot) foot.insertBefore(box, foot.querySelector(".sb-tail")); }
  else if (box.parentNode !== document.body) document.body.append(box);
}

const clock = (since) => {
  const seconds = Math.max(0, Math.round((Date.now() - (Date.parse(since) || Date.now())) / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
};

function progressOf(job) {
  const { sources, section, rest } = job.progress || {};
  const of = (pair) => `${num(pair[0])}/${num(pair[1])}`;
  return [sources && `자료 읽는 중 ${of(sources)}`, section && `${of(section)} ${job.mode === "edit" ? "부분" : "섹션"}`,
    rest && `이어 쓰는 중 ${of(rest)}`].filter(Boolean).join(" · ");
}

function wordOf(job) {
  const state = stateOf(job);
  if (state === "running") {
    const more = progressOf(job);
    return more ? `AI ${more}` : STAGES[job.stage] || "AI 작성 중";
  }
  return state === "ready" ? "AI 제안 도착" : state === "lost" ? "AI 작업이 사라짐" : "AI 답을 받지 못함";
}

function rowOf(job) {
  const state = stateOf(job), here = job.project === app.state.id;
  const project = !here && app.state.status?.projects.find((p) => p.id === job.project);
  const title = [nameOf(job), project && (project.name || project.id)].filter(Boolean).join(" · ");
  const seconds = state === "running" && h("span", { class: "aj-time", "data-since": job.started_at, "aria-hidden": "true" });
  const main = h("button", { type: "button", class: "aj-main", "data-key": `aj-open-${job.project}`,
    "aria-label": `${wordOf(job)}: ${title}`,
    "data-tip": `${wordOf(job)}: ${title}${state === "failed" ? ` — ${reasonOf(job)}` : ""}`,
    onclick: (e) => {
      // the narrow rail shows the glyph only: what can be done is in a menu
      if (document.documentElement.hasAttribute("data-rail") && state === "running") {
        openMenu(e.currentTarget, [{ label: `${title} 열기`, icon: "doc", onSelect: () => openJob(job.project) },
          { label: "AI 중지", icon: "stop", onSelect: () => stopJob(job) }]);
      } else openJob(job.project);
    } },
  state === "running" ? h("span", { class: "spin", "aria-hidden": "true" }) : icon(state === "ready" ? "spark" : "warn", "s16"),
  h("span", { class: "aj-text" }, h("span", { class: "aj-word" }, wordOf(job), seconds), h("span", { class: "aj-title" }, title)));
  let side = null;
  if (state === "running") {
    side = iconButton("stop", "AI 중지", () => stopJob(job), { cls: "small aj-side" });
    side.setAttribute("data-key", `aj-stop-${job.project}`);
  } else if (state !== "ready") {
    side = iconButton("x", "지우기", () => discard(job.project, job.id), { cls: "small aj-side" });
    side.setAttribute("data-key", `aj-drop-${job.project}`);
  }
  return h("div", { class: "aj-row", "data-state": state }, main, side);
}

function tick() {
  for (const node of box.querySelectorAll(".aj-time")) node.textContent = ` · ${clock(node.dataset.since)}`;
}

function paint() {
  if (!box) return;
  const list = [...jobs.values()];
  const sig = JSON.stringify([app.state.id, list.map((j) => [j.project, j.id, stateOf(j), wordOf(j), nameOf(j)])]);
  if (sig !== drawn) {
    drawn = sig;
    fill(box, list.map(rowOf));
    box.hidden = !list.length;
  }
  place();
  tick();
  clearInterval(ticker);
  if (list.some((j) => j.running)) ticker = setInterval(tick, 1000);
  const marks = JSON.stringify(list.filter((j) => j.project === app.state.id).map((j) => [j.path, stateOf(j)]));
  if (marks !== marked) { marked = marks; hooks.changed(); }
}

// The project of the job is opened first: its notes and its pages are what the review is drawn from.
async function reach(project) {
  if (app.state.id !== project) app.go("wiki", project);
  for (let n = 0; n < 200 && !(app.state.id === project && app.state.project); n++) {
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  return app.state.id === project;
}

export async function openJob(project) {
  if (!(await reach(project))) return;
  await refresh(project);
  const job = jobs.get(project);
  if (!job) { toast(GONE); return; }
  const state = stateOf(job);
  if (state === "ready") review(job);
  else if (state === "failed") failure(job);
  else if (state === "lost") toast(LOST_JOB, { ms: 8000 });
  else if (job.path) hooks.open(job.path);
  else app.go("wiki", project);
}

function failure(job) {
  const dialog = openDialog({ title: "AI에게 시키기",
    body: callout("warn", h("p", { class: "message" }, job.error || "답을 받지 못했습니다.")),
    footer: [btn("지우기", () => { dialog.close(); discard(job.project, job.id); }, { attrs: { "data-key": "wa-drop" } }),
      job.code === "ai_not_ready" && btn("설정 열기", () => { dialog.close(); app.go("settings"); }),
      btn("다시 시키기", () => { dialog.close(); retry(job); }, { kind: "primary", attrs: { "data-key": "wa-again" } })] });
}

async function retry(job) {
  await discard(job.project, job.id);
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
  let ask = opts.ask || "", folder = opts.folder ?? "";
  let evidence = mode === "new" && !!app.state.project?.warehouse.exists;
  let state = "opening", replace = false, closed = false;
  // the model, the sources and the reference notes of this request; nothing chosen is sent as nothing
  const again = carry?.project === project ? carry : null;
  carry = null;
  let catalog = null, cats = null, listed = null, talks = null, skipChat = false;
  let scope = again?.scope || [];
  const refs = new Set(again?.refs || []);
  const chatIds = new Set(again?.chats || []);
  const stored = app.pref("aiModel") || {};
  let model = stored.model || "", effort = stored.effort || "";

  const holder = h("div", { class: "wa" });
  const dialog = openDialog({ title: "AI에게 시키기", wide: true, body: [holder], footer: [h("span")],
    onSubmit: () => { if (state === "ask") start(); }, onClose: () => { closed = true; } });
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
    const ai = app.state.status?.ai;
    if (!catalog?.supported || !catalog.models.length || catalog.backend === "claude_api" || ai?.app) {
      model = effort = "";
      return null;
    }
    const found = (id) => catalog.models.find((m) => m.id === id);
    if (model && !found(model)?.proven) model = effort = "";
    const levels = h("select", { id: "wa-effort", "data-key": "wa-effort" });
    const keep = () => app.setPref("aiModel", { model, effort });
    const paint = () => {
      const variants = found(model || catalog.default.resolved)?.variants || [];
      if (!variants.includes(effort)) effort = "";
      fill(levels, h("option", { value: "", selected: !effort }, "현재 설정"),
        variants.map((v) => h("option", { value: v, selected: v === effort }, effortLabel(v))));
      levels.disabled = !variants.length;
    };
    levels.addEventListener("change", () => { effort = levels.value; keep(); });
    const usual = catalog.default.resolved ? `현재 설정 · ${catalog.default.resolved}` : "현재 설정";
    const select = h("select", { id: "wa-model", "data-key": "wa-model",
      onchange: (e) => { model = e.currentTarget.value; paint(); keep(); check(); } },
    h("option", { value: "", selected: !model }, usual),
    catalog.models.map((m) => h("option", { value: m.id, selected: m.id === model, disabled: !m.proven },
      m.proven ? m.id : `${m.id} — 확인 전`)));
    paint();
    return h("div", { class: "row wa-model" }, h("div", { class: "field" }, h("label", { for: "wa-model" }, "모델"), select),
      h("div", { class: "field" }, h("label", { for: "wa-effort" }, "추론 강도"), levels));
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
    show("ask", [h("div", { class: "field" }, h("label", { for: "wa-ask" }, "무엇을 할까요?"), box), range, where,
      toggle, !warehouse && h("p", { class: "help" }, "먼저 동기화하세요."), sources, referred?.node, talking?.node, models, sent,
      code === "ai_not_ready" && h("div", { class: "row" }, settings())], [close, go]);
    if (problem) dialog.setError(new Error(problem));
    if (referred) referred.paint();
    if (talking) talking.paint();
    check();
    box.focus({ preventScroll: true });
  }

  // One job for a project: what runs, or waits for its review, is said before another is asked for.
  function taken(job) {
    const name = `'${nameOf(job)}' ${job.mode === "new" ? "초안" : "문서"}`;
    if (job.running) {
      show("taken", callout("info", h("p", { class: "message" },
        `AI가 지금 ${name} 작업을 하는 중입니다. 프로젝트마다 한 번에 하나만 시킬 수 있습니다.`)),
      [shutButton(), btn("중지", async () => { await stopJob(job); if (here()) asking(); },
        { glyph: "stop", attrs: { "data-key": "wa-stop" } })]);
    } else {
      show("taken", callout("info", h("p", { class: "message" },
        `${name}의 AI 제안이 아직 있습니다. 먼저 적용하거나 버리세요.`)),
      [shutButton(), btn("버리고 새로 시키기", () => { replace = true; asking(); }, { attrs: { "data-key": "wa-replace" } }),
        btn("제안 보기", () => { dialog.close(); openJob(project); }, { kind: "primary", attrs: { "data-key": "wa-see" } })]);
    }
  }

  async function start() {
    if ((state !== "ask" && state !== "offer") || !request() || tooMuch()) return;
    const part = scopeNow();
    if (mode === "edit" && !part) return;
    const wanted = request();
    if (!talked().length && !skipChat && CHAT_WORD.test(wanted) && talks?.chats?.length) { chatOffer(); return; }
    const given = { mode, ask: wanted, evidence, ...(replace ? { replace: true } : {}),
      ...(model ? { model } : {}), ...(effort ? { effort } : {}), ...(evidence && scope.length ? { scope } : {}),
      ...(picks().length ? { refs: picks().map((n) => n.path) } : {}),
      ...(talked().length ? { chats: talked().map((c) => c.id) } : {}),
      ...(mode === "edit" ? { path: opts.path, base: opts.base(), from: part.from, to: part.to } : { folder }) };
    show("sending", h("p", { class: "wa-wait" }, h("span", { class: "spin", "aria-hidden": "true" }),
      h("span", { role: "status" }, "보내는 중")), [shutButton()]);
    bump(project);
    let reply;
    try {
      reply = await app.api(jobUrl(project), "POST", given);
    } catch (error) {
      if (!here()) { toast(error.message, { ms: 8000 }); return; }
      if (error.code === "busy" || error.code === "waiting") {
        await refresh(project);
        const job = jobs.get(project);
        if (here() && job && (job.running || job.result)) { taken(job); return; }
      }
      if (here()) asking(error.message, error.code);
      return;
    }
    // Closing the dialog now cancels nothing: the job is the indicator's.
    bump(project);
    jobs.set(project, { project, id: reply.id, running: true, stage: evidence ? "search" : "model", mode,
      path: mode === "edit" ? opts.path : null, title: mode === "edit" ? opts.title : "", ask: wanted, folder,
      refs: given.refs || [], chats: given.chats || [], scope: given.scope || [],
      started_at: new Date().toISOString() });
    remember(project, reply.id);
    paint();
    schedule();
    app.announceJob(project);
    dialog.close();
    toast(SENT);
  }

  show("opening", h("p", { class: "wa-wait" }, h("span", { class: "spin", "aria-hidden": "true" }),
    h("span", { role: "status" }, "연결을 확인하는 중")), [shutButton("취소")]);
  const quiet = (url) => app.api(url).catch(() => null);
  [, , catalog, cats, listed, talks] = await Promise.all([refresh(project), app.loadStatus().catch(() => {}),
    quiet("/api/models"), quiet(`${app.base(project)}/categories`), quiet(jobUrl(project, "/notes")), quiet(jobUrl(project, "/chats"))]);
  if (!here()) return;
  const job = jobs.get(project);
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

async function review(job) {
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
  const drop = () => { dialog.close(); discard(project, job.id); };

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
    if (result.unchanged) {
      show([head, callout("info", h("p", { class: "message" }, "바꿀 것이 없다고 답했습니다."))],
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
      const done = () => { dialog.close(); discard(project, job.id); };
      try {
        if (mode === "new") await hooks.create(result, { title, folder, close: done });
        else await hooks.apply(result, job.path, { close: done });
      } catch (error) {
        apply.disabled = false;
        dialog.setError(error);
      }
    }, { kind: "primary", attrs: { "data-key": "wa-apply" } });
    if (problem) apply.disabled = true;
    show([problem && callout("warn", h("p", { class: "message", role: "alert" }, problem)), head, notices, where, name,
      tabs, shown, h("p", { class: "help" }, sentLine()),
      mode === "edit" && h("p", { class: "help" }, "적용 전 글은 '이전 버전'에 남습니다.")], [dropIt, more, copy, apply]);
    // not on 적용: an Enter pressed for something else must not apply
    shown.querySelector("[tabindex]")?.focus({ preventScroll: true });
  }

  proposal();
}
