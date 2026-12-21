// Run with the locally provisioned Playwright WebKit. Every URL and every API response is a fixture.
const { webkit } = require("playwright-core");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");

async function fixture() {
  const guides = await import("/static/wikiguide.js");
  const items = Array.from({ length: 43 }, (_, i) => ({ path: `노트/검토${i}.md`, sha: String(i), title: `주제 ${i} <img src=a>`,
    flags: i === 0 ? ["S3"] : [], item: i ? null : "o01", status: i % 2 ? "draft" : "reviewed", exempt: false }));
  const server = { guide: { type: "rules", name: "가이드", version: 1, sources: {}, subject: "환불 관련 자료 정리", character: { depth: "normal" } },
    types: [{ id: "rules", name: "규칙" }], sources: [{ source: "문서", role: "background" }], pages: { total: 43 },
    estimate: { batches: [{ id: "1", label: "첫 묶음", calls_low: 2, calls_high: 10, minutes_high: 3 }] }, outline: { version: 2, items: [{ id: "o01", title: "시험 문서", kind: "rule", form: "rule" }] },
    sample: { made_at: "2026-12-12", pages: [{ title: "시험 문서", text: "이전 문의를 정리했습니다.", notes: 2 }] },
    drift: { warn: true, words: "메모 10개 중 4개가 개요에 맞지 않습니다." } };
  let job = null, stop = false;
  window.calls = [];
  const app = { pref() {}, setPref() {}, state: { id: "sample", mode: "app" }, base: () => "/p", go: (...args) => { window.navigation = args; }, wikiChanged() {},
    api: async (url, method, body) => {
      window.calls.push({ url, method, body });
      if (url.endsWith("/jobs")) return { jobs: [] };
      if (url.endsWith("/card")) return {};
      if (url.endsWith("/guide")) return server;
      if (url.endsWith("/cancel")) { stop = true; job.running = false; return { cancelled: true }; }
      if (method === "POST" && url.endsWith("/check")) {
        job = { id: "j", running: true, title: "가이드 준수 점검", stage: "model" };
        return { id: "j" };
      }
      if (method === "POST" && url.includes("/pages/")) {
        if (body.action === "conform") {
          job = { id: "c", running: false, result: { path: items[0].path, kind: "conform", proposed: true } };
          return { id: "c" };
        }
        items[0].exempt = body.action === "exempt";
        return {};
      }
      return { rows: items, counts: { pages: 43, flagged: 1, cached: 0 }, words: { S3: "길이 초과" },
        budget: 20, limit: 100, job: stop && job?.running ? null : job, guide_version: 1, outline_version: 2 };
    } };
  (await import("/static/aijobs.js")).initJobs(app);
  guides.initGuide(app, {});
  document.querySelector("#fixture").append(guides.retrofitCard({ retrofit: { pages: 43 } }, () => guides.openSummary(server)));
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
      const styles = ["look", "chart", "app", "shell", "views", "layout", "wiki", "wikiguide"].map((n) =>
        `<link rel="stylesheet" href="/static/${n}.css">`).join("");
      return route.fulfill({ contentType: "text/html", body: `<!doctype html><html lang="ko" data-mode="app" data-theme="${width < 500 ? "dark" : "light"}">
        <meta charset="utf-8">${styles}<body><dialog id="dlg"></dialog><div id="toasts"></div><div id="tip"></div>
        <section class="view" id="fixture"></section><script src="/static/chart.js"></script><script type="module">(${fixture})();</script>` });
    }
    if (/^\/static\/[\w.-]+\.(js|css)$/.test(url.pathname)) {
      const file = path.join(__dirname, "../../askdb", url.pathname);
      return route.fulfill({ body: fs.readFileSync(file), contentType: file.endsWith(".js") ? "text/javascript" : "text/css" });
    }
    return route.abort();
  });
  await page.goto("http://fixture.invalid/");
  const key = (name) => page.locator(`[data-key="${name}"]`).first();
  await key("wk-retro-later").click();
  await key("wg-batch-1").uncheck();
  assert(await key("wg-start").isDisabled());
  await key("wg-batch-1").check();
  assert(await key("wg-start").isEnabled());
  await key("wg-check").click();
  await key("wg-check-filter").waitFor();
  await key("wg-check-next").click();
  assert.equal(await page.locator(".wg-check-item").count(), 3);
  await key("wg-check-filter").selectOption("S3");
  assert.equal(await page.locator(".wg-check-item").count(), 1);
  assert.equal(await page.locator("img").count(), 0);
  assert((await page.locator("#dlg .dlg-body").evaluate((box) => box.scrollWidth - box.clientWidth)) <= 1);
  await page.getByLabel("AI 요청 한도").fill("101");
  assert(await key("wg-check-model").isDisabled());
  await page.getByLabel("AI 요청 한도").fill("1");
  await key("wg-check-model").click();
  await key("wg-check-ok").click();
  await key("wg-stop-check").click();
  await key("wg-check-exempt-0").click();
  await key("wg-check-ok").click();
  await key("wg-check-include-0").click();
  await key("wg-check-ok").click();
  await key("wg-check-conform-0").click();
  await key("wg-check-ok").click();
  await key("wg-open-draft").click();
  assert.equal(await page.evaluate(() => window.navigation[2].rest.join("/")), "노트/검토0.md");
  const calls = await page.evaluate(() => window.calls);
  assert.deepEqual(calls.find((c) => c.body?.model)?.body.pages, ["노트/검토0.md"]);
  await page.evaluate(async () => {
    const jobs = await import("/static/aijobs.js");
    jobs.openJob({ id: "sample", target: "guide:sample", kind: "wiki_guide", project: "sample", result: {} });
  });
  await key("wg-sample").waitFor();
  assert((await key("wg-doc-0").innerText()).includes("이전 문의"));
  await key("wg-tab-guide").click();
  assert(await page.locator("#wg-panel-guide").isVisible());
  assert(await key("wg-sample-go").isEnabled());
  assert.deepEqual(errors, []);
  await page.close();
  console.log("wiki guide review WebKit OK", width);
}
(async () => {
  const browser = await webkit.launch();
  try { for (const width of [1280, 375]) await run(browser, width); } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exitCode = 1; });
