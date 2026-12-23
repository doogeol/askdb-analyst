// Each selection is scoped to this project. One-off choices stay in memory until their question is accepted.
import { h, btn, busy, openDialog, toast, downloadFrom } from "./ui.js";
import { parse } from "./markdown.js";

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
  request(app, app.state.id, { chat, path, summary: true }).then((data) => {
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
  if (draft.save) await request(app, project, { chat, path, scope: "chat", choice: draft.model, summary: true });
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

const normalized = (s) => s.normalize("NFC").toLowerCase().replace(/[\s·._/-]+/gu, "");

// Keep a native select on every platform. Search is local, including for project-defined names.
function chooser(data, choose, activate, empty) {
  const count = h("span", { class: "writing-count", role: "status" });
  const input = h("input", { type: "search", class: "input", name: "form-search", "data-key": "writing-search",
    placeholder: "양식명, 명세서, RTOS 등", maxlength: "90", autocomplete: "off", "aria-label": "양식 검색" });
  const clear = btn(null, () => { input.value = ""; fill(); input.focus(); },
    { kind: "quiet iconbtn small", glyph: "x", attrs: { "aria-label": "양식 검색어 지우기", "data-key": "writing-clear" } });
  const box = h("div", { class: "writing-finder" },
    h("div", { class: "writing-finder-label" }, h("label", { for: "writing-query" }, "양식 검색"), count),
    h("div", { class: "writing-query" }, input, clear));
  input.id = "writing-query";
  const spec = data.templates.find((item) => item.id === "feature_spec");
  const shortcut = btn("상세 명세서 · " + (spec?.sections.length || 0) + "장", () => {
    input.value = "";
    fill(spec.id);
    choose.focus();
  }, { kind: "small quiet writing-jump", attrs: { "data-key": "writing-spec" } });
  if (spec) box.append(shortcut);
  let last = "";
  function fill(prefer = choose.value || last) {
    const query = normalized(input.value);
    const terms = input.value.trim().split(/\s+/).map(normalized).filter(Boolean);
    const groups = new Map();
    let total = 0, keep = false;
    for (const item of data.templates) {
      const meta = data.index?.[item.id];
      const group = meta?.group || "내 양식";
      const haystack = normalized([item.name, group, meta?.aliases || "", ...item.sections].join(" "));
      if (query && !haystack.includes(query) && !terms.every((word) => haystack.includes(word))) continue;
      if (!groups.has(group)) groups.set(group, h("optgroup", { label: group }));
      groups.get(group).append(option(item.id, item.name));
      if (item.id === prefer) keep = true;
      total++;
    }
    const custom = groups.get("내 양식");
    // Put the long form just after everyday documents. Keep native option navigation.
    const detail = groups.get("상세 명세");
    const everyday = groups.get("일반·업무");
    groups.delete("내 양식");
    choose.replaceChildren(...groups.values());
    if (detail && everyday) everyday.after(detail);
    if (custom) choose.append(custom);
    clear.hidden = !input.value;
    choose.disabled = total === 0;
    count.textContent = query ? total + "개 일치" : "전체 " + total + "개";
    if (!total) {
      choose.append(option("", "검색 결과 없음"));
      shortcut.setAttribute("aria-pressed", "false");
    }
    empty(!total);
    if (!total) return;
    if (keep) choose.value = prefer;
    last = choose.value;
    activate(last);
    shortcut.setAttribute("aria-pressed", String(last === spec?.id));
  }
  choose.addEventListener("change", () => {
    last = choose.value;
    shortcut.setAttribute("aria-pressed", String(last === spec?.id));
    activate(last);
  });
  input.addEventListener("input", () => fill());
  input.addEventListener("keydown", (event) => {
    if (event.isComposing) return;
    if (event.key === "Enter" || event.key === "ArrowDown") {
      event.preventDefault();
      if (!choose.disabled) choose.focus();
    } else if (event.key === "Escape" && input.value) {
      event.preventDefault();
      event.stopPropagation();
      input.value = "";
      fill();
    }
  });
  return { box, reset: (key) => { input.value = ""; fill(key); } };
}

function sampleText(value) {
  return value.split(/\n\n/).map((paragraph) => {
    const lines = paragraph.split("\n");
    if (lines[0] === "~~~text" && lines.at(-1) === "~~~") return h("pre", null, lines.slice(1, -1).join("\n"));
    if (lines.every((line) => /^(\d+\. |- )/.test(line))) {
      return h(lines[0].startsWith("- ") ? "ul" : "ol", null, lines.map((line) => h("li", null, line.replace(/^(\d+\. |- )/, ""))));
    }
    return h("p", null, paragraph);
  });
}

function illustration({ title, diagram, image }) {
  if (!image?.startsWith("data:image/svg+xml;base64,")) return null;
  const img = h("img", { src: image, alt: title + " " + diagram + ". 세부 순서는 다음 표에 있습니다." });
  const pane = h("div", { class: "writing-drawing", tabindex: 0, role: "region", "aria-label": diagram }, img);
  const zoom = btn("확대", () => {
    const larger = pane.classList.toggle("large");
    zoom.textContent = larger ? "폭에 맞추기" : "확대";
    zoom.setAttribute("aria-pressed", String(larger));
  }, { kind: "small quiet", attrs: { "data-key": "writing-zoom", "aria-pressed": "false" } });
  return h("figure", null, h("figcaption", null, diagram, zoom), pane);
}

function sampleChapter(part, i) {
  const { title, text, columns, rows, topics, review } = part;
  return h("section", null, h("h4", null, (i + 1) + ". " + title),
    text && sampleText(text), illustration(part),
    columns.length > 0 && h("div", { class: "writing-scroll", role: "region", tabindex: 0, "aria-label": title + " 표" },
      h("table", null,
        h("thead", null, h("tr", null, columns.map((col) => h("th", { scope: "col" }, col)))),
        h("tbody", null, rows.map((row) => h("tr", null, row.map((cell, j) => h("td", { "data-field": columns[j] }, cell))))))),
    topics?.map(([label, prose]) => [h("h5", null, label), sampleText(prose)]),
    review && h("div", { class: "writing-review" }, h("strong", null, "검토 기준"), sampleText(review)));
}

function sampleView(data) {
  const box = h("div", { class: "writing-sample", "data-key": "writing-sample" },
    h("h3", null, data.title), h("p", { class: "help" }, data.notice));
  if (!data.sections[0].group) {
    box.append(...data.sections.map(sampleChapter));
    return { box };
  }
  const pick = h("select", { "aria-label": "예시에서 읽을 장", "data-key": "writing-chapter" });
  const groups = new Map();
  data.sections.forEach(({ group, title, diagram }, i) => {
    if (!groups.has(group)) groups.set(group, h("optgroup", { label: group }));
    groups.get(group).append(option(String(i), (i + 1) + ". " + title + (diagram ? " · " + diagram : "")));
  });
  pick.append(...groups.values());
  const page = h("div", { class: "writing-page" });
  const label = h("div", { role: "status", class: "writing-page-at" });
  const last = data.sections.length - 1;
  const show = (number) => {
    const i = Math.min(last, Math.max(0, number));
    const section = data.sections[i];
    pick.value = String(i);
    prev.disabled = i === 0;
    next.disabled = i === last;
    label.textContent = section.group + " · " + (i + 1) + " / " + (last + 1) + "장";
    page.replaceChildren(sampleChapter(section, i));
  };
  const prev = btn("이전", () => show(+pick.value - 1), { kind: "small quiet", attrs: { "aria-label": "이전 장", "data-key": "writing-prev" } });
  const next = btn("다음", () => show(+pick.value + 1), { kind: "small quiet", attrs: { "aria-label": "다음 장", "data-key": "writing-next" } });
  pick.addEventListener("change", () => show(+pick.value));
  box.append(label, h("div", { class: "writing-pager" }, prev, pick, next), page);
  show(0);
  return { box, show };
}

function scrollToPreview(node) {
  const panel = node.closest(".dlg-body");
  if (panel) panel.scrollTop += node.getBoundingClientRect().top - panel.getBoundingClientRect().top - 8;
}

function outline(app, project, data, preview, item) {
  const plan = data.plans?.[item.layout || item.id] || {};
  const steps = item.sections.map((title, index) => {
    const section = Object.hasOwn(plan, title) ? plan[title] : null;
    return h("li", { "data-part": section?.role || "detail" },
      h("strong", null, item.numbered ? (index + 1) + ". " + title : title),
      section?.tip && h("span", null, section.tip,
        section.columns && h("small", { class: "writing-cols" }, section.columns.join(" · ")),
        section?.topics && h("small", { class: "writing-detail" }, [...section.topics, "검토 기준"].join(" · ")),
        item.id === "feature_spec" && section?.diagram &&
          btn(section.diagram + " 보기", () => exampleAt(index), { kind: "quiet small writing-figure-link" })));
  });
  const body = h("div", { class: "writing-plan" });
  const url = (kind, format) => app.base(project) + "/writing/form?" + new URLSearchParams({ id: item.id, kind, format });
  const hasExample = data.index?.[item.id]?.example;
  let sample, active = false, revision = 0;
  const view = (example, jump = false) => {
    active = example;
    revision++;
    for (const [button, pressed] of [[planButton, !example], [sampleButton, example]]) {
      button.setAttribute("aria-pressed", String(pressed));
    }
    for (const [button, type] of downloads) {
      button.setAttribute("aria-label", (example ? "작성 예시" : "빈 양식") + " " + type + " 내려받기");
      button.title = button.getAttribute("aria-label");
    }
    label.textContent = example ? "작성 예시" : "빈 양식";
    body.replaceChildren(example ? sample.box : h("ol", { class: "writing-steps" }, steps));
    if (example && (jump || matchMedia("(max-width:660px)").matches)) {
      requestAnimationFrame(() => { if (active && body.isConnected) scrollToPreview(jump ? sample.box : preview); });
    }
  };
  const planButton = btn("구성", () => view(false), { kind: "quiet small", attrs: { "data-key": "writing-plan" } });
  const exampleAt = (index) => busy(sampleButton, async () => {
    try {
      const at = revision;
      sample ||= sampleView(await app.api(url("example", "preview")));
      if (body.isConnected && revision === at) {
        if (index !== undefined) sample.show?.(index);
        view(true, index !== undefined);
      }
    } catch (error) { if (body.isConnected) toast(error.message); }
  });
  const sampleButton = btn("작성 예시", () => exampleAt(), { kind: "quiet small", attrs: { "data-key": "writing-example" } });
  const label = h("span", null, "");
  const downloads = [["docx", "Word"], ["md", "Markdown"]].map(([fmt, type]) => [
    btn(type, () => downloadFrom(url(active ? "example" : "blank", fmt), item.name + "." + fmt),
      { kind: "small quiet", glyph: "down", attrs: { "data-key": "writing-" + fmt } }), type]);
  preview.dataset.writing = item.layout || item.id;
  view(false);
  preview.replaceChildren(h("div", { class: "writing-outline-head" }, h("strong", null, item.name), h("span", null, "." + item.export)),
    h("p", { class: "help" }, item.hint || (steps.length ? item.visual + " 중심 · 직접 정한 순서로 작성합니다."
      : "절 순서나 분량을 고정하지 않고 질문에 맞게 답합니다.")),
    steps.length ? h("div", { class: "writing-toolbar" },
      hasExample && h("div", { role: "group", "aria-label": "양식 미리보기" }, planButton, sampleButton),
      h("div", { class: "writing-files" }, label, downloads.map(([button]) => button))) : null,
    body);
}

export async function open(app, { chat, path, manage = false }, node) {
  const project = app.state.id;
  if (!project) { toast("프로젝트를 먼저 여세요."); return; }
  const key = scopeKey(project, chat, path);
  const data = await request(app, project, { chat, path });
  if (project !== app.state.id) return;
  const chosen = pending.get(key)?.model || data.selected;
  const choose = h("select", { name: "writing", "data-key": "writing-select" });
  const scope = h("select", { name: "scope" }, !manage && chat && option("once", "이번 질문만"),
    !manage && chat && option("chat", "이 대화 기본값"), path && option("page", "이 노트 기본값"),
    path?.includes("/") && option("folder", "이 폴더 기본값"), option("project", "프로젝트 기본값"));
  if (chat && !manage) scope.value = pending.get(key)?.save === false ? "once" : "chat";
  const preview = h("section", { class: "writing-outline", "aria-label": "양식 구성", "aria-live": "polite" });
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
  const ok = h("button", { type: "submit", class: "btn primary", "data-key": "writing-apply" }, "적용");
  const none = h("p", { class: "writing-none help", hidden: true, role: "status" },
    "일치하는 양식이 없습니다. 검색어를 줄이거나 지우세요.");
  const drafts = new Map();
  let current = null;
  const show = (id) => {
    if (!id || current === id) return;
    if (current) drafts.set(current, { name: name.value, sections: sections.value, numbered: numbered.checked,
      ...Object.fromEntries(Object.keys(controls).map((k) => [k, controls[k].value])) });
    current = id;
    const item = selected();
    const draft = drafts.get(id) || (chosen.id === id ? chosen : item);
    for (const k of Object.keys(controls)) controls[k].value = draft[k];
    name.value = draft.name;
    sections.value = Array.isArray(draft.sections) ? draft.sections.join("\n") : draft.sections;
    numbered.checked = draft.numbered;
    outline(app, project, data, preview, item);
    // When the pinned selector changes a long example, show the new form from the top.
    // In the stacked layout the search and selector stay at the user's scroll position.
    if (preview.isConnected && matchMedia("(min-width:661px)").matches) {
      const panel = preview.closest(".dlg-body");
      if (panel) panel.scrollTop = 0;
    }
    if (id === "custom") editor.open = true;
  };
  const finder = chooser(data, choose, show, (isEmpty) => {
    ok.disabled = isEmpty;
    none.hidden = !isEmpty;
    preview.hidden = editor.hidden = isEmpty;
    for (const field of [scope, ...Object.values(controls)]) field.disabled = isEmpty;
  });
  finder.reset(chosen.id);
  const file = h("input", { type: "file", accept: ".json", "aria-label": "양식 JSON 가져오기" });
  const add = async (value) => {
    const result = await request(app, project, { template: value });
    data.templates.push(result.template);
    finder.reset(result.template.id);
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
  const set = async (value) => {
    if (scope.value === "once" || (scope.value === "chat" && chat === "new")) {
      if (value) pending.set(key, { model: value, save: scope.value === "chat" });
      else pending.delete(key);
    } else {
      await request(app, project, { chat, path, scope: scope.value, choice: value, summary: true });
      pending.delete(key);
    }
    dialog.close();
    if (node) caption(node, value);
    refresh(app);
  };
  const dialog = openDialog({ title: manage ? "양식 관리" : "문서 양식", wide: true, cls: "writing-dialog",
    body: h("div", { class: "writing-config" },
      h("div", { class: "writing-panels" },
        h("div", { class: "writing-fields" }, finder.box, field("양식", choose), field("적용 위치", scope),
          h("div", { class: "writing-tone" }, tones.map((k) => field(labels[k], controls[k])))),
        none, preview),
      editor),
    footer: [btn("기본값 복원", () => set(null).catch((error) => dialog.setError(error))), btn("취소", () => dialog.close()), ok],
    onSubmit: () => !choose.disabled && busy(ok, async () => { try { await set(model()); } catch (error) { dialog.setError(error); } }) });
}

export function card(app) {
  return h("div", { class: "card set-card" }, h("h3", null, "문서 양식"),
    h("p", { class: "help" }, "보고서와 펌웨어·소프트웨어 설계 양식에서 빈 문서와 작성 예시를 확인합니다. 내 양식을 저장하거나 가져올 수 있습니다."),
    btn("양식 관리", () => open(app, { manage: true }).catch(app.fail), { attrs: { "data-key": "writing-manage" } }));
}

export function label(entry, url, powerpoint) {
  const model = entry.writing_style;
  if (!model) return null;
  const fmt = model.export;
  const download = fmt === "pptx" ? powerpoint : () => downloadFrom(url + "/document?format=" + fmt, "답변." + fmt);
  return h("div", { class: "row writing-used" }, h("strong", null, model.name),
    entry.text && btn("." + fmt + " 내려받기", download, { kind: "small quiet", glyph: "down" }),
    entry.style_notice && (!entry.edited_at || entry.currentWriting) && h("span", { class: "help" }, entry.style_notice));
}

// Keep the Markdown renderer's direct children and source line numbers. The research outline,
// evidence pins, native table tools and text selections all address those same nodes.
export function decorate(md, entry) {
  const model = entry.writing_style;
  if (!md || !model || model.id === "general") return;
  md.dataset.writing = model.layout || model.id;
  if (model.density === "간결") md.classList.add("writing-compact");
  const finish = () => {
    const names = Object.entries(entry.writing_parts || {});
    let role = "";
    for (const block of md.children) {
      if (block.tagName === "H1") role = "";
      if (block.tagName === "H2") {
        const text = block.textContent.trim().replace(/^\d+[.)]\s+/, "");
        const section = names.find(([label]) => text === label ||
          (text.startsWith(label) && /^\s*[·:：—–-]/.test(text.slice(label.length))));
        role = section?.[1] || "detail";
      }
      if (role) block.dataset.part = role;
    }
  };
  if (!md.hasAttribute("aria-busy")) { finish(); return; }
  const observer = new MutationObserver(() => {
    if (!md.hasAttribute("aria-busy")) { observer.disconnect(); finish(); }
  });
  observer.observe(md, { attributes: true, attributeFilter: ["aria-busy"] });
}


export function hasSpec(text) {
  return text.includes("%% askdb-table ") || text.includes("도식 틀 · 아래 연결은") ||
    (text.includes("## 정상 흐름") && text.includes("유한 상태 기계와 전이표"));
}

// The editor still owns the document and the save operation. Map the old selection around all updated fences.
export async function redraw(app, project, text) {
  const result = await app.api(app.base(project) + "/writing/figures", "POST", { text });
  const notes = [result.changed.length ? "그림 " + result.changed.length + "개를 새로 그렸습니다." : "바뀐 그림이 없습니다."];
  if (result.manual.length) notes.push("직접 편집했거나 여러 그림이 있어 유지한 장 · " + result.manual.join(", "));
  if (result.waiting.length) notes.push("표를 확인할 장 · " + result.waiting.join(", "));
  function move(point) {
    let delta = 0;
    for (const [start, end, length] of result.ranges) {
      if (point < start) break;
      if (point < end) return start + delta + Math.min(point - start, length);
      delta += length - (end - start);
    }
    return point + delta;
  }
  return { text: result.text, message: notes.join(" "), move };
}


export function specEditor(app, field, preview, paint, submit) {
  const project = app.state.id;
  let previous = null, indexed = null, composing = false, lineAt = [];
  const note = h("p", { class: "help", role: "status" }, "원문과 근거는 보존됩니다. 직접 편집한 그림은 그대로 둡니다.");
  const picker = h("select", { class: "input", "aria-label": "편집할 장 선택", "data-key": "writing-edit-jump" });
  const redrawButton = btn("표로 그림 새로 그리기", () => busy(redrawButton, refresh),
    { kind: "small", glyph: "diagram", attrs: { "data-key": "writing-redraw" } });
  const undo = btn("그림 갱신 취소", () => {
    if (submit.disabled || composing || !previous || previous.result !== field.value) return;
    replace(previous.text, previous.selection);
    previous = null;
    undo.hidden = true;
    note.textContent = "그림을 갱신하기 전으로 되돌렸습니다. 표는 그대로 유지됩니다.";
  }, { kind: "small quiet", attrs: { "data-key": "writing-redraw-undo", hidden: true } });
  function index() {
    if (field.value === indexed) return;
    indexed = field.value;
    const lines = indexed.split("\n"), options = [option("", "장으로 이동")];
    let start = 0;
    lineAt = lines.map((line) => { const pos = start; start += line.length + 1; return pos; });
    for (const b of parse(indexed)) {
      if (b.type !== "heading" || b.level !== 2) continue;
      const name = lines[b.line - 1].replace(/^\s*##\s*/, "").trim();
      options.push(option(String(b.line - 1), options.length + ". " + name.replace(/^\d+[.)]\s+/, "")));
    }
    picker.replaceChildren(...options);
    pointToCaret();
  }
  function pointToCaret() {
    const position = field.selectionStart;
    let item = 0;
    while (item + 1 < picker.length && lineAt[Number(picker.options[item + 1].value)] <= position) item++;
    picker.selectedIndex = item;
  }
  function replace(text, selection) {
    const top = field.scrollTop;
    field.value = text;
    field.setSelectionRange(...selection);
    field.scrollTop = top;
    field.dispatchEvent(new Event("input"));
    if (field.hidden) { paint(); inspect(); }
  }
  async function refresh() {
    if (submit.disabled || composing) return;
    const text = field.value;
    try {
      const result = await redraw(app, project, text);
      if (!field.isConnected || submit.disabled || app.state.id !== project) return;
      if (composing || text !== field.value) {
        note.textContent = "작업 중 본문이 바뀌었습니다. 표를 확인하고 다시 시도하세요.";
        return;
      }
      if (text !== result.text) {
        const selection = [field.selectionStart, field.selectionEnd];
        previous = { text, selection, result: result.text };
        replace(result.text, selection.map(result.move));
        undo.hidden = false;
      }
      note.textContent = result.message;
    } catch (error) {
      note.textContent = error.message;
    }
  }
  field.addEventListener("compositionstart", () => { composing = true; });
  field.addEventListener("compositionend", () => { composing = false; });
  field.addEventListener("input", () => {
    undo.hidden = !previous || previous.result !== field.value;
  });
  field.addEventListener("blur", () => {
    if (!field.hidden && !composing) { index(); pointToCaret(); }
  });
  function inspect() {
    index();
    pointToCaret();
    const section = preview.querySelectorAll(":scope > h2")[picker.selectedIndex - 1];
    if (section) section.scrollIntoView({ block: "start" });
    else preview.closest(".dlg-body").scrollTop = 0;
  }
  function resume() {
    const area = field.closest(".dlg-body");
    area.scrollTop = 0;
    if (field.getBoundingClientRect().top > area.getBoundingClientRect().bottom - 90) field.scrollIntoView({ block: "start" });
  }
  picker.addEventListener("focus", index);
  picker.addEventListener("pointerdown", index);
  picker.addEventListener("change", () => {
    if (composing) return;
    const n = Number(picker.value), order = picker.selectedIndex - 1;
    const pos = lineAt[n] || 0;
    if (field.hidden) {
      field.setSelectionRange(pos, pos);
      const heading = preview.querySelectorAll(":scope > h2")[order];
      if (heading) heading.scrollIntoView({ block: "start" });
      else preview.closest(".dlg-body").scrollTop = 0;
    } else {
      field.setSelectionRange(pos, pos);
      field.focus();
      resume();
    }
  });
  index();
  const node = h("div", { class: "writing-edit" }, h("div", null, picker, redrawButton, undo), note);
  return { node, inspect, resume };
}
