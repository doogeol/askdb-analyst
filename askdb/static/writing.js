// Each selection is scoped to this project. One-off choices stay in memory until their question is accepted.
import { h, btn, busy, openDialog, toast, downloadFrom } from "./ui.js";

const pending = new Map();
const targets = new WeakMap();
const scopeKey = (project, chat, path) => JSON.stringify([project, path || chat || "new"]);
const request = (app, project, data) => app.api(app.base(project) + "/writing", "POST", data);
const option = (value, name) => h("option", { value }, name);
const field = (label, node) => h("label", { class: "field" }, h("span", null, label), node);
const labels = { syntax: "문장 형식", tone: "말투", density: "분량", visual: "시각 자료", export: "기본 내보내기" };
const tones = ["syntax", "tone", "density"];

export function button(app, target, key) {
  const node = btn("양식", () => open(app, target(), node).catch(app.fail),
    { kind: "quiet small writing-pick", attrs: { "data-key": key, "aria-haspopup": "dialog" } });
  targets.set(node, target);
  queueMicrotask(() => paint(app, node));
  return node;
}

function caption(node, item) {
  node.textContent = item?.id && item.id !== "general" ? item.name : "양식";
  node.title = "문서 양식 · " + (item?.name || "일반");
  node.setAttribute("aria-label", node.title);
}

export function paint(app, node) {
  const target = targets.get(node);
  if (!target || !app.state.id) return;
  const { chat, path } = target();
  const key = scopeKey(app.state.id, chat, path);
  if (node.dataset.choice === key) return;
  node.dataset.choice = key;
  const once = pending.get(key);
  if (once) { caption(node, once.model); return; }
  request(app, app.state.id, { chat, path }).then((data) => {
    if (node.dataset.choice === key) caption(node, data.selected);
  }).catch(() => { caption(node, null); });
}

function refresh(app) {
  for (const node of document.querySelectorAll(".writing-pick")) {
    delete node.dataset.choice;
    paint(app, node);
  }
}

export async function apply(app, project, previous, chat, body, path = null) {
  const key = scopeKey(project, previous, path);
  const draft = pending.get(key);
  if (!draft) return () => {};
  body.writing_style = draft.model;
  if (draft.save) await request(app, project, { chat, path, scope: "chat", choice: draft.model });
  return () => {
    if (pending.get(key) === draft) pending.delete(key);
    refresh(app);
  };
}

function download(value) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2)], { type: "application/json" }));
  const link = h("a", { href: url, download: "문서양식.json", hidden: true });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export async function open(app, { chat, path, manage = false }, node) {
  const project = app.state.id;
  if (!project) { toast("프로젝트를 먼저 여세요."); return; }
  const key = scopeKey(project, chat, path);
  const data = await request(app, project, { chat, path });
  if (project !== app.state.id) return;
  const chosen = pending.get(key)?.model || data.selected;
  const choose = h("select", { name: "writing", "data-key": "writing-select" }, data.templates.map((item) => option(item.id, item.name)));
  const scope = h("select", { name: "scope" }, !manage && chat && option("once", "이번 질문만"),
    !manage && chat && option("chat", "이 대화 기본값"), path && option("page", "이 노트 기본값"),
    path?.includes("/") && option("folder", "이 폴더 기본값"), option("project", "프로젝트 기본값"));
  if (chat && !pending.has(key) && !manage) scope.value = "chat";
  const preview = h("p", { class: "help", "aria-live": "polite" });
  const controls = Object.fromEntries(Object.entries(data.options).map(([k, values]) =>
    [k, h("select", { name: k }, values.map((v) => option(v, k === "export" ? "." + v : v)))]));
  const name = h("input", { type: "text", maxlength: "60", name: "name" });
  const sections = h("textarea", { rows: 5, name: "sections", placeholder: "절 제목을 한 줄에 하나씩 적습니다." });
  const numbered = h("input", { type: "checkbox", name: "numbered" });
  const selected = () => data.templates.find((item) => item.id === choose.value);
  const model = () => ({ ...selected(), ...Object.fromEntries(tones.map((k) => [k, controls[k].value])) });
  const template = () => ({ ...model(), name: name.value.trim(), numbered: numbered.checked,
    sections: sections.value.split("\n").map((line) => line.trim()).filter(Boolean),
    visual: controls.visual.value, export: controls.export.value });
  const editor = h("details", { open: manage }, h("summary", null, "양식 복사·편집 및 가져오기"));
  const show = (item) => {
    choose.value = item.id;
    for (const k of Object.keys(controls)) controls[k].value = item[k];
    name.value = item.name;
    sections.value = item.sections.join("\n");
    numbered.checked = item.numbered;
    preview.textContent = item.sections.length ? item.sections.join(" → ") + " · " + item.visual + " · ." + item.export : "기본 자유 형식";
  };
  choose.addEventListener("change", () => {
    show(selected());
    if (choose.value === "custom") editor.open = true;
  });
  show(chosen);
  const file = h("input", { type: "file", accept: ".json", "aria-label": "양식 JSON 가져오기" });
  const add = async (value) => {
    const result = await request(app, project, { template: value });
    data.templates.push(result.template);
    choose.append(option(result.template.id, result.template.name));
    show(result.template);
    editor.open = false;
    toast("새 양식을 저장했습니다. 적용할 위치를 선택하세요.");
  };
  file.addEventListener("change", async () => {
    const source = file.files[0];
    if (!source) return;
    try {
      if (source.size > 16384) throw new Error("16KB 이하의 양식 파일을 선택하세요.");
      await add(JSON.parse(await source.text()));
    } catch (error) { dialog.setError(error); }
  });
  editor.append(h("div", { class: "stack" }, field("새 양식 이름", name), field("절 순서", sections),
    field(labels.visual, controls.visual), field(labels.export, controls.export),
    h("label", { class: "check" }, numbered, "제목에 번호 붙이기"),
    h("div", { class: "row" }, btn("새 양식으로 저장", () => add(template()).catch((error) => dialog.setError(error)),
      { attrs: { "data-key": "writing-save" } }), btn("JSON 내보내기", () => download(template()))),
    field("JSON 가져오기", file)));
  const ok = h("button", { type: "submit", class: "btn primary", "data-key": "writing-apply" }, "적용");
  const set = async (value) => {
    if (scope.value === "once" || (scope.value === "chat" && chat === "new")) {
      if (value) pending.set(key, { model: value, save: scope.value === "chat" });
      else pending.delete(key);
    } else {
      await request(app, project, { chat, path, scope: scope.value, choice: value });
      pending.delete(key);
    }
    dialog.close();
    if (node) caption(node, value);
    refresh(app);
  };
  const dialog = openDialog({ title: manage ? "양식 관리" : "문서 양식", body: h("div", { class: "stack" },
    field("양식", choose), preview, field("적용 위치", scope),
    h("div", { class: "row" }, tones.map((k) => field(labels[k], controls[k]))), editor),
    footer: [btn("기본값 복원", () => set(null).catch((error) => dialog.setError(error))), btn("취소", () => dialog.close()), ok],
    onSubmit: () => busy(ok, async () => { try { await set(model()); } catch (error) { dialog.setError(error); } }) });
}

export function card(app) {
  return h("div", { class: "card set-card" }, h("h3", null, "문서 양식"),
    h("p", { class: "help" }, "프로젝트의 기본 양식을 고르거나 새 양식을 저장하고 가져옵니다."),
    btn("양식 관리", () => open(app, { manage: true }).catch(app.fail), { attrs: { "data-key": "writing-manage" } }));
}

export function label(entry, url) {
  const model = entry.writing_style;
  if (!model) return null;
  const fmt = model.export;
  const href = fmt === "pptx" ? url + "/deck.pptx" : url + "/document?format=" + fmt;
  return h("div", { class: "row writing-used" }, h("strong", null, model.name),
    entry.style_notice && h("span", { class: "help" }, entry.style_notice),
    btn("." + fmt + " 내려받기", () => downloadFrom(href, "답변." + fmt), { kind: "small quiet", glyph: "down" }));
}
