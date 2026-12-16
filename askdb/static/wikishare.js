// "노트 공유" (design wiki share §1.3, §2.7): one note as an HTML file that opens without askdb, or as a link that
// this PC serves. The server builds the file; the frame below shows those very bytes, the button downloads them and
// a link holds a copy of them. No HTML is made or read here.
import { h, fill, btn, icon, openDialog, copyButton, callout, toast, num, bytes, skeleton } from "./ui.js";

const DONE = "파일을 내려받았습니다. 받은 사람은 askdb 없이 열 수 있습니다.";
const EVIDENCE = "근거(출처 파일 이름·인용)";
const ALWAYS = "알려진 형태의 비밀번호·키만 자동으로 가립니다. 보내기 전에 미리보기를 확인하세요.";

const some = (count, words) => (count > 0 ? words(num(count)) : null);

// What the report says, as the rows of the dialog.
function rows(report) {
  const inside = ["글",
    some(report.pictures, (n) => `그림 ${n}개(${bytes(report.picture_bytes)})`),
    some(report.tables, (n) => `표 ${n}개`),
    some(report.diagrams, (n) => `다이어그램 ${n}개(그림과 원본)`),
    report.evidence_in ? EVIDENCE : null];
  const changed = [
    some(report.masks, (n) => `가린 비밀 ${n}곳`),
    some(report.diagrams_failed, (n) => `그리지 못한 다이어그램 ${n}개는 원본 글로`),
    some(report.wiki_links, (n) => `위키 링크 ${n}개는 글자로`),
    some(report.page_links, (n) => `문서 링크 ${n}개는 글자로`)];
  const left = [
    report.evidence && !report.evidence_in ? EVIDENCE : null,
    some(report.documents, (n) => `첨부 HTML 문서 ${n}개`),
    some(report.outside, (n) => `외부 그림 ${n}개`),
    some(report.retired, (n) => `가려서 지우는 중인 그림 ${n}개`),
    some(report.missing, (n) => `찾을 수 없는 그림 ${n}개`)];
  const care = [
    some(report.exif, (n) => `사진 ${n}장에 촬영 정보(위치·시각·기기)가 남아 있습니다. 그림 편집에서 한 번 적용하면 지워집니다.`),
    report.evidence_in ? "「근거」에 적힌 자료 파일 이름과 인용문이 함께 나갑니다." : null,
    report.large ? "파일이 10 MB를 넘어 메일 첨부 한도를 넘을 수 있습니다." : null,
    ALWAYS];
  const said = (list) => list.filter(Boolean).join(" · ") || "없음";
  const row = (name, value) => [h("dt", null, name), h("dd", null, value)];
  return h("dl", { class: "wk-share-report" },
    row("들어가는 것", said(inside)), row("바뀌는 것", said(changed)), row("빠지는 것", said(left)),
    row("주의", care.filter(Boolean).map((line) => h("p", null, line))));
}

export const EXPIRIES = [["1h", "1시간"], ["8h", "8시간"], ["1d", "1일"], ["3d", "3일"], ["7d", "7일"], ["30d", "30일"]];
// The four sentences of design §2.4, said where a link is made and before the switch goes on.
export const WARNINGS = [
  "이 링크는 암호화되지 않습니다(HTTP). 같은 네트워크의 통신을 볼 수 있는 사람은 내용도 볼 수 있습니다. Tailscale 주소는 Tailscale이 암호화합니다.",
  "이 PC가 켜져 있고 askdb가 열려 있는 동안만 열립니다. 절전, 종료, 네트워크 변경 시 링크는 열리지 않습니다.",
  "링크를 아는 사람은 로그인 없이 누구나 봅니다. 링크를 보낸 메신저·메일에도 주소가 남습니다.",
  "다른 PC에서 열리지 않으면 Windows 방화벽이나 사용 중인 네트워크가 막고 있는 것입니다. 허용은 관리자 권한이 필요할 수 있습니다."];

const pad = (value) => String(value).padStart(2, "0");
const inputStamp = (date) => `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
export const zoneName = () => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch { return ""; } };

// Exact local date and time ("2026-12-20 14:30"), for a tooltip.
export function localStamp(epoch) {
  const date = new Date(epoch * 1000);
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function leftWords(seconds) {
  if (seconds === null || seconds === undefined) return "기한 없음";
  const days = Math.floor(seconds / 86400), hours = Math.floor(seconds % 86400 / 3600), minutes = Math.ceil(seconds % 3600 / 60);
  if (days) return `${days}일 ${hours}시간 남음`;
  if (hours) return `${hours}시간 남음`;
  return minutes > 0 ? `${minutes}분 남음` : "곧 끝남";
}

// The 기한 control of a new link: presets, a date of one's own, and 무기한 only when the settings allow it.
// `update(shares)` takes the allowed choices and the person's default; `value()` is what the server is sent (or throws).
export function expiryPicker() {
  const select = h("select", { "data-key": "wk-share-expiry", "aria-label": "기한" });
  const at = h("input", { type: "datetime-local", "data-key": "wk-share-expiry-at", "aria-label": "기한 날짜와 시각" });
  const note = h("p", { class: "help" });
  const el = h("div", { class: "stack" }, h("div", { class: "row" }, select, at), note);
  let shown = null;
  function sync() {
    at.hidden = select.value !== "custom";
    if (select.value === "custom") {
      const now = new Date();
      at.min = inputStamp(new Date(now.getTime() + 120000));
      at.max = inputStamp(new Date(now.getTime() + 365 * 86400000 - 60000));
      if (!at.value) at.value = inputStamp(new Date(now.getTime() + 7 * 86400000));
    }
    note.textContent = select.value === "custom" ? `내 PC의 시간대(${zoneName() || "지역 시간"}) 기준입니다. 지금부터 365일 안에서 고릅니다.`
      : select.value === "unlimited" ? "기한이 없어 끄기 전에는 계속 열립니다(이 PC가 켜져 있고 askdb가 열려 있는 동안). 링크를 받은 사람이 오래 볼 수 있으니 꼭 필요할 때만 쓰세요." : "";
  }
  select.addEventListener("change", sync);
  return {
    el,
    update(shares) {
      const unlimited = Boolean(shares?.allow_unlimited), key = `${unlimited}`;
      if (shown !== key) {
        const keep = select.value;
        fill(select, [...EXPIRIES, ["custom", "날짜 직접 정하기…"], ...(unlimited ? [["unlimited", "무기한"]] : [])]
          .map(([value, label]) => h("option", { value }, label)));
        select.value = keep && [...select.options].some((option) => option.value === keep) ? keep : (shares?.default_expiry || "7d");
        shown = key;
      }
      if (![...select.options].some((option) => option.value === select.value)) select.value = "7d";
      sync();
    },
    value() {
      if (select.value !== "custom") return { expires: select.value };
      const time = new Date(at.value).getTime();
      if (!at.value || Number.isNaN(time)) throw new Error("기한의 날짜와 시각을 확인하세요.");
      if (time < Date.now() + 60000) throw new Error("기한은 지금보다 뒤여야 합니다.");
      if (time > Date.now() + 365 * 86400000) throw new Error("기한은 오늘부터 365일 안에서 정합니다.");
      return { expires: "custom", at: time / 1000 };
    },
  };
}

// What one link says about its time, and the ways to change it later (the address stays). `apply(call, done)` runs a call and redraws.
export function timeBlock(app, link, books, apply) {
  const soon = !link.expired && !link.unlimited && link.left < 86400;
  const words = link.unlimited ? "기한 없음" : link.expired ? `기한이 지났습니다 · ${localStamp(link.expires)}` : leftWords(link.left);
  const label = h("span", { class: soon ? "wk-share-soon" : "", "data-key": "wk-share-left",
    title: link.unlimited ? "기한 없음" : `끝나는 때 ${localStamp(link.expires)} (${zoneName() || "내 PC 시간"})` }, soon ? `${words} · 곧 끝납니다` : words);
  if (link.expired) return h("p", null, label);
  const set = (body, done) => apply(() => app.api(`${books}/${link.id}/expiry`, "PUT", body), done);
  const at = h("input", { type: "datetime-local", "aria-label": "바꿀 기한", "data-key": "wk-share-change-at" });
  const form = h("div", { class: "row", hidden: true }, at,
    btn("적용", () => {
      const time = new Date(at.value).getTime();
      if (!at.value || Number.isNaN(time)) { toast("기한의 날짜와 시각을 확인하세요.", { ms: 5000 }); return; }
      set({ expires: "custom", at: time / 1000 }, "기한을 바꿨습니다.");
    }, { kind: "small primary", attrs: { "data-key": "wk-share-change-go" } }),
    btn("닫기", () => { form.hidden = true; }, { kind: "small" }));
  return h("div", { class: "stack" }, h("p", null, label),
    h("div", { class: "row" },
      btn("1일 연장", () => set({ delta: 86400 }, "기한을 하루 늘렸습니다."), { kind: "small", attrs: { "data-key": "wk-share-extend" } }),
      !link.unlimited && btn("1일 줄이기", () => set({ delta: -86400 }, "기한을 하루 줄였습니다."),
        { kind: "small", attrs: { "data-key": "wk-share-shorten" } }),
      btn("날짜로 바꾸기", () => {
        const now = new Date();
        at.min = inputStamp(new Date(now.getTime() + 120000));
        at.max = inputStamp(new Date(now.getTime() + 365 * 86400000 - 60000));
        at.value = at.value || inputStamp(new Date((link.expires || now.getTime() / 1000 + 86400) * 1000));
        form.hidden = !form.hidden;
      }, { kind: "small", attrs: { "data-key": "wk-share-change" } })),
    form);
}

// A link made with an address the PC no longer uses cannot be opened by those who got it; the one-click fix makes a new link on the current one.
export function addressWarning(link, remake) {
  return link.host_changed && callout("warn", h("p", null, `주소가 바뀌었습니다. 이 링크는 예전 주소(${link.host})로 만들어져 받은 사람이 열 수 없습니다.`),
    h("div", { class: "row" }, btn("새 주소로 다시 만들기", remake, { kind: "small", attrs: { "data-key": "wk-share-remake" } })));
}

// The chip of a shared note in its header. Asked once in a while, not at every redraw.
let asked = null;
function fillChip(app, path, chip) {
  const at = `${app.base()} ${path}`;
  if (!asked || asked.at !== at || Date.now() - asked.time > 10000) {
    asked = { at, time: Date.now(), got: app.api(`${app.base()}/wiki/shares?path=${encodeURIComponent(path)}`).catch(() => null) };
  }
  asked.got.then((found) => {
    const links = (found?.links || []).filter((link) => !link.expired), running = links.filter((link) => link.running);
    chip.hidden = !links.length;
    chip.textContent = running.length ? `공유 중 · ${leftWords(running.some((link) => link.left === null) ? null : Math.max(...running.map((link) => link.left)))}` : "공유 멈춤";
  });
}

export function shareChip(app, path, open) {
  const chip = h("button", { type: "button", class: "chip wk-share-chip", hidden: true, "data-key": "wk-share-chip", onclick: open });
  fillChip(app, path, chip);
  return chip;
}

// The words of ask.js APP_DATA_WARN (not imported: ask.js imports this module).
export const APP_DATA_WARN = "이 앱이 표의 내용을 볼 수 있습니다. 앱이 악의적이면 인터넷 이름 조회를 통해 내용이 밖으로 나갈 수 있습니다. 신뢰하는 앱에만 켜세요.";
export const APPS_RUN = "받는 사람의 브라우저에서 AI가 만든 앱이 격리된 칸 안에서 실행됩니다. 네트워크·저장소는 막혀 있습니다.";
export const PREVIEW_DEAD = "미리보기에서는 앱이 실행되지 않습니다. 공유한 파일과 링크에서는 실행됩니다.";

// A conversation is shared by the same dialog: `chat` says what differs (design: the chat side of the note share).
export function openChatShare(app, cid) {
  const sql = h("input", { type: "checkbox", checked: app.advanced(), "data-key": "chat-share-sql" });
  const apps = h("input", { type: "checkbox", checked: true, "data-key": "chat-share-apps" });
  const data = h("input", { type: "checkbox", "data-key": "chat-share-data" });
  const photos = h("input", { type: "checkbox", checked: true, "data-key": "chat-share-photos" });
  const dataWarn = callout("warn", h("p", null, APP_DATA_WARN));
  const dataRow = h("label", { class: "check" }, data, "답의 표를 앱에 넣기");
  const syncApps = () => {
    dataRow.hidden = !apps.checked;
    dataWarn.hidden = !(apps.checked && data.checked);
  };
  syncApps();
  const limit = h("select", { "data-key": "chat-share-rows", "aria-label": "표 행 수" },
    [[0, "표 빼기"], [10, "10행까지"], [50, "50행까지"], [200, "200행까지"], [1000, "1000행까지"]].map(
      ([value, label]) => h("option", { value, selected: value === 50 }, label)));
  const chat = {
    title: "대화 공유", path: `chat:${cid}`, noun: "대화", url: `${app.base()}/chats/${encodeURIComponent(cid)}/share/build`,
    body: () => ({ sql: sql.checked, rows: Number(limit.value), apps: apps.checked, data: apps.checked && data.checked,
      photos: photos.checked }),
    options: (again) => {
      sql.onchange = limit.onchange = photos.onchange = again;
      apps.onchange = data.onchange = () => { syncApps(); again(); };
      return h("div", { class: "stack" },
        h("label", { class: "check" }, sql, "SQL 넣기"), h("label", { class: "row" }, "결과 표", limit),
        h("label", { class: "check" }, apps, "앱을 동작하는 상태로 포함"), h("p", { class: "help" }, APPS_RUN),
        dataRow, dataWarn,
        h("label", { class: "check" }, photos, "질문과 함께 보낸 사진 포함"),
        callout("warn", h("p", null, "결과 표와 SQL에는 내부 데이터(고객·금액·내부 이름 등)가 그대로 들어 있을 수 있습니다. 미리보기에서 확인한 뒤 보내세요.")),
        h("p", { class: "help" }, "다른 형식: ",
          h("a", { href: app.exportUrl(cid), download: "", "data-key": "chat-share-md" }, "Markdown(.md)"),
          app.hasExcel() && [" · ", h("a", { href: app.excelUrl(cid), download: "", "data-key": "chat-share-xlsx" }, "엑셀(.xlsx)")]));
    },
    rows: (report) => {
      const row = (label, value) => [h("dt", null, label), h("dd", null, value)];
      const said = (list) => list.filter(Boolean).join(" · ") || "없음";
      return h("dl", { class: "wk-share-report" },
        row("들어가는 것", said([`질문 ${num(report.turns)}개와 답`, some(report.tables, (n) => `표 ${n}개(${num(report.rows)}행)`),
          some(report.charts, (n) => `차트 ${n}개`), report.sql_on && some(report.sql, (n) => `SQL ${n}개`),
          some(report.diagrams, (n) => `다이어그램 ${n}개(그림과 원본)`), some(report.svgs, (n) => `그림(SVG) ${n}개`),
          some(report.photos_in, (n) => `사진 ${n}장`), some(report.apps_running, (n) => `실행되는 앱 ${n}개`),
          some(report.apps_data, (n) => `표가 들어간 앱 ${n}개`)])),
        row("바뀌는 것", said([some(report.masks, (n) => `가린 비밀 ${n}곳`),
          some(report.diagrams_failed, (n) => `그리지 못한 다이어그램 ${n}개는 원본 글로`),
          some(report.secret_columns, (n) => `비밀 이름의 열 ${n}개는 값을 가림`),
          some(report.cut, (n) => `표 ${n}행은 잘림`), some(report.tables_off, (n) => `표 ${n}개는 뺌`)])),
        row("빠지는 것", said(["근거·참고 파일 목록", "모델·소요 시간", "다른 대화", some(report.photos, (n) => `첨부 사진 ${n}장`),
          !report.apps_on && some(report.apps_boxed, (n) => `앱 ${n}개는 실행하지 않고 코드만`)])),
        row("주의", [report.large && h("p", null, "파일이 10 MB를 넘어 메일 첨부 한도를 넘을 수 있습니다."),
          report.apps_data > 0 && h("p", null, APP_DATA_WARN), h("p", null, ALWAYS)]));
    },
    stale: "대화가 공유한 뒤 바뀌었습니다. 링크는 공유한 때의 내용을 보여 줍니다.",
  };
  openShare(app, chat.path, "file", chat);
}

export function openShare(app, path, first = "file", chat = null) {
  const base = app.base();
  const books = `${base}/wiki/shares`;
  const preview = h("div", { class: "wk-share", "aria-live": "polite" }, skeleton());
  const panel = h("div", { class: "wk-share" });
  const download = h("button", { type: "button", class: "btn primary", disabled: true, "data-key": "wk-share-get" },
    icon("down"), "파일 내려받기");
  const create = h("button", { type: "button", class: "btn primary", disabled: true, hidden: true, "data-key": "wk-share-make" },
    "링크 만들기");
  let tab = first, made = null, turn = 0, shares = null;
  const tabs = [["file", "파일로 내보내기"], ["link", "링크로 공유"]].map(([id, label]) => h("button",
    { type: "button", class: "btn small", "data-key": `wk-share-tab-${id}`, onclick: () => show(id) }, label));
  const dialog = openDialog({ title: chat ? chat.title : "노트 공유", wide: true, cls: "wk-share-dlg",
    body: h("div", { class: "wk-share" }, h("div", { class: "row", role: "group", "aria-label": "공유 방법" }, tabs), preview, panel),
    footer: [btn("취소", () => dialog.close(), { attrs: { "data-key": "wk-share-close" } }), download, create],
    onClose: () => {  // the links may have changed: the header says so at once
      asked = null;
      const chip = document.querySelector(".wk-share-chip");
      if (chip && !chat && base === app.base()) fillChip(app, path, chip);
    } });
  const address = () => `${base}/wiki/share/builds/${made.build}`;
  // Off unless asked for: the 근거 section names the source files and quotes them. Shown only when the page has one;
  // each change builds the file again, so the frame and the button always hold the same bytes.
  const evidence = h("input", { type: "checkbox", "data-key": "wk-share-evidence" });
  const evidenceRow = h("label", { class: "check" }, evidence, `${EVIDENCE} 넣기`);
  evidence.addEventListener("change", () => make());
  const extra = chat?.options(() => make());
  const expiry = expiryPicker();

  async function make() {
    const mine = ++turn;
    download.disabled = create.disabled = true;
    made = null;
    let got;
    try {
      got = await app.api(chat ? chat.url : `${base}/wiki/share/build`, "POST",
        chat ? chat.body() : { path, evidence: evidence.checked });
    } catch (error) {
      if (mine !== turn) return;
      fill(preview);
      dialog.setError(error);
      return;
    }
    if (mine !== turn) return;
    made = got;
    dialog.setError(null);
    const frame = h("iframe", { class: "wk-share-view", sandbox: "", src: address(),
      title: "미리보기 (실제로 나가는 파일)", referrerpolicy: "no-referrer" });
    const focused = document.activeElement === evidence;  // a newer answer redraws the box under the keyboard
    fill(preview, h("p", { class: "help" }, "미리보기 (실제로 나가는 파일)"), frame,
      made.report.apps_running > 0 && h("p", { class: "help", "data-key": "wk-share-apps-dead" }, PREVIEW_DEAD),
      chat ? extra : made.report.evidence ? evidenceRow : null, chat ? chat.rows(made.report) : rows(made.report),
      h("p", { class: "wk-share-file" }, "파일 ", h("strong", null, made.name), ` · ${bytes(made.report.bytes)}`));
    if (focused) evidence.focus();
    download.disabled = create.disabled = false;
  }

  function show(id) {
    tab = id;
    tabs.forEach((button, at) => button.setAttribute("aria-pressed", String(["file", "link"][at] === id)));
    download.hidden = id !== "file";
    panel.hidden = id !== "link";
    paint();
    if (id === "link") load();
  }

  async function load() {
    try {
      shares = await app.api(`${books}?path=${encodeURIComponent(path)}`);
      dialog.setError(null);
    } catch (error) { dialog.setError(error); }
    paint();
  }

  // One change to the links, then the list as it now is. A preview lives ten minutes: an older one is made again.
  async function change(call, done) {
    try {
      await call();
      if (done) toast(done);
      dialog.setError(null);
    } catch (error) {
      if (error.code === "not_found") {  // the preview's ten minutes are over, or the link is gone
        toast(error.message, { ms: 6000 });
        await make();
      } else dialog.setError(error);
    }
    await load();
  }

  // Asked on the button itself: a confirm dialog would take the one dialog element from this one.
  function twice(label, sure, key, run) {
    const button = btn(label, () => {
      if (button.textContent === sure) { run(); return; }
      button.textContent = sure;
    }, { kind: "small", attrs: { "data-key": key } });
    button.addEventListener("blur", () => { button.textContent = label; });
    return button;
  }

  function row(link) {
    const act = (label, key, run, kind = "small") => btn(label, run, { kind, attrs: { "data-key": key } });
    const url = link.url && h("code", { class: "wk-share-url" }, link.url);
    const reopen = () => {
      let chosen;
      try { chosen = expiry.value(); } catch (error) { toast(error.message, { ms: 5000 }); return; }
      return change(() => app.api(`${books}/${link.id}/reopen`, "POST", { build: made?.build || "", ...chosen }),
        "링크를 다시 열었습니다. 전에 보낸 주소로 열립니다.");
    };
    if (link.expired) {
      return h("li", { class: "wk-share-link" },
        h("p", { class: "help" }, "기한이 지난 링크입니다. 지금은 열리지 않고, 일주일 동안 이 목록에 남습니다."),
        timeBlock(app, link, books, change),
        h("p", { class: "help" }, "위 '기한'에서 새 기한을 고르고 다시 열면, 위의 미리보기 내용으로 전에 보낸 주소가 다시 열립니다."),
        act("다시 열기(새 기한)", "wk-share-reopen", reopen));
    }
    return h("li", { class: "wk-share-link" },
      url ? h("div", { class: "row" }, url, copyButton(() => link.url, () => url),
        h("a", { class: "btn small", href: link.url, target: "_blank", rel: "noopener noreferrer", "data-key": "wk-share-open-here" }, "이 주소로 열어 보기"))
        : h("p", { class: "help" }, link.running ? "주소는 저장하지 않아 다시 보여 줄 수 없습니다. 필요하면 새 링크로 바꾸세요."
          : "멈춤 · 지금은 열리지 않습니다."),
      addressWarning(link, () => change(() => app.api(`${books}/${link.id}/rotate`, "POST", {}), "새 주소로 링크를 만들었습니다.")),
      h("p", { class: "help" }, `${link.running ? "열림" : "멈춤"} · 열린 횟수 ${num(link.opens)}`),
      timeBlock(app, link, books, change),
      link.stale && callout("warn", h("p", null, chat ? chat.stale : "노트가 공유한 뒤 바뀌었습니다. 링크는 공유한 때의 내용을 보여 줍니다.")),
      h("div", { class: "row" },
        !link.running && act("다시 켜기", "wk-share-resume", () => change(() => app.api(`${books}/${link.id}/resume`, "POST", {}))),
        link.stale && act("공유본 갱신", "wk-share-refresh", () => change(
          () => app.api(`${books}/${link.id}/refresh`, "POST", { build: made?.build || "" }), "공유본을 위의 미리보기로 바꿨습니다.")),
        twice("새 링크로 바꾸기", "한 번 더 누르면 지금 링크가 끊깁니다", "wk-share-rotate",
          () => change(() => app.api(`${books}/${link.id}/rotate`, "POST", {}), "새 링크를 만들었습니다.")),
        act("공유 끄기", "wk-share-revoke", () => change(() => app.api(`${books}/${link.id}`, "DELETE"), "링크를 껐습니다."), "small danger")));
  }

  function paint() {
    create.hidden = tab !== "link" || !shares?.enabled;
    if (tab !== "link") return;
    if (!shares) { fill(panel, skeleton()); return; }
    if (!shares.allowed) { fill(panel, callout("info", h("p", null, shares.why))); return; }
    if (!shares.enabled) {
      fill(panel, h("p", null, "링크 공유가 꺼져 있습니다."), h("div", { class: "row" },
        btn("설정에서 켜기", () => { dialog.close(); app.openShareSettings(); }, { attrs: { "data-key": "wk-share-settings" } })));
      return;
    }
    expiry.update(shares);
    fill(panel,
      shares.problem && callout("warn", h("p", null, shares.problem)),
      shares.clock_unsure && btn("시계 확인(지금 시각이 맞습니다)", () => change(() => app.api("/api/share/clock", "POST", {})), { kind: "small" }),
      h("p", { "data-key": "wk-share-host" }, "공유 주소: ", h("strong", null, shares.shown_host ? `${shares.shown_host}:${shares.port}` : "없음"),
        shares.host ? " (직접 입력)" : "", " · 설정 > 공유에서 바꿉니다."),
      h("div", { class: "stack" }, h("span", null, "기한"), expiry.el),
      callout("warn", WARNINGS.map((line) => h("p", null, line))),
      shares.links.length > 0 && h("ul", { class: "wk-share-links" }, shares.links.map(row)));
  }

  create.addEventListener("click", async () => {
    if (!made) return;
    let chosen;
    try { chosen = expiry.value(); } catch (error) { toast(error.message, { ms: 5000 }); return; }
    create.disabled = true;
    await change(() => app.api(books, "POST", { build: made.build, ...chosen }), "링크를 만들었습니다.");
    create.disabled = !made;
  });

  download.addEventListener("click", async () => {
    if (!made) return;
    download.disabled = true;
    // A build is kept for ten minutes. Asked first, or the browser would save the refusal as the file.
    let held = false;
    try { held = (await fetch(address(), { method: "HEAD", credentials: "same-origin" })).ok; } catch { held = false; }
    if (!held) {
      await make();
      if (made) toast("미리보기를 새로 만들었습니다. 확인한 뒤 다시 내려받으세요.", { ms: 6000 });
      return;
    }
    const link = h("a", { href: `${address()}/file`, download: made.name, hidden: true });
    document.body.append(link);
    link.click();
    link.remove();
    dialog.close();
    toast(DONE, { ms: 6000 });
  });

  show(tab);
  make();
}
