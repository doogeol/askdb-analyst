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
  const api = call(app);
  const [data, me] = await Promise.all([api("/due"), api("/me")]);
  let only = mine && !!me.name;
  const picked = new Set();
  const lists = h("div", { class: "wk-duelists", "data-scroll": "due" });
  const submit = h("button", { type: "submit", class: "btn primary", "data-key": "wt-ok", disabled: true }, "점검했습니다");
  const row = (r, word) => {
    const box = h("input", { type: "checkbox", checked: picked.has(r.path), "aria-label": `${r.title} 고르기`,
      onchange: (e) => { if (e.target.checked) picked.add(r.path); else picked.delete(r.path); count(); } });
    return h("li", { class: "wt-trow" }, box,
      h("button", { type: "button", class: "wk-blbtn wt-tname", onclick: () => { dialog.close(); open(r.path); } }, r.title),
      h("span", { class: "muted" }, [r.owner, word(r)].filter(Boolean).join(" · ")));
  };
  const count = () => {
    submit.disabled = !picked.size;
    submit.textContent = picked.size ? `점검했습니다 (${num(picked.size)})` : "점검했습니다";
  };
  const paint = () => {
    const groups = [["기한 지남", data.overdue, (r) => (r.days ? `${num(r.days)}일 지남` : "오늘")],
      ["곧 기한(14일)", data.soon, (r) => `${num(r.days)}일 남음`],
      ["오래 안 고친 노트", data.old, (r) => `${num(r.days)}일 전 수정`]];
    lists.replaceChildren(...groups.map(([title, found, word]) => {
      const list = only ? found.filter((r) => r.owner === me.name) : found;
      return h("section", null, h("h3", { class: "wk-ihead" }, `${title} ${num(list.length)}`),
        list.length ? h("ul", { class: "wt-tlist" }, list.map((r) => row(r, word))) : h("p", { class: "help" }, "없습니다."));
    }));
  };
  const filter = h("input", { type: "checkbox", id: "wk-due-mine", checked: only, disabled: !me.name,
    onchange: (e) => { only = e.target.checked; picked.clear(); count(); paint(); } });
  const name = h("input", { type: "text", class: "input", maxlength: "40", value: me.name, autocomplete: "off",
    "aria-label": "내 이름", placeholder: "내 이름", "data-key": "wk-due-name",
    onchange: async (e) => {
      try { me.name = (await api("/me", "PUT", { name: e.target.value })).name; filter.disabled = !me.name; paint(); } catch (error) { say(error); }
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
    title: "점검할 노트", wide: true,
    body: [h("div", { class: "wk-duebar" }, name, cycle, h("label", { class: "wk-duemine" }, filter, "내 담당만")), lists],
    footer: [btn("닫기", () => dialog.close()), submit],
    onSubmit: async () => {
      try {
        const reply = await api("/due/check", "POST", { paths: [...picked].slice(0, 100) });
        const failed = reply.results.filter((r) => !r.ok);
        toast(failed.length ? `${num(failed.length)}개는 표시하지 못했습니다: ${failed[0].error}` : "점검했다고 표시했습니다");
        await openDue(app, { open, changed, mine: only });
        changed();
      } catch (error) { dialog.setError(error); }
    },
  });
}
