// 에이전트 (design-agent §2): the heading, the strip 확인할 것 and the four tabs: agentjobs.js, agentsubs.js,
// agentshare.js, agenthub.js.
import { h, fill, icon, viewhead } from "./ui.js";
import * as hubTab from "./agenthub.js";
import * as jobsTab from "./agentjobs.js";
import * as shareTab from "./agentshare.js";
import * as subsTab from "./agentsubs.js";

const TABS = [["jobs", "예약 작업"], ["subs", "내 구독 관리"], ["share", "나의 작업 공유하기"], ["hub", "허브"]];
const JOB_ID = /^j[0-9a-f]{10}$/;
const SUB_ID = /^s[0-9a-f]{6,32}$/;
const KIND_TAB = { pairing: "share", inbox: "share", outbox: "subs" };  // when an item names no tab of its own
const KIND_SECTION = { pairing: "sh-pending-card", inbox: "sh-inbox-card" };  // where on that tab it is

let app = null;
let root = null, strip = null, nav = null, body = null, jobsBox = null, subsBox = null, shareBox = null, hubBox = null;
let attention = null;  // the last answer of /agent/attention, of the open project
let painted = "";

export function init(given) {
  app = given;
  root = document.getElementById("v-agent");
  strip = h("section", { class: "ag-attention", "aria-labelledby": "ag-attention-title", hidden: true });
  nav = h("nav", { class: "ag-nav", "aria-label": "에이전트 화면" });
  const home = h("div", { class: "ag-switch" }, nav);
  app.pane("agent", nav, home, { rail: false });
  jobsBox = h("div", { class: "ag-jobs" });
  subsBox = h("div", { class: "ag-jobs", hidden: true });
  shareBox = h("div", { class: "ag-jobs", hidden: true });
  hubBox = h("div", { class: "ag-jobs", hidden: true });
  body = h("div", { class: "ag-body" }, jobsBox, subsBox, shareBox, hubBox);
  root.append(viewhead({ title: "에이전트" }),
    h("div", { class: "scroll pg", tabindex: "-1", role: "region", "aria-label": "에이전트 내용" },
      h("div", { class: "column" }, strip, home, body)));
  const hooks = { changed: () => refresh() };
  jobsTab.init(app, jobsBox, hooks);
  subsTab.init(app, subsBox, hooks);
  shareTab.init(app, shareBox, hooks);
  hubTab.init(app, hubBox, hooks);
}

export function reset() {
  attention = null;
  painted = "";
  jobsTab.reset();
  subsTab.reset();
  shareTab.reset();
  hubTab.reset();
  if (strip) strip.hidden = true;
}

export function enter() {
  refresh();
  const { tab, job, sub } = routeNow();
  leave();
  if (tab === "jobs") jobsTab.enter(job, sub);
  else if (tab === "subs") subsTab.enter(job, sub);
  else if (tab === "hub") hubTab.enter();
  else shareTab.enter();
}

export function leave() {
  jobsTab.leave();
  subsTab.leave();
  shareTab.leave();
  hubTab.leave();
}

export function paint() {
  const { tab } = routeNow();
  paintNav(tab);
  jobsBox.hidden = tab !== "jobs";
  subsBox.hidden = tab !== "subs";
  shareBox.hidden = tab !== "share";
  hubBox.hidden = tab !== "hub";
  paintStrip();
  if (tab === "jobs") jobsTab.paint();
}

// The route of the view: #/project/agent[/tab[/job or subscription[/runs|proposals|settings]]].
function routeNow() {
  const route = app.state.route || {};
  const tab = TABS.some(([id]) => id === route.tab) ? route.tab : "jobs";
  const id = tab === "jobs" ? JOB_ID : tab === "subs" ? SUB_ID : null;
  return { tab, job: id?.test(route.job || "") ? route.job : null, sub: route.sub || null };
}

function paintNav(tab) {
  const key = `${app.state.id} ${tab}`;
  if (painted === key) return;
  painted = key;
  const glyph = { jobs: "clock", subs: "inbox", share: "export", hub: "hub" };
  const title = root.querySelector(".viewhead h1");
  title.textContent = TABS.find(([id]) => id === tab)[1];
  title.title = title.textContent;
  fill(nav, TABS.map(([id, label]) => h("a", { href: app.hashOf("agent", { tab: id }),
    "aria-current": id === tab ? "page" : null, "data-key": `ag-tab-${id}` }, icon(glyph[id]), label)));
}

// Asked when a project opens, on the status poll of the app and when the view is entered. The nav badge says the count.
export async function refresh() {
  if (!app?.state.id) return;
  const base = app.base();
  let found;
  try {
    found = await app.api(`${base}/agent/attention`);
  } catch {
    return;  // the strip and the badge keep what they showed; a lost connection has its own banner
  }
  if (base !== app.base()) return;
  attention = found;
  app.setBadge("agent", found.count);
  if (app.state.view === "agent") paintStrip();
}

function paintStrip() {
  const items = attention?.items || [];
  strip.hidden = !items.length;
  fill(strip, items.length > 0 && [
    h("h2", { class: "section-title", id: "ag-attention-title" }, "확인할 것"),
    h("ul", { class: "ag-attention-list" }, items.map((item, i) => h("li", null,
      h("button", { type: "button", class: "btn quiet ag-attention-item", "data-key": `ag-att-${i}`,
        onclick: () => follow(item) }, icon(item.kind === "failed" ? "warn" : "clock"), h("span", null, item.text))))),
  ]);
}

function follow(item) {
  const tab = TABS.some(([id]) => id === item.tab) ? item.tab : KIND_TAB[item.kind] || "jobs";
  const id = tab === "jobs" ? JOB_ID : tab === "subs" ? SUB_ID : null;
  const job = id?.test(item.ref || "") ? item.ref : null;
  const sub = job && tab === "jobs" ? (item.kind === "proposals" ? "proposals" : "runs") : null;
  if (KIND_SECTION[item.kind]) shareTab.reveal(KIND_SECTION[item.kind]);
  app.go("agent", app.state.id, { tab, job, sub });
}
