// Note templates (design wiki more §2): the choice in the new-note dialog, saving a note as one, the list.
import { h, btn, busy, openDialog, confirmDialog, toast } from "./ui.js";

const field = (label, input, id) => h("div", { class: "field" }, h("label", { for: id }, label), input);
const call = (app) => (path, method = "GET", body) => app.api(`${app.base()}/wiki/templates${path}`, method, body);

// The select and the preview of the new-note dialog. `title` and `where` are its fields: a template
// fills an empty (or still suggested) title and picks its folder.
export function templateField(app, title, where, { manage }) {
  const select = h("select", { id: "wt-template", "data-key": "wt-template" }, h("option", { value: "" }, "빈 노트"));
  const preview = h("pre", { class: "wt-preview", hidden: true, "aria-label": "템플릿 미리 보기", tabindex: "0" });
  let list = [], suggested = "";
  select.addEventListener("change", () => {
    const given = list.find((t) => t.id === select.value);
    preview.hidden = !given;
    preview.textContent = given ? given.preview : "";
    if (!title.value.trim() || title.value === suggested) title.value = suggested = given ? given.suggest : "";
    if (given && given.folder && [...where.options].some((o) => o.value === given.folder)) where.value = given.folder;
  });
  call(app)("").then((data) => {
    list = data.templates;
    select.append(...list.map((t) => h("option", { value: t.id }, t.builtin ? t.name : `${t.name} (내 템플릿)`)));
  }).catch(() => {});   // without the list a blank note can still be made
  const link = btn("템플릿 관리", manage, { kind: "quiet small", attrs: { "data-key": "wt-manage" } });
  return { value: () => select.value, nodes: [field("템플릿", select, "wt-template"), preview, link] };
}

export function saveAsTemplate(app, path, title) {
  const input = h("input", { type: "text", id: "wt-tname", maxlength: "60", autocomplete: "off", value: title.slice(0, 60),
    autofocus: true, "data-key": "wt-tname" });
  const submit = h("button", { type: "submit", class: "btn primary", "data-key": "wt-ok" }, "저장");
  const dialog = openDialog({
    title: "템플릿으로 저장",
    body: [field("템플릿 이름", input, "wt-tname"),
      h("p", { class: "muted" }, "저장된 글을 템플릿으로 만듭니다. {{날짜}}, {{시각}}, {{제목}}, {{담당자}}는 새 노트를 만들 때 채웁니다.")],
    footer: [btn("취소", () => dialog.close()), submit],
    onSubmit: () => {
      busy(submit, async () => {
        dialog.setError(null);
        await call(app)("", "POST", { name: input.value, from: path });
        dialog.close();
        toast("템플릿으로 저장했습니다");
      }).catch((error) => dialog.setError(error));
    },
  });
}

export async function manageTemplates(app) {
  const own = (await call(app)("")).templates.filter((t) => !t.builtin);
  const row = (t) => h("li", { class: "wt-trow" }, h("span", { class: "wt-tname" }, t.name),
    btn("고치기", () => editTemplate(app, t.id), { kind: "small", attrs: { "data-key": `wt-tedit-${t.id}` } }),
    btn("지우기", async () => {
      const yes = await confirmDialog({ title: "템플릿 지우기", text: `'${t.name}' 템플릿을 지웁니다. 되돌릴 수 없습니다.`, ok: "지우기", danger: true });
      try { if (yes) await call(app)(`/${t.id}`, "DELETE"); await manageTemplates(app); } catch (error) { toast(error.message); }
    }, { kind: "small", attrs: { "data-key": `wt-tdel-${t.id}` } }));
  const dialog = openDialog({
    title: "내 템플릿",
    body: [own.length ? h("ul", { class: "wt-tlist" }, own.map(row))
      : h("p", { class: "muted" }, "아직 없습니다. 노트의 ⋯ 메뉴에서 '템플릿으로 저장'을 고르면 여기에 생깁니다.")],
    footer: [btn("새 템플릿", () => editTemplate(app, null), { attrs: { "data-key": "wt-tnew" } }), btn("닫기", () => dialog.close())],
  });
}

async function editTemplate(app, id) {
  const given = id ? await call(app)(`/${id}`) : { name: "", title: "", folder: "", body: "" };
  const name = h("input", { type: "text", id: "wt-tname", maxlength: "60", value: given.name, "data-key": "wt-tname" });
  const title = h("input", { type: "text", id: "wt-ttitle", maxlength: "120", value: given.title, "data-key": "wt-ttitle" });
  const text = h("textarea", { id: "wt-tbody", rows: "14", "data-key": "wt-tbody" });
  text.value = given.body;
  const submit = h("button", { type: "submit", class: "btn primary", "data-key": "wt-ok" }, "저장");
  const dialog = openDialog({
    title: id ? "템플릿 고치기" : "새 템플릿", wide: true,
    body: [field("이름", name, "wt-tname"), field("새 노트 제목(선택)", title, "wt-ttitle"), field("내용", text, "wt-tbody")],
    footer: [btn("취소", () => manageTemplates(app)), submit],
    onSubmit: () => {
      busy(submit, async () => {
        dialog.setError(null);
        await call(app)(id ? `/${id}` : "", id ? "PUT" : "POST",
          { name: name.value, title: title.value, folder: given.folder, body: text.value });
        await manageTemplates(app);
      }).catch((error) => dialog.setError(error));
    },
  });
}
