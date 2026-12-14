// Change requests (design wiki more §5): a returned file becomes a proposal, seen as a diff and taken
// whole or in parts.
import { h, btn, openDialog, toast, num } from "./ui.js";

const MAX_FILE = 2_000_000;
const STATE = { open: "열림", accepted: "반영함", partly: "일부 반영", rejected: "반려함" };
const call = (app) => (path, method = "GET", body) => app.api(`${app.base()}/wiki/requests${path}`, method, body);
const say = (error) => toast(error.message || String(error), { ms: 6000 });

// UTF-8 first, then CP949 (the browser's euc-kr), as for other returned files.
async function decode(file) {
  const bytes = await file.arrayBuffer();
  for (const codec of ["utf-8", "euc-kr"]) {
    try { return new TextDecoder(codec, { fatal: true }).decode(bytes); } catch { /* the next one */ }
  }
  return new TextDecoder("utf-8").decode(bytes);
}

export function requestFromFile(app, path, { changed }) {
  const picker = h("input", { type: "file", accept: ".md,.txt,text/markdown,text/plain", hidden: true, "data-key": "wk-req-file" });
  picker.addEventListener("cancel", () => picker.remove());
  picker.addEventListener("change", async () => {
    const file = picker.files[0];
    picker.remove();
    if (!file) return;
    if (!/\.(md|txt)$/i.test(file.name)) { toast("마크다운(.md)이나 글(.txt) 파일만 열 수 있습니다."); return; }
    if (file.size > MAX_FILE) { toast("파일은 2MB까지입니다."); return; }
    try {
      const made = await call(app)("", "POST", { path, body: await decode(file), from: "file", note: file.name });
      changed();
      await openRequest(app, made.id, { changed });
    } catch (error) { say(error); }
  });
  document.body.append(picker);
  picker.click();
}

export async function openRequests(app, { changed, path = null }) {
  const all = (await call(app)("")).requests.filter((r) => !path || r.path === path);
  const row = (r) => h("li", { class: "wt-trow" },
    h("button", { type: "button", class: "wk-blbtn wt-tname", "data-key": `wk-req ${r.id}`,
      onclick: () => openRequest(app, r.id, { changed }).catch(say) }, r.title || r.path),
    h("span", { class: "muted" }, [r.author?.name, r.note, String(r.created).slice(0, 10), STATE[r.status]].filter(Boolean).join(" · ")));
  const dialog = openDialog({
    title: "변경 요청", wide: true,
    body: [all.length ? h("ul", { class: "wt-tlist" }, all.map(row))
      : h("p", { class: "muted" }, "요청이 없습니다. 노트의 ⋯ 메뉴에서 동료가 고친 파일을 열면 여기에 생깁니다.")],
    footer: [btn("닫기", () => dialog.close())],
  });
}

export async function openRequest(app, id, { changed }) {
  const given = await call(app)(`/${id}`);
  const open = given.status === "open";
  const picked = new Set(given.hunks.filter((x) => x.applies).map((x) => x.n));
  const submit = h("button", { type: "submit", class: "btn primary", "data-key": "wt-ok" }, "고른 부분 반영");
  const count = () => { submit.disabled = !open || !picked.size; };
  const side = (lines, cls, sign) => lines.map((line) => h("div", { class: `wk-req-line ${cls}` }, `${sign} ${line}`));
  const hunk = (x) => h("li", { class: `wk-req-hunk${x.applies ? "" : " is-gone"}` },
    h("label", { class: "wk-req-pick" },
      h("input", { type: "checkbox", checked: open && picked.has(x.n), disabled: !open || !x.applies, "data-key": `wk-req-h ${x.n}`,
        onchange: (e) => { if (e.target.checked) picked.add(x.n); else picked.delete(x.n); count(); } }),
      x.applies ? `${num(x.line)}번째 줄` : "그 사이 바뀐 곳이라 반영할 수 없습니다"),
    side(x.old, "del", "−"), side(x.new, "add", "+"));
  const finish = async (action) => {
    try {
      const reply = await call(app)(`/${id}`, "POST", { action, sha: given.sha, picks: [...picked] });
      dialog.close();
      toast(reply.status === "rejected" ? "반려했습니다" : "반영했습니다. 고치기 전 글은 '이전 버전'에 있습니다.");
      changed();
    } catch (error) { dialog.setError(error); }
  };
  const dialog = openDialog({
    title: `변경 요청 · ${given.title}`, wide: true,
    body: [h("p", { class: "muted" }, [given.author?.name, given.note, String(given.created).slice(0, 10), STATE[given.status]].filter(Boolean).join(" · ")),
      open && given.changed && h("p", { class: "help" }, "요청을 만든 뒤에 노트가 바뀌었습니다. 지금 글에 맞춰 보여 줍니다."),
      given.hunks.length ? h("ul", { class: "wk-req-list", "data-scroll": "req" }, given.hunks.map(hunk))
        : h("p", { class: "muted" }, "다른 곳이 없습니다.")],
    footer: [btn("닫기", () => dialog.close()),
      open && btn("반려", () => finish("reject"), { attrs: { "data-key": "wk-req-reject" } }), open && submit].filter(Boolean),
    onSubmit: () => finish("accept"),
  });
  count();
}
