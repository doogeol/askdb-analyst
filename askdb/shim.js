// What the desktop app adds to askdb's own pages so that they can do in its window what they do in a
// browser (docs/design-desktop-app.md §7). The app injects it; it is not served and not part of
// static/, whose files a browser gets unchanged. It draws nothing of its own: a banner or a toast
// is made with the page's own ui.js.
(() => {
  "use strict";
  // Only askdb's own top document. A sandboxed preview has the origin "null": it gets nothing.
  if (window.__askdb || window.top !== window || window.origin !== location.origin
      || location.hostname !== "127.0.0.1") return;
  const mac = /^Mac/.test(navigator.platform);

  // One message to the host, by the channel pywebview opened: there is no script of its own to
  // wait for, and nothing here needs eval, which the page's policy forbids.
  function post(name, args = [], id = null) {
    const params = [{ name, args, id }];
    const webkit = window.webkit?.messageHandlers?.jsBridge;
    if (webkit) webkit.postMessage(JSON.stringify({ funcName: "askdb", params, id: "0" }));
    else window.chrome?.webview?.postMessage(["askdb", JSON.stringify(params), "0"]);
  }
  let count = 0;
  const waiting = new Map();
  const call = (name, ...args) => new Promise((resolve, reject) => {
    waiting.set(++count, { resolve, reject });
    post(name, args, count);
  });
  const reply = (id, value, error) => {
    const found = waiting.get(id);
    waiting.delete(id);
    if (error) found?.reject(new Error(error));
    else found?.resolve(value);
  };

  // --- unsaved text: what would make a browser ask before leaving -----------------------------
  const unload = new Set();
  const add = window.addEventListener, remove = window.removeEventListener;
  window.addEventListener = function (type, listener, options) {
    if (type === "beforeunload" && listener) unload.add(listener);
    return add.call(this ?? window, type, listener, options);
  };
  window.removeEventListener = function (type, listener, options) {
    if (type === "beforeunload") unload.delete(listener);
    return remove.call(this ?? window, type, listener, options);
  };
  function dirty() {
    return [...unload, window.onbeforeunload].filter(Boolean).some((listener) => {
      const event = { type: "beforeunload", defaultPrevented: false, returnValue: "",
        preventDefault() { this.defaultPrevented = true; } };
      try {
        if (typeof listener === "function") listener.call(window, event);
        else listener.handleEvent(event);
      } catch {
        return false;
      }
      return event.defaultPrevented || !!event.returnValue;
    });
  }

  // --- new windows ----------------------------------------------------------------------------
  const absolute = (url) => new URL(url, location.href).href;
  const open = (url, features = "") => post("open", [absolute(url), String(features)]);
  window.open = (url, target, features = "") => {
    const handle = { closed: false, opener: null, focus() {}, close() { this.closed = true; },
      document: { title: "", body: { textContent: "" } },  // what a waiting tab is filled with
      location: { replace: (to) => open(to, features), assign: (to) => open(to, features),
        set href(to) { open(to, features); } } };
    if (url) open(url, features);
    return url && /noopener|noreferrer/.test(features) ? null : handle;
  };
  function link(event) {
    const anchor = !event.defaultPrevented && event.target.closest?.("a[href], area[href]");
    if (!anchor || anchor.hasAttribute("download") || (event.type === "auxclick" && event.button !== 1)) return;
    if (anchor.target !== "_blank" && !(event.button === 1 || event.ctrlKey || event.metaKey || event.shiftKey)) return;
    event.preventDefault();
    open(anchor.getAttribute("href"));
  }
  add.call(window, "click", link);
  add.call(window, "auxclick", link);

  // --- keys a browser would have taken (on macOS the menu bar has them) -----------------------
  add.call(window, "keydown", (event) => {
    if (mac || event.altKey || event.metaKey) return;
    const key = event.key.toLowerCase();
    let name = null;
    if (event.ctrlKey) {
      name = { w: "close", n: event.shiftKey ? "launcher" : "new_window", q: "quit", r: "reload" }[key];
      if (key === "j" || key === "u") name = "";  // the engine's download and source panes never open
    } else if (key === "f5") name = "reload";
    if (name === null || name === undefined) return;
    event.preventDefault();
    event.stopPropagation();
    if (name && !event.repeat) post(name);
  }, true);

  // --- told by the host -----------------------------------------------------------------------
  // the whole address: a script the host injects has no base of its own to resolve a path against
  const ui = () => import(new URL("/static/ui.js", location.href).href);
  let banner = null, watched = null;
  async function showBanner(text) {
    const box = document.getElementById("banner");
    banner?.remove();
    banner = null;
    watched?.disconnect();
    if (box && !box.childElementCount) box.hidden = true;
    if (!box || !text) return;
    const { h, btn, callout } = await ui();
    banner = callout("crit", h("p", null, text), { action: btn("지금 다시 연결", () => post("retry"), { kind: "small" }) });
    const keep = () => {  // the page repaints its banner: ours stays in it
      if (banner && banner.parentElement !== box) box.prepend(banner);
      if (banner && box.hidden) box.hidden = false;
      for (const other of box.children) {  // the page's own "connection lost" speaks of a terminal
        if (other !== banner && other.textContent.startsWith("서버와 연결이 끊겼습니다")) other.hidden = true;
      }
    };
    watched = new MutationObserver(keep);
    watched.observe(box, { childList: true, attributes: true });
    keep();
  }
  async function saved(name) {
    const { toast } = await ui();
    toast(`저장했습니다: ${name}`, { action: { label: "폴더 열기", onclick: () => post("reveal", [name]) } });
  }
  async function say(text) {
    (await ui()).toast(text);
  }
  // A window on a server says so where a folder path is typed.
  function server(host) {
    const note = () => {
      for (const field of document.querySelectorAll(".dl-field > .field, [data-type-panel=folder] > .field")) {
        if (field.querySelector("[data-remote]")) continue;
        const help = document.createElement("p");
        help.className = "help";
        help.dataset.remote = "";
        help.textContent = `이 경로는 서버(${host})의 경로입니다.`;
        field.append(help);
      }
    };
    new MutationObserver(note).observe(document.body, { childList: true, subtree: true });
    note();
  }

  window.__askdb = { call, post, reply, dirty, banner: showBanner, saved, say, server,
    ask: (id) => post("answer", [id, dirty()]) };

  function ready() {
    let title = null;
    const report = () => { if (document.title !== title) post("title", [(title = document.title)]); };
    new MutationObserver(report).observe(document.head, { childList: true, subtree: true, characterData: true });
    report();
    post("loaded");
  }
  if (document.readyState === "loading") add.call(document, "DOMContentLoaded", ready);
  else ready();
})();
