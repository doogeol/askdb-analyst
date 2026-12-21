// Owner, review cycle and reminders (design wiki more §4): the pane's fields, the header chip, the list.
import { h, btn, openDialog, openMenu, toast, num } from "./ui.js";

export const CYCLES = [[30, "1개월"], [90, "3개월"], [180, "6개월"], [365, "1년"]];
const call = (app) => (path, method = "GET", body) => app.api(`${app.base()}/wiki${path}`, method, body);
const say = (error) => toast(error.message || String(error), { ms: 6000 });

export const isDue = (page, today = new Date()) => !!page?.due && page.due <= localDay(today);
const localDay = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

// The fields under 속성. `page` has owner, review_days (null: the project's default), checked, due.
export function dueFields(page, { editable, owners, set, check }) {
  if (page.kind === "index") return null;
  const owner = h("input", { type: "text", class: "input", maxlength: "40", autocomplete: "off", list: "wk-owners",
    value: page.owner || "", "aria-label": "담당자", "data-key": "wk-prop-owner", disabled: !editable,
    onchange: (e) => set({ owner: e.target.value }) });
  const given = page.review_days;
  const own = given && !CYCLES.some(([d]) => d === given);
  const select = h("select", { class: "input", "aria-label": "점검 주기", "data-key": "wk-prop-cycle", disabled: !editable,
    onchange: (e) => {
      if (e.target.value === "own") { days.hidden = false; days.focus(); return; }
      set({ review_days: e.target.value === "" ? null : Number(e.target.value) });
    } },
    [["", "기본값"], ["0", "없음"], ...CYCLES.map(([d, w]) => [String(d), w]), ["own", "직접 입력"]].map(([value, word]) =>
      h("option", { value, selected: value === (own ? "own" : given === null || given === undefined ? "" : String(given)) }, word)));
  const days = h("input", { type: "number", class: "input", min: "7", max: "1095", value: own ? String(given) : "",
    hidden: !own, placeholder: "7~1095일", "aria-label": "점검 주기(일)", "data-key": "wk-prop-days", disabled: !editable,
    onchange: (e) => set({ review_days: Number(e.target.value) }) });
  return h("div", { class: "wk-due" },
    h("div", { class: "wk-prop" }, h("label", { class: "wk-plabel" }, "담당자"), owner,
      h("datalist", { id: "wk-owners" }, owners.map((name) => h("option", { value: name })))),
    h("div", { class: "wk-prop" }, h("label", { class: "wk-plabel" }, "점검 주기"), select, days),
    h("p", { class: "help" }, page.checked ? `마지막 점검 ${page.checked}` : "아직 점검한 적이 없습니다.",
      page.due ? ` · 다음 점검 ${page.due}` : ""),
    editable && btn("오늘 점검함", check, { kind: "small", glyph: "check", attrs: { "data-key": "wk-prop-check" } }));
}

// The chip in the page's head when the check is due.
export function dueChip(page, { check, change, later }) {
  if (!isDue(page)) return null;
  const days = Math.round((Date.parse(localDay(new Date())) - Date.parse(page.due)) / 86400000);
  return h("button", { type: "button", class: "chip warn wk-duechip", "data-key": "wk-duechip", "aria-haspopup": "menu",
    onclick: (e) => openMenu(e.currentTarget, [
      { label: "점검했습니다", icon: "check", key: "wk-due-check", onSelect: check },
      { label: "주기 바꾸기", icon: "edit", key: "wk-due-change", onSelect: change },
      { label: "나중에(7일)", icon: "history", key: "wk-due-later", onSelect: later }]) },
    days > 0 ? `점검 필요 · ${num(days)}일 지남` : "점검 필요 · 오늘");
}

// 점검할 노트: three groups, `내 담당만`, several at once; the person's name and the default cycle.
export async function openDue(app, { open, changed, mine = false }) {
  const api = call(app), project = app.state.id;
  const [data, me] = await Promise.all([api("/due"), api("/me")]);
  if (project !== app.state.id) return;
  let only = mine && !!me.name, saving = false;
  const picked = new Set();
  const lists = h("div", { class: "wk-duelists", "data-scroll": "due" });
  const submit = h("button", { type: "submit", class: "btn primary", "data-key": "wt-ok", disabled: true }, "점검했습니다");
  const defer = btn("7일 미루기", () => submitList(true), { attrs: { "data-key": "wk-due-defer", disabled: true } });
  function count() {
    defer.disabled = submit.disabled = saving || !picked.size;
    submit.textContent = picked.size ? `점검했습니다 (${num(picked.size)})` : "점검했습니다";
  }
  async function submitList(later) {
    if (saving || !picked.size || project !== app.state.id) return;
    saving = true;
    count();
    try {
      const reply = await api(later ? "/due/snooze" : "/due/check", "POST", { paths: [...picked] });
      if (project !== app.state.id) return;
      const failed = reply.results?.filter((r) => !r.ok) || [];
      toast(failed.length ? `${num(failed.length)}개를 표시하지 못했습니다. ${failed[0].error}` :
        later ? `${num(picked.size)}개를 7일 미뤘습니다.` : "점검했다고 표시했습니다");
      changed();
      if (dialog.form.isConnected && dialog.form.closest("dialog")?.open) await openDue(app, { open, changed, mine: only });
    } catch (error) { dialog.setError(error); }
    finally { saving = false; count(); }
  }
  function row(r, word) {
    const box = h("input", { type: "checkbox", checked: picked.has(r.path), "aria-label": `${r.title} 고르기`,
      onchange: (e) => {
        if (e.target.checked && picked.size >= 100) { e.target.checked = false; toast("한 번에 100개까지 고를 수 있습니다."); return; }
        if (e.target.checked) picked.add(r.path); else picked.delete(r.path);
        count();
      } });
    return h("li", { class: "wt-trow" }, box,
      h("button", { type: "button", class: "wk-blbtn wt-tname", onclick: () => { dialog.close(); open(r.path); } }, r.title),
      h("span", { class: "muted" }, [r.owner, r.changed && "원본 바뀜", word(r)].filter(Boolean).join(" · ")));
  }
  const groups = [["오늘까지 점검할 노트", data.overdue, (r) => (r.days ? `${num(r.days)}일 지남` : "오늘")],
    ["곧 기한(14일)", data.soon, (r) => `${num(r.days)}일 남음`],
    ["오래 안 고친 노트", data.old, (r) => `${num(r.days)}일 전 수정`],
    ["원본이 바뀐 노트", data.changed || [], () => "다시 확인"]];
  function paint() {
    const visible = groups.map(([title, rows, word]) => [title, rows.filter((r) => !only || r.owner === me.name), word]);
    const shown = visible.flatMap(([, rows]) => rows);
    if (!shown.length) {
      lists.replaceChildren(h("p", { class: "help" }, only ? "내 담당 중 점검할 노트가 없습니다. ‘내 담당만’을 해제하거나 노트 정보에서 담당자를 지정하세요."
        : "지금 점검할 노트가 없습니다. 노트의 정보 › 속성에서 담당자와 점검 주기를 정하거나 위에서 기본 주기를 고르세요."));
      return;
    }
    const all = btn("목록에서 최대 100개 선택", () => {
      picked.clear();
      for (const r of shown.slice(0, 100)) picked.add(r.path);
      count(); paint();
    }, { kind: "small" });
    const candidates = [...visible[2][1], ...visible[3][1]].slice(0, 20);
    const draft = candidates.length ? btn("AI에게 점검 순서 묻기", () => {
      dialog.close();
      app.askNew("다음 위키 노트 중 먼저 점검할 것과 이유를 제안해 주세요. 원본 변경과 오래된 정보를 우선 살펴주세요.\n"
        + candidates.map((r) => `- ${r.title} (${r.changed ? "원본 바뀜" : "오래된 노트"})`).join("\n"));
    }, { kind: "small" }) : null;
    lists.replaceChildren(h("div", { class: "row" }, all, btn("선택 해제", () => { picked.clear(); count(); paint(); }, { kind: "small" }), draft),
      ...visible.filter(([, rows]) => rows.length).map(([title, rows, word]) =>
        h("section", null, h("h3", { class: "wk-ihead" }, `${title} ${num(rows.length)}`),
          h("ul", { class: "wt-tlist" }, rows.map((r) => row(r, word))))));
  }
  const filter = h("input", { type: "checkbox", id: "wk-due-mine", checked: only, disabled: !me.name,
    onchange: (e) => { only = e.target.checked; picked.clear(); count(); paint(); } });
  const name = h("input", { type: "text", class: "input", maxlength: "40", value: me.name, autocomplete: "off",
    "aria-label": "내 이름", placeholder: "내 이름", "data-key": "wk-due-name",
    onchange: async (e) => {
      try {
        me.name = (await api("/me", "PUT", { name: e.target.value })).name;
        filter.disabled = !me.name;
        if (!me.name) only = filter.checked = false;
        picked.clear(); count(); paint();
      } catch (error) { say(error); }
    } });
  const cycle = h("select", { class: "input", "aria-label": "기본 점검 주기", "data-key": "wk-due-default",
    onchange: async (e) => {
      try {
        await api("/due/default", "PUT", { review_days: Number(e.target.value), old_days: data.old_days });
        await openDue(app, { open, changed, mine: only }); changed();
      } catch (error) { say(error); }
    } }, [[0, "기본 주기 없음"], ...CYCLES].map(([d, w]) => h("option", { value: String(d), selected: d === data.default_days }, d ? `기본 주기 ${w}` : w)),
    data.default_days && !CYCLES.some(([d]) => d === data.default_days)
      ? h("option", { value: String(data.default_days), selected: true }, `기본 주기 ${data.default_days}일`) : null);
  paint();
  const dialog = openDialog({
    title: "점검할 노트", wide: true, cls: "wk-due-dialog",
    body: [h("p", { class: "help" }, "노트가 여전히 맞는지 확인하고 점검일을 갱신하세요. 90일 주기로 정하면 마지막 점검일(처음에는 수정일)부터 90일 뒤에 알려 줍니다."),
      h("div", { class: "wk-duebar" }, name, cycle, h("label", { class: "wk-duemine" }, filter, "내 담당만")), lists],
    footer: [btn("닫기", () => dialog.close()), defer, submit],
    onSubmit: () => submitList(false),
  });
}
