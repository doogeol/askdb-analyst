// The account folder (askdb/account.py): where this person's settings are, what each file holds, the offer
// to copy what an earlier askdb left elsewhere (askdb/legacy.py), and the settings backup
// (askdb/prefsbackup.py). A path never goes from here to the server: an older place is named as the server
// listed it, a settings backup by its file name. Everything from the server reaches the page as text.
import { h, icon, fill, btn, busy, callout, errorCallout, copyButton, openDialog, skeleton, bytes, when, toast } from "./ui.js";
import { call, pathLine, useDialog } from "./data.js";

const ACCOUNT = "/api/data/account";
const OPEN = "/api/data/account/open";
const LEGACY = "/api/data/legacy";
const IMPORT = "/api/data/legacy/import";
const DISMISS = "/api/data/legacy/dismiss";
const ARCHIVES = "/api/settings-backups";
const PREVIEW = "/api/settings-backups/preview";
const RESTORE = "/api/settings-backups/restore";

const COPY_ONLY = "복사만 합니다. 이전 위치의 파일은 그대로 남고 지우지 않습니다. 같은 이름의 프로젝트와 여기에 있는 더 최근 파일은 덮어쓰지 않습니다.";
const ASKED_AGAIN = [
  "설정 폴더에 쓸 수 없을 때: 저장한 것이 남지 않아 다음에 다시 묻습니다. 위의 '쓰기 확인'을 보세요.",
  "동의 문구나 askdb 버전이 바뀌었을 때: 해당 연결의 동의나 연결 테스트를 다시 묻습니다.",
  "다른 PC에서 만든 설정 백업을 복원했을 때: 동의는 이 PC에서 다시 받습니다.",
  "API 키를 받은 주소가 바뀌었을 때: 키를 다시 입력합니다.",
  "저장 위치 폴더가 없을 때(외장 디스크를 뺀 경우 등): 위치를 다시 묻습니다.",
];
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
const mono = (text) => h("span", { class: "mono dl-path-text", lang: "en", translate: "no" }, text);
const at = (iso) => (iso ? when(iso) : "알 수 없음");

let app = null;
export function init(given) { app = given; }

// --- an earlier askdb's places -------------------------------------------------------------------------

function wordsOf(data) {
  return data.projects.length && data.settings.length ? "설정과 프로젝트를" : data.projects.length ? "프로젝트를" : "설정을";
}

// The banner: 이전 위치에서 … 찾았습니다: <path> · 가져오기 / 그대로 쓰기. `onChange(next)` gets the new scan.
export function legacyCallout(data, onChange) {
  const places = [...data.projects, ...data.settings];
  if (!places.length) return null;
  return callout("info", h("p", null, `이전 위치에서 ${wordsOf(data)} 찾았습니다: `, mono(places[0].path),
    places.length > 1 ? ` 외 ${places.length - 1}곳` : null), {
    action: [btn("가져오기…", () => legacyDialog(data, onChange), { kind: "small", attrs: { "data-key": "legacy-open" } }),
      btn("그대로 쓰기", (e) => busy(e.currentTarget, () => keepAll(data, onChange)), { kind: "small", attrs: { "data-key": "legacy-keep" } })],
  });
}

async function keepAll(data, onChange) {
  let next = data;
  try {
    for (const item of data.projects) next = await call(DISMISS, "POST", { kind: "projects", path: item.path });
    for (const item of data.settings) next = await call(DISMISS, "POST", { kind: "settings", path: item.path });
  } catch (error) {
    toast(error.message);
    return;
  }
  toast("지금 위치를 그대로 씁니다. 이전 위치는 다시 묻지 않습니다.");
  onChange(next);
}

async function waitImport() {
  for (;;) {
    const found = await call(LEGACY);
    if (!found.import?.running) return found;
    await sleep(700);
  }
}

function resultNodes(found) {
  const done = found.import;
  if (done?.error) return callout("crit", h("p", { class: "message" }, done.error));
  const result = done?.result;
  if (!result) return null;
  const copied = result.copied || [];
  const skipped = [...(result.skipped || []), ...(result.kept || [])];
  return callout(copied.length ? "good" : "info", [
    h("p", null, copied.length ? `복사했습니다: ${copied.join(", ")}` : "복사한 것이 없습니다."),
    skipped.length > 0 && h("ul", null, skipped.map((item) => h("li", null, `${item.name}: ${item.why}`))),
    result.safety && h("p", { class: "help" }, "바꾸기 전 파일의 사본: ", mono(result.safety)),
    result.restart && h("p", { class: "help" }, "저장 위치 설정은 askdb를 다시 시작하면 적용됩니다."),
  ], { role: "status" });
}

function hereLine(data) {
  const here = data.here?.workspace;
  return here ? h("p", { class: "help" }, "지금 위치: ", mono(here.path), ` · 프로젝트 ${here.count}개 · 마지막 변경 ${at(here.modified)}`) : null;
}

function projectBlock(item, data, run, close) {
  return h("section", { class: "stack", "aria-label": "이전 위치의 프로젝트" },
    h("h3", null, `프로젝트 ${item.count}개`),
    pathLine(item.path, null),
    h("p", { class: "help" }, `마지막 변경 ${at(item.modified)} · ${item.projects.slice(0, 12).join(", ")}${item.projects.length > 12 ? " …" : ""}`),
    hereLine(data),
    item.clashes?.length > 0 && h("p", { class: "dl-note" }, icon("info"),
      h("span", null, `이름이 같아 건너뛸 프로젝트: ${item.clashes.join(", ")} (지금 것을 덮어쓰지 않습니다)`)),
    item.in_program && h("p", { class: "dl-note" }, icon("warn"),
      h("span", null, "이전 버전의 프로그램 폴더 안입니다. 그 폴더를 지우면 함께 지워지므로 복사해 두세요.")),
    h("div", { class: "row" },
      btn("프로젝트 복사", (e) => busy(e.currentTarget, () => run({ kind: "projects", path: item.path })),
        { kind: "primary", attrs: { "data-key": "legacy-copy-projects" } }),
      !item.in_program && btn("이전 위치를 계속 쓰기…", () => { close(); useDialog({ initial: item.path, check: true }); },
        { attrs: { "data-key": "legacy-use" } }),
      btn("다시 묻지 않기", (e) => busy(e.currentTarget, () => run({ dismiss: true, kind: "projects", path: item.path })),
        { attrs: { "data-key": "legacy-dismiss-projects" } })));
}

function settingsBlock(item, data, run) {
  const here = new Map((data.here?.settings?.files || []).map((file) => [file.name, file]));
  return h("section", { class: "stack", "aria-label": "이전 위치의 설정" },
    h("h3", null, "설정"),
    pathLine(item.path, null),
    h("ul", { class: "acct-files" }, item.files.map((file) => h("li", null, mono(file.name),
      ` 이전 ${at(file.modified)} · 여기 ${here.has(file.name) ? at(here.get(file.name).modified) : "없음"}`))),
    h("div", { class: "row" },
      btn("없는 것만 가져오기", (e) => busy(e.currentTarget, () => run({ kind: "settings", path: item.path, replace: false })),
        { kind: "primary", attrs: { "data-key": "legacy-copy-settings" } }),
      here.size > 0 && btn("더 최근 것으로 바꾸기", (e) => busy(e.currentTarget, () => run({ kind: "settings", path: item.path, replace: true })),
        { attrs: { "data-key": "legacy-replace-settings" } }),
      btn("다시 묻지 않기", (e) => busy(e.currentTarget, () => run({ dismiss: true, kind: "settings", path: item.path })),
        { attrs: { "data-key": "legacy-dismiss-settings" } })),
    here.size > 0 && h("p", { class: "help" }, "바꾸는 파일은 먼저 before-import-<시각> 폴더에 사본을 남깁니다. 여기 것이 더 최근이면 바꾸지 않습니다."));
}

export function legacyDialog(data, onChange) {
  const result = h("div", { role: "status" });
  const body = h("div", { class: "stack" });
  let current = data;
  const dialog = openDialog({
    title: "이전 위치에서 가져오기", wide: true, body: [h("p", null, COPY_ONLY), body, result],
    footer: [btn("닫기", () => dialog.close(), { attrs: { "data-key": "legacy-close" } })],
  });
  async function run(request) {
    fill(result);
    try {
      if (request.dismiss) {
        current = await call(DISMISS, "POST", { kind: request.kind, path: request.path });
      } else {
        await call(IMPORT, "POST", request);
        current = await waitImport();
        fill(result, resultNodes(current));
        if (request.kind === "projects" && current.import?.result?.copied?.length) await app?.loadStatus?.().catch(() => {});
      }
    } catch (error) {
      fill(result, errorCallout(error));
      return;
    }
    onChange(current);
    paint();
  }
  function paint() {
    fill(body,
      current.projects.map((item) => projectBlock(item, current, run, () => dialog.close())),
      current.settings.map((item) => settingsBlock(item, current, run)),
      !current.projects.length && !current.settings.length && h("p", { class: "help" }, "더 가져올 이전 위치가 없습니다."));
  }
  paint();
  return dialog;
}

// --- 설정 › 저장 위치: the account folder ----------------------------------------------------------------

async function openFolder(which) {
  try {
    await call(OPEN, "POST", { which });
  } catch (error) {
    toast(error.message);
  }
}

// Fills `card` and returns {load}.
export function accountCard(card) {
  let turn = 0;
  let legacy = null;
  fill(card, skeleton());

  async function load() {
    const mine = ++turn;
    let data;
    try {
      [data, legacy] = await Promise.all([call(ACCOUNT), call(LEGACY).catch(() => null)]);
    } catch (error) {
      if (mine === turn) fill(card, errorCallout(error), h("div", { class: "row" }, btn("다시 시도", load)));
      return;
    }
    if (mine === turn) paint(data);
  }

  function warnings(list) {
    return (list || []).map((item) => h("p", { class: "dl-note" }, icon(item.info ? "info" : "warn"), h("span", null, item.text)));
  }

  function paint(data) {
    const folderText = mono(data.folder);
    const rows = data.files.map((file) => h("tr", null,
      h("th", { scope: "row" }, mono(file.name)),
      h("td", null, file.holds),
      h("td", null, file.exists ? `${at(file.modified)} · ${bytes(file.bytes || 0)}` : "아직 없음")));
    fill(card,
      legacy?.offer && legacyCallout(legacy, (next) => { legacy = next; paint(data); }),
      h("h3", null, "이 계정의 설정 폴더"),
      h("p", { class: "help" }, "AI 연결, 동의, 프록시, 공유, 화면 설정처럼 프로젝트에 속하지 않는 설정은 모두 이 한 폴더에 있습니다. "
        + "실행한 폴더나 askdb 버전이 바뀌어도 같은 곳입니다."),
      h("div", { class: "dl-path" }, folderText, copyButton(data.folder, folderText, "acct-copy")),
      h("p", { class: "dl-meta" },
        data.origin === "env" ? "환경 변수 ASKDB_CONFIG_DIR 로 지정 · " : "기본 위치 · ",
        data.writable === true ? "쓰기 확인: 됩니다" : `쓰기 확인: 안 됩니다 (${data.write_error || "알 수 없음"})`,
        typeof data.free === "number" ? ` · 남은 공간 ${bytes(data.free)}` : null),
      data.writable === false && callout("crit", h("p", { class: "message" },
        "설정 폴더에 쓸 수 없어 바꾼 설정이 남지 않습니다. 폴더 권한과 남은 공간을 확인하거나, 쓸 수 있는 폴더를 환경 변수 ASKDB_CONFIG_DIR 로 지정한 뒤 다시 실행하세요.")),
      warnings(data.warnings),
      !data.remote && h("div", { class: "row" }, btn("설정 폴더 열기", () => openFolder("account"), { kind: "small", attrs: { "data-key": "acct-open" } })),
      h("table", { class: "acct-table" },
        h("caption", { class: "sr" }, "설정 폴더의 파일과 담긴 것"),
        h("thead", null, h("tr", null, h("th", { scope: "col" }, "파일"), h("th", { scope: "col" }, "담긴 것"), h("th", { scope: "col" }, "상태"))),
        h("tbody", null, rows)),
      h("p", { class: "help" }, "기록(", data.logs.map((log) => log.name).join(", "), ")도 같은 폴더에 있습니다."),
      h("h3", null, "프로젝트"),
      data.workspace ? h("div", { class: "dl-path" }, mono(data.workspace)) : h("p", { class: "help" }, "저장 위치를 아직 열지 못했습니다."),
      warnings(data.workspace_warnings),
      data.workspace && !data.remote && h("div", { class: "row" },
        btn("프로젝트 폴더 열기", () => openFolder("workspace"), { kind: "small", attrs: { "data-key": "acct-open-workspace" } })),
      h("p", { class: "help" }, "프로젝트마다의 설정(project.yaml, 기준, 평가 문항)은 그 프로젝트 폴더에 있고 프로젝트 백업에 들어갑니다."),
      h("details", null, h("summary", null, "설정을 다시 묻는 경우"), h("ul", null, ASKED_AGAIN.map((text) => h("li", null, text)))));
  }

  return { load };
}

// --- 설정 › 설정 백업과 복원 ---------------------------------------------------------------------------------

export function settingsBackupCard(card) {
  let turn = 0;
  let withVault = false;
  function forgetPassword() {
    withVault = false;
    for (const field of card.querySelectorAll("input[type=password]")) field.value = "";
    const checkbox = card.querySelector("[data-key=acct-vault]");
    if (checkbox) checkbox.checked = false;
    const fields = card.querySelector("[data-key=acct-secret]");
    if (fields) fields.hidden = true;
  }
  fill(card, skeleton());

  async function load() {
    const mine = ++turn;
    let data;
    try {
      data = await call(ARCHIVES);
    } catch (error) {
      if (mine === turn) fill(card, errorCallout(error), h("div", { class: "row" }, btn("다시 시도", load)));
      return;
    }
    if (mine === turn) paint(data);
  }

  function paint(data) {
    const note = h("div", { role: "status" });
    const first = h("input", { type: "password", id: "acct-pass", autocomplete: "new-password", "data-key": "acct-pass" });
    const second = h("input", { type: "password", id: "acct-pass2", autocomplete: "new-password", "data-key": "acct-pass2" });
    const secret = h("div", { class: "stack", "data-key": "acct-secret", hidden: !withVault },
      h("div", { class: "field" }, h("label", { for: "acct-pass" }, "암호 (8자 이상)"), first),
      h("div", { class: "field" }, h("label", { for: "acct-pass2" }, "암호 확인"), second),
      h("p", { class: "help" }, "암호를 잊으면 API 키는 복원할 수 없습니다. askdb는 암호를 저장하지 않습니다."));
    const tick = h("input", { type: "checkbox", checked: withVault, disabled: !data.crypto, "data-key": "acct-vault",
      onchange: (e) => { withVault = e.target.checked; secret.hidden = !withVault; if (!withVault) forgetPassword(); } });
    async function make() {
      fill(note);
      if (withVault && first.value !== second.value) { fill(note, callout("crit", h("p", { class: "message" }, "두 암호가 다릅니다."))); return; }
      let reply;
      try {
        reply = await call(ARCHIVES, "POST", { include_vault: withVault, passphrase: withVault ? first.value : null });
      } catch (error) {
        fill(note, errorCallout(error));
        return;
      }
      forgetPassword();
      toast("설정 백업을 만들었습니다");
      paint(reply);
    }
    fill(card,
      h("p", null, "AI 연결, 동의, 프록시, 공유, 화면, 저장 위치 설정을 프로젝트 백업과 따로 한 파일(askdb-settings-….zip)로 만듭니다. "
        + "기본값에서는 API 키가 빠집니다."),
      h("details", null, h("summary", null, "들어가는 것과 빠지는 것"),
        h("ul", null, data.included.map((item) => h("li", null, mono(item.name), ` ${item.holds}`))),
        h("p", { class: "help" }, `빠지는 것: ${data.left_out.join(", ")}, vault.json (API 키, 아래에서 고를 때만 암호로 잠가 넣음)`),
        h("p", { class: "help" }, "다른 PC에서 복원하면 동의(앱 연결, 환경 변수, 직접 연결, 더 넓게 쓰기)와 연결 테스트 기록은 지우고 그 PC에서 다시 묻습니다. "
          + "그 PC에 없는 AI 프로그램의 경로는 비웁니다. 저장 위치는 보여 주고 적용할지 묻습니다.")),
      data.folder && h("p", { class: "help" }, "만들 곳: ", mono(data.folder)),
      h("label", { class: "check" }, tick, h("span", null, "비밀 저장소 포함 (API 키를 암호로 잠가 넣기)")),
      !data.crypto && h("p", { class: "help" }, "이 askdb에는 암호화에 쓸 라이브러리가 없어 비밀 저장소를 넣을 수 없습니다."),
      secret,
      h("div", { class: "row" }, btn("설정 백업 만들기", (e) => busy(e.currentTarget, make), { kind: "primary", attrs: { "data-key": "acct-backup" } })),
      note,
      data.archives.length
        ? h("ul", { class: "acct-archives" }, data.archives.map((item) => h("li", null,
          h("span", null, `${when(item.created_at)} · ${bytes(item.bytes)} · `, mono(item.file)),
          btn("복원…", () => restoreDialog(item, load), { kind: "small", attrs: { "data-key": `acct-restore-${item.file}` } }))))
        : h("p", { class: "help" }, "아직 설정 백업이 없습니다. 다른 PC에서 만든 파일은 위의 폴더에 넣으면 여기에 보입니다."));
  }

  return { load, forgetPassword };
}

const STATE_WORDS = { new: "새로 만듦", same: "바뀌는 것 없음", changed: "바뀜" };

function changeRow(item) {
  const keys = [...item.added.map((key) => `+${key}`), ...item.changed.map((key) => `~${key}`), ...item.removed.map((key) => `-${key}`)];
  return h("li", null, mono(item.name), ` ${STATE_WORDS[item.state] || item.state}`,
    keys.length > 0 && h("details", null, h("summary", null, `항목 ${keys.length}개`),
      h("p", { class: "mono", lang: "en", translate: "no" }, keys.join("  "))));
}

function restoreDialog(item, done) {
  const body = h("div", { class: "stack" }, skeleton());
  let applyLocation = false;
  const passphrase = h("input", { type: "password", id: "acct-restore-pass", autocomplete: "off", "data-key": "acct-restore-pass" });
  const yes = h("button", { type: "submit", class: "btn primary", "data-key": "acct-restore-yes", disabled: true }, "복원");
  const dialog = openDialog({
    title: "설정 복원", wide: true, body,
    footer: [btn("취소", () => dialog.close()), yes],
    onSubmit: () => busy(yes, go),
  });

  async function show() {
    let shown;
    try {
      shown = await call(PREVIEW, "POST", { file: item.file, apply_location: applyLocation });
    } catch (error) {
      fill(body, errorCallout(error));
      yes.disabled = true;
      return;
    }
    yes.disabled = false;
    const where = shown.location;
    fill(body,
      h("p", null, `${when(shown.created_at)}에 askdb ${shown.app_version}로 만든 설정 백업입니다 (${shown.same_pc ? "이 PC에서 만든 것" : "다른 PC에서 만든 것"}).`),
      h("p", { class: "help" }, "복원하기 전에 지금 설정의 사본을 설정 폴더에 settings.before-restore-<시각>.json 으로 남깁니다."),
      h("h3", null, "바뀌는 것"),
      shown.changes.length ? h("ul", null, shown.changes.map(changeRow)) : h("p", { class: "help" }, "이 백업에는 설정 파일이 없어 바뀌는 것이 없습니다."),
      shown.cleared.length > 0 && callout("info", [h("p", null, "다른 PC에서 만든 백업이라 아래는 지우고 이 PC에서 다시 묻습니다:"),
        h("ul", null, shown.cleared.map((text) => h("li", null, text)))]),
      shown.paths_cleared.length > 0 && callout("info", [h("p", null, "이 PC에 없는 프로그램 경로라 비웁니다 (설정 › AI 연결에서 다시 찾습니다):"),
        h("ul", null, shown.paths_cleared.map((one) => h("li", null, `${one.connection}: `, mono(one.path))))]),
      where && h("div", { class: "stack" },
        h("h3", null, "저장 위치"),
        h("p", null, "백업의 것: ", mono(where.archive || "기본 위치"), " · 지금: ", mono(where.here || "기본 위치")),
        h("label", { class: "check" },
          h("input", { type: "checkbox", checked: applyLocation, "data-key": "acct-restore-location",
            onchange: (e) => { applyLocation = e.target.checked; show(); } }),
          h("span", null, "백업의 저장 위치 설정도 적용 (askdb를 다시 시작하면 적용됩니다. 그 폴더가 이 PC에 있어야 합니다)"))),
      shown.has_vault && h("div", { class: "field" },
        h("label", { for: "acct-restore-pass" }, "비밀 저장소(API 키)도 복원하려면 암호"), passphrase,
        h("p", { class: "help" }, "비워 두면 API 키는 복원하지 않고 지금 것을 그대로 둡니다.")),
      !shown.has_vault && h("p", { class: "help" }, "이 백업에는 API 키가 없습니다. 지금 API 키는 그대로 둡니다."));
  }

  async function go() {
    let reply;
    try {
      reply = await call(RESTORE, "POST", { file: item.file, apply_location: applyLocation, passphrase: passphrase.value || null });
    } catch (error) {
      dialog.setError(error);
      return;
    }
    passphrase.value = "";
    dialog.close();
    toast(reply.restart ? "설정을 복원했습니다. 저장 위치는 askdb를 다시 시작하면 적용됩니다." : "설정을 복원했습니다.", {
      action: { label: "화면 다시 열기", onclick: () => location.reload() },
    });
    done();
  }

  show();
  return dialog;
}
