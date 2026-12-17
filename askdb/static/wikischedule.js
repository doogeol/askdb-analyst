// 일정 모아보기 (design boards 5): the dated cards and items of every note, one list, read only. The server gathers
// (GET /wiki/schedule, askdb/web_wiki_schedule.py); the filters run here on that one reply. `today` is given by the caller.
import { h, btn, openDialog, num } from "./ui.js";
import * as S from "./schedule.js";
import { scheduleNode, dayLabel, cut } from "./scheduleview.js";

const ALL = "";
const WORDS = { high: "높음", mid: "보통", low: "낮음" };

// Monday of the week that holds day `n`.
const monday = (n) => n - S.weekday(n);

// The group of a row: 기한 지남, 이번 주, 다음 주, 그 뒤, 끝남.
export function groupOf(row, today) {
  if (row.done) return "끝남";
  const t = S.dayNumber(today), e = S.dayNumber(row.end);
  if (row.overdue || (t !== null && e !== null && e < t)) return "기한 지남";
  if (t === null || e === null) return "그 뒤";
  const week = monday(t);
  if (e < week + 7) return "이번 주";
  if (e < week + 14) return "다음 주";
  return "그 뒤";
}
const ORDER = ["기한 지남", "이번 주", "다음 주", "그 뒤", "끝남"];

// The rows as a timeline body: each note is a 묶음, each row an item (the §3.6 drawing, read only).
export function bodyOf(rows) {
  const lines = ["제목: 일정 모아보기", "단위: 주"];
  const notes = [...new Set(rows.map((r) => r.path))];
  for (const path of notes) {
    const first = rows.find((r) => r.path === path);
    lines.push(`## ${String(first.note || path).replace(/\s+/g, " ").trim() || path}`);
    for (const r of rows.filter((x) => x.path === path)) {
      lines.push(S.itemLine({ title: r.title, start: r.start, end: r.end, progress: r.progress, assignees: r.assignees, labels: r.labels,
        priority: r.priority, milestone: !!r.milestone, checked: r.done ? true : null }));
    }
  }
  return lines.join("\n");
}

export async function openSchedule(app, { open, today }) {
  const reply = await app.api(`${app.base()}/wiki/schedule?today=${encodeURIComponent(today)}`);
  const facets = reply.facets || {}, items = reply.items || [];
  const pick = { folder: ALL, who: ALL, label: ALL, status: ALL, hide: true, view: "list" };
  const results = h("div", { class: "ss-wide", "data-scroll": "ss-list" });

  const select = (label, key, values, word) => {
    const el = h("select", { class: "input", "aria-label": label, "data-key": `ss-${key}`,
      onchange: (e) => { pick[key] = e.target.value; paint(); } },
    h("option", { value: ALL }, "전체"), (values || []).map((v) => h("option", { value: v }, cut(v, 40))));
    return h("label", null, h("span", null, label), el);
  };
  const hide = h("input", { type: "checkbox", checked: true, "data-key": "ss-hide", onchange: (e) => { pick.hide = e.target.checked; paint(); } });
  const seg = h("div", { class: "sc-seg", role: "radiogroup", "aria-label": "보기" }, [["list", "목록"], ["timeline", "타임라인"]].map(([id, label]) =>
    h("button", { type: "button", role: "radio", class: `sc-seg-b${id === pick.view ? " on" : ""}`, "aria-checked": String(id === pick.view), "data-key": `ss-view-${id}`,
      onclick: () => { pick.view = id; for (const b of seg.children) { const on = b.getAttribute("data-key") === `ss-view-${id}`; b.classList.toggle("on", on); b.setAttribute("aria-checked", String(on)); } paint(); } }, label)));

  const filtered = () => items.filter((r) => (!pick.folder || r.path === pick.folder || r.path.startsWith(`${pick.folder}/`))
    && (!pick.who || r.assignees.includes(pick.who)) && (!pick.label || r.labels.includes(pick.label)) && (!pick.status || r.status === pick.status)
    && !(pick.hide && r.done));

  // to the note, then to the card (the page is drawn a moment later)
  const jump = (row) => {
    dialog.close();
    Promise.resolve(open(row.path)).then(() => {
      let tries = 0;
      const look = () => {
        const block = document.querySelector(`[data-line="${row.line}"]`);
        if (!block && tries++ < 25) { setTimeout(look, 120); return; }
        if (!block) return;
        block.scrollIntoView({ block: "center" });
        const card = block.querySelector(`[data-item="${row.item}"]`) || block;
        card.classList.add("ss-hit");
        setTimeout(() => card.classList.remove("ss-hit"), 1600);
      };
      look();
    });
  };

  const listOf = (rows) => {
    const groups = new Map(ORDER.map((name) => [name, []]));
    for (const r of rows) groups.get(groupOf(r, today)).push(r);
    return ORDER.filter((name) => groups.get(name).length).map((name) => h("section", { class: `ss-group${name === "기한 지남" ? " late" : ""}` },
      h("h3", null, `${name} ${num(groups.get(name).length)}`),
      h("ul", { class: "ss-list" }, groups.get(name).map((r) => h("li", { class: "ss-row" },
        h("button", { type: "button", class: "sc-link", onclick: () => jump(r) }, cut(r.title, 120) || "제목 없음"),
        h("span", { class: "ss-where" }, [r.note, r.board && r.board !== r.note ? r.board : null].filter(Boolean).join(" · ")),
        r.assignees.length > 0 && h("span", { class: "ss-where" }, r.assignees.map((a) => `@${a}`).join(" ")),
        r.priority && r.priority !== "mid" && h("span", { class: `sc-pri ${r.priority}` }, WORDS[r.priority]),
        h("span", { class: `ss-day${name === "기한 지남" ? " late" : ""}` }, name === "기한 지남" && h("span", { class: "sc-late" }, "기한 지남 "),
          r.start && r.start !== r.end ? `${dayLabel(r.start, today)} ~ ${dayLabel(r.end, today)}` : dayLabel(r.end, today)))))));
  };

  const paint = () => {
    const rows = filtered();
    if (!rows.length) { results.replaceChildren(h("p", { class: "help" }, "날짜가 있는 카드나 항목이 없습니다.")); return; }
    results.replaceChildren(...[reply.truncated && h("p", { class: "help" }, "일정이 많아 앞의 2,000개만 보여 줍니다."),
      pick.view === "timeline" ? scheduleNode(bodyOf(rows), "timeline", { today, mode: "read", noCards: true }) : listOf(rows)].flat().filter(Boolean));
  };

  const dialog = openDialog({
    title: "일정 모아보기", wide: true, cls: "ss-dialog",
    body: [h("div", { class: "ss-bar" }, select("폴더", "folder", facets.folders), select("담당자", "who", facets.assignees), select("라벨", "label", facets.labels),
      select("상태", "status", facets.statuses), h("label", null, hide, h("span", null, "끝난 항목 숨기기")), seg), results],
    footer: [btn("닫기", () => dialog.close())],
  });
  paint();
  return dialog;
}
