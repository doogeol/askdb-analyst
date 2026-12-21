// Offline smoke for the real DOM modules with a delayed, in-memory API.
// Run with a local Playwright + WebKit installation: node tests/browser/share_sched.cjs
const { webkit } = require("playwright-core");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

async function fixture() {
  const share = await import("/static/wikishare.js");
  const jobs = await import("/static/agentjobs.js");
  const time = "2026-12-23T09:30:00+09:00";
  const kinds = ["encyclopedia", "ask", "digest"].map((id) => ({ id, label: id, ready: true }));
  let job = null, view = null;
  const status = (state) => ({ state, line: "일정", word: state, next_due: job.enabled ? time : null });
  const listing = { kinds, local_time: time, defaults: { target_chat: "예약", target_wiki: "백과",
    budget: { calls_run: 40, calls_day: 120, pages_run: 20, out_tokens_run: 200000 } } };
  const mock = window.mock = { mode: "personal", enabled: true, allowed: true, shown_host: "pc.invalid", links: [],
    port: 8090, allow_unlimited: true, default_expiry: "1d", attempts: 0 };
  Object.defineProperty(navigator, "clipboard", { value: { writeText: async (value) => { mock.copied = value; } } });
  const app = { base: () => "", exportUrl: () => "#", advanced: () => false, hasExcel: () => false,
    state: { id: "test", view: "agent" }, fail: (error) => { throw error; },
    go: (_, id, next) => jobs.enter(next.job, next.sub), hashOf: (_, next) => "#" + next.sub,
    async api(url, method = "GET", body) {
      if (url.endsWith("/build")) return { build: "test", name: "note", report: { bytes: 20, turns: 2, cards: 3 } };
      if (url.startsWith("/wiki/shares?")) return structuredClone(mock);
      if (url === "/api/share/qr") return { rows: ["1"] };
      if (url === "/api/share/open-confirm") { mock.open_confirmed = true; return {}; }
      if (url === "/api/share") { Object.assign(mock, body); return {}; }
      if (url === "/wiki/shares" && method === "POST") {
        mock.attempts += 1;
        await new Promise((resolve) => setTimeout(resolve, 250));
        if (mock.refused) throw new Error("시험 오류");
        const link = { id: "link", url: "http://pc.invalid/s/fake", running: true, opens: 0, coded: !!body.code,
          expires: Date.now() / 1000 + 3600, unlimited: body.expires === "unlimited", left: 3600 };
        mock.links = [link];
        return { id: link.id, url: link.url };
      }
      if (url === "/wiki/shares/link" && method === "DELETE") { mock.links = []; return {}; }
      if (url === "/api/sched/settings") return { calls_day_all: 50 };
      if (url === "/sched/options") return { sources: [{ name: "manual" }], wiki_folders: [], subs: [],
        connections: [{ id: "connection", name: "연결", ready: true }] };
      if (url === "/sched" && method === "GET") return { ...listing, jobs: job ? [{ ...job, status: view }] : [] };
      if (method === "POST" && url === "/sched") {
        job = { ...body, id: "j0000000001" };
        view = status("idle");
      } else if (method === "PATCH") {
        if (body.keep === 0) throw new Error("보관 개수 오류");
        Object.assign(job, body);
        view = status("idle");
      } else if (url.endsWith("/run")) view = status("waiting");
      else if (url.endsWith("/stop")) view = status("idle");
      else if (method === "DELETE") { job = null; return {}; }
      else if (url !== "/sched/j0000000001") throw new Error(url);
      return { job: { ...job, status: view }, proposals: [], runs: [] };
    } };
  window.showShare = (kind) => {
    if (kind === "note") share.openShare(app, "note");
    if (kind === "chat") share.openChatShare(app, "chat");
    if (kind === "dash") share.openDashShare(app, "dash", "대시보드");
  };
  jobs.init(app, document.querySelector("#jobs"), { changed() {} });
  jobs.enter();
}

async function check(browser, width) {
  const page = await browser.newPage({ viewport: { width, height: 780 }, timezoneId: "UTC" });
  const errors = [];
  page.on("pageerror", (error) => { errors.push(error.message); console.error(error); });
  page.setDefaultTimeout(4000);
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.hostname !== "fixture.invalid") return route.abort();
    if (url.pathname === "/") {
      const styles = ["look", "app", "shell", "views", "agent", "wiki"].map((name) =>
        `<link rel="stylesheet" href="/static/${name}.css">`).join("");
      return route.fulfill({ contentType: "text/html", body: `<!doctype html><html lang="ko" data-mode="${width < 500 ? "app" : "desk"}">
        <meta charset="utf-8">${styles}<body><dialog id="dlg"></dialog><div id="toasts"></div>
        <div id="jobs" class="scroll pg"></div><script type="module">(${fixture})();</script>` });
    }
    if (/^\/static\/[\w.-]+\.(js|css)$/.test(url.pathname)) {
      const file = path.join(__dirname, "../../askdb", url.pathname);
      return route.fulfill({ body: fs.readFileSync(file), contentType: file.endsWith(".js") ? "text/javascript" : "text/css" });
    }
    return route.fulfill({ contentType: "text/html", body: "preview" });
  });
  await page.goto("http://fixture.invalid/");
  const key = (id) => page.locator(`[data-key="${id}"]`);
  const click = (id) => key(id).click();
  const fill = (id, value) => key(id).fill(value);
  const set = (values) => page.evaluate((changes) => Object.assign(window.mock, changes), values);
  const open = async (kind) => {
    await page.evaluate((which) => window.showShare(which), kind);
    await click("wk-share-tab-link");
  };
  await key("job-new").waitFor();
  const close = async () => { await click("wk-share-close"); await page.locator("#dlg").waitFor({ state: "hidden" }); };
  await set({ enabled: false });
  await open("note");
  await key("wk-share-settings").waitFor();
  assert.equal(await key("wk-share-make").isVisible(), false);
  await close();
  await set({ enabled: true, shown_host: null });
  await open("chat");
  await key("wk-share-host").waitFor();
  assert(await key("wk-share-make").isDisabled());
  await close();
  await set({ shown_host: "pc.invalid" });
  for (const kind of ["note", "chat", "dash"]) {
    await open(kind);
    await key("wk-share-expiry").waitFor();
    if (kind === "note") {
      await click("wk-mode-open");
      assert(await key("wk-share-make").isDisabled());
      await click("wk-mode-open-confirm");
      await fill("wk-share-new-code", "abcd");
      await click("wk-share-make");
      await page.getByText("접근 코드는 8~64자로 적어 주세요.").waitFor();
      await fill("wk-share-new-code", "test-code");
      await set({ refused: true });
      await click("wk-share-make");
      await page.getByText("시험 오류").waitFor();
      assert.equal(await key("wk-share-new-code").inputValue(), "test-code");
      await set({ refused: false });
    }
    await key("wk-share-expiry").selectOption(kind === "chat" ? "unlimited" : "1h");
    await click("wk-share-make");
    assert(await key("wk-share-make").isDisabled());
    await key("wk-share-done").waitFor();
    assert.equal(await key("wk-share-make").isVisible(), false);
    assert.equal(await key("wk-share-new-code").isVisible(), false);
    await page.getByText(kind === "chat" ? "기한 없음" : "만료 ", { exact: false }).first().waitFor();
    await click("wk-share-copy");
    assert.equal(await page.evaluate(() => window.mock.copied), "http://pc.invalid/s/fake");
    await click("wk-share-qr");
    await page.locator(".qr-svg").waitFor();
    assert(await page.locator(".dlg-body").evaluate((el) => el.scrollWidth <= el.clientWidth + 1));
    if (kind === "chat") {
      await close();
      await open(kind);
      await key("wk-share-url").waitFor();
    }
    await click("wk-share-revoke");
    await key("wk-share-url").waitFor({ state: "hidden" });
    await close();
  }
  assert.equal(await page.evaluate(() => window.mock.attempts), 4);
  await click("job-new");
  await fill("ag-new-name", "일간");
  await fill("ag-new-text", "정리");
  await click("ag-new-src-manual");
  await click("job-save");
  await key("job-next").waitFor();
  assert.match(await key("job-next").textContent(), /09:30:00 .*UTC\+09:00/);
  await click("job-j0000000001-edit");
  await click("ag-edit-kind-ask");
  await fill("ag-edit-chat", "보관");
  await fill("ag-edit-model", "demo");
  await fill("ag-edit-tokens-run", "5000");
  await fill("ag-edit-keep", "0");
  await click("settings-save");
  await page.getByText("보관 개수 오류").waitFor();
  await fill("ag-edit-keep", "7");
  await click("settings-save");
  await page.getByText("설정을 저장했습니다.", { exact: true }).waitFor();
  for (const [keyName, value] of [["keep", "7"], ["chat", "보관"], ["tokens-run", "5000"], ["model", "demo"]]) {
    assert.equal(await key("ag-edit-" + keyName).inputValue(), value);
  }
  await click("jobpage-run");
  await click("jobpage-stop");
  await click("jobpage-on");
  await key("job-next").waitFor({ state: "hidden" });
  await click("settings-delete");
  await page.locator("dialog").getByRole("button", { name: "삭제" }).click();
  await key("job-new").waitFor();
  assert.deepEqual(errors, []);
  console.log(`Offline shares + jobs OK at ${width}px`);
  await page.close();
}
(async () => {
  const browser = await webkit.launch();
  try {
    for (const width of [1280, 375]) await check(browser, width);
  } finally {
    await browser.close();
  }
})();
