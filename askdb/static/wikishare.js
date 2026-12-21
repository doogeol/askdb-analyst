// "노트 공유" (design wiki share §1.3, §2.7): one note as an HTML file that opens without askdb, or as a link that
// this PC serves. The server builds the file; the frame below shows those very bytes, the button downloads them and
// a link holds a copy of them. No HTML is made or read here.
import { NOTE_WORDS } from "./mdx.js";
import { h, fill, btn, icon, openDialog, callout, toast, num, bytes, skeleton, copyText } from "./ui.js";
import { addressLine } from "./qrcode.js";
import { modeBlock, firewallNote, selfTest, keepFresh, HTTP_NOTE } from "./sharemode.js";

const DONE = "파일을 내려받았습니다. 받은 사람은 askdb 없이 열 수 있습니다.";
const EVIDENCE = "근거(출처 파일 이름·인용)";
const ALWAYS = "알려진 형태의 비밀번호·키만 자동으로 가립니다. 보내기 전에 미리보기를 확인하세요.";

// A count by code: the words without their per-note parts (a name, a line, the source of an expression).
const noteWord = (code) => String(NOTE_WORDS?.[code] ?? code).replace(/[ :]*[<{(]?%(?:name|line|detail)%(?:번째 줄)?[>})]?/g, "").trim();
const mdxNote = ([code, count]) => `MDX: ${noteWord(code)} ${num(count)}건`;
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
    some(report.page_links, (n) => `문서 링크 ${n}개는 글자로`),
    ...Object.entries(report.mdx_notes || {}).filter(([, count]) => count > 0).map(mdxNote)];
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

// The five ends the screens offer: these three, 직접 정함 and 끄기 전까지 (8h, 3d, 30d still work for older links).
export const EXPIRIES = [["1h", "1시간"], ["1d", "1일"], ["7d", "7일"]];
// The four sentences of design §2.4, said where a link is made and before the switch goes on.
export const WARNINGS = [
  "이 링크는 암호화되지 않습니다(HTTP). 같은 네트워크의 통신을 볼 수 있는 사람은 내용도 볼 수 있습니다. Tailscale 주소는 Tailscale이 암호화합니다.",
  "이 PC가 켜져 있고 askdb가 열려 있는 동안만 열립니다. 절전, 종료, 네트워크 변경 시 링크는 열리지 않고, askdb를 다시 켜면 모든 링크가 멈춰 있습니다.",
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
      : select.value === "unlimited" ? "기한이 없어 끄기 전에는 계속 열립니다. 그래도 askdb를 닫으면 링크는 멈추고, 다시 켜야 열립니다. 링크를 받은 사람이 오래 볼 수 있으니 꼭 필요할 때만 쓰세요." : "";
  }
  select.addEventListener("change", sync);
  return {
    el,
    update(shares) {
      const unlimited = Boolean(shares?.allow_unlimited), key = `${unlimited} ${shares?.mode}`;  // a new mode brings its own default
      if (shown !== key) {
        const keep = select.value;
        fill(select, [...EXPIRIES, ["custom", "직접 정함"], ...(unlimited ? [["unlimited", "끄기 전까지"]] : [])]
          .map(([value, label]) => h("option", { value }, label)));
        const fallback = [...select.options].some((option) => option.value === shares?.default_expiry) ? shares.default_expiry : "7d";
        select.value = keep && shown !== null && [...select.options].some((option) => option.value === keep) && shown.split(" ")[1] === String(shares?.mode) ? keep : fallback;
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
      !link.unlimited && link.left <= 364 * 86400 && btn("1일 연장", () => set({ delta: 86400 }, "기한을 하루 늘렸습니다."), { kind: "small", attrs: { "data-key": "wk-share-extend" } }),
      !link.unlimited && link.left > 86460 && btn("1일 줄이기", () => set({ delta: -86400 }, "기한을 하루 줄였습니다."),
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

// A link made with an address the PC no longer uses cannot be opened by those who got it. While this run still knows the
// link's key, "새 주소 복사" gives the new address (the old key works there); else the link is made anew (다시 만들기).
// `readdress()` returns the new address (or throws); `remake()` rotates the key; `done()` redraws.
export function addressWarning(link, { readdress, remake, done }) {
  if (!link.host_changed) return null;
  const fallback = h("div", { class: "stack" });
  const copy = btn("새 주소 복사", async () => {
    try {
      const address = await readdress();
      await copyText(address, null, "새 주소를 복사했습니다");
      await done?.();
    } catch (error) {
      if (error.code === "no_token") {
        fill(fallback, h("p", { class: "help" }, error.message),
          btn("새 주소로 다시 만들기", remake, { kind: "small", attrs: { "data-key": "wk-share-remake" } }));
      } else toast(error.message || String(error), { ms: 6000 });
    }
  }, { kind: "small primary", attrs: { "data-key": "wk-share-readdress" } });
  return callout("warn", [h("p", null, `주소가 바뀌었습니다. 이 링크는 예전 주소(${link.host})로 만들어져 받은 사람이 열 수 없습니다.`),
    h("div", { class: "row" }, copy), fallback]);
}

// The access code of one link: set, changed or removed later. The code is not kept (only a salted hash), so it is never shown again.
export function accessCode(app, link, books, apply, mode) {
  const least = mode === "open" ? 8 : 4;
  if (link.expired) return null;
  const input = h("input", { type: "text", class: "input", minlength: least, maxlength: 64, autocomplete: "off", spellcheck: false,
    "aria-label": `새 접근 코드(${least}~64자)`, placeholder: `${least}~64자`, "data-key": "wk-share-code-input" });
  const form = h("div", { class: "row", hidden: true }, input,
    btn("적용", () => {
      if ([...input.value].length < least || input.value.length > 64) { toast(`접근 코드는 ${least}~64자로 적어 주세요.`, { ms: 5000 }); return; }
      apply(() => app.api(`${books}/${link.id}/code`, "PUT", { code: input.value }), "접근 코드를 바꿨습니다.");
    }, { kind: "small primary", attrs: { "data-key": "wk-share-code-go" } }),
    btn("닫기", () => { form.hidden = true; }, { kind: "small" }));
  return h("div", { class: "stack" },
    h("p", { class: "help", "data-key": "wk-share-coded" }, link.coded ? "접근 코드가 걸려 있습니다. 코드는 저장하지 않아 다시 볼 수 없습니다. 잊었으면 새로 정하세요."
      : "접근 코드가 없습니다. 링크를 아는 사람은 누구나 엽니다."),
    h("div", { class: "row" },
      btn(link.coded ? "코드 바꾸기" : "코드 걸기", () => { form.hidden = !form.hidden; if (!form.hidden) input.focus(); }, { kind: "small", attrs: { "data-key": "wk-share-code" } }),
      link.coded && btn("코드 없애기", () => apply(() => app.api(`${books}/${link.id}/code`, "PUT", { code: null }), "접근 코드를 없앴습니다."),
        { kind: "small", attrs: { "data-key": "wk-share-code-off" } })),
    form);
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

// A dashboard is shared by the same dialog: its page (the HTML export) is the snapshot a link holds.
export function openDashShare(app, id, name) {
  const apps = h("input", { type: "checkbox", checked: true, "data-key": "dash-share-apps" });
  const dash = {
    title: "대시보드 공유", path: `dash:${id}`, noun: "대시보드", url: `${app.base()}/dash/b/${encodeURIComponent(id)}/share/build`,
    body: () => ({ apps: apps.checked }),
    options: (again) => {
      apps.onchange = again;
      return h("div", { class: "stack" }, h("label", { class: "check" }, apps, "앱을 동작하는 상태로 포함"), h("p", { class: "help" }, APPS_RUN),
        callout("warn", h("p", null, "표와 카드에는 내부 데이터(고객·금액·내부 이름 등)가 그대로 들어 있을 수 있습니다. 미리보기에서 확인한 뒤 보내세요.")));
    },
    rows: (report) => {
      const row = (label, value) => [h("dt", null, label), h("dd", null, value)];
      const said = (list) => list.filter(Boolean).join(" · ") || "없음";
      return h("dl", { class: "wk-share-report" },
        row("들어가는 것", said([`${name || "대시보드"} 카드 ${num(report.cards)}개`, some(report.tables, (n) => `표 ${n}개`),
          some(report.pictures, (n) => `그림 ${n}개`), some(report.apps_running, (n) => `실행되는 앱 ${n}개`)])),
        row("빠지는 것", said(["카드를 만든 질문·근거", !report.apps_on && some(report.apps_boxed, (n) => `앱 ${n}개는 실행하지 않고 코드만`)])),
        row("주의", [report.large && h("p", null, "파일이 10 MB를 넘어 메일 첨부 한도를 넘을 수 있습니다."), h("p", null, ALWAYS)]));
    },
    stale: "대시보드가 공유한 뒤 바뀌었습니다. 링크는 공유한 때의 내용을 보여 줍니다.",
  };
  openShare(app, dash.path, "file", dash);
}

// `source`: null for a wiki note; for a conversation or a dashboard {title, path, noun, url, body(), options(again), rows(report), stale}.
export function openShare(app, path, first = "file", source = null) {
  const chat = source;
  const base = app.base();
  const books = `${base}/wiki/shares`;
  const preview = h("div", { class: "wk-share", "aria-live": "polite" }, skeleton());
  const panel = h("div", { class: "wk-share" });
  const download = h("button", { type: "button", class: "btn primary", disabled: true, "data-key": "wk-share-get" },
    icon("down"), "파일 내려받기");
  const create = h("button", { type: "button", class: "btn primary", disabled: true, hidden: true, "data-key": "wk-share-make" },
    "링크 만들기");
  let tab = first, made = null, turn = 0, shares = null, gone = false, version = null;
  let completed = null, request = 0, writing = false, switching = false, failed = false, loadError = null;
  const modeState = {};
  const close = btn("닫기", () => dialog.close(), { attrs: { "data-key": "wk-share-close" } });
  const tabs = [["file", "파일로 내보내기"], ["link", "링크로 공유"]].map(([id, label]) => h("button",
    { type: "button", class: "btn small", "data-key": `wk-share-tab-${id}`, onclick: () => show(id) }, label));
  const dialog = openDialog({ title: chat ? chat.title : "노트 공유", wide: true, cls: "wk-share-dlg",
    body: h("div", { class: "wk-share" }, h("div", { class: "row", role: "group", "aria-label": "공유 방법" }, tabs), panel, preview),
    footer: [close, download, create],
    onClose: () => {  // the links may have changed: the header says so at once
      gone = true;
      stopWatching();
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
  const code = h("input", { type: "text", class: "input", minlength: 4, maxlength: 64, autocomplete: "off", spellcheck: false,
    placeholder: "접근 코드(선택, 4~64자 · 일반 오픈 공유는 8자 이상)", "aria-label": "접근 코드(선택, 4~64자)", "data-key": "wk-share-new-code" });

  async function make() {
    const mine = ++turn;
    download.disabled = create.disabled = true;
    made = null;
    if (shares) paint();
    let got;
    try {
      got = await app.api(chat ? chat.url : `${base}/wiki/share/build`, "POST",
        chat ? chat.body() : { path, evidence: evidence.checked });
    } catch (error) {
      if (gone || mine !== turn) return;
      fill(preview, callout("warn", error.message), btn("미리보기 다시 시도", make));
      return;
    }
    if (gone || mine !== turn) return;
    made = got;
    const frame = h("iframe", { class: "wk-share-view", sandbox: "", src: address(),
      title: "미리보기 (실제로 나가는 파일)", referrerpolicy: "no-referrer" });
    const focused = document.activeElement === evidence;  // a newer answer redraws the box under the keyboard
    fill(preview, h("p", { class: "help" }, "미리보기 (실제로 나가는 파일)"), frame,
      made.report.apps_running > 0 && h("p", { class: "help", "data-key": "wk-share-apps-dead" }, PREVIEW_DEAD),
      chat ? extra : made.report.evidence ? evidenceRow : null, chat ? chat.rows(made.report) : rows(made.report),
      h("p", { class: "wk-share-file" }, "파일 ", h("strong", null, made.name), ` · ${bytes(made.report.bytes)}`));
    if (focused) evidence.focus();
    download.disabled = false;
    paint();
  }

  function show(id) {
    tab = id;
    dialog.setError(null);
    tabs.forEach((button, at) => button.setAttribute("aria-pressed", String(["file", "link"][at] === id)));
    download.hidden = id !== "file";
    panel.hidden = id !== "link";
    dialog.body.scrollTop = 0;
    paint();
    if (id === "link") load();
  }

  async function load(quiet = false) {
    if (gone || (quiet && (writing || switching))) return;
    const mine = ++request;
    try {
      const found = await app.api(`${books}?path=${encodeURIComponent(path)}`);
      if (gone || mine !== request) return;
      if (version !== null && found.addr_version !== version) toast("공유 주소가 바뀌었습니다. 링크 주소를 확인하세요.", { ms: 6000 });
      version = found.addr_version;
      shares = found;
      loadError = null;
      if (completed) {
        const current = found.links.find((link) => link.id === completed.id);
        completed = current?.running && current.url ? current : null;
      }
    } catch (error) {
      if (gone || mine !== request) return;
      loadError = error;
    }
    paint();
  }
  const stopWatching = keepFresh(() => load(true), { alive: () => !gone, shown: () => tab === "link" });

  function blocked() {
    if (modeState.confirming || (shares.mode === "open" && !shares.open_confirmed)) return "일반 오픈 공유는 먼저 확인이 필요합니다.";
    if (shares.mode === "open" && shares.remote) return "일반 오픈 공유 링크는 askdb를 실행한 PC에서 관리하세요.";
    if (shares.clock_unsure) return "먼저 이 PC의 시각을 확인하세요.";
    if (shares.personal_ready === false || !shares.shown_host) return "공유할 주소가 없습니다. 네트워크 연결과 공유 설정을 확인하세요.";
    return "";
  }

  function controls() {
    const link = tab === "link";
    const done = link && !!completed;
    preview.hidden = done || (link && !shares?.enabled);
    create.hidden = !link || done || !shares?.enabled || !shares.allowed || !!loadError;
    create.disabled = !made || writing || switching || create.hidden || !!blocked();
    create.textContent = writing ? "링크 만드는 중…" : switching ? "설정 저장 중…" : failed ? "다시 시도" : "링크 만들기";
    create.setAttribute("aria-busy", String(writing || switching));
    tabs.forEach((button) => { button.disabled = writing || switching; });
    panel.inert = writing || switching;
    preview.inert = writing;
  }

  async function change(call, done) {
    dialog.setError(null);
    try {
      await call();
      if (done) toast(done);
    } catch (error) {
      dialog.setError(error);
      if (error.code === "not_found") await make();
    }
    await load();
  }

  function revoke(link) {
    return btn("링크 끄기", (event) => {
      const button = event.currentTarget;
      button.disabled = true;
      return change(async () => {
        await app.api(`${books}/${link.id}`, "DELETE");
        if (completed?.id === link.id) completed = null;
        shares.links = shares.links.filter((held) => held.id !== link.id);
      }, "링크를 껐습니다.").finally(() => { button.disabled = false; });
    }, { kind: "small danger", attrs: { "data-key": "wk-share-revoke" } });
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
    const act = (label, key, run) => btn(label, run, { kind: "small", attrs: { "data-key": key,
      disabled: !!blocked() || (!made && ["wk-share-refresh", "wk-share-reopen"].includes(key)) } });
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
        h("p", { class: "help" }, "위 '기한'에서 새 기한을 고르고 다시 열면, 아래 미리보기 내용으로 전에 보낸 주소가 다시 열립니다."),
        act("다시 열기(새 기한)", "wk-share-reopen", reopen));
    }
    return h("li", { class: "wk-share-link" },
      link.url ? [addressLine(app, link.url, "wk-share"),
        h("a", { class: "btn small", href: link.url, target: "_blank", rel: "noopener noreferrer", "data-key": "wk-share-open-here" }, "이 주소로 열어 보기")]
        : h("p", { class: "help" }, link.running ? "주소는 저장하지 않아 다시 보여 줄 수 없습니다. 필요하면 새 링크로 바꾸세요."
          : "멈춤 · 지금은 열리지 않습니다."),
      !blocked() && addressWarning(link, { readdress: () => app.api(`${books}/${link.id}/readdress`, "POST", {}).then((got) => got.url),
        remake: () => change(() => app.api(`${books}/${link.id}/rotate`, "POST", {}), "새 주소로 링크를 만들었습니다."), done: load }),
      h("p", { class: "help" }, `${link.running ? "열림" : "멈춤"} · 열린 횟수 ${num(link.opens)}`),
      !blocked() && timeBlock(app, link, books, change),
      !blocked() && accessCode(app, link, books, change, shares.mode),
      link.stale && callout("warn", h("p", null, chat ? chat.stale : "노트가 공유한 뒤 바뀌었습니다. 링크는 공유한 때의 내용을 보여 줍니다.")),
      h("div", { class: "row" },
        !link.running && act("다시 켜기", "wk-share-resume", () => change(() => app.api(`${books}/${link.id}/resume`, "POST", {}))),
        link.stale && act("공유본 갱신", "wk-share-refresh", () => change(
          () => app.api(`${books}/${link.id}/refresh`, "POST", { build: made?.build || "" }), "공유본을 아래 미리보기로 바꿨습니다.")),
        !blocked() && twice("새 링크로 바꾸기", "한 번 더 누르면 지금 링크가 끊깁니다", "wk-share-rotate",
          () => change(() => app.api(`${books}/${link.id}/rotate`, "POST", {}), "새 링크를 만들었습니다.")),
        revoke(link)));
  }

  function paint() {
    controls();
    if (tab !== "link") return;
    const retry = loadError && [callout("warn", loadError.message || String(loadError)), btn("목록 다시 불러오기", () => load())];
    if (completed) {
      fill(panel, h("h3", { role: "status", "data-key": "wk-share-done" }, "링크를 만들었습니다."),
        addressLine(app, completed.url, "wk-share"),
        h("p", null, completed.unlimited ? "기한 없음" : completed.expires ? `만료 ${localStamp(completed.expires)} (${zoneName()})` : "기한 확인 중…",
          completed.coded ? " · 접근 코드는 링크와 따로 전달하세요." : ""),
        retry,
        h("div", { class: "row" }, revoke(completed),
          btn("새 링크 만들기", () => { completed = null; paint(); dialog.body.scrollTop = 0; },
            { kind: "small", attrs: { "data-key": "wk-share-new" } })));
      return;
    }
    if (loadError) { fill(panel, retry); return; }
    if (!shares) { fill(panel, skeleton()); return; }
    if (!shares.allowed) { fill(panel, callout("info", h("p", null, shares.why))); return; }
    if (!shares.enabled) {
      fill(panel, h("p", null, "링크 공유가 꺼져 있습니다."), h("div", { class: "row" },
        shares.remote ? "askdb를 실행한 PC의 설정에서 켜세요." : btn("설정에서 켜기", () => { dialog.close(); app.openShareSettings(); }, { attrs: { "data-key": "wk-share-settings" } })));
      return;
    }
    expiry.update(shares);
    const open = shares.mode === "open";
    code.minLength = open ? 8 : 4;
    code.placeholder = `${code.minLength}~64자`;
    code.setAttribute("aria-label", `접근 코드(선택, ${code.placeholder})`);
    fill(panel,
      shares.links.length > 0 && btn(`만든 링크 ${shares.links.length}개 보기`, () =>
        panel.querySelector(".wk-share-links")?.scrollIntoView({ block: "start" }), { kind: "small" }),
      shares.problem && callout("warn", h("p", null, shares.problem)),
      shares.clock_unsure && !shares.remote && btn("시계 확인(지금 시각이 맞습니다)", () => change(() => app.api("/api/share/clock", "POST", {})), { kind: "small" }),
      !shares.remote && modeBlock(app, shares, { reload: load, paint, key: "wk-mode", state: modeState,
        pending: (value) => { switching = value; controls(); } }),
      shares.remote && h("p", { class: "help" }, "공유 방식은 askdb를 실행한 PC에서 변경할 수 있습니다."),
      blocked() && callout("warn", blocked()),
      h("p", { "data-key": "wk-share-host" }, "공유 주소: ", h("strong", null, shares.shown_host ? `${shares.shown_host}:${shares.listening_port || shares.port}` : "없음"),
        shares.host && shares.mode !== "tailscale" ? " (직접 입력)" : "", " · 설정 > 접속 및 공유에서 바꿉니다."),
      h("div", { class: "stack" }, h("span", null, "기한"), expiry.el),
      h("div", { class: "stack" }, h("span", null, "접근 코드(선택)"), code,
        h("p", { class: "help" }, open ? "일반 오픈 공유에서는 접근 코드를 함께 쓰기를 권합니다. 코드를 모르면 링크가 있어도 열리지 않습니다."
          : "코드를 걸면 링크를 연 사람이 코드를 입력해야 봅니다. 코드는 저장하지 않고, 만든 뒤에는 다시 볼 수 없습니다.")),
      callout("warn", [h("p", null, "링크에는 아래 미리보기 내용이 담깁니다. 보내기 전에 민감한 정보가 없는지 확인하세요."),
        h("p", null, WARNINGS[1]), h("p", null, "접근 코드가 없으면 링크를 아는 누구나 볼 수 있습니다. 주소는 메일이나 메신저에도 남습니다.")]),
      shares.mode !== "tailscale" && h("p", { class: "help", "data-key": "wk-share-http" }, `${HTTP_NOTE}.`),
      shares.mode !== "tailscale" && h("details", null, h("summary", null, "방화벽 안내"), firewallNote(shares.firewall, "wk-share-firewall")),
      shares.running && !blocked() && selfTest(app, "/api/share/selftest", "wk-share-selftest"),
      shares.links.length > 0 && h("ul", { class: "wk-share-links" }, shares.links.map(row)));
  }

  create.addEventListener("click", async () => {
    if (create.disabled || !made || blocked()) return;
    dialog.setError(null);
    try {
      const chosen = expiry.value();
      if (code.value && ([...code.value].length < code.minLength || code.value.length > 64)) {
        throw new Error(`접근 코드는 ${code.minLength}~64자로 적어 주세요.`);
      }
      writing = true;
      request += 1;  // discard any list read before this change
      controls();
      const link = await app.api(books, "POST", { build: made.build, ...chosen, ...(code.value ? { code: code.value } : {}) });
      if (gone) { toast("링크를 만들었습니다. 공유 창에서 확인하세요."); return; }
      completed = { ...link, coded: !!code.value };
      failed = false;
      code.value = "";
      paint();
      dialog.body.scrollTop = 0;
    } catch (error) {
      if (gone) { toast(error.message); return; }
      failed = true;
      dialog.setError(error);
      if (error.code === "not_found") await make();
    } finally {
      writing = false;
      controls();
    }
    await load();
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
