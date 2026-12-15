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
    report.evidence_in ? EVIDENCE : null];
  const changed = [
    some(report.masks, (n) => `가린 비밀 ${n}곳`),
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

export const EXPIRIES = [["1h", "1시간"], ["1d", "1일"], ["7d", "7일"], ["30d", "30일"]];
// The four sentences of design §2.4, said where a link is made and before the switch goes on.
export const WARNINGS = [
  "이 링크는 암호화되지 않습니다(HTTP). 같은 네트워크의 통신을 볼 수 있는 사람은 내용도 볼 수 있습니다. Tailscale 주소는 Tailscale이 암호화합니다.",
  "이 PC가 켜져 있고 askdb가 열려 있는 동안만 열립니다. 절전, 종료, 네트워크 변경 시 링크는 열리지 않습니다.",
  "링크를 아는 사람은 로그인 없이 누구나 봅니다. 링크를 보낸 메신저·메일에도 주소가 남습니다.",
  "다른 PC에서 열리지 않으면 Windows 방화벽이나 회사 네트워크가 막고 있는 것입니다. 허용은 관리자 권한이 필요할 수 있습니다."];

export function leftWords(seconds) {
  const days = Math.floor(seconds / 86400), hours = Math.floor(seconds % 86400 / 3600), minutes = Math.ceil(seconds % 3600 / 60);
  if (days) return `${days}일 ${hours}시간 남음`;
  return hours ? `${hours}시간 남음` : `${minutes}분 남음`;
}

// The chip of a shared note in its header. Asked once in a while, not at every redraw.
let asked = null;
function fillChip(app, path, chip) {
  const at = `${app.base()} ${path}`;
  if (!asked || asked.at !== at || Date.now() - asked.time > 10000) {
    asked = { at, time: Date.now(), got: app.api(`${app.base()}/wiki/shares?path=${encodeURIComponent(path)}`).catch(() => null) };
  }
  asked.got.then((found) => {
    const links = found?.links || [], running = links.filter((link) => link.running);
    chip.hidden = !links.length;
    chip.textContent = running.length ? `공유 중 · ${leftWords(Math.max(...running.map((link) => link.left)))}` : "공유 멈춤";
  });
}

export function shareChip(app, path, open) {
  const chip = h("button", { type: "button", class: "chip wk-share-chip", hidden: true, "data-key": "wk-share-chip", onclick: open });
  fillChip(app, path, chip);
  return chip;
}

// A conversation is shared by the same dialog: `chat` says what differs (design: the chat side of the note share).
export function openChatShare(app, cid) {
  const sql = h("input", { type: "checkbox", checked: app.advanced(), "data-key": "chat-share-sql" });
  const limit = h("select", { "data-key": "chat-share-rows", "aria-label": "표 행 수" },
    [[0, "표 빼기"], [10, "10행까지"], [50, "50행까지"], [200, "200행까지"], [1000, "1000행까지"]].map(
      ([value, label]) => h("option", { value, selected: value === 50 }, label)));
  const chat = {
    title: "대화 공유", path: `chat:${cid}`, noun: "대화", url: `${app.base()}/chats/${encodeURIComponent(cid)}/share/build`,
    body: () => ({ sql: sql.checked, rows: Number(limit.value) }),
    options: (again) => {
      sql.onchange = limit.onchange = again;
      return h("div", { class: "stack" },
        h("label", { class: "check" }, sql, "SQL 넣기"), h("label", { class: "row" }, "결과 표", limit),
        callout("warn", h("p", null, "결과 표와 SQL에는 회사 데이터(고객·금액·내부 이름 등)가 그대로 들어 있을 수 있습니다. 미리보기에서 확인한 뒤 보내세요.")),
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
          some(report.diagrams, (n) => `다이어그램 ${n}개는 글자로`)])),
        row("바뀌는 것", said([some(report.masks, (n) => `가린 비밀 ${n}곳`),
          some(report.secret_columns, (n) => `비밀 이름의 열 ${n}개는 값을 가림`),
          some(report.cut, (n) => `표 ${n}행은 잘림`), some(report.tables_off, (n) => `표 ${n}개는 뺌`)])),
        row("빠지는 것", said(["근거·참고 파일 목록", "모델·소요 시간", "다른 대화", some(report.photos, (n) => `첨부 사진 ${n}장`)])),
        row("주의", [report.large && h("p", null, "파일이 10 MB를 넘어 메일 첨부 한도를 넘을 수 있습니다."), h("p", null, ALWAYS)]));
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
  const expiry = h("select", { "data-key": "wk-share-expiry", "aria-label": "기간" },
    EXPIRIES.map(([value, label]) => h("option", { value, selected: value === "7d" }, label)));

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
    return h("li", { class: "wk-share-link" },
      url ? h("div", { class: "row" }, url, copyButton(() => link.url, () => url))
        : h("p", { class: "help" }, link.running ? "주소는 저장하지 않아 다시 보여 줄 수 없습니다. 필요하면 새 링크로 바꾸세요."
          : "멈춤 · 지금은 열리지 않습니다."),
      h("p", { class: "help" }, `${link.running ? "열림" : "멈춤"} · ${leftWords(link.left)} · 열린 횟수 ${num(link.opens)}`),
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
    fill(panel,
      shares.problem && callout("warn", h("p", null, shares.problem)),
      h("p", null, "주소 ", h("strong", null, shares.address ? `${shares.address}:${shares.port}` : "없음"), " · 설정 > 공유에서 바꿉니다."),
      h("label", { class: "row" }, "기간", expiry),
      callout("warn", WARNINGS.map((line) => h("p", null, line))),
      shares.links.length > 0 && h("ul", { class: "wk-share-links" }, shares.links.map(row)));
  }

  create.addEventListener("click", async () => {
    if (!made) return;
    create.disabled = true;
    await change(() => app.api(books, "POST", { build: made.build, expires: expiry.value }), "링크를 만들었습니다.");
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
