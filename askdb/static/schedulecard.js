// The card dialog (design boards 3.5): every field of an item, one 저장 = one change of the note (ops composed on the model,
// one replacement over the touched lines, one undo). Read mode opens the same dialog with the fields locked.
import { h, btn, openDialog, toast } from "./ui.js";
import * as S from "./schedule.js";
import { cut } from "./scheduleview.js";

let seq = 0;
const PRIORITIES = [["", "없음"], ["high", "높음"], ["mid", "보통"], ["low", "낮음"]];
const names = (text, mark) => [...new Set(String(text).split(/[,，\n]+/).map((s) => s.trim().replace(mark, "").replace(/\s+/g, "")).filter(Boolean))];
const same = (a, b) => a.length === b.length && a.every((x, i) => x === b[i]);

// cardDialog(ctx, index | null, {section, focus}) — `null`: a new card in `section`.
export function cardDialog(ctx, index, extra = {}) {
  const { model, edit, today } = ctx;
  const fresh = index === null;
  const it = fresh ? { title: "", section: extra.section ?? -1, checked: null, milestone: false, assignees: [], labels: [], start: null, end: null, priority: null,
    progress: null, id: null, after: [], link: null, checks: [], notes: [] } : model.items[index];
  if (!it) return;
  const locked = !edit;
  const id = ++seq;
  const word = model.lang === "kanban" ? "열" : "묶음";
  const field = (label, control, hint) => h("label", { class: "sc-field" }, h("span", { class: "sc-field-l" }, label), control, hint && h("span", { class: "sc-hint" }, hint));

  const title = h("input", { type: "text", class: "input", value: it.title, maxlength: "200", autocomplete: "off", disabled: locked || null, "data-sc-field": "title" });
  const sectionOptions = [...(model.items.some((x) => x.section < 0) || !model.sections.length ? [[-1, "미분류"]] : []), ...model.sections.map((s, i) => [i, s.name])];
  const section = h("select", { class: "input", disabled: locked || null },
    sectionOptions.map(([value, label]) => h("option", { value: String(value), selected: value === it.section ? "" : null }, cut(label, 60))));
  const whoList = `sc-who-${id}`, tagList = `sc-tag-${id}`;
  const all = (key) => [...new Set(model.items.flatMap((x) => x[key]))];
  const who = h("input", { type: "text", class: "input", value: it.assignees.join(", "), list: whoList, autocomplete: "off", disabled: locked || null, placeholder: "이름, 이름" });
  const labels = h("input", { type: "text", class: "input", value: it.labels.join(", "), list: tagList, autocomplete: "off", disabled: locked || null, placeholder: "라벨, 라벨" });
  const start = h("input", { type: "date", class: "input", value: it.start || "", disabled: locked || null });
  const end = h("input", { type: "date", class: "input", value: it.end || "", disabled: locked || null, "data-sc-field": "end" });
  const priority = h("select", { class: "input", disabled: locked || null },
    PRIORITIES.map(([value, label]) => h("option", { value, selected: (it.priority || "") === value ? "" : null }, label)));
  const progress = h("input", { type: "number", class: "input", min: "0", max: "100", step: "1", value: it.progress === null ? "" : String(it.progress), disabled: locked || null, inputmode: "numeric" });
  const milestone = h("input", { type: "checkbox", checked: it.milestone ? "" : null, disabled: locked || null });
  const link = h("input", { type: "text", class: "input", value: it.link ?? "", disabled: locked || null, autocomplete: "off", placeholder: "노트 이름" });
  const others = model.items.map((x, i) => [x, i]).filter(([x, i]) => i !== index && x.title);
  const firstAfter = it.after[0] ? model.items.findIndex((x) => x.id === it.after[0]) : -1;
  const after = h("select", { class: "input", disabled: locked || null },
    h("option", { value: "-1" }, "없음"),
    others.map(([x, i]) => h("option", { value: String(i), selected: i === firstAfter ? "" : null }, cut(x.title, 50))));
  const note = h("textarea", { class: "input sc-note", rows: "2", disabled: locked || null, maxlength: "500", "aria-label": "메모" }, "");
  note.value = it.notes[0] ?? "";

  // the checklist
  const rows = it.checks.map((c, i) => ({ orig: i, done: c.done, text: c.text, gone: false }));
  const list = h("div", { class: "sc-checks" });
  const paint = () => {
    list.replaceChildren(...rows.filter((r) => !r.gone).map((r) => {
      const box = h("input", { type: "checkbox", checked: r.done ? "" : null, disabled: locked || null, "aria-label": "끝남", onchange: () => { r.done = box.checked; } });
      const text = h("input", { type: "text", class: "input", value: r.text, disabled: locked || null, "aria-label": "할 일", maxlength: "200", autocomplete: "off",
        oninput: () => { r.text = text.value; },
        onkeydown: (e) => { if (e.key === "Enter") { e.preventDefault(); e.stopPropagation(); addRow(); } } });
      return h("div", { class: "sc-check" }, box, text, !locked && btn("지우기", () => { r.gone = true; paint(); }, { kind: "quiet small" }));
    }));
  };
  const addRow = () => {
    if (rows.filter((r) => !r.gone).length >= S.LIMITS.checks) { toast(`체크리스트는 ${S.LIMITS.checks}개까지 둘 수 있습니다.`); return; }
    rows.push({ orig: null, done: false, text: "", gone: false });
    paint();
    list.querySelectorAll("input[type=text]")[list.querySelectorAll("input[type=text]").length - 1]?.focus();
  };
  paint();

  const problem = h("p", { class: "sc-error", role: "alert" });
  const toggleStart = () => { startField.hidden = milestone.checked; };
  milestone.addEventListener("change", toggleStart);
  const startField = field("시작일", start);
  toggleStart();

  const submit = () => {
    problem.textContent = "";
    const name = title.value.replace(/\s+/g, " ").trim();
    const s = milestone.checked ? "" : start.value, e = end.value;
    if (s && e && e < s) { problem.textContent = "마감일이 시작일보다 빠릅니다."; end.focus(); return false; }
    if (s && !e) { problem.textContent = "시작일만 있으면 마감일도 넣어 주세요."; end.focus(); return false; }
    const prog = progress.value.trim();
    if (prog && !(Number(prog) >= 0 && Number(prog) <= 100 && Number.isInteger(Number(prog)))) { problem.textContent = "진행률은 0에서 100 사이의 정수입니다."; progress.focus(); return false; }
    const targetSection = Number(section.value);
    const ops = [];
    // a dependency names its predecessor by id: one is made when it has none
    let afterId = null;
    const pick = Number(after.value);
    if (pick >= 0) {
      const pred = model.items[pick];
      afterId = pred.id;
      if (!afterId) {
        const used = new Set(model.items.map((x) => x.id).filter(Boolean));
        let n = 1;
        while (used.has(`a${n}`)) n++;
        afterId = `a${n}`;
        ops.push({ kind: "set", item: pick, field: "id", value: afterId });
      }
    }
    const afterList = pick >= 0 ? [afterId, ...it.after.slice(1).filter((x) => x !== afterId)] : it.after.slice(1);
    const wantWho = names(who.value, /^@/), wantTags = names(labels.value, /^#/);
    const linkText = link.value.replace(/[\r\n]+/g, " ").replace(/^\[\[|\]\]$/g, "").trim() || null;
    const live = rows.filter((r) => !r.gone && r.text.trim());
    const memo = note.value.replace(/\s+/g, " ").trim();
    if (fresh) {
      if (!name) { problem.textContent = "제목을 넣어 주세요."; title.focus(); return false; }
      const fields = { title: name, checked: null, milestone: milestone.checked, assignees: wantWho, labels: wantTags, start: s || null, end: e || null,
        priority: priority.value || null, progress: prog === "" ? null : Number(prog), after: afterList, link: linkText,
        checks: live.map((r) => ({ done: r.done, text: r.text.trim() })), notes: memo ? [memo] : [] };
      ops.push({ kind: "add", section: targetSection, fields });
      ctx.write(ops, { say: `'${cut(name, 40)}' 카드를 추가했습니다`, track: { item: 0, part: "card" } });
      return true;
    }
    if (name !== it.title) {
      if (!name) { problem.textContent = "제목을 넣어 주세요."; title.focus(); return false; }
      ops.push({ kind: "set", item: index, field: "title", value: name });
    }
    if (!same(wantWho, it.assignees)) ops.push({ kind: "set", item: index, field: "assignees", value: wantWho });
    if (!same(wantTags, it.labels)) ops.push({ kind: "set", item: index, field: "labels", value: wantTags });
    if (milestone.checked !== it.milestone) ops.push({ kind: "set", item: index, field: "milestone", value: milestone.checked });
    const startNow = it.start || "", endNow = it.end || "";
    if (s !== startNow || e !== endNow) ops.push({ kind: "dates", item: index, start: s || null, end: e || s || null });
    if ((priority.value || null) !== it.priority) ops.push({ kind: "set", item: index, field: "priority", value: priority.value || null });
    const progNow = prog === "" ? null : Number(prog);
    if (progNow !== it.progress) ops.push({ kind: "set", item: index, field: "progress", value: progNow });
    if (linkText !== it.link) ops.push({ kind: "set", item: index, field: "link", value: linkText });
    if (!same(afterList, it.after)) ops.push({ kind: "set", item: index, field: "after", value: afterList });
    if (memo !== (it.notes[0] ?? "")) ops.push({ kind: "note", item: index, text: memo });
    // the checklist: texts and boxes, then rows taken out (last first), then rows put in
    for (const r of rows) {
      if (r.orig === null || r.gone) continue;
      const was = it.checks[r.orig];
      if (r.text.trim() !== was.text) ops.push({ kind: "checkText", item: index, row: r.orig, text: r.text.trim() });
      if (r.done !== was.done) ops.push({ kind: "check", item: index, row: r.orig, value: r.done });
    }
    for (const r of rows.filter((x) => x.orig !== null && x.gone).sort((a, b) => b.orig - a.orig)) ops.push({ kind: "checkDel", item: index, row: r.orig });
    let count = rows.filter((r) => r.orig !== null && !r.gone).length;
    for (const r of rows.filter((x) => x.orig === null && !x.gone && x.text.trim())) {
      ops.push({ kind: "checkAdd", item: index, text: r.text.trim() });
      if (r.done) ops.push({ kind: "check", item: index, row: count, value: true });
      count++;
    }
    if (targetSection !== it.section) ops.push({ kind: "move", item: index, section: targetSection, before: null });
    if (!ops.length) return true;
    ctx.write(ops, { say: `'${cut(name || it.title, 40)}' 카드를 고쳤습니다`, track: { item: index, part: "card" } });
    return true;
  };

  const del = !fresh && !locked && btn("지우기", () => {
    dialog.close();
    if (ctx.write([{ kind: "remove", item: index }], { say: "카드를 지웠습니다", track: { item: index, part: "card" } })) {
      toast("카드를 지웠습니다", { action: { label: "실행 취소", onclick: () => ctx.opts.undo?.(false) } });
    }
  }, { kind: "danger" });
  const dialog = openDialog({
    title: "카드", wide: true, cls: "sc-dialog",
    body: [
      field("제목", title),
      field(word, section),
      field("담당자", who),
      field("라벨", labels),
      h("div", { class: "sc-two" }, startField, field("마감일", end)),
      h("label", { class: "sc-field sc-inline" }, milestone, h("span", null, "마일스톤")),
      h("div", { class: "sc-two" }, field("우선순위", priority), field("진행률", progress, "0에서 100")),
      field("연결 노트", link),
      field("앞선 항목", after),
      h("div", { class: "sc-field" }, h("span", { class: "sc-field-l" }, "체크리스트"), list, !locked && btn("항목", addRow, { glyph: "plus", kind: "quiet small" })),
      field("메모", note),
      h("datalist", { id: whoList }, all("assignees").map((v) => h("option", { value: v }))),
      h("datalist", { id: tagList }, all("labels").map((v) => h("option", { value: v }))),
      problem,
    ],
    footer: [del, btn("닫기", () => dialog.close()), !locked && h("button", { type: "submit", class: "btn primary" }, "저장")],
    onSubmit: () => { if (locked) return; if (submit()) dialog.close(); },
  });
  if (extra.focus === "end") end.focus();
  return dialog;
}
