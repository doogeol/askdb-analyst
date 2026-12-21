// A split reader shares the wiki's save operation and revision check. Only one pane edits at a time.
import { h, btn, fill, toast, errorCallout, skeleton } from "./ui.js";
import { renderInto } from "./markdown.js";
import { readable, withoutFront } from "./wikitext.js";

let owner = null;
const drafts = new Map();
window.addEventListener("beforeunload", (event) => {
  if (drafts.size) { event.preventDefault(); event.returnValue = ""; }
});

export function noteReader(app, root, group) {
  const head = h("div", { class: "dk-note-tools" });
  const box = h("article", { class: "scroll md dk-paper", tabindex: "0", "aria-label": "노트 본문" });
  root.append(head, box);
  let key = "", generation = 0, page;
  function leave() {
    if (owner === root) owner = null;
    generation++;
    key = "";
    page = null;
  }
  function paint(force = false) {
    const path = group.active()?.slice(2);
    const target = app.base() + "/wiki/pages/" + path?.split("/").map(encodeURIComponent).join("/");
    if (key === target && !force) return;
    key = target;
    const mine = ++generation;
    const fresh = () => mine === generation && key === target;
    const full = () => app.go("wiki", app.state.id, { rest: path.split("/") });
    const refresh = () => paint(true);
    function read() {
      if (!fresh()) return;
      if (owner === root) owner = null;
      const title = h("strong", { title: path }, page.title);
      fill(head, title, btn("위키 열기", full, { kind: "small quiet" }),
        btn("새로 고침", refresh, { kind: "small quiet" }),
        !page.html && !page.draft && btn(drafts.has(target) ? "편집 계속" : "편집", edit, { kind: "small", glyph: "edit" }));
      fill(box);
      if (page.html || page.draft) {
        fill(box, h("p", null, page.html ? "HTML 문서는 위키에서 볼 수 있습니다." : "저장되지 않은 초안이 있습니다. 위키에서 확인하세요."), btn("위키 열기", full));
      } else renderInto(box, readable(page.text), {});
    }
    function edit() {
      if (owner && owner !== root) { toast("다른 노트의 편집을 먼저 마쳐 주세요."); return; }
      owner = root;
      const held = drafts.get(target);
      const original = withoutFront(page.text);
      const text = h("textarea", { class: "input dk-edit", "aria-label": page.title + " 본문" });
      text.value = held?.text ?? original;
      const sha = held?.sha || page.sha;
      text.oninput = () => {
        if (text.value === original) drafts.delete(target);
        else drafts.set(target, { text: text.value, sha });
      };
      const status = h("span", { role: "status" });
      const cancel = btn("취소", () => { drafts.delete(target); read(); }, { kind: "small quiet" });
      const save = btn("저장", async () => {
        if (!fresh()) return;
        text.readOnly = save.disabled = cancel.disabled = true;
        try {
          await app.api(target, "POST", { action: "save", text: text.value, sha, keep: true, settle: true });
          if (drafts.get(target)?.text === text.value) drafts.delete(target);
          if (!fresh()) return;
          owner = null;
          app.wikiChanged();
          refresh();
          toast("노트를 저장했습니다.");
        } catch (e) {
          status.textContent = e.message;
          text.readOnly = save.disabled = cancel.disabled = false;
        }
      }, { kind: "small primary" });
      text.onkeydown = (e) => {
        if ((e.ctrlKey || e.metaKey) && e.key === "s") { e.preventDefault(); save.click(); }
      };
      fill(head, h("strong", { title: path }, page.title), cancel, save);
      fill(box, status, text);
      text.focus();
    }
    fill(head, h("strong", null, path));
    fill(box, skeleton());
    app.api(target).then((data) => {
      if (!fresh()) return;
      page = data;
      read();
    }, (error) => { if (fresh()) fill(box, errorCallout(error), btn("다시 시도", refresh)); });
  }
  return { paint, leave, reset: leave, focus: () => box.focus() };
}
