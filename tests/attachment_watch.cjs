// Exercise the actual composer state machine, with fake time and a server that can stop responding.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const text = fs.readFileSync(process.argv[2], "utf8");
const part = (a, b) => text.slice(text.indexOf(a), text.indexOf(b, text.indexOf(a)));
const model = part("const EXTENSIONS =", "export const APP_DATA_WARN") + part("let queue =", "function init()")
  + part("const trayOf =", "function chipState(");

async function exercise(problem) {
  let now = 0, serial = 0;
  const timers = new Map();
  const timer = (fn, ms) => { timers.set(++serial, { fn, due: now + ms }); return serial; };
  const flush = () => new Promise(resolve => setImmediate(resolve));
  const advance = async ms => {
    const end = now + ms;
    await flush();
    for (;;) {
      const next = [...timers.entries()].sort((a, b) => a[1].due - b[1].due)[0];
      if (!next || next[1].due > end) break;
      timers.delete(next[0]);
      now = next[1].due;
      next[1].fn();
      await flush();
    }
    now = end;
  };
  const tab = { tray: [] };
  const project = { warehouse: { exists: true }, sync: {} };
  const calls = [];
  const state = { project, tabs: new Map([["here", tab]]), cid: "here", turn: 1 };
  const api = async (url, method, body) => {
    calls.push([url, body]);
    if (url.endsWith("/files")) {
      if (problem === "poll") return new Promise(() => {});
      if (problem === "offline") throw new Error("offline");
      return { files: [{ path: "memo.md", state: problem ? "pending" : "ready", tables: [], notes: [] }] };
    }
    if (url.endsWith("/sync")) {
      project.busy = "sync";
      project.sync = { sync_id: "mine", running: true };
      return { sync_id: "mine" };
    }
    return {};
  };
  const app = { state, tabs: { cache: () => tab }, FEATURES: { attach: true }, base: () => "/p", api,
    loadProject: async () => {}, render() {}, schedule() {}, fail(e) { throw e; } };
  const upload = { ATTACHMENTS: "attachments", async attach(base, file, signal) {
    if (problem === "upload") return new Promise((_, reject) => signal?.addEventListener("abort", () => reject(new Error("abort"))));
    if (problem === "busy") throw Object.assign(new Error("busy"), { code: "busy" });
    return { stored: [{ path: file.name }] };
  } };
  const context = vm.createContext({ app, upload, AbortController, Date: { now: () => now }, keys: 0,
    peek: () => tab, setTimeout: timer, clearTimeout: id => timers.delete(id) });
  vm.runInContext(model, context);
  if (problem === "other") project.busy = "sync";
  const concurrent = problem === "answer" || problem === "swap-timeout";
  if (concurrent) {
    state.chats = { busy: "ask", running: [{ chat: "elsewhere" }] };
    project.busy = "ask";
  }
  context.attach([{ name: "memo.md", size: 12 }]);
  const item = tab.tray[0];
  assert.ok(context.holding(), problem);
  await advance(2200);
  if (concurrent) {
    assert.equal(calls.filter(([url]) => url.endsWith("/sync")).length, 1, "start while another chat is answering");
    assert.equal(project.sync.sync_id, "mine");
    project.sync.swapping = true;
    await advance(6 * 60 * 1000);
    assert.equal(item.state, "reading", "waiting for the old reader is not a stalled upload");
    assert.ok(context.holding(), "the attachment cannot be asked about before publication");
    assert.match(context.waitingFor(), /반영/);
    assert.equal(calls.filter(([url]) => url.endsWith("/sync")).length, 1);
    assert.equal(calls.filter(([url]) => url.endsWith("/cancel")).length, 0);
    if (problem === "swap-timeout") {
      await advance(10 * 60 * 1000);
      assert.equal(item.state, "stalled");
      assert.equal(context.holding(), "");
      const cancelled = calls.filter(([url]) => url.endsWith("/cancel"));
      assert.equal(cancelled.length, 1);
      assert.equal(cancelled[0][1].sync_id, "mine");
      return;
    }
    problem = "";
    project.busy = "ask";
    project.sync = { sync_id: "mine", running: false };
    await advance(3000);
    assert.equal(item.state, "ready");
    assert.equal(context.holding(), "");
    return;
  }
  if (problem === "cancel" || problem === "other") context.cancelAttachment(item);
  else await advance(16 * 60 * 1000);
  assert.equal(context.holding(), "", problem);
  assert.equal(item.state, "stalled", problem);
  assert.ok(item.notes[0], problem);
  const stopped = calls.filter(([url]) => url.endsWith("/cancel"));
  if (problem === "cancel" || problem === "sync") assert.equal(stopped[0][1].sync_id, "mine");
  if (problem === "other") assert.equal(stopped.length, 0);
  problem = "";
  project.busy = null;
  context.readAgain(item);
  await advance(3000);
  assert.equal(item.state, "ready");
  assert.equal(context.holding(), "");
}
(async () => {
  for (const mode of ["sync", "cancel", "other", "upload", "busy", "poll", "offline", "answer", "swap-timeout"]) await exercise(mode);
})().catch(error => { console.error(error); process.exitCode = 1; });
