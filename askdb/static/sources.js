// 자료: what to read, the sync that reads it, and what could not be read.
import { h, icon, fill, btn, busy, callout, codeBlock, confirmDialog, dataTable, duration, emptyState,
  errorCallout, num, openDialog, skeleton, toast, viewhead, when } from "./ui.js";

const KINDS = { folder: { word: "폴더", glyph: "src" }, github: { word: "GitHub", glyph: "git" }, site: { word: "웹사이트", glyph: "globe" } };
let app, root, actions, column, guide, card, list, left;
let noPull = false, lastPull = null, runningCard = null, logsOpen = false, filter = "", skippedOpen = false;
let head = null, headFor = "";

export function init(given) {
  app = given;
  root = document.getElementById("v-sources");
  actions = h("div", { class: "actions" });
  guide = h("div");
  card = h("div");
  list = h("div", { class: "column" });
  left = h("div", { class: "column" });
  column = h("div", { class: "column" },
    h("p", { class: "help" }, "분석할 폴더, 저장소, 웹사이트를 등록하고 동기화합니다."), guide, card, list, left);
  root.append(h("div", { class: "scroll", tabindex: "-1" }, column));
}

// The header differs by mode and names the project in app mode: it is rebuilt when either changes.
function paintHead() {
  const wanted = `${app.state.mode} ${app.state.id}`;
  if (wanted === headFor) return;
  headFor = wanted;
  const next = viewhead({ title: "자료", actions: [actions] });
  if (head) head.replaceWith(next);
  else root.prepend(next);
  head = next;
}

export function reset() {
  noPull = logsOpen = skippedOpen = false;
  lastPull = runningCard = null;
  filter = "";
  fill(card);
  fill(list);
  fill(left);
  fill(guide);
  fill(actions);
}

export function leave() { app.state.justSynced = false; }

const syncing = () => app.state.project?.busy === "sync";

export function paint() {
  const { project, review } = app.state;
  paintHead();
  if (!project) {
    fill(card, skeleton());
    return;
  }
  const sources = project.sources;
  paintActions();
  fill(guide, !project.warehouse.exists && app.stepsGuide());
  progress();
  fill(list, !sources.length ? emptyState({
    glyph: "src", title: "분석할 자료를 추가하세요",
    text: "폴더, GitHub 저장소, 웹사이트를 등록하면 그 안의 표와 문서를 읽습니다. 원본은 바꾸지 않습니다.",
    actions: btn("자료 추가", openAdd, { kind: "primary", glyph: "plus", attrs: { "data-key": "add-source-empty" } }),
  }) : sources.map(sourceCard));
  fill(left, review && leftOut(review));
}

function paintActions() {
  const { project, justSynced } = app.state;
  const sources = project.sources;
  const remote = sources.some((s) => s.type !== "folder");
  const sync = project.sync;
  const due = !project.warehouse.exists || project.warehouse.stale || sync.error || sync.cancelled;
  const open = actions.querySelector("details")?.open;
  fill(actions, sources.length > 0 && [
    remote && !syncing() && h("details", { class: "options", open }, h("summary", { "data-key": "sync-options" }, "옵션"),
      h("div", { class: "card panel" }, h("label", { class: "check" },
        h("input", { type: "checkbox", checked: noPull, "data-key": "no-pull", onchange: (e) => { noPull = e.target.checked; } }),
        h("span", null, "원격 자료는 새로 받지 않기")))),
    btn("자료 추가", openAdd, { glyph: "plus", attrs: { "data-key": "add-source" } }),
    !syncing() && btn("동기화", (e) => busy(e.currentTarget, start),
      { kind: due && !justSynced ? "primary" : "", glyph: "sync", attrs: { "data-key": "sync" } }),
  ]);
}

// --- sync ---------------------------------------------------------------------------------------

export function syncInfo() {
  const { project } = app.state;
  const events = project.sync.events;
  const last = (stage) => events.filter((e) => e.stage === stage).pop();
  const now = events.filter((e) => e.stage !== "log").pop();
  lastPull = last("pull") || lastPull;
  // The server keeps the last events only: after a reload the position comes from the source name.
  const n = lastPull?.n || project.sources.length || 1;
  const at = project.sources.findIndex((s) => s.name === now?.source) + 1;
  const i = lastPull && (!now?.source || lastPull.source === now.source) ? lastPull.i : at || 1;
  const part = now?.total !== undefined ? now.done / Math.max(1, now.total) : 0;
  const table = {
    pull: ["자료 가져오는 중", 1, 10 * (i - 1) / n, now?.source],
    crawl: ["사이트 수집하는 중", 1, 10 * ((i - 1) + part) / n, `페이지 ${now?.done}/최대 ${now?.total} · ${now?.source}`],
    load: ["파일 읽는 중", 2, 10 + 70 * ((i - 1) + part) / n, `${now?.source} · 파일 ${now?.done}/${now?.total}`],
    model: ["분석용 데이터 만드는 중", 3, 85],
    swap: ["마무리하는 중", 4, 97],
    done: ["마무리하는 중", 4, 100],
  };
  const [label, step, percent, detail] = table[now?.stage] || ["시작하는 중", 1, null, ""];
  return { label, step, percent: percent === null ? null : Math.min(100, percent), detail: detail || "",
    logs: events.filter((e) => e.stage === "log").slice(-5).map((e) => e.message) };
}

// Repaints the sync card only, so that polling never disturbs the rest of the view.
export function progress() {
  const { project } = app.state;
  if (!project) return;
  if (syncing()) {
    if (!runningCard) {
      runningCard = buildRunning();
      fill(card, runningCard.node);
      paintActions();
    }
    updateRunning();
    return;
  }
  runningCard = lastPull = null;
  fill(card, restingCard());
}

function buildRunning() {
  const title = h("b", { class: "title", "aria-live": "polite" });
  const meta = h("p", { class: "small muted num" });
  const bar = h("progress", { max: "100", "aria-label": "동기화 진행" });
  const detail = h("p", { class: "small muted num" });
  const log = h("pre", { class: "code", lang: "en" });
  const details = h("details", { hidden: true, open: logsOpen, ontoggle: (e) => { logsOpen = e.target.open; } },
    h("summary", null, "자세한 기록"), log);
  const cancel = btn("중지", (e) => busy(e.currentTarget, async () => {
    try {
      await app.api(`${app.base()}/sync/cancel`, "POST");
    } catch (error) {
      app.fail(error);
    }
  }), { kind: "small", glyph: "stop", attrs: { "data-key": "sync-stop" } });
  const node = h("div", { class: "card sync pad" },
    h("div", { class: "head" }, h("div", { class: "grow" }, title, meta), cancel), bar, detail, details);
  return { node, title, meta, bar, detail, log, details };
}

function updateRunning() {
  const info = syncInfo();
  const ui = runningCard;
  const set = (node, text) => { if (node.textContent !== text) node.textContent = text; };
  set(ui.title, `동기화 중 · ${info.label}`);
  set(ui.meta, `${info.step}/4 단계 · ${duration(app.state.project.sync.started_at)}`);
  if (info.percent === null) ui.bar.removeAttribute("value");
  else ui.bar.value = info.percent;
  set(ui.detail, info.detail);
  ui.details.hidden = !info.logs.length;
  set(ui.log, info.logs.join("\n"));
}

function restingCard() {
  const { project, meta, status, justSynced } = app.state;
  const { sync, warehouse, sources } = project;
  const line = (glyph, tone, title, text) => h("div", { class: "head" }, glyph && icon(glyph, tone),
    h("div", { class: "grow" }, h("b", { class: "title" }, title), h("p", { class: "small muted num" }, text)));
  const failed = sync.error && callout("crit", [
    h("p", null, warehouse.exists ? "이전 데이터는 그대로입니다." : "자료를 확인한 뒤 다시 시도하세요."),
    codeBlock(sync.error),
  ], { head: "동기화하지 못했습니다.", action: btn("다시 시도", (e) => busy(e.currentTarget, start), { kind: "small", attrs: { "data-key": "sync-retry" } }) });
  const cancelled = sync.cancelled && callout("info",
    h("p", null, warehouse.exists ? "동기화를 중지했습니다. 이전 데이터는 그대로입니다." : "동기화를 중지했습니다."));
  let state = null;
  if (!warehouse.exists) {
    state = sources.length > 0 && line(null, "", "아직 동기화하지 않았습니다",
      "자료를 읽어 분석용 데이터로 만듭니다. 자료가 많으면 몇 분 걸릴 수 있습니다.");
  } else if (warehouse.stale) {
    state = line("warn", "warn", "바뀐 내용이 있습니다", "동기화하면 반영됩니다.");
  } else {
    const counts = meta.counts;
    state = line("tick", "good", "최신 상태입니다", [`${when(warehouse.synced_at)} 동기화`, counts && `표 ${num(counts.tables)}개`,
      counts && `문서 ${num(counts.docs)}개`, counts && `제외 ${num(counts.skipped)}개`].filter(Boolean).join(" · "));
  }
  const stats = justSynced && sync.result;
  const why = stats && breakdown(stats.skipped_by_reason);
  const next = stats && h("div", { class: "row" },
    h("div", { class: "stats grow" }, [`표 ${num(stats.tables)}`, `문서 ${num(stats.docs)}`, `표 연결 ${num(stats.joins)}`,
      `계산식 ${num(stats.metrics)}`].map((t) => h("span", { class: "chip" }, t)),
    stats.problems.length > 0 && h("span", { class: "chip crit" }, icon("warn"), `문제 ${stats.problems.length}`)),
    status?.ai.ready ? btn("질문하러 가기", () => app.go("ask"), { kind: "primary", attrs: { "data-key": "go-ask" } })
      : btn("기준 확인하기", () => app.go("review"), { attrs: { "data-key": "go-review" } }));
  if (!failed && !cancelled && !state) return null;
  return [failed || cancelled, state && h("div", { class: "card sync pad" }, state,
    why && h("p", { class: "small muted num" }, `제외 ${num(total(stats.skipped_by_reason))}개 · ${why}`), next)];
}

export async function start() {
  try {
    app.state.justSynced = false;
    await app.api(`${app.base()}/sync`, "POST", { pull: !noPull });
    lastPull = runningCard = null;
    await app.loadProject();
  } catch (error) {
    app.fail(error);
  }
  app.render();
  app.schedule();
}

// --- source cards -------------------------------------------------------------------------------

function sourceCard(source) {
  const kind = KINDS[source.type] || { word: source.type, glyph: "doc" };
  const patterns = (value) => [].concat(value || []).join(", ");
  return h("div", { class: "card src" },
    h("div", { class: "tile" }, icon(kind.glyph)),
    h("div", { class: "body" },
      h("p", null, h("span", { class: "name" }, source.name), h("span", { class: "kind" }, kind.word)),
      h("p", { class: "mono muted", lang: "en", translate: "no" }, source.path || source.url),
      h("div", { class: "meta" },
        source.type === "site" && h("span", { class: "chip" }, source.max_pages === 1 ? "이 페이지만" : `최대 ${num(source.max_pages)}쪽`),
        source.network === "private" && h("span", { class: "chip" }, "내부망"),
        source.include && h("span", { class: "chip" }, `포함: ${patterns(source.include)}`),
        source.exclude && h("span", { class: "chip" }, `제외: ${patterns(source.exclude)}`))),
    btn("제거", () => remove(source), { kind: "quiet small", attrs: {
      disabled: syncing(), title: syncing() ? "동기화 중에는 바꿀 수 없습니다." : null,
      "aria-label": `${source.name} 제거`, "data-key": `remove-${source.name}` } }));
}

async function remove(source) {
  const sure = await confirmDialog({ title: "자료 제거", ok: "제거", danger: true,
    text: `자료 '${source.name}'을 목록에서 뺄까요? 원본 파일은 지우지 않습니다. 다음 동기화부터 빠집니다.` });
  if (!sure) return;
  try {
    await app.api(`${app.base()}/sources/${encodeURIComponent(source.name)}`, "DELETE");
    await Promise.all([app.loadProject(), app.loadStatus()]);
    toast("자료를 뺐습니다");
  } catch (error) {
    app.fail(error);
  }
  app.render();
}

// --- what could not be read ---------------------------------------------------------------------

const total = (byReason) => Object.values(byReason || {}).reduce((sum, count) => sum + count, 0);

// "reason count · …", the most frequent first (the server's order), the rest summed.
function breakdown(byReason) {
  const found = Object.entries(byReason || {});
  const parts = found.slice(0, 5).map(([reason, count]) => `${reason} ${num(count)}`);
  if (found.length > 5) parts.push(`그 외 ${num(total(Object.fromEntries(found.slice(5))))}`);
  return parts.join(" · ");
}

function leftOut(review) {
  const { rows, truncated, by_reason: byReason } = review.skipped;
  if (!review.problems.length && !rows.length) return null;
  const names = [...new Set(rows.map((r) => r.source))];
  if (!names.includes(filter)) filter = "";
  const chosen = filter ? rows.filter((r) => r.source === filter) : rows;
  const table = h("div");
  const paintTable = () => {
    const found = filter ? rows.filter((r) => r.source === filter) : rows;
    fill(table, dataTable({ columns: ["자료", "경로", "이유"], rows: found.slice(0, 200).map((r) => [r.source, r.path, r.reason]) },
      { key: "skipped", label: "제외된 파일" }),
    found.length > 200 && h("p", { class: "help" }, "처음 200개만 보입니다."));
  };
  if (chosen.length) paintTable();
  // The reasons are counted over all rows, also when the list itself is cut off.
  const count = total(byReason) ? num(total(byReason)) : `${num(rows.length)}${truncated ? "+" : ""}`;
  const why = breakdown(byReason);
  return [
    h("h2", { class: "section-title" }, "가져오지 못한 항목"),
    review.problems.map((p) => callout("crit", h("p", { class: "message" }, p))),
    rows.length > 0 && h("details", { open: skippedOpen, ontoggle: (e) => { skippedOpen = e.target.open; } },
      h("summary", { "data-key": "skipped" }, `제외된 파일 ${count}개`,
        why && h("span", { class: "small muted num" }, ` · ${why}`)),
      h("p", { class: "help" }, "소스 코드와 설정 파일(.py .vue .java .xml 등)도 읽습니다. 비밀값 파일(.env, 키), 바이너리, 지원하지 않는 형식(이미지 등)은 건너뛰며, 크기 제한을 넘는 파일도 건너뜁니다. PDF와 한글(.hwp)은 읽는 구성 요소가 설치되어 있어야 가져옵니다."),
      names.length > 1 && h("div", { class: "field skipfilter" }, h("label", { for: "skip-source" }, "자료"),
        h("select", { id: "skip-source", "data-key": "skip-source", onchange: (e) => { filter = e.target.value; paintTable(); } },
          h("option", { value: "" }, "전체"), names.map((n) => h("option", { value: n, selected: n === filter }, n)))),
      table),
  ];
}

// --- add dialog ---------------------------------------------------------------------------------

function field(id, label, control, help) {
  control.id = id;
  if (help) control.setAttribute("aria-describedby", `${id}-help`);
  return h("div", { class: "field" }, h("label", { for: id }, label), control, help && h("p", { class: "help", id: `${id}-help` }, help));
}

const text = (attrs) => h("input", { type: "text", maxlength: "1000", autocomplete: "off", spellcheck: "false", ...attrs });
const checkbox = () => h("input", { type: "checkbox", checked: true });

export function openAdd() {
  if (!app.state.project || document.getElementById("dlg").open) return;
  const folder = text({ placeholder: "/Users/이름/Documents/매출" });
  const repo = text({ placeholder: "owner/repo 또는 https://github.com/owner/repo" });
  const address = text({ placeholder: "https://docs.example.com/guide/", inputmode: "url" });
  const scope = h("select", null, h("option", { value: "tree" }, "하위 페이지까지"), h("option", { value: "page" }, "이 페이지만"));
  const pages = h("input", { type: "number", min: "1", max: "500", value: "50", inputmode: "numeric" });
  scope.addEventListener("change", () => { pages.disabled = scope.value === "page"; });
  const checks = { github: checkbox(), site: checkbox() };
  const verify = (kind) => h("label", { class: "check" }, checks[kind], h("span", null, "추가하기 전에 접근할 수 있는지 확인"));
  const panels = {
    folder: h("div", { class: "stack", "data-type-panel": "folder" }, field("add-folder", "폴더 경로", folder,
      "Finder에서 폴더를 고르고 ⌥⌘C(경로 이름 복사), Windows에서는 Shift+우클릭 > 경로로 복사 후 붙여 넣으세요. ~/ 로 시작해도 됩니다.")),
    github: h("div", { class: "stack", "data-type-panel": "github", hidden: true },
      field("add-repo", "저장소", repo, "비공개 저장소는 이 컴퓨터의 git 로그인을 그대로 씁니다."), verify("github")),
    site: h("div", { class: "stack", "data-type-panel": "site", hidden: true },
      field("add-url", "주소", address, "같은 사이트의 하위 페이지만 수집합니다. 로그인이 필요한 사이트와 JavaScript로 그리는 화면은 지원하지 않습니다."),
      field("add-scope", "범위", scope), field("add-pages", "최대 페이지 수", pages), verify("site")),
  };
  const name = text({ maxlength: "64" });
  const include = text({ placeholder: "*.csv, docs/*" });
  const exclude = text({ placeholder: "backups/*" });
  const includeRow = field("add-include", "이 파일만 가져오기", include);
  const filters = h("summary", null, "가져올 파일 고르기 (선택)");
  let kind = "folder";
  const choose = (value) => {
    kind = value;
    for (const [key, panel] of Object.entries(panels)) panel.hidden = key !== kind;
    includeRow.hidden = kind === "site";
    exclude.placeholder = kind === "site" ? "blog/*" : "backups/*";
    filters.textContent = kind === "site" ? "제외할 주소 고르기 (선택)" : "가져올 파일 고르기 (선택)";
    dialog?.setError(null);
  };
  const types = h("fieldset", { class: "stack" }, h("legend", null, "종류"),
    h("div", { class: "seg" }, [["folder", "폴더"], ["github", "GitHub 저장소"], ["site", "웹사이트"]].map(([value, label]) =>
      h("label", null, h("input", { type: "radio", name: "type", value, checked: value === "folder", autofocus: value === "folder",
        onchange: () => choose(value) }), h("span", null, label)))));
  const add = h("button", { type: "submit", class: "btn primary" }, "추가");
  let dialog = null;
  const target = () => ({ folder, github: repo, site: address })[kind];
  const wrong = (control, message) => {
    dialog.setError(new Error(message));
    control.setAttribute("aria-invalid", "true");
    control.focus();
  };

  async function submit() {
    if (add.disabled) return;
    for (const control of [folder, repo, address, pages]) control.removeAttribute("aria-invalid");
    dialog.setError(null);
    // A path pasted from a file manager often comes wrapped in quotes.
    const value = target().value.trim().replace(/^["']+|["']+$/g, "").trim();
    if (!value) return wrong(target(), { folder: "폴더 경로를 입력하세요.", github: "저장소를 입력하세요.", site: "주소를 입력하세요." }[kind]);
    const split = (s) => s.split(",").map((p) => p.trim()).filter(Boolean);
    const body = { type: kind, target: value, name: name.value.trim(), exclude: split(exclude.value),
      verify: kind === "folder" ? true : checks[kind].checked };
    if (kind === "site") {
      body.max_pages = scope.value === "page" ? 1 : Number(pages.value);
      if (!Number.isInteger(body.max_pages) || body.max_pages < 1 || body.max_pages > 500) {
        return wrong(pages, "최대 페이지 수는 1에서 500 사이의 정수입니다.");
      }
    } else body.include = split(include.value);
    const project = app.base();
    add.textContent = "확인하는 중…";
    try {
      await busy(add, () => app.api(`${project}/sources`, "POST", body));
    } catch (error) {
      add.textContent = "추가";
      dialog.setError(error);
      return target().setAttribute("aria-invalid", "true");
    }
    dialog.close();
    toast("자료를 추가했습니다. 동기화하면 반영됩니다.");
    await Promise.all([app.loadProject(), app.loadStatus()]);
    app.render();
    actions.querySelector("[data-key=add-source]")?.focus();
    return undefined;
  }

  dialog = openDialog({
    title: "자료 추가",
    body: [types, panels.folder, panels.github, panels.site, field("add-name", "이름 (선택)", name, "비워 두면 폴더·저장소·사이트 이름을 씁니다."),
      h("details", null, filters, h("div", { class: "stack" }, includeRow,
        field("add-exclude", "이 파일은 빼기", exclude, "쉼표로 구분합니다. * 는 아무 글자나 뜻합니다.")))],
    footer: [btn("취소", () => dialog.close()), add],
    onSubmit: () => submit().catch((error) => app.fail(error)),
  });
}
