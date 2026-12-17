// The 타임라인 of a schedule block (design boards 3.6): names on the left, a scrolling day axis on the right, a bar for each
// dated item. Positions are numbers from schedule.js geometry(), put on elements as --sc-* custom properties. Bars are
// dragged with Pointer Events and moved with the keys; every change is one write (ctx.write).
import { h, icon } from "./ui.js";
import * as S from "./schedule.js";
import { follow, dayLabel, rangeLabel, cut, dragged } from "./scheduleview.js";

const ROW = 32, HEAD = 24;
const NS = "http://www.w3.org/2000/svg";
const svgEl = (tag, attrs) => {
  const element = document.createElementNS(NS, tag);
  for (const [key, value] of Object.entries(attrs)) element.setAttribute(key, String(value));
  return element;
};
const px = (node, name, value) => node.style.setProperty(name, String(value));

// ISO week number (Monday first; the week with the year's first Thursday is week 1).
function isoWeek(n) {
  const thursday = n - S.weekday(n) + 3;
  const year = S.ymd(thursday)[0];
  return Math.floor((thursday - S.dayNumber(`${year}-01-01`)) / 7) + 1;
}

// The header cells of one row: [{x, w, text}] over the days [from, to).
function cells(g, level) {
  const { unit, from, to, dayWidth: dw } = g;
  const out = [];
  const push = (a, b, text) => out.push({ x: (Math.max(a, from) - from) * dw, w: (Math.min(b, to) - Math.max(a, from)) * dw, text });
  if (level === 1) {
    const yearly = unit === "month" || unit === "quarter";
    let n = from;
    while (n < to) {
      const [y, m] = S.ymd(n);
      const next = yearly ? S.dayNumber(`${y + 1}-01-01`) : (m === 12 ? S.dayNumber(`${y + 1}-01-01`) : S.dayNumber(`${y}-${String(m + 1).padStart(2, "0")}-01`));
      push(n, next, yearly ? `${y}년` : `${y}년 ${m}월`);
      n = next;
    }
    return out;
  }
  let n = from;
  while (n < to) {
    const next = S.unitNext(n, unit);
    const [y, m, d] = S.ymd(n);
    push(n, next, unit === "day" ? String(d) : unit === "week" ? `${isoWeek(n)}주` : unit === "month" ? `${m}월` : `${Math.floor((m - 1) / 3) + 1}분기`);
    n = next;
  }
  return out;
}

const barLabel = (ctx, model, item) => {
  const sp = S.span(item), today = ctx.today;
  const bits = [cut(item.title, 80) || "제목 없음"];
  if (item.milestone) bits.push(`마일스톤 ${dayLabel(S.dayOf(sp[1]), today)}`);
  else if (sp[0] === sp[1]) bits.push(`${dayLabel(S.dayOf(sp[0]), today)} 하루`);
  else bits.push(`${dayLabel(S.dayOf(sp[0]), today)}부터 ${dayLabel(S.dayOf(sp[1]), today)}까지`);
  if (item.progress !== null) bits.push(`${item.progress}%`);
  if (S.isDone(model, item)) bits.push("끝남");
  else if (S.overdue(model, item, today)) bits.push("기한 지남");
  return bits.join(", ");
};

export function timelineNode(ctx) {
  const { model, st, edit, today } = ctx;
  let unit = st.zoom || model.meta.zoom || null;
  let g;
  if (unit) g = S.geometry(model, unit, today);
  else {
    for (const u of ["week", "month", "quarter"]) {
      unit = u;
      g = S.geometry(model, u, today);
      if (g.reason !== "long") break;
    }
  }
  ctx.unit = unit;
  if (g.reason === "none") { ctx.reason = "날짜가 있는 항목이 없어 표로 보여 줍니다."; return null; }
  if (g.reason === "long") { ctx.reason = "기간이 너무 길어 표로 보여 줍니다."; return null; }
  const items = model.items, dw = g.dayWidth;
  const barOf = new Map(g.bars.map((b) => [b.item, b]));

  // the rows that are shown (a collapsed 묶음 hides its items)
  const rows = [];
  let hidden = false;
  for (const r of g.rows) {
    if (r.section !== undefined) { hidden = st.collapsed.has(r.section); rows.push({ head: r.section }); } else if (!hidden || items[r.item].section < 0) rows.push({ item: r.item });
  }
  const rowOf = new Map();
  rows.forEach((r, i) => { if (r.item !== undefined) rowOf.set(r.item, i); });

  const move = (index, start, end, say) => ctx.write([{ kind: "dates", item: index, start, end }], { say, track: { item: index, part: "bar" } });
  // a key press: relative to the text as it is now (a quick second press may come before the page is drawn again)
  const nudge = (index, which, by) => {
    let said = "";
    ctx.write((fresh) => {
      const it = fresh.items[index], sp = it && S.span(it);
      if (!sp) return null;
      let [a, e] = sp;
      const single = it.start === null && which === "move";
      if (which === "move") { a += by; e += by; } else if (which === "start") a = Math.min(a + by, e); else e = Math.max(e + by, a);
      said = e === a ? `${dayLabel(S.dayOf(e), today)}` : `${dayLabel(S.dayOf(a), today)}부터 ${dayLabel(S.dayOf(e), today)}까지`;
      return [{ kind: "dates", item: index, start: single || (it.milestone && it.start === null) ? null : S.dayOf(a), end: S.dayOf(e) }];
    }, { get say() { return said; }, track: { item: index, part: "bar" } });
  };

  // ---- the names
  const names = h("div", { class: "sc-tl-names" }, h("div", { class: "sc-tl-corner" }));
  const plotRows = h("div", { class: "sc-tl-rows" });
  rows.forEach((r) => {
    if (r.head !== undefined) {
      const s = model.sections[r.head], open = !st.collapsed.has(r.head);
      const count = items.filter((it) => it.section === r.head).length;
      names.append(h("div", { class: "sc-tl-row sc-tl-sec" }, h("button", { type: "button", class: "sc-tl-tog", "aria-expanded": String(open), "data-sc-focus": `sec:${r.head}`,
        onclick: () => { if (open) st.collapsed.add(r.head); else st.collapsed.delete(r.head); ctx.carry = { focus: `sec:${r.head}` }; ctx.redraw(); } },
      icon("chev-down", "chev"), h("span", { class: "sc-tl-secname" }, cut(s.name, 60)), h("span", { class: "sc-col-n" }, String(count)))));
      plotRows.append(h("div", { class: "sc-tl-r sc-tl-sechead" }));
      return;
    }
    const it = items[r.item], bar = barOf.get(r.item);
    const late = S.overdue(model, it, today), dependsWrong = it.after.some((id) => {
      const p = items.find((x) => x.id === id), a = S.span(it), b = p && S.span(p);
      return a && b && a[0] < b[1];
    });
    const label = h("span", { class: "sc-tl-nm" }, it.milestone && h("span", { class: "sc-ms-mark", "aria-hidden": "true" }, "◆ "), cut(it.title) || "제목 없음");
    const open = () => { if (!dragged()) ctx.openCard(r.item); };
    names.append(h("div", { class: "sc-tl-row" },
      h("button", { type: "button", class: "sc-tl-name", title: it.title.length > 24 ? cut(it.title, 200) : null, onclick: open, "data-sc-focus": `name:${r.item}` }, label),
      !bar && h("span", { class: "sc-warn" }, "날짜 없음"),
      late && h("span", { class: "sc-late" }, "기한 지남"),
      dependsWrong && h("span", { class: "sc-warn sc-order" }, "순서 확인")));
    const track = h("div", { class: "sc-tl-r", "data-item": String(r.item) });
    if (!bar) {
      track.append(edit ? h("button", { type: "button", class: "btn quiet small sc-nodate", onclick: () => ctx.openCard(r.item, { focus: "end" }) }, "날짜 넣기")
        : h("span", { class: "sc-nodate" }, "날짜 없음"));
    }
    plotRows.append(track);
  });

  // ---- the plot: header, weekend shading, bars, today, dependencies
  const plot = h("div", { class: "sc-tl-plot" });
  px(plot, "--sc-w", g.width);
  px(plot, "--sc-dw", dw);
  px(plot, "--sc-cell", unit === "day" ? dw : unit === "week" ? dw * 7 : 0);
  plot.setAttribute("data-unit", unit);
  const head = h("div", { class: "sc-tl-head" });
  for (const level of [1, 2]) {
    const row = h("div", { class: `sc-tl-h sc-tl-h${level}` });
    for (const c of cells(g, level)) {
      const cell = h("div", { class: "sc-tl-hc" }, h("span", null, c.text));
      px(cell, "--sc-x", c.x);
      px(cell, "--sc-cw", c.w);
      row.append(cell);
    }
    head.append(row);
  }
  plot.append(head);
  const body = h("div", { class: "sc-tl-body" });
  px(body, "--sc-h", rows.length * ROW);
  if (unit === "day" || unit === "week") {
    for (let n = g.from; n < g.to; n++) {
      if (S.weekday(n) < 5) continue;
      const we = h("div", { class: "sc-we", "aria-hidden": "true" });
      px(we, "--sc-x", (n - g.from) * dw);
      px(we, "--sc-cw", dw);
      body.append(we);
    }
  }
  if (unit === "month" || unit === "quarter") {
    for (let n = S.unitNext(g.from, unit); n < g.to; n = S.unitNext(n, unit)) {
      const line = h("div", { class: "sc-vl", "aria-hidden": "true" });
      px(line, "--sc-x", (n - g.from) * dw);
      body.append(line);
    }
  }
  body.append(plotRows);

  // dependencies: from the end of the one it follows to the start of this one, at right angles
  const lines = svgEl("svg", { class: "sc-dep", width: g.width, height: rows.length * ROW, "aria-hidden": "true" });
  for (const it of items) {
    const i = items.indexOf(it), to = barOf.get(i);
    if (!to || !rowOf.has(i)) continue;
    for (const id of it.after) {
      const pi = items.findIndex((x) => x.id === id), from = barOf.get(pi);
      if (!from || !rowOf.has(pi)) continue;
      const x1 = from.x + from.w, y1 = rowOf.get(pi) * ROW + ROW / 2, x2 = to.x, y2 = rowOf.get(i) * ROW + ROW / 2;
      const mid = Math.max(x1 + 8, Math.min(x2 - 8, x1 + 8));
      const wrong = S.span(it)[0] < S.span(items[pi])[1];
      lines.append(svgEl("path", { class: `sc-dep-line${wrong ? " late" : ""}`, d: `M${x1} ${y1}H${mid}V${y2}H${x2}`, fill: "none" }),
        svgEl("path", { class: `sc-dep-head${wrong ? " late" : ""}`, d: `M${x2} ${y2}l-5 -3.5v7z` }));
    }
  }
  body.append(lines);

  const tip = h("div", { class: "sc-tip", hidden: true, "aria-hidden": "true" });
  const bars = [];
  const roveTo = (button) => { for (const b of bars) b.button.setAttribute("tabindex", b.button === button ? "0" : "-1"); };
  const next = (index, by) => {
    const here = bars.findIndex((b) => b.index === index);
    const to = bars[here + by];
    if (to) { roveTo(to.button); to.button.focus(); }
  };
  const keys = (e, index) => {
    const mod = e.ctrlKey || e.metaKey;
    if (mod && !e.altKey && (e.code === "KeyZ" || e.code === "KeyY")) { e.preventDefault(); e.stopPropagation(); ctx.opts.undo?.(e.code === "KeyY" || e.shiftKey); return; }
    if (mod) return;
    if (e.key === "ArrowUp" || e.key === "ArrowDown") { e.preventDefault(); e.stopPropagation(); next(index, e.key === "ArrowUp" ? -1 : 1); return; }
    if (e.key === "Enter") { e.preventDefault(); e.stopPropagation(); ctx.openCard(index); return; }
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    e.stopPropagation();
    if (!edit) return;
    const sign = e.key === "ArrowLeft" ? -1 : 1;
    if (e.altKey && e.shiftKey) nudge(index, "end", sign);
    else if (e.altKey) nudge(index, "start", sign);
    else nudge(index, "move", sign * (e.shiftKey ? 7 : 1));
  };

  for (const r of rows) {
    if (r.item === undefined) continue;
    const index = r.item, b = barOf.get(index);
    if (!b) continue;
    const it = items[index], ms = it.milestone;
    const done = S.isDone(model, it), late = S.overdue(model, it, today);
    const bar = h("button", { type: "button", class: `sc-bar${ms ? " ms" : ""}${done ? " done" : ""}${late ? " late" : ""}`, "data-item": String(index), "data-sc-focus": `bar:${index}`,
      tabindex: "-1", "aria-label": barLabel(ctx, model, it),
      onclick: () => { if (!dragged()) ctx.openCard(index); },
      onkeydown: (e) => keys(e, index), onfocus: (e) => roveTo(e.currentTarget) });
    px(bar, "--sc-x", b.x);
    px(bar, "--sc-w", b.w);
    if (!ms && it.progress !== null) { const fill = h("span", { class: "sc-fill", "aria-hidden": "true" }); px(fill, "--sc-p", it.progress); bar.append(fill); }
    if (edit && !ms) bar.append(h("span", { class: "sc-h l", "data-edge": "start", "aria-hidden": "true" }), h("span", { class: "sc-h r", "data-edge": "end", "aria-hidden": "true" }));
    const sp = S.span(it);
    const trackRow = plotRows.children[rowOf.get(index)];
    trackRow.append(bar);
    bars.push({ index, button: bar });
    if (edit) {
      bar.addEventListener("pointerdown", (e) => {
        const edge = ms ? "move" : e.target.closest?.(".sc-h")?.getAttribute("data-edge") || "move";
        const [a, z] = sp;
        const span = Math.max(1, z - a + 1);
        let days = 0;
        const show = () => {
          const s = edge === "end" ? a : a + (edge === "move" ? days : Math.min(days, span - 1));
          const t = edge === "start" ? z : z + (edge === "move" ? days : Math.max(days, 1 - span));
          tip.textContent = rangeLabel(S.dayOf(s), S.dayOf(t), today);
          tip.hidden = false;
          px(tip, "--sc-x", Math.max(0, b.x + (edge === "move" ? days * dw : edge === "start" ? Math.min(days, span - 1) * dw : 0)));
          px(tip, "--sc-ty", rowOf.get(index) * ROW - 24);
          return [s, t];
        };
        follow(bar, e, {
          threshold: 4,
          early: true,
          begin: () => { bar.classList.add("dragging"); body.append(tip); },
          move: (dx) => {
            days = Math.round(dx / dw);
            if (edge === "move") px(bar, "--sc-dx", `${days * dw}px`);
            else if (edge === "start") { const d = Math.min(days, span - 1); px(bar, "--sc-x", b.x + d * dw); px(bar, "--sc-w", b.w - d * dw); } else { const d = Math.max(days, 1 - span); px(bar, "--sc-w", b.w + d * dw); }
            show();
          },
          finish: () => {
            const [s, t] = show();
            tip.hidden = true;
            clear();
            if (days === 0) return;
            const single = it.start === null;
            move(index, single && edge === "move" ? null : S.dayOf(s), S.dayOf(t), `${it.title ? `'${cut(it.title, 40)}' ` : ""}${rangeLabel(S.dayOf(s), S.dayOf(t), today)}`);
          },
          cancel: () => { tip.hidden = true; clear(); },
        });
        const clear = () => {
          bar.classList.remove("dragging");
          bar.style.removeProperty("--sc-dx");
          px(bar, "--sc-x", b.x);
          px(bar, "--sc-w", b.w);
        };
      });
    }
  }
  if (bars.length) bars[0].button.setAttribute("tabindex", "0");

  if (g.todayX !== null) {
    const line = h("div", { class: "sc-today", "aria-hidden": "true" });
    px(line, "--sc-x", g.todayX);
    const label = h("div", { class: "sc-today-l", "aria-hidden": "true" }, "오늘");
    px(label, "--sc-x", g.todayX);
    plot.append(label);
    body.append(line);
  }
  plot.append(body);
  const scroller = h("div", { class: "sc-tl-scroll sc-scroll", "data-scroll": "sc-tl", tabindex: "-1" }, plot);
  scroller.addEventListener("scroll", () => { st.left = scroller.scrollLeft; }, { passive: true });
  ctx.later(() => {
    if (st.left === null) {
      const first = g.bars.length ? Math.min(...g.bars.map((b) => b.x)) : 0;
      st.left = Math.max(0, (g.todayX !== null ? g.todayX - 140 : first - 40));
    }
    scroller.scrollLeft = st.left;
  });
  px(names, "--sc-rows", rows.length);
  return h("div", { class: "sc-tl", "data-unit": unit }, names, scroller);
}
