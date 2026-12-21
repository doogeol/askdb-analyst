// Run with the locally provisioned Playwright WebKit. Every URL and every API response is a fixture.
const { webkit } = require("playwright-core");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");

async function fixture() {
  const { openGraph } = await import("/static/wikigraph.js");
  const { openDue } = await import("/static/wikidue.js");
  const { openSchedule } = await import("/static/wikischedule.js");
  const { analyse, shortest } = await import("/static/relations.js");
  const nodes = [["a", "회의"], ["b", "예산"], ["c", "비용"], ["d", "고립"], ["e", "빈 문서", true]];
  const network = { nodes, edges: [["a", "b", 1], ["b", "c", 1], ["a", "e", 1]] };
  const testModel = analyse({ nodes: Array.from({ length: 5000 }, (_, i) => [String(i), "제목 " + i]),
    edges: Array.from({ length: 4900 }, (_, i) => [String(i + 1), "0", 1]) });
  window.large = [testModel.hubs[0].id, testModel.orphans.length, shortest(testModel, "3", "50").length];
  window.calls = [];
  let deferred = false;
  const app = { state: { id: "sample" }, base: () => "/p", go: (...args) => { window.navigation = args; },
    wikiChanged() {}, api: async (url, method, data) => {
      window.calls.push({ url, method, data });
      if (url.endsWith("/graph/note")) return { path: "notes/연결.md" };
      if (url.includes("/graph?")) return { network, nodes: nodes.map(([id, title, missing]) => ({ id, title, missing, kind: missing ? "missing" : "note" })),
        edges: network.edges.map(([from, to, count]) => ({ from, to, count })), orphan_count: 1, orphans: [{ id: "d", title: "고립" }] };
      if (url.endsWith("/me")) return { name: "담당" };
      if (url.endsWith("/due/snooze")) { deferred = true; return { until: "2026-12-26" }; }
      if (url.endsWith("/due")) return { default_days: 90, old: [], soon: [], overdue: deferred ? [] :
        ["가", "나"].map((title) => ({ path: "n/" + title, title, owner: "담당", days: 1 })) };
      if (url.includes("/schedule?")) return { items: [{ title: "시안 확인", note: "기획", path: "노트/기획.md", line: 2, item: 0, done: false,
        assignees: ["담당"], status: "시작", labels: [], start: "2026-12-18", end: "2026-12-19" }], facets: { assignees: ["담당"] } };
      throw Error(url);
    } };
  const open = (value) => { window.opened = value; };
  window.show = (name) => {
    if (name === "graph") return openGraph(app, { open });
    if (name === "due") return openDue(app, { open, changed() {} });
    if (name === "schedule") return openSchedule(app, { open, today: "2026-12-19" });
    return openGraph(app, { open, entry: { text: "@홍길동 #1234 **비용**", evidence:
      Array.from({ length: 30 }, (_, i) => ({ path: `업무${i}.md`, source: "wiki" })) } });
  };
  window.show("due");
}
async function run(browser, width) {
  const page = await browser.newPage({ viewport: { width, height: 800 } });
  const errors = [];
  page.setDefaultTimeout(4000);
  page.on("pageerror", (error) => { errors.push(error.message); console.error(error); });
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.hostname !== "fixture.invalid") return route.abort();
    if (url.pathname === "/") {
      const styles = ["look", "chart", "app", "shell", "views", "layout", "wiki", "schedule"].map((n) =>
        `<link rel="stylesheet" href="/static/${n}.css">`).join("");
      return route.fulfill({ contentType: "text/html", body: `<!doctype html><html lang="ko" data-mode="app" data-theme="${width < 500 ? "dark" : "light"}">
        <meta charset="utf-8">${styles}<body><dialog id="dlg"></dialog><div id="toasts"></div><div id="tip"></div>
        <section class="view" id="v-stats"></section><script src="/static/chart.js"></script><script type="module">(${fixture})();</script>` });
    }
    if (/^\/static\/[\w.-]+\.(js|css)$/.test(url.pathname)) {
      const file = path.join(__dirname, "../../askdb", url.pathname);
      return route.fulfill({ body: fs.readFileSync(file), contentType: file.endsWith(".js") ? "text/javascript" : "text/css" });
    }
    return route.abort();
  });
  await page.goto("http://fixture.invalid/");
  const click = (label) => page.getByRole("button", { name: label, exact: true }).first().click();
  const key = (name) => page.locator(`[data-key="${name}"]`).first().click();
  await page.waitForFunction(() => window.large);
  assert.deepEqual(await page.evaluate(() => window.large), ["0", 99, 3]);
  await click("목록에서 최대 100개 선택");
  await click("7일 미루기");
  await page.getByText(/지금 점검할 노트가 없습니다/).waitFor();
  assert.equal((await page.evaluate(() => window.calls.find((r) => r.url.endsWith("/snooze")))).data.paths.length, 2);
  await page.evaluate(() => window.show("schedule"));
  await key("ss-view-month");
  await page.locator(".ss-cell").first().waitFor();
  await key("ss-view-week");
  assert.equal(await page.locator(".ss-cell").count(), 7);
  await page.getByLabel("시작일").fill("2026-12-20");
  await page.getByText(/조건에 맞는 일정/).waitFor();
  await page.getByLabel("시작일").fill("2026-12-15");
  await page.locator(".ss-cell button").first().click();
  assert.equal(await page.evaluate(() => window.opened), "노트/기획.md");
  await page.evaluate(() => window.show("graph"));
  await page.getByText("연결 분석과 최단 경로").click();
  await page.getByText("끊긴 링크 1건").click();
  await page.getByText("노트 만들기", { exact: true }).first().waitFor();
  await page.getByText("최단 경로", { exact: true }).click();
  await page.getByLabel("도착 노트").selectOption("c");
  await click("경로 찾기");
  assert.equal(await page.locator(".wg-node.is-match").count(), 3);
  await page.evaluate(() => window.show("answer"));
  await click("더 보기");
  assert.equal(await page.locator(".wg-node").count(), 34);
  await page.locator(".wg-node.k-note").first().press("Enter");
  assert.equal(await page.evaluate(() => window.opened.source.source), "wiki");
  await page.evaluate(() => window.show("answer"));
  await click("노트로 저장");
  await click("저장");
  await page.waitForFunction(() => window.navigation?.[0] === "wiki");
  assert.deepEqual(errors, []);
  await page.close();
  console.log("relations WebKit OK", width);
}
(async () => {
  const browser = await webkit.launch();
  try { for (const width of [1280, 375]) await run(browser, width); } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exitCode = 1; });
