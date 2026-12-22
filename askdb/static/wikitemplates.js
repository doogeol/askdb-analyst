// Note templates (design wiki more §2): the choice in the new-note dialog, saving a note as one, the list.
import { h, fill, btn, busy, openDialog, confirmDialog, toast } from "./ui.js";

const field = (label, input, id) => h("div", { class: "field" }, h("label", { for: id }, label), input);
const call = (app) => (path, method = "GET", body) => app.api(`${app.base()}/wiki/templates${path}`, method, body);

// The select and the preview of the new-note dialog. `title` and `where` are its fields: a template
// fills an empty (or still suggested) title and picks its folder.
export function templateField(request, title, where, { manage, previous }) {
  const select = h("select", { id: "wt-template", "data-key": "wt-template" });
  const preview = h("pre", { class: "wt-preview", hidden: true, "aria-label": "템플릿 미리 보기", tabindex: "0" });
  const notice = h("div", { class: "row", role: "status", hidden: true });
  let list = previous?.selected ? [previous.selected] : [];
  let suggested = previous?.suggested || "";
  const current = () => list.find(t => t.id === select.value);
  function paint() {
    const given = current();
    preview.hidden = !given;
    preview.textContent = given ? given.preview : "";
  }
  function options(id) {
    fill(select, h("option", { value: "" }, "빈 노트"),
      list.map(t => h("option", { value: t.id }, t.builtin ? t.name : t.name + " (내 템플릿)")));
    if (list.some(t => t.id === id)) select.value = id;
    paint();
  }
  select.addEventListener("change", () => {
    const given = current();
    paint();
    if (!title.value.trim() || title.value === suggested) title.value = suggested = given ? given.suggest : "";
    if (given?.folder && [...where.options].some(o => o.value === given.folder)) {
      where.value = given.folder;
      where.dispatchEvent(new Event("change"));
    }
  });
  async function load() {
    select.disabled = true;
    notice.hidden = true;
    try {
      const id = select.value;
      list = (await request("")).templates;
      options(id);
      if (id && !select.value) {
        fill(notice, "선택했던 템플릿이 삭제되어 빈 노트로 바뀌었습니다.");
        notice.hidden = false;
      }
    } catch {
      fill(notice, h("span", { class: "help" }, "템플릿 목록을 불러오지 못했습니다."),
        btn("다시 시도", load, { kind: "small" }));
      notice.hidden = false;
    } finally { select.disabled = false; }
  }
  options(previous?.selected?.id);
  load();
  const link = btn("템플릿 관리", () => busy(link, manage), { kind: "quiet small", attrs: { "data-key": "wt-manage" } });
  return { value: () => select.value, snapshot: () => ({ selected: current(), suggested }),
    nodes: [field("템플릿", select, "wt-template"), notice, preview, link] };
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

export async function manageTemplates(request, resume, from) {
  const own = (await request("")).templates.filter((t) => !t.builtin);
  // A request can finish after a close or after another tool has opened the shared dialog.
  if (from ? !from.closest("dialog[open]") || from.inert : document.querySelector("#dlg[open]")) return;
  const edit = id => editTemplate(request, resume, id, dialog.form).catch(error => dialog.setError(error));
  const row = (t) => h("li", { class: "wt-trow" }, h("span", { class: "wt-tname" }, t.name),
    btn("고치기", () => edit(t.id), { kind: "small", attrs: { "data-key": `wt-tedit-${t.id}` } }),
    btn("지우기", async () => {
      const yes = await confirmDialog({ title: "템플릿 지우기", text: `'${t.name}' 템플릿을 지웁니다. 되돌릴 수 없습니다.`, ok: "지우기", danger: true });
      try {
        if (yes) await request(`/${t.id}`, "DELETE");
        await manageTemplates(request, resume);
      } catch (error) {
        toast(error.message);
        resume();
      }
    }, { kind: "small", attrs: { "data-key": `wt-tdel-${t.id}` } }));
  const dialog = openDialog({
    title: "내 템플릿", onClose: () => { if (dialog.form.isConnected) resume(); },
    body: [own.length ? h("ul", { class: "wt-tlist" }, own.map(row))
      : h("p", { class: "muted" }, "아직 없습니다. 노트의 ⋯ 메뉴에서 '템플릿으로 저장'을 고르면 여기에 생깁니다.")],
    footer: [btn("새 템플릿", () => edit(null), { attrs: { "data-key": "wt-tnew" } }), btn("닫기", () => dialog.close())],
  });
}

async function editTemplate(request, resume, id, from) {
  const given = id ? await request(`/${id}`) : { name: "", title: "", folder: "", body: "" };
  if (!from.closest("dialog[open]")) return;
  const name = h("input", { type: "text", id: "wt-tname", maxlength: "60", value: given.name, "data-key": "wt-tname" });
  const title = h("input", { type: "text", id: "wt-ttitle", maxlength: "120", value: given.title, "data-key": "wt-ttitle" });
  const text = h("textarea", { id: "wt-tbody", rows: "14", "data-key": "wt-tbody" });
  text.value = given.body;
  const submit = h("button", { type: "submit", class: "btn primary", "data-key": "wt-ok" }, "저장");
  const dialog = openDialog({
    title: id ? "템플릿 고치기" : "새 템플릿", wide: true, onClose: () => { if (dialog.form.isConnected) resume(); }, guard: () => !submit.disabled,
    body: [field("이름", name, "wt-tname"), field("새 노트 제목(선택)", title, "wt-ttitle"), field("내용", text, "wt-tbody")],
    footer: [btn("취소", () => {
      if (!submit.disabled) manageTemplates(request, resume, dialog.form).catch(error => dialog.setError(error));
    }), submit],
    onSubmit: () => {
      busy(submit, async () => {
        dialog.setError(null);
        await request(id ? `/${id}` : "", id ? "PUT" : "POST",
          { name: name.value, title: title.value, folder: given.folder, body: text.value });
        // The write succeeded even if refreshing the list fails. Do not offer a duplicate save.
        await manageTemplates(request, resume, dialog.form).catch(error => {
          toast(error.message);
          dialog.close();
        });
      }).catch((error) => dialog.setError(error));
    },
  });
}
