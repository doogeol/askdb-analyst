// What the mind map asks of the server and of the rest of the page (design mindmap §12.4, §12.5, §9): the
// 마인드맵 만들기 dialog, the watch over the jobs (a map is made in the server while the person does other things),
// 다시 만들기 and 이 노드 더 자세히, 이 주제로 질문하기, 이 가지를 노트로, and opening a source.
import { h, btn, openDialog, toast, callout } from "./ui.js";
import * as ask from "./ask.js";
import * as files from "./files.js";
import { registerKind } from "./aijobs.js";

let app = null, host = {};
const B = (given = app) => `${given.base()}/mindmap`;
const say = (error) => error?.message || String(error);

// --- the watch over the jobs ------------------------------------------------------------------------------------

const tracked = new Map();   // "project/id" -> the job as last seen
const told = new Set();
const listeners = new Set();
let timer = null;

export const subscribe = (fn) => { listeners.add(fn); return () => listeners.delete(fn); };

export function init(given, hooks = {}) {
  app = given;
  host = hooks;
  addEventListener("hashchange", () => setTimeout(check, 50));
  setTimeout(check, 50);
  // The server lists a map being built with the other AI jobs: the status bar, the job list and the busy marks show it.
  // This module's own watch tells of the end (a toast with 열기), so the list's toast is left out (`arrived`).
  registerKind("mindmap", {
    name: (job) => job.title || "마인드맵",
    word: (job) => (job.mm === "build" ? "마인드맵 만드는 중" : job.mm === "expand" ? "가지 뽑는 중" : "마인드맵 다시 만드는 중"),
    arrived: () => true,
    open: (job) => {
      const path = job.result?.saved?.path || job.path;
      if (path) openNote(app.state.id, path);
    },
  });
}

// Once, on entering the wiki or a chat: jobs that run are watched.
export function check() {
  if (!app?.state?.id || !app.FEATURES?.wiki || !["wiki", "ask"].includes(app.state.view)) return;
  tick();
}

const keyOf = (project, id) => `${project}/${id}`;

function track(id) {
  tracked.set(keyOf(app.state.id, id), { id, project: app.state.id });
  tick();
}

async function tick() {
  clearTimeout(timer);
  timer = null;
  const project = app?.state?.id;
  if (!project || app.state.ended) return;
  let got;
  try {
    got = await app.api(`${B()}/jobs`);
  } catch {
    if (tracked.size) timer = setTimeout(tick, 5000);
    return;
  }
  const list = got.jobs || [];
  const present = new Set(list.map((j) => keyOf(project, j.id)));
  for (const job of list) {
    const key = keyOf(project, job.id);
    if (job.running) { tracked.set(key, { ...job, project }); continue; }
    if (!tracked.has(key) || told.has(key)) continue;   // ended before this page was watching
    told.add(key);
    tracked.delete(key);
    ended(job, project);
  }
  for (const key of [...tracked.keys()]) if (key.startsWith(`${project}/`) && !present.has(key)) tracked.delete(key);
  if ([...tracked.keys()].some((key) => key.startsWith(`${project}/`))) timer = setTimeout(tick, 2000);
}

const openNote = (project, path) => app.go("wiki", project, { rest: path.split("/") });

function ended(job, project) {
  if (project !== app.state.id) return;
  if (job.code === "stopped") return;
  if (job.error && !job.proposal && !job.saved) { toast(`마인드맵을 만들지 못했습니다: ${job.error}`, { ms: 9000 }); return; }
  if (job.kind === "build") {
    if (job.saved) {
      toast(`'${job.title}' 마인드맵을 만들었습니다`, { action: { label: "열기", onclick: () => openNote(project, job.saved.path) } });
      host.reload?.();
    } else if (job.proposal) {
      toast("마인드맵을 만들었지만 저장하지 못했습니다", { ms: 10000, action: { label: "위키에 저장", onclick: () => saveBuilt(job) } });
    }
    return;
  }
  if (job.proposal) {
    let taken = false;
    for (const fn of listeners) { fn(job); taken = true; }
    if (!taken) toast("마인드맵 제안을 만들었습니다. 지도에서 확인하세요.", { ms: 8000 });
  }
}

async function saveBuilt(job) {
  try {
    const got = await apply(app, job.id, { title: job.title });
    toast(`'${job.title}' 마인드맵을 저장했습니다`, { action: { label: "열기", onclick: () => openNote(app.state.id, got.path) } });
    host.reload?.();
  } catch (error) {
    toast(say(error), { ms: 8000 });
  }
}

// --- jobs of one map --------------------------------------------------------------------------------------------

export const apply = (given, id, body) => given.api(`${B(given)}/jobs/${encodeURIComponent(id)}/apply`, "POST", body);
export const discard = (given, id) => given.api(`${B(given)}/jobs/${encodeURIComponent(id)}/discard`, "POST", {});
export const jobTree = (given, id) => given.api(`${B(given)}/jobs/${encodeURIComponent(id)}`);

// The newest job of this map that waits for a press (a proposal), or null.
export async function waiting(given, path, n) {
  const got = await given.api(`${B(given)}/jobs`);
  return (got.jobs || []).find((j) => j.proposal && !j.running && ["rebuild", "expand"].includes(j.kind)
    && j.target && j.target.path === path && (j.target.n || 0) === (n || 0)) || null;
}

async function start(body, words) {
  const got = await app.api(`${B()}/jobs`, "POST", body);
  toast(words);
  track(got.id);
  return got.id;
}

export function startRebuild(given, target) {
  app = given || app;
  return start({ kind: "rebuild", target }, "마인드맵을 다시 만드는 중입니다. 다른 일을 해도 됩니다.");
}

export function startExpand(given, target, node) {
  app = given || app;
  return start({ kind: "expand", target, node }, "하위 가지를 뽑는 중입니다. 다른 일을 해도 됩니다.");
}

// --- 마인드맵 만들기 (§12.4) --------------------------------------------------------------------------------------

const WHAT = {
  notes: (o) => (o.paths.length === 1 ? "노트 1개" : `노트 ${o.paths.length}개`),
  folder: (o) => `폴더 '${o.path.split("/").pop()}'의 노트`,
  wiki: () => "위키 전체",
  chat: () => "이 대화",
  answer: () => "이 답",
};

// origin: the `from` of §2; defaults: {what, title}
export function createFrom(given, origin, defaults = {}) {
  app = given || app;
  const what = defaults.what || (WHAT[origin.type]?.(origin) ?? "이 자료");
  const title = h("input", { type: "text", class: "input", maxlength: "120", autocomplete: "off", "data-key": "mm-new-title" });
  title.value = defaults.title || "";
  const folder = h("input", { type: "text", class: "input", maxlength: "200", autocomplete: "off", "data-key": "mm-new-folder" });
  folder.value = "마인드맵";
  const field = (label, control) => h("label", { class: "field" }, h("span", { class: "label" }, label), control);
  const reason = h("div", { class: "mm-reason" });
  let delegate = false;   // 알아서 다하기 (settings: wiki): the log of the job says what it decided
  app.api("/api/autopilot").then((got) => { delegate = got?.wiki === true; auto.checked = delegate; }).catch(() => {});
  const auto = h("input", { type: "checkbox", "data-key": "mm-new-autopilot", "aria-describedby": "mm-auto-help",
    onchange: (e) => { delegate = e.currentTarget.checked; app.api("/api/autopilot", "PUT", { wiki: delegate }).catch(() => {}); } });
  const make = h("button", { type: "submit", class: "btn primary", "data-key": "mm-new-make" }, "만들기");
  const plain = btn("제목만으로 만들기", () => run(true), { attrs: { "data-key": "mm-new-outline" } });
  const dialog = openDialog({
    title: "마인드맵 만들기",
    body: [h("p", null, `${what}에서 가지를 뽑습니다.`), field("제목", title), field("저장할 폴더", folder), reason,
      h("label", { class: "check" }, auto, "알아서 다하기"),
      h("p", { class: "help", id: "mm-auto-help" }, "전체 위임: 확인 없이 끝까지 진행하고, 정한 것은 작업 기록에 남깁니다. 이미 있는 지도를 고치는 일은 제안으로 남습니다."),
      h("p", { class: "help" }, "제목만으로 만들기: AI 없이 소제목과 링크로 바로 만듭니다.")],
    footer: [btn("취소", () => dialog.close()), plain, make],
    onSubmit: () => run(false),
  });
  async function run(outline) {
    const body = { kind: "build", from: origin, folder: folder.value.trim() || "마인드맵", ...(title.value.trim() ? { title: title.value.trim() } : {}),
      ...(outline ? { outline: true } : {}), ...(delegate && !outline ? { autopilot: true } : {}) };
    try {
      const got = await app.api(`${B()}/jobs`, "POST", body);
      dialog.close();
      toast("마인드맵을 만드는 중입니다. 다른 일을 해도 됩니다.");
      track(got.id);
    } catch (error) {
      if (error.code === "ai_not_ready") {
        reason.replaceChildren(callout("warn", h("p", null, say(error))));
        make.classList.remove("primary");
        plain.classList.add("primary");
        plain.focus();
      } else {
        dialog.setError(error);
      }
    }
  }
  return dialog;
}

// --- 이 주제로 질문하기, 이 가지를 노트로, 위키에 저장 -------------------------------------------------------------

export function askAbout(given, { path, n, node, route, chat }) {
  app = given || app;
  const question = `'${route.join(" › ")}'에 대해 자세히 설명해 줘.`;
  if (path) ask.prefill(question, { mindmap: { path, n: n || 0, node } });
  else ask.prefill(question, { here: !!chat });
}

const tellNote = (got) => toast(`'${got.title}' 노트를 만들었습니다`, { action: { label: "열기", onclick: () => openNote(app.state.id, got.path) } });

export async function nodeToNote(given, { path, n, source, node }) {
  app = given || app;
  try {
    const got = await app.api(`${B()}/outline`, "POST", path ? { path, n: n || 0, node } : { source, node });
    tellNote(got);
    host.reload?.();
  } catch (error) {
    if (error.status === 409 && error.reply?.path) {
      toast(say(error), { ms: 8000, action: { label: "열기", onclick: () => openNote(app.state.id, error.reply.path) } });
    } else toast(say(error), { ms: 8000 });
  }
}

export async function saveSource(given, source, title) {
  app = given || app;
  try {
    const got = await app.api(`${B()}/note`, "POST", { title, source });
    tellNote(got);
    host.reload?.();
  } catch (error) {
    toast(say(error), { ms: 8000 });
  }
}

// --- opening a source (one function: the dock branch will point it at its panel) ---------------------------------

export function sourceLabel(src) {
  if (src.kind === "page") return `${src.title || (src.path.split("/").pop() || src.path).replace(/\.md$/, "")}${src.heading ? ` › ${src.heading}` : ""}`;
  if (src.kind === "chat") return `대화: ${src.title || src.cid}`;
  return `${src.source}/${src.path}`;
}

export function openSource(given, src) {
  app = given || app;
  if (src.kind === "page") { openNote(app.state.id, src.path); return; }
  if (src.kind === "chat") { app.openChat(src.cid, src.eid ? { entry: src.eid } : {}); return; }
  const [from, to] = /^(\d+)(?:-(\d+))?$/.exec(src.lines || "")?.slice(1).map(Number) || [];
  files.openPanel({ source: src.source, path: src.path, from: from || null, to: to || null });
}
