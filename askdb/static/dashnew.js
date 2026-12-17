// Making a dashboard (design-dashboard-tree §3): the 새 대시보드 dialog with its templates, AI에게 시키기
// (describe, review, then write) and the dialog that pins an object of an answer onto a dashboard.
// The server keeps and runs every SQL; the review dialog only shows what the model proposed.
import { h, fill, btn, busy, openDialog, toast, num, codeBlock, callout } from "./ui.js";
import { added, discardJob, jobById, refreshJobs, registerKind, stateOf } from "./aijobs.js";

const EMPTY = "이름을 적어 주세요.";
const TEMPLATE_WORDS = {
  blank: "카드 없이 시작합니다",
  metrics: "숫자 4칸과 차트 1칸",
  overview: "차트, 표, 제목 글",
  weekly: "제목, 숫자 3칸, 차트, 표, 메모",
  apps: "제목, 웹 앱 2칸, 링크",
};
const KIND_WORD = { query: "조회", text: "글", slot: "빈 칸" };
const VIEW_WORD = { number: "숫자", chart: "차트", table: "표" };
const field = (label, input, id) => h("div", { class: "field" }, h("label", { for: id }, label), input);

const listeners = new Set();
// The tree repaints when something was made or pinned from elsewhere (a chat answer).
export const onChange = (fn) => { listeners.add(fn); };
const changed = () => { for (const fn of listeners) fn(); };

const dash = (app, rest = "") => `${app.base()}/dash${rest}`;
let seq = 0;
const uid = (name) => `dn-${name}-${++seq}`;

// Every folder a dashboard can go to, as options: the top first, a level shown by indentation.
export function folderOptions(data, chosen = "") {
  const list = [...(data?.folders || [])].sort((a, b) => a.path.localeCompare(b.path, "ko"));
  return [h("option", { value: "", selected: chosen === "" }, "맨 위"),
    list.map((f) => h("option", { value: f.path, selected: f.path === chosen },
      `${"  ".repeat(Math.max(0, (f.depth || 1) - 1))}${f.name}`))];
}

// --- 새 대시보드 ---------------------------------------------------------------------------------

// ctx: {app, data(), reload(), open(id)}
export function newDashboard(ctx, { folder = "", title = "" } = {}) {
  const { app } = ctx;
  const data = ctx.data();
  const templates = data?.templates?.length ? data.templates : [{ id: "blank", title: "빈 대시보드", cards: 0 }];
  const name = uid("title"), where = uid("where");
  const input = h("input", { type: "text", id: name, maxlength: "120", autocomplete: "off", value: title, autofocus: true,
    "data-key": "dn-title" });
  const select = h("select", { id: where, "data-key": "dn-where" }, folderOptions(data, folder));
  const group = uid("tpl");
  const radios = templates.map((t, i) => h("label", { class: "dt-tpl" },
    h("input", { type: "radio", name: group, value: t.id, checked: i === 0, "data-key": `dn-tpl ${t.id}` }),
    h("span", { class: "dt-tplname" }, t.title),
    h("span", { class: "help" }, TEMPLATE_WORDS[t.id] || (t.cards ? `카드 ${num(t.cards)}장` : ""))));
  const ok = h("button", { type: "submit", class: "btn primary", "data-key": "dn-ok" }, "만들기");
  const ai = btn("AI에게 시키기", () => {
    const keep = { folder: select.value, ask: input.value.trim() };
    dialog.close();
    queueMicrotask(() => aiDashboard(ctx, keep));
  }, { kind: "quiet", glyph: "spark", attrs: { "data-key": "dn-ai" } });
  const dialog = openDialog({
    title: "새 대시보드",
    body: [field("이름", input, name), field("위치", select, where),
      h("fieldset", { class: "dt-tpls" }, h("legend", null, "처음 모양"), radios),
      h("p", { class: "help" }, "빈 칸은 나중에 대화의 답으로 채웁니다.")],
    footer: [ai, btn("취소", () => dialog.close()), ok],
    onSubmit: () => {
      if (!input.value.trim()) { dialog.setError(new Error(EMPTY)); input.focus(); return; }
      busy(ok, async () => {
        dialog.setError(null);
        const template = radios.map((r) => r.querySelector("input")).find((i) => i.checked)?.value || "blank";
        const made = await app.api(dash(app, "/new"), "POST", { folder: select.value, title: input.value.trim(), template });
        dialog.close();
        await ctx.reload();
        ctx.open(made.id);
        toast("대시보드를 만들었습니다");
        changed();
      }).catch((error) => dialog.setError(error));
    },
  });
  return dialog;
}

// --- AI에게 시키기 -------------------------------------------------------------------------------
// The request is sent and the dialog closes at once: the proposal is made in the background (a job of aijobs.js,
// several at once), and a toast says when it is there. Nothing is made until 만들기 in its review. What was typed in a
// dialog closed without sending is kept as a draft and comes back when it is opened again.

const SENT = "AI에게 시켰습니다. 기다리는 동안 다른 일을 해도 됩니다. 제안이 오면 알려 드립니다.";
const drafts = new Map();   // project -> { ask, folder } of a dialog closed without sending
let host = null;            // the dashboard screen's context, for a proposal that arrives in another menu

export function registerDashAi(ctx) {
  host = ctx;
  registerKind("dash", { name: (job) => job.title || "새 대시보드", word: () => "AI 대시보드 쓰는 중", open: (job) => openJob(job) });
}

export function aiDashboard(ctx, { folder = "", ask = "" } = {}) {
  const { app } = ctx;
  const data = ctx.data();
  const project = app.state.id;
  const kept = drafts.get(project);
  const area = uid("ask"), where = uid("where");
  const text = h("textarea", { id: area, rows: "5", maxlength: "2000", autocomplete: "off", autofocus: true,
    placeholder: "예) 지역별 월 매출 추이와 상위 거래처 표를 한 화면에 보고 싶습니다.", "data-key": "dn-ask" }, ask || kept?.ask || "");
  const select = h("select", { id: where, "data-key": "dn-ai-where" }, folderOptions(data, folder || kept?.folder || ""));
  const go = h("button", { type: "submit", class: "btn primary", "data-key": "dn-propose" }, "제안 받기");
  let sent = false;
  const dialog = openDialog({
    title: "AI에게 시키기",
    body: [h("p", { class: "help" }, "무엇을 보려는 대시보드인지 적으세요. 제안을 확인한 뒤에만 만듭니다. 기다리는 동안 다른 일을 해도 됩니다."),
      field("원하는 것", text, area), field("위치", select, where)],
    footer: [btn("취소", () => dialog.close()), go],
    onClose: () => {
      if (!sent && text.value.trim()) drafts.set(project, { ask: text.value, folder: select.value });
    },
    onSubmit: () => {
      const wanted = text.value.trim();
      if (!wanted) { dialog.setError(new Error("원하는 것을 적어 주세요.")); text.focus(); return; }
      busy(go, async () => {
        dialog.setError(null);
        const reply = await app.api(dash(app, "/ai/jobs"), "POST", { ask: wanted, folder: select.value });
        sent = true;
        drafts.delete(project);
        added(project, { id: reply.id, kind: "dash", title: wanted.slice(0, 40), ask: wanted, folder: select.value });
        dialog.close();
        toast(SENT);
      }).catch((error) => dialog.setError(error));
    },
  });
  return dialog;
}

async function openJob(job) {
  const ctx = host;
  if (!ctx) { toast("대시보드 화면을 열 수 없습니다."); return; }
  const { app } = ctx;
  if (app.state.id !== job.project || app.state.view !== "dash") {
    app.go("dash", job.project);
    for (let n = 0; n < 200 && !(app.state.id === job.project && app.state.project); n++) {
      await new Promise((resolve) => setTimeout(resolve, 50));
    }
  }
  await refreshJobs(job.project);
  const now = jobById(job.id);
  if (!now) { toast("이미 처리했거나 없는 AI 제안입니다."); return; }
  const state = stateOf(now);
  if (state === "running") { toast("AI가 대시보드를 제안하는 중입니다. 끝나면 알려 드립니다."); return; }
  if (state === "failed") {
    const dialog = openDialog({ title: "AI에게 시키기",
      body: callout("warn", h("p", { class: "message" }, now.error || "제안을 받지 못했습니다.")),
      footer: [btn("지우기", () => { dialog.close(); discardJob(now); }),
        btn("다시 시키기", () => { dialog.close(); discardJob(now); aiDashboard(ctx, { folder: now.folder || "", ask: now.ask || "" }); },
          { kind: "primary" })] });
    return;
  }
  if (!ctx.data()) await ctx.reload();
  review(ctx, now);
}

// The proposal of a finished job: nothing has run yet. 만들기 makes the dashboard in the folder chosen here (the one
// asked for, when it is still there: a folder renamed or removed meanwhile is not made again under its old name).
function review(ctx, job) {
  const { app } = ctx;
  const proposal = job.result;
  const data = ctx.data();
  const still = (data?.folders || []).some((f) => f.path === job.folder);
  const titleId = uid("name"), whereId = uid("where");
  const name = h("input", { type: "text", id: titleId, maxlength: "120", autocomplete: "off", value: proposal.title || "",
    "data-key": "dn-name" });
  const select = h("select", { id: whereId, "data-key": "dn-ai-where" }, folderOptions(data, still ? job.folder : ""));
  const rows = (proposal.cards || []).map((card) => {
    const box = h("input", { type: "checkbox", checked: true, "aria-label": `${card.title || KIND_WORD[card.kind] || "카드"} 넣기`,
      "data-key": `dn-keep ${card.index}` });
    const cardTitle = card.kind === "query" ? h("input", { type: "text", maxlength: "80", autocomplete: "off",
      value: card.title || "", "aria-label": "카드 이름", "data-key": `dn-ct ${card.index}` }) : null;
    const row = h("li", { class: "dt-prop" },
      h("div", { class: "dt-prophead" }, box,
        h("span", { class: "chip" }, KIND_WORD[card.kind] || "카드"),
        card.view && h("span", { class: "chip" }, VIEW_WORD[card.view] || card.view),
        card.kind === "slot" && h("span", { class: "chip" }, VIEW_WORD[card.want] || card.want || "")),
      cardTitle,
      card.kind === "text" && h("p", { class: "dt-proptext" }, card.text || ""),
      card.kind === "slot" && h("p", { class: "help" }, card.hint || ""),
      card.why && h("p", { class: "help" }, card.why),
      card.sql && h("details", { class: "dt-sql" }, h("summary", null, "SQL 보기"), codeBlock(card.sql, { lang: "sql" })));
    return { card, box, cardTitle, row };
  });
  const dropped = proposal.dropped || [];
  const make = h("button", { type: "submit", class: "btn primary", "data-key": "dn-create" }, "만들기");
  const dialog = openDialog({
    title: "제안 확인",
    wide: true,
    body: [h("p", { class: "help" }, `요청: ${job.ask || ""}`), field("대시보드 이름", name, titleId), field("위치", select, whereId),
      job.folder && !still && h("p", { class: "help", role: "status" }, `요청한 폴더 ‘${job.folder}’가 그 사이 없어져 맨 위로 골라 두었습니다.`),
      h("ul", { class: "dt-props", "aria-label": "제안한 카드" }, rows.map((r) => r.row)),
      !rows.length && h("p", { class: "help" }, "넣을 수 있는 카드가 없습니다."),
      dropped.length > 0 && callout("warn", h("ul", null, dropped.map((line) => h("li", null, String(line)))),
        { head: "빼 둔 것" }),
      h("p", { class: "help" }, "아직 아무것도 실행되지 않았습니다. 만들면 고른 카드가 읽기 전용으로 조회됩니다.")],
    // 닫기 keeps the proposal (the indicator opens it again); 버리기 throws it away
    footer: [btn("버리기", () => { dialog.close(); discardJob(job); }, { attrs: { "data-key": "dn-drop" } }),
      btn("다시 쓰기", () => { dialog.close(); discardJob(job); aiDashboard(ctx, { folder: select.value, ask: job.ask || "" }); },
        { attrs: { "data-key": "dn-back" } }),
      btn("닫기", () => dialog.close()), make],
    onSubmit: () => {
      const kept = rows.filter((r) => r.box.checked);
      if (!name.value.trim()) { dialog.setError(new Error(EMPTY)); name.focus(); return; }
      busy(make, async () => {
        dialog.setError(null);
        const titles = {};
        for (const r of kept) if (r.cardTitle?.value.trim()) titles[r.card.index] = r.cardTitle.value.trim();
        const made = await app.api(dash(app, "/ai/create"), "POST", { proposal: proposal.proposal,
          keep: kept.map((r) => r.card.index), titles, title: name.value.trim(), folder: select.value });
        dialog.close();
        discardJob(job);
        await ctx.reload();
        ctx.open(made.id);
        toast("대시보드를 만들었습니다");
        changed();
      }).catch((error) => dialog.setError(error));
    },
  });
  (rows[0]?.box || name).focus();
}

// --- 대시보드에 고정 (from an answer) -------------------------------------------------------------

const NEW = "__new";

// what: {kind: "query", cid, entry} | {kind: "diagram", source, lang, title?} | {kind: "text", text, title?}
export async function pinDialog(app, what) {
  let data;
  try {
    data = await app.api(dash(app));
  } catch (error) {
    toast(error?.message || String(error), { ms: 6000 });
    return null;
  }
  const max = data.max || 200;
  const usable = data.dashboards.filter((d) => !d.damaged && d.id);
  const room = (d) => d.cards < 24;
  const label = (d) => `${d.folder ? `${d.folder} / ` : ""}${d.title}${room(d) ? "" : " (가득 참)"}`;
  const last = app.pref("dashLast");
  const first = usable.find((d) => d.id === last && room(d)) || usable.find(room);
  const where = uid("dash"), cardName = uid("card");
  const select = h("select", { id: where, "data-key": "pin-where" },
    usable.map((d) => h("option", { value: d.id, disabled: !room(d), selected: first?.id === d.id }, label(d))),
    data.dashboards.length < max && h("option", { value: NEW, selected: !first }, "새 대시보드 만들기…"));
  const newName = h("input", { type: "text", id: uid("new"), maxlength: "120", autocomplete: "off", "data-key": "pin-new-name" });
  const newWhere = h("select", { "aria-label": "새 대시보드의 위치", "data-key": "pin-new-where" }, folderOptions(data, ""));
  const fresh = h("div", { class: "dt-pinnew" }, field("새 대시보드 이름", newName, newName.id),
    field("위치", newWhere, newWhere.id = uid("nw")));
  const sync = () => { fresh.hidden = select.value !== NEW; };
  select.addEventListener("change", sync);
  sync();
  let radios = [];
  let views = null;
  if (what.kind === "query") {
    const { rows } = what.entry.result;
    const kinds = [what.entry.chart && ["chart", "차트"], ["table", "표"],
      rows.length === 1 && rows[0].some((v) => typeof v === "number") && ["number", "숫자 하나"]].filter(Boolean);
    const firstView = what.entry.chart ? "chart" : kinds.length > 1 && what.entry.result.columns.length === 1 ? "number" : "table";
    const group = uid("view");
    radios = kinds.map(([value, word]) => h("label", { class: "check" },
      h("input", { type: "radio", name: group, value, checked: value === firstView }), word));
    views = h("fieldset", null, h("legend", null, "보기"), radios);
  }
  const namable = what.kind !== "text";
  const cardField = namable && h("input", { type: "text", id: cardName, class: "input", maxlength: "80", autocomplete: "off",
    "data-key": "pin-title", value: what.title || "",
    placeholder: what.kind === "query" ? "비우면 차트 제목이나 질문으로 정합니다" : "비우면 ‘다이어그램’" });
  const note = what.kind === "query"
    ? `카드는 자료가 바뀌면 다시 계산합니다(행 ${num(500)}개까지). AI는 부르지 않습니다.`
    : what.kind === "diagram" ? "그림의 원문을 카드로 두고 대시보드에서 다시 그립니다." : "답의 글을 글 카드로 둡니다.";
  const ok = h("button", { type: "submit", class: "btn primary", "data-key": "pin-ok" }, "고정");
  const headline = { query: "대시보드에 고정", diagram: "다이어그램을 대시보드에 고정", text: "글을 대시보드에 고정" }[what.kind];
  const dialog = openDialog({
    title: headline,
    body: [field("대시보드", select, where), fresh, views, namable && field("카드 이름", cardField, cardName),
      h("p", { class: "help" }, `${note} 카드는 맨 끝에 놓입니다.`)],
    footer: [btn("취소", () => dialog.close()), ok],
    onSubmit: () => {
      if (select.value === NEW && !newName.value.trim()) { dialog.setError(new Error(EMPTY)); newName.focus(); return; }
      busy(ok, async () => {
        dialog.setError(null);
        let id = select.value;
        if (id === NEW) {
          id = (await app.api(dash(app, "/new"), "POST", { folder: newWhere.value, title: newName.value.trim(), template: "blank" })).id;
        }
        const title = cardField ? cardField.value.trim() : "";
        const count = await put(app, id, what, title, radios.map((r) => r.querySelector("input")).find((i) => i.checked)?.value);
        app.setPref("dashLast", id);
        changed();
        done(id, count);
      }).catch((error) => dialog.setError(error));
    },
  });

  function done(id, count) {
    title.textContent = "고정했습니다";
    const open = btn("열기", () => { dialog.close(); app.go("dash", app.state.id, { id }); },
      { kind: "primary", attrs: { "data-key": "pin-open" } });
    fill(dialog.body, h("p", { role: "status", "data-key": "pin-done" }, `${num(count)}번 카드로 추가됨`));
    fill(foot, btn("닫기", () => dialog.close(), { attrs: { "data-key": "pin-close" } }), open);
    open.focus();
  }
  const foot = dialog.form.querySelector("footer");
  const title = dialog.form.querySelector("h2");
  return dialog;
}

// The card is added at the end; the number it got (its place among the cards) comes back.
async function put(app, id, what, title, view) {
  if (what.kind === "query") {
    await app.api(dash(app, `/b/${id}/cards`), "POST", { chat: what.cid, entry: what.entry.id, view, title });
    return (await app.api(dash(app, `/b/${id}`))).cards.length;
  }
  const op = what.kind === "diagram" ? { op: "diagram", source: what.source, lang: what.lang === "mermaid" || what.lang === "wave" ? what.lang : "diagram",
    ...(title ? { title } : {}) } : { op: "text", text: what.text };
  // The sha the page saw: asked just now; a change made at the same moment elsewhere is asked for once more.
  for (let attempt = 0; ; attempt += 1) {
    const page = await app.api(dash(app, `/b/${id}`));
    try {
      const done = await app.api(dash(app, `/b/${id}`), "PATCH", { sha: page.sha, ops: [op] });
      return done.dashboard.cards.length;
    } catch (error) {
      if (error.code !== "changed" || attempt) throw error;
    }
  }
}
