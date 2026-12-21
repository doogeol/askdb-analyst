// Run with the locally provisioned Playwright WebKit. Every URL and every API response is a fixture.
const { webkit } = require("playwright-core");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");

async function fixture() {
  const stats = await import("/static/stats.js");
  const nav = await import("/static/statsnav.js");
  const at = "2026-12-19T08:15:00+09:00";
  const counts = { activity: 111, samples: 6, mean: 2800, median: 2000, p90: 4500, duration: 16800, phases: { model: 14000 },
    questions: 7, calls: 9, tools: 1, tokens: 11, limits: 1, failures: 1, stopped: 0, refresh: 2 };
  const wiki = { pages: 20, drafts: 7, reviewed: 13, overdue: 2, soon: 1, old: 0, topics: [["태그", 4]], ai_drafts: 2, stale: 1,
    cut: false, orphans: 5, missing: 2 };
  window.urls = [];
  const app = { state: { id: "sample" }, base: () => "/p", go: (...args) => { window.navigation = args; },
    openChat: (id) => { window.chat = id; }, wikiChanged() {}, fail: (e) => { throw e; },
    api: async (url) => {
      window.urls.push(url);
      const args = new URL(url, location.href).searchParams;
      if (url.endsWith("/note")) return { path: "notes/합계.md" };
      const offset = Number(args.get("offset"));
      const event = { at, a: "me", k: "wiki.save", target: "h:1" };
      const now = window.empty ? { ...counts, activity: 0, questions: 0, samples: 0, phases: {} } : counts;
      return { from: "2026-12-13", to: "2026-12-19", today: "2026-12-19", now, previous: counts, enabled: !window.empty, wiki,
        hours: Array.from({ length: 7 }, () => Array.from({ length: 24 }, (_, i) => i)), days: { "2026-12-19": 111 },
        cards: 3, boards: 1, apps: [{ hour: 2, day: 3, total: 7, caps: { hour: 20, day: 100 } }], groups: [counts], limit: 100, today_calls: 4,
        slow: [{ at, title: "질문 대화", cid: "c1", ms: 8000, phases: { model: 7000 } }],
        sources: [{ name: "자료 1", used: 1, files: 12, size: 6829 }], reasons: [["암호", 3]], available: true,
        sync: { at, n: { files_read: 8, files_total: 11, skipped: 3 }, r: "ok", d: 3000 },
        targets: { "h:1": { path: "notes/이름.md", area: "wiki", label: "<img onerror=alert()>", folderId: "h:2" },
          "h:2": { path: "notes", label: "노트 폴더", area: "wiki", folder: true } },
        items: offset ? [event] : [event, event], folders: [["노트 폴더", 12]], owners: [10], total: 101, offset };
    } };
  stats.init(app);
  window.jumpTo = (path) => { nav.activity(app, "wiki", path); return stats.enter(); };
  await stats.enter();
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
      const styles = ["look", "chart", "app", "shell", "views", "layout", "stats"].map((n) =>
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
  const check = async (part) => {
    await page.getByText(part, { exact: false }).first().waitFor({ state: "visible" });
    const delta = await page.locator(".scroll.pg").evaluate((box) => box.scrollWidth - box.clientWidth);
    assert(delta <= 1, `${part} overflow ${delta}px`);
  };
  await check("살펴볼 것");
  await page.locator("figure svg").first().waitFor();
  const csv = page.waitForEvent("download");
  await click("요약 CSV");
  assert((await csv).suggestedFilename().endsWith(".csv"));
  await click("노트로 저장");
  await click("노트 만들기");
  await page.waitForFunction(() => window.navigation?.[0] === "wiki");
  await click("속도"); await check("느린 질문");
  await click("질문 대화"); assert.equal(await page.evaluate(() => window.chat), "c1");
  await click("위키"); await check("태그별 노트 수");
  await click("자료"); await check("자료별 현황");
  await click("AI 사용"); await check("한도 알림");
  await click("활동"); await check("활동 101건");
  await page.evaluate(() => window.jumpTo("notes"));
  await page.getByLabel("하위 폴더 포함").uncheck();
  await page.getByLabel("누가").selectOption("job");
  await page.getByLabel("종류").selectOption("draft");
  await click("다음 100건");
  await check("이력 보기");
  await click("노트 열기");
  assert.equal(await page.evaluate(() => window.navigation[2].rest.join("/")), "notes/이름.md");
  assert.equal(await page.locator("img").count(), 0);
  await page.evaluate(() => window.jumpTo("notes/이름.md"));
  const urls = await page.evaluate(() => window.urls);
  assert(!urls.some((url) => decodeURIComponent(url).includes("이름")));
  assert(urls.some((url) => url.includes("actor=job") && url.includes("nested=0") && url.includes("offset=100")));
  assert(urls.at(-1).includes("scope=h%3A1"));
  await page.getByText("직접 선택").click();
  await page.getByLabel("시작일").fill("2026-12-18");
  await click("적용");
  assert((await page.evaluate(() => window.urls.at(-1))).includes("from=2026-12-18"));
  await page.evaluate(() => { window.empty = true; });
  await click("속도"); await check("이 기간에는 질문이 없습니다"); await check("통계 기록이 꺼져 있습니다");
  assert.deepEqual(errors, []);
  await page.close();
  console.log("stats WebKit OK", width);
}
(async () => {
  const browser = await webkit.launch();
  try { for (const width of [1280, 375]) await run(browser, width); } finally { await browser.close(); }
})().catch((e) => { console.error(e); process.exitCode = 1; });
