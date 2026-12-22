// "AI로 정리하기" of the conversation explorer: the model proposes folders and which conversations go in
// them; the person reviews it here (renames folders, unticks or moves conversations) and nothing moves until
// 적용 is pressed. The model reads titles and first questions only (the server builds that, at most 200).
import { h, icon, btn, busy, toast, openDialog } from "./ui.js";
import { added, discardJob, jobById, refreshJobs, registerKind, stateOf } from "./aijobs.js";

const MAX_NAME = 40;

const SENT = "AI에게 정리 제안을 시켰습니다. 기다리는 동안 다른 일을 해도 됩니다. 정리 중에 새로 만든 항목은 이번 정리에서 제외됩니다.";
const hows = new Map();   // target ("organize:chats", "organize:wiki") -> how its proposal is reviewed and applied

const defaults = (app) => {
  return {
    noun: "대화",
    target: "organize:chats",
    view: "ask",
    intro: "연결된 모델에 대화의 제목과 첫 질문만 보냅니다(최근 200개까지). 답변과 결과 데이터는 보내지 않습니다.",
    start: () => app.api(`${app.base()}/chats/organize`, "POST", { background: true }),
    apply: (plan) => {
      const { id, turn } = app.state;
      return app.mutateChats(() => {
        if (id !== app.state.id || turn !== app.state.turn) throw new Error("프로젝트가 바뀌어 정리를 중단했습니다.");
        return app.api(`${app.base(id)}/chats/organize/apply`, "POST", { folders: plan });
      });
    },
    undo: (done) => undo(app, app.base(), done),
    count: (done) => Object.keys(done.moved).length,
  };
};

// A screen says how the proposals of its tree are reviewed: a proposal that arrives after a reload or in another
// menu is opened with it. The jobs themselves are aijobs.js's (kind "organize").
export function registerOrganize(app, how = {}) {
  const full = { ...defaults(app), ...how };
  hows.set(full.target, full);
  registerKind("organize", { name: (job) => job.title || "AI 정리", open: (job) => openProposal(app, job) });
  return full;
}

async function openProposal(app, job) {
  const how = hows.get(job.target);
  if (!how) { toast("이 정리 제안은 이 화면에서 열 수 없습니다."); return; }
  if (app.state.id !== job.project) {
    app.go(how.view, job.project);
    for (let n = 0; n < 200 && app.state.id !== job.project; n++) await new Promise((resolve) => setTimeout(resolve, 50));
  }
  await refreshJobs(job.project);
  if (app.state.id !== job.project) return;
  const now = jobById(job.id);
  if (!now) { toast("이미 처리했거나 없는 정리 제안입니다."); return; }
  const state = stateOf(now);
  if (state === "running") { toast("AI가 정리를 제안하는 중입니다. 끝나면 알려 드립니다."); return; }
  if (state === "failed") {
    const dialog = openDialog({ title: "AI로 정리하기",
      body: h("p", { class: "message", role: "alert" }, now.error || "제안을 받지 못했습니다."),
      footer: [btn("지우기", () => { dialog.close(); discardJob(now); }), btn("닫기", () => dialog.close(), { kind: "primary" })] });
    return;
  }
  review(app, how, now.result, now);
}

// `how` replaces what is different for another kind of item (the wiki's notes): { noun, intro, target, view, start(),
// apply(plan), undo(done), count(done), entry?(item) }. The default is the conversations of the explorer. 제안 받기 sends the
// request and closes at once: the proposal is made in the background (aijobs.js), and nothing moves until 적용.
export function openOrganize(app, how = {}) {
  how = registerOrganize(app, how);
  const project = app.state.id, turn = app.state.turn;
  const ask = h("button", { type: "submit", class: "btn primary" }, "제안 받기");
  const dialog = openDialog({
    title: "AI로 정리하기",
    body: [
      h("p", null, how.intro),
      h("p", null, `모델은 폴더와 옮길 ${how.noun}를 제안만 합니다. 제안이 오면 알려 드리고, 고친 뒤 ‘적용’을 눌러야 ${how.noun}가 옮겨집니다. 적용한 직후에는 되돌릴 수 있습니다.`),
      h("p", { class: "help" }, `기다리는 동안 다른 일을 해도 됩니다. 제안을 받은 뒤에 만들거나 열어 둔 ${how.noun}는 옮기지 않습니다.`),
    ],
    footer: [btn("취소", () => dialog.close()), ask],
    onSubmit: () => {
      if (project !== app.state.id || turn !== app.state.turn) { dialog.close(); return; }
      busy(ask, () => how.start()).then((reply) => {
        added(project, { id: reply.id, kind: "organize", target: how.target, title: how.noun === "노트" ? "위키 노트 정리" : "대화 정리" });
        dialog.close();
        toast(SENT, { ms: 6000 });
      }, dialog.setError);
    },
  });
}

function review(app, how, proposal, job = null) {
  const { id, turn } = app.state;
  const current = () => app.state.id === id && app.state.turn === turn;
  if (!proposal.folders.length) {
    const dialog = openDialog({ title: "AI로 정리하기",
      body: h("p", null, `모델이 옮길 만한 묶음을 찾지 못했습니다. ${how.noun}가 더 쌓인 뒤 다시 해 보세요.`),
      footer: [btn("닫기", () => { dialog.close(); if (job) discardJob(job); }, { kind: "primary" })] });
    return;
  }
  const groups = proposal.folders.map((g) => ({ existing: g.existing, name: g.name, input: null }));
  const items = proposal.folders.flatMap((g, at) => g.chats.map((c) => ({ ...c, group: at, on: true })));
  const ok = h("button", { type: "submit", class: "btn primary" }, "적용");
  const list = h("div", { class: "org-groups" });
  const note = h("p", { class: "org-note" });

  const count = () => items.filter((i) => i.on).length;
  const tally = () => {
    ok.textContent = `적용 (${how.noun} ${count()}개)`;
    ok.disabled = count() === 0;
    note.textContent = `${how.noun} ${proposal.total}개를 살펴 ${proposal.moves}개의 이동을 제안했습니다.`;
    for (const [at, group] of groups.entries()) {
      const n = items.filter((i) => i.on && i.group === at).length;
      group.count.textContent = `${n}개`;
    }
  };
  const label = (at) => (groups[at].existing ? groups[at].name : groups[at].input?.value.trim() || groups[at].name);
  const relabel = () => {
    for (const option of list.querySelectorAll("option")) option.textContent = label(Number(option.value));
  };

  const chatRow = (item) => {
    const box = h("input", { type: "checkbox", checked: item.on, "aria-label": `${item.title} 옮기기`,
      onchange: () => { item.on = box.checked; tally(); } });
    const pick = h("select", { class: "org-to", "aria-label": `${item.title} 폴더`, "data-id": item.id,
      onchange: () => { item.group = Number(pick.value); draw(); list.querySelector(`select[data-id="${item.id}"]`)?.focus(); } },
    groups.map((_, at) => h("option", { value: String(at), selected: at === item.group }, label(at))));
    return h("li", { class: "org-chat" },
      h("label", { class: "org-main" }, box, icon("chat"),
        h("span", { class: "org-text" }, h("span", { class: "org-title" }, item.title),
          item.first && h("span", { class: "org-first" }, item.first))),
      pick);
  };

  const draw = () => {
    list.replaceChildren(...groups.map((group, at) => {
      if (!group.input) {
        group.input = group.existing ? null : h("input", { type: "text", class: "org-name", maxlength: String(MAX_NAME),
          value: group.name, autocomplete: "off", spellcheck: "false", "aria-label": "폴더 이름", oninput: relabel });
        group.count = h("span", { class: "org-n" });
      }
      const mine = items.filter((i) => i.group === at);
      return h("section", { class: "org-group" },
        h("div", { class: "org-head" }, icon("folder"),
          group.input || h("span", { class: "org-name org-existing" }, group.name),
          group.existing ? h("span", { class: "ex-here" }, "기존 폴더") : h("span", { class: "ex-here" }, "새 폴더"),
          group.count),
        mine.length ? h("ul", { class: "org-chats" }, mine.map(chatRow)) : h("p", { class: "org-empty" }, "대화가 없으면 폴더를 만들지 않습니다."));
    }));
    tally();
  };
  draw();

  const dialog = openDialog({
    title: "AI가 제안한 정리",
    wide: true,
    body: [h("p", { class: "org-lead" }, `아래는 제안일 뿐 아직 아무것도 옮기지 않았습니다. 폴더 이름을 고치고, 옮기지 않을 ${how.noun}는 체크를 끄고, 다른 폴더로 보낼 ${how.noun}는 오른쪽에서 고르세요.`),
      note, list],
    // 닫기 keeps the proposal (the indicator opens it again); 버리기 throws it away
    footer: [job && btn("버리기", () => { dialog.close(); discardJob(job); }), btn("닫기", () => dialog.close()), ok],
    onSubmit: () => {
      if (!current()) { dialog.close(); return; }
      const plan = [];
      for (const [at, group] of groups.entries()) {
        const chats = items.filter((i) => i.on && i.group === at).map((i) => (how.entry ? how.entry(i) : i.id));
        if (!chats.length) continue;
        const name = group.existing ? group.name : group.input.value.trim();
        if (!group.existing && (!name || [...name].length > MAX_NAME)) {
          group.input.setAttribute("aria-invalid", "true");
          group.input.focus();
          dialog.setError(`폴더 이름은 1~${MAX_NAME}자여야 합니다.`);
          return;
        }
        plan.push({ name, existing: group.existing, chats });
      }
      busy(ok, () => how.apply(plan)).then((done) => {
        if (!current()) return;
        dialog.close();
        if (job) discardJob(job);
        toast(`${how.noun} ${how.count(done)}개를 정리했습니다.`, { ms: 9000, action: { label: "되돌리기", onclick: () => current() && how.undo(done) } });
      }, dialog.setError);
    },
  });
}

// Every conversation back where it was; the folders this made are removed when they are empty again.
async function undo(app, base, done) {
  const turn = app.state.turn;
  const back = new Map();
  for (const [id, parent] of Object.entries(done.moved)) {
    if (!back.has(parent)) back.set(parent, []);
    back.get(parent).push(id);
  }
  try {
    await app.mutateChats(async () => {
      for (const [parent, ids] of back) {
        if (turn !== app.state.turn) return;
        await app.api(`${base}/chats/bulk`, "POST", { ids, parent });
      }
      if (turn === app.state.turn && done.created.length) await app.api(`${base}/chats/bulk-delete`, "POST", { ids: done.created });
    });
    if (turn === app.state.turn) toast("정리하기 전으로 되돌렸습니다.");
  } catch (error) {
    toast(error.message || String(error));
  }
}
