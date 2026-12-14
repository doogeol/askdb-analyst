// Comments on a note (design wiki more §5): a section of the info pane; the words a comment is pinned
// to are marked with the CSS highlight API, so the drawn text itself is never touched.
import { h, btn, busy, confirmDialog, toast, num } from "./ui.js";

const squash = (text) => String(text).replace(/\s+/g, " ").trim();

export function createComments({ app, area }) {
  const id = "wk-comments-head";
  const head = h("h3", { class: "wk-ihead", id }, "댓글");
  const list = h("div", { class: "wk-cms" });
  const input = h("input", { type: "text", class: "input", maxlength: "4000", autocomplete: "off",
    "aria-label": "새 댓글", placeholder: "댓글", "data-key": "wk-cm-new" });
  const who = h("input", { type: "text", class: "input", maxlength: "40", autocomplete: "off",
    "aria-label": "글쓴이(비우면 내 이름)", placeholder: "글쓴이", "data-key": "wk-cm-who" });
  const picked = h("p", { class: "wk-cm-quote", hidden: true });
  const send = h("button", { type: "submit", class: "btn small", "data-key": "wk-cm-add" }, "남기기");
  const form = h("form", { class: "wk-cm-form" }, picked, input, h("div", { class: "wk-cm-row" }, who, send));
  const el = h("section", { class: "wk-isec", "aria-labelledby": id }, head, list, form);
  let path = "", items = [], selected = null, turn = 0;

  const url = (rest = "") => `${app.base()}/wiki/comments/${path.split("/").map(encodeURIComponent).join("/")}${rest}`;
  const say = (error) => toast(error.message || String(error), { ms: 6000 });

  // The words marked in the page's text, remembered while the focus moves to the pane.
  function remember() {
    const found = getSelection();
    if (!found || found.isCollapsed || !found.rangeCount) return;
    const range = found.getRangeAt(0);
    const node = range.commonAncestorContainer.nodeType === 1 ? range.commonAncestorContainer : range.commonAncestorContainer.parentElement;
    const md = node?.closest(".md");
    if (!md || !area().contains(md)) return;
    const quote = squash(found.toString()).slice(0, 300);
    if (!quote) return;
    const block = node.closest("[data-line]") || md;
    const whole = squash(block.textContent), at = whole.indexOf(quote);
    selected = { quote, line: Number(block.getAttribute("data-line")) || 1,
      before: at > 0 ? whole.slice(Math.max(0, at - 60), at).trim() : "",
      after: at >= 0 ? whole.slice(at + quote.length, at + quote.length + 60).trim() : "" };
    picked.textContent = `“${quote}”`;
    picked.hidden = false;
  }
  document.addEventListener("selectionchange", remember);

  function unpick() { selected = null; picked.hidden = true; }
  picked.addEventListener("click", unpick);
  picked.title = "눌러서 고른 글 빼기";

  // Where each anchored, open comment's words are in the drawn page.
  function ranges() {
    const out = [];
    const md = area().querySelector(".md");
    if (!md) return out;
    for (const item of items) {
      if (item.status !== "open" || item.lost || !item.anchor) continue;
      const blocks = [...md.querySelectorAll("[data-line]")];
      const near = blocks.filter((b) => Number(b.getAttribute("data-line")) <= item.at).pop() || md;
      const range = find(near, item.anchor.quote) || find(md, item.anchor.quote);
      if (range) out.push({ item, range });
    }
    return out;
  }
  function find(root, quote) {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let text = "";
    const places = [];
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      for (let i = 0; i < node.data.length; i++) {
        const c = /\s/.test(node.data[i]) ? " " : node.data[i];
        if (c === " " && text.endsWith(" ")) continue;
        text += c;
        places.push([node, i]);
      }
    }
    const at = text.indexOf(quote);
    if (at < 0 || !quote) return null;
    const range = document.createRange();
    range.setStart(places[at][0], places[at][1]);
    const last = places[at + quote.length - 1];
    range.setEnd(last[0], last[1] + 1);
    return range;
  }
  function mark() {
    if (!window.CSS?.highlights || !window.Highlight) return;
    CSS.highlights.set("wk-comment", new Highlight(...ranges().map((r) => r.range)));
  }

  function goTo(item) {
    const found = ranges().find((r) => r.item.id === item.id);
    found?.range.startContainer.parentElement.scrollIntoView({ block: "center" });
  }

  const act = (run) => async () => {
    try { await run(); await load(); } catch (error) { say(error); }
  };

  function rowOf(item) {
    const reply = h("input", { type: "text", class: "input", maxlength: "4000", autocomplete: "off",
      "aria-label": "답글", placeholder: "답글 쓰고 Enter", "data-key": `wk-cm-reply ${item.id}`,
      onkeydown: (e) => {
        if (e.isComposing || e.keyCode === 229 || e.key !== "Enter" || !reply.value.trim()) return;
        e.preventDefault();
        act(() => app.api(url(), "POST", { body: reply.value, reply_to: item.id, author: who.value }))();
      } });
    const by = (c) => h("span", { class: "muted" }, [c.author?.name, String(c.created || "").slice(0, 10)].filter(Boolean).join(" · "));
    return h("li", { class: `wk-cm${item.status === "done" ? " is-done" : ""}` },
      item.lost && h("span", { class: "chip warn" }, "위치를 잃음"),
      item.anchor && h("button", { type: "button", class: "wk-cm-quote", "data-key": `wk-cm-go ${item.id}`, onclick: () => goTo(item) }, `“${item.anchor.quote}”`),
      h("p", { class: "wk-cm-body" }, item.body), by(item),
      (item.replies || []).map((r) => h("div", { class: "wk-cm-reply" }, h("p", { class: "wk-cm-body" }, r.body), by(r))),
      h("div", { class: "wk-cm-row" },
        btn(item.status === "done" ? "다시 열기" : "완료", act(() => app.api(url(`/${item.id}`), "PUT", { status: item.status === "done" ? "open" : "done" })),
          { kind: "quiet small", attrs: { "data-key": `wk-cm-done ${item.id}` } }),
        btn("지우기", async () => {
          if (!await confirmDialog({ title: "댓글 지우기", text: "댓글과 답글을 지웁니다. 되돌릴 수 없습니다.", ok: "지우기", danger: true })) return;
          await act(() => app.api(url(`/${item.id}`), "DELETE"))();
        }, { kind: "quiet small", attrs: { "data-key": `wk-cm-del ${item.id}` } })),
      item.status === "open" && reply);
  }

  function paint() {
    const open = items.filter((c) => c.status === "open").length;
    head.textContent = open ? `댓글 ${num(open)}` : "댓글";
    const done = items.filter((c) => c.status === "done");
    list.replaceChildren(
      h("ul", { class: "wk-cmlist" }, items.filter((c) => c.status !== "done").map(rowOf)),
      done.length ? h("details", null, h("summary", null, `완료 ${num(done.length)}`), h("ul", { class: "wk-cmlist" }, done.map(rowOf))) : "");
    mark();
  }

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    if (!input.value.trim()) return;
    busy(send, async () => {
      await app.api(url(), "POST", { body: input.value, anchor: selected, author: who.value });
      input.value = who.value = "";   // another person's name is typed each time
      unpick();
      await load();
    }).catch(say);
  });

  async function load() {
    const mine = ++turn, wanted = path;
    const reply = await app.api(url());
    if (mine !== turn || wanted !== path) return;
    items = reply.items;
    who.placeholder = reply.me || "글쓴이";
    paint();
  }

  // Called each time the pane is painted: a new page is asked for, the same one is only marked again.
  let shownAt = "";
  function show(rel) {
    el.hidden = !rel || rel === "index.md";
    if (el.hidden) { path = shownAt = ""; items = []; CSS.highlights?.delete("wk-comment"); return; }
    const at = `${app.base()} ${rel}`;   // the same path in another project is another note
    if (at === shownAt) { mark(); return; }
    shownAt = at;
    path = rel;
    items = [];
    unpick();
    input.value = "";
    paint();
    load().catch(say);
  }

  return { el, show };
}
