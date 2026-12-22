// 설정: the AI connection and its test, snippets for other AI tools, screen and project.
import { statsCard } from "./statssettings.js";
import { performanceCard } from "./performance.js";
import * as formats from "./writing.js";
import * as models from "./models.js";
import * as width from "./width.js";
import { netCard } from "./netsettings.js";
import { connectionsCard, chatCard } from "./connections.js";
import { extCard } from "./extensions.js";
import { shareCard } from "./sharesettings.js";
import { accessCard } from "./accesssettings.js";
import { searchCard } from "./searchsettings.js";
import { hubCard } from "./hub.js";
import { pictureCard, catalogCard, bind as bindPictures } from "./imgread.js";
import { wikiCard } from "./wikisettings.js";
import { autoConfirmCard } from "./wikiconfirm.js";
import { liveCard } from "./livesettings.js";
import { syncCard } from "./set_sync.js";
import { mailSettings } from "./set_mail.js";
import { subworkCard } from "./subworksettings.js";
import { WORDS, levelOr } from "./visuals.js";
import { settingsRows, typesOr, maxOr, LEVEL_HELP } from "./visualplan.js";
import { settingsSection as koguardCard } from "./koguard.js";
import { settingsCard as organizeCard } from "./autoorg.js";
import { call, folderField, pathLine, repointDialog, storageCard } from "./data.js";
import { accountCard, settingsBackupCard } from "./account.js";
import { displayText, osInfo, pathText, pickButtons, revealButton } from "./picker.js";
import * as keywords from "./keywords.js";
import { folderOf, nameProblem, normalizeName } from "./projname.js";
import { bytes, h, icon, fill, btn, busy, callout, codeBlock, confirmDialog, copyButton, copyText, errorCallout, openDialog, skeleton,
  num, summary, switchControl, toast, viewhead, when, windowChip, windowSource, UNKNOWN_WINDOW } from "./ui.js";

const MODEL_ID = /^[A-Za-z0-9._:/@-]{1,200}$/;
const CUSTOM = "(custom)";  // not a valid model ID, so it cannot collide with one
const STEPS = [["P1", "실행 파일"], ["P2", "조회 도구 연결"], ["P3", "모델 응답·도구 호출"], ["P4", "제한 확인"]];
const DIRECT_STEPS = [["D1", "주소 연결"], ["D2", "인증"], ["D3", "모델 확인"]];
const STATE_WORDS = { wait: "대기", run: "진행 중", ok: "통과", fail: "실패", skip: "건너뜀" };
const CARDS = {
  opencode: "이 컴퓨터의 OpenCode와 그 연결(사내 LLM 등)을 그대로 사용합니다.",
  claude_api: "ANTHROPIC_API_KEY 또는 ant auth login 을 설정한 터미널에서 실행한 경우.",
  direct: "조직이나 직접 마련한 AI 서버의 주소와 API 키를 입력해 연결합니다.",
};
const APP_FINE_PRINT = "askdb는 이 앱의 수정되지 않은 실행 파일을 그대로 실행합니다. 로그인과 요금은 본인 계정에 속합니다. askdb는 이 앱의 제공사와 제휴 관계가 아닙니다.";
const appCard = (backend) => `앱으로 연결 · 이 PC에서 본인 계정으로 로그인한 ${backend.label}를 그대로 씁니다.`;
const HTTP_WARNING = "http는 키와 질문이 암호화되지 않은 채 전송됩니다. 내부망에서만 쓰세요.";
const MAX_DIRECT_MODELS = 50;
const consentText = (host) => `질문, 관련 문서 조각, 조회 결과가 ${host} 로 전송됩니다. 이 주소를 운영하는 곳이 데이터를 보관하거나 이용할 수 있습니다. 조직 규정상 보내도 되는 곳인지 확인하세요.`;

// What a backup is shown as: the project's name now when it is still here, else the name it had then.
const backupName = (item) => app?.state?.status?.projects?.find((p) => p.id === item.project)?.name || item.name || item.project;
const KINDS = { manual: "수동", auto: "자동", upgrade: "버전 변경 전", export: "내보내기" };
const PERIODS = [["off", "끔"], ["daily", "매일"], ["weekly", "매주"]];
const RESTORED = "복원했습니다. 동기화하면 질문할 수 있습니다.";
const IMPORTED = (count) => `가져왔습니다. 폴더 자료 ${count}개를 이 PC의 폴더에 연결하세요.`;
const EXPORT_NOT_IN = ["API 키와 AI 연결 설정은 들어가지 않습니다. 새 PC에서 다시 연결하세요.",
  "폴더 자료는 원본이 들어가지 않습니다. 새 PC에서 폴더를 다시 연결합니다."];
// What the dialog of 다른 PC로 내보내기 offers: [key, text, on by default]. The reports are the one that is off.
const EXPORT_WITH = [["wiki", "위키", true], ["chats", "대화 (질문, 답, 조회 결과가 암호화 없이 들어갑니다)", true],
  ["uploads", "올린 파일 (원본 그대로)", true], ["styles", "사용자 문서 양식", true], ["reports", "리포트 파일", false]];
const BACKUP_FOLDER = "/api/data/backup";
const KEEPS = Array.from({ length: 30 }, (_, i) => i + 1);
const CHECK_SAYS = "파일이 깨지지 않았는지만 확인합니다. 누가 내용을 바꿨는지는 알 수 없고, 백업은 암호화되지 않습니다.";
const NO_BACKUPS_HERE = "이 폴더에 askdb 백업 파일이 없습니다.";

let stats, live, shares, access, relay, network, search, pictures, accountInfo, prefsBackup, catalog, wikiSize, connCards, cardsBox, organize, ext;
let app, root, ai, answers, talk, tools, screen, limits, projectCard, backupCard, storageEl, storage, bar, scroller, index, sessions;
// The sections, in the order of the page and of the index beside it.
const ITEMS = [["more", "기준과 도구", ""],
  ["ai", "AI 연결", "질문에 답하는 AI를 어디에 연결할지 정하고, 연결되는지 확인합니다."],
  ["screen", "화면", "테마와 메뉴 위치, 글자 표시를 바꾸면 이 계정에서 여는 모든 창에 적용됩니다."],
  ["chat", "대화", "한꺼번에 몇 개의 질문을 실행할지 정합니다."],
  ["mail", "메일", "잠긴 PST 파일을 읽을 때만 클래식 Outlook을 잠깐 닫고 다시 여는 기능입니다."],
  ["sync", "동기화", "여러 프로젝트를 언제, 무엇을, 몇 개씩 함께 동기화할지 정합니다."],
  ["answers", "답변", "답 방식, 시간 제한, 근거 표시, 새 대화의 방식, 답변 언어처럼 답에 관한 설정입니다."],
  ["search", "의미 검색", "질문과 위키 AI가 문서·코드를 찾는 방법입니다. 색인이 있으면 단어가 달라도 뜻이 비슷한 조각을 함께 찾습니다."],
  ["catalog", "그림과 표", "동기화할 때 문서 속 그림과 표를 목록으로 만들어 검색과 답에 씁니다."],
  ["schedule", "예약 작업", "이 프로젝트에서 반복할 작업과 실행 시각, 최근 결과를 관리합니다."],
  ["wiki", "위키", "위키 노트에 관한 설정입니다. 이 PC에만 저장됩니다."],
  ["conversation", "긴 대화", "긴 대화와 긴 답을 다루는 방법입니다."],
  ["talk", "시각화", "질문 창의 답에 표·차트·다이어그램을 함께 넣을지 정합니다."],
  ["organize", "정리", "새 대화, 노트, 자료를 알맞은 폴더로 옮기는 자동 정리의 설정입니다."],
  ["agent", "에이전트", "큰 일을 여러 일꾼이 나눠 하는 방식(병렬 일꾼 수, 깊이)과 대화·노트 창 하나의 보조 일꾼 수입니다."],
  ["pictures", "그림 읽기", "문서 속 그림을 AI 모델이 읽어 뜻을 저장합니다. 동의해야 켜집니다."],
  ["network", "네트워크 (프록시)", "프록시를 거쳐야 바깥 사이트에 접속되는 경우의 설정입니다."],
  ["live", "실시간 웹", "질문할 때 웹사이트를 지금 읽는 양의 상한입니다."],
  ["ext", "외부 도구", "AI가 답할 때 쓸 수 있는 외부 도구(MCP 서버)와 스킬을 등록합니다. 등록만으로는 아무것도 실행되지 않습니다."],
  ["stats", "통계 기록", "활동을 기록할지 정하고 보관 기간을 바꿉니다."],
  ["diagnostics", "성능 기록", "메뉴 전환과 서버 응답이 느린 구간을 확인합니다."],
  ["storage", "저장 위치", "프로젝트, 대화, 올린 파일, 위키가 저장되는 폴더입니다."],
  ["backup", "백업과 복원", "백업에는 대화와 올린 파일이 암호화 없이 들어갑니다."],
  ["prefs", "설정 백업과 복원", "프로젝트 백업과 따로, 이 계정의 설정(AI 연결, 동의, 프록시, 공유, 화면, 저장 위치)을 한 파일로 백업하고 되돌립니다."],
  ["share", "접속 및 공유", "askdb를 다른 PC에서 여는 주소와, 노트·대화·대시보드를 이 PC가 여는 링크로 보내는 방식(개인 IP · 테일스케일 · 일반 오픈 공유)입니다. 꺼져 있으면 아무것도 열지 않습니다."],
  ["hub", "중계 서버 모드", "같은 네트워크의 다른 PC들이 공유를 맡겨 두는 곳을 이 PC에 엽니다. 꺼져 있으면 아무것도 하지 않습니다."],
  ["project", "이 프로젝트", ""],
  ["tools", "OpenCode에서 직접 쓰기 (선택)", "이 화면의 질문 기능에는 필요 없습니다. OpenCode 안에서 이 프로젝트의 데이터에 직접 물어보고 싶을 때만 쓰세요."]];
const GROUPS = [
  ["화면·조작", ["screen", "more"]],
  ["AI 연결·모델", ["ai", "agent", "ext", "tools"]],
  ["대화·답변", ["answers", "chat", "conversation", "talk"]],
  ["자료·동기화", ["project", "sync", "mail", "organize", "search", "catalog", "pictures", "live"]],
  ["위키·예약", ["wiki", "schedule"]],
  ["공유·보안", ["share", "hub", "network"]],
  ["저장·진단", ["storage", "backup", "prefs", "stats", "diagnostics"]],
];
const SECTIONS = GROUPS.flatMap(([, ids]) => ids.map((id) => ITEMS.find(([key]) => key === id)));
const secs = {};
let selectedGroup = 0, searchBox, groupTitle, countLine, groupSelect, resultList, clearSearch;
const normalizeTerm = (s) => s.normalize("NFC").toLowerCase().replace(/\s+/g, "");
const groupFor = (id) => GROUPS.findIndex(([, ids]) => ids.includes(id));

function showGroup(number, reset = true) {
  selectedGroup = number;
  groupSelect.value = String(number);
  if (reset) searchBox.value = "";
  const term = normalizeTerm(searchBox.value);
  const hits = [];
  const words = searchBox.value.trim().split(/\s+/).map(normalizeTerm);
  GROUPS.forEach(([title, ids], n) => {
    const button = index.querySelector(`[data-group="${n}"]`);
    const list = button.nextElementSibling;
    let matches = 0;
    for (const id of ids) {
      const section = secs[id], link = section.link;
      const enabled = id !== "backup" || (app.FEATURES.backup && !!app.state.id);
      // Never index live card content: it can contain credentials, filenames and user data.
      const label = normalizeTerm(section.labels);
      const matched = enabled && (!term || (label + normalizeTerm(title)).includes(term)
        || words.every((word) => label.includes(word) || normalizeTerm(title).includes(word)));
      const visible = matched && !term && number === n;
      section.el.classList.toggle("outside-group", !visible);
      link.hidden = !matched;
      if (term && matched) {
        const name = section.heading.textContent;
        const rank = normalizeTerm(name) === term ? 0 : normalizeTerm(name).includes(term) ? 1
          : label.includes(term) ? 2 : words.every((word) => label.includes(word)) ? 3 : 4;
        hits.push({ id, title, name, rank });
      }
      if (matched) matches++;
    }
    button.hidden = !matches;
    list.hidden = !matches || (!term && number !== n);
    button.setAttribute("aria-expanded", String(!list.hidden));
  });
  hits.sort((a, b) => a.rank - b.rank);
  const total = hits.length;
  clearSearch.hidden = !term;
  groupSelect.hidden = !!term;
  resultList.hidden = !term || !total;
  resultList.replaceChildren(...hits.map(({ id, title, name }) =>
    h("button", { type: "button", "data-setting": id, onclick: () => jump(id) },
      icon(SECTION_ICON[id] || "gear"), h("span", null, name), h("small", null, title), icon("chev"))));
  groupTitle.textContent = term ? "검색 결과" : GROUPS[number][0];
  countLine.textContent = term ? (total ? "설정 " + total + "개" : "일치하는 설정이 없습니다. 다른 단어로 검색해 보세요.") : "";
  countLine.hidden = !term;
  groupTitle.parentElement.parentElement.toggleAttribute("data-searching", !!term);
  if (reset) scroller.scrollTop = 0;
  requestAnimationFrame(follow);
}

function navigation() {
  function clear() {
    watchingJump?.abort();
    showGroup(selectedGroup);
    searchBox.focus();
  }
  function move(e) {
    if (e.isComposing || !searchBox.value.trim() || e.altKey || e.ctrlKey || e.metaKey) return;
    const first = resultList.firstElementChild;
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      clear();
    } else if (first && e.key === "Enter" && e.target === searchBox) {
      e.preventDefault();
      first.click();
    } else if (first && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
      e.preventDefault();
      const down = e.key === "ArrowDown";
      const dest = e.target === searchBox ? (down ? first : resultList.lastElementChild)
        : (down ? e.target.nextElementSibling : e.target.previousElementSibling);
      (dest || searchBox).focus();
    }
  }
  resultList = h("div", { class: "set-results", id: "settings-results", onkeydown: move, hidden: true });
  clearSearch = h("button", { type: "button", class: "btn quiet small", "aria-label": "검색 지우기",
    hidden: true, onclick: clear }, icon("x"));
  searchBox = h("input", { type: "search", class: "input", placeholder: "설정 검색", "aria-label": "설정 검색",
    "aria-controls": resultList.id, "data-key": "settings-search", autocomplete: "off", oninput: () => {
      watchingJump?.abort();
      showGroup(selectedGroup, false);
      scroller.scrollTop = 0;
    }, onkeydown: move });
  groupTitle = h("h1");
  countLine = h("p", { class: "help", role: "status" });
  groupSelect = h("select", { class: "input set-small-nav", "aria-label": "설정 그룹",
    onchange: () => { watchingJump?.abort(); showGroup(Number(groupSelect.value)); } },
    GROUPS.map(([name], n) => h("option", { value: String(n) }, name)));
  return h("nav", { class: "set-index", "aria-label": "설정 목차" },
    h("div", { class: "set-filter" }, h("div", { class: "set-find" }, icon("search"), searchBox, clearSearch), groupSelect),
    GROUPS.map(([name, ids], n) => {
      const list = h("div", { class: "set-links", id: "settings-group-" + n }, ids.map((id) => {
        const [, title, text] = SECTIONS.find(([key]) => key === id);
        secs[id].labels = title + text + (TERMS[id] || "");
        secs[id].link = h("button", { type: "button", class: "set-link", "data-key": `set-go-${id}`,
          onclick: () => open(id) }, icon(SECTION_ICON[id]), title.replace(/ \(선택\)$/, ""));
        return secs[id].link;
      }));
      const control = h("button", { type: "button", class: "set-group", "data-group": String(n),
        "aria-controls": list.id, "aria-expanded": "false", onclick: () => {
          watchingJump?.abort();
          if (selectedGroup === n && !searchBox.value) {
            list.hidden = !list.hidden;
            control.setAttribute("aria-expanded", String(!list.hidden));
          } else showGroup(n);
        } }, name, icon("chev"));
      return h("div", { class: "set-nav-group" }, control, list);
    }));
}
const SECTION_ICON = {
  sync: "sync", mail: "mail", stats: "bars", schedule: "clock", diagnostics: "gauge", more: "tool", ai: "plug", screen: "theme", chat: "chat", answers: "list-check", search: "search", catalog: "table",
  wiki: "book", conversation: "history", talk: "bars", organize: "folder", agent: "agent", pictures: "image",
  network: "hub", live: "globe", ext: "tool", storage: "src", backup: "archive", prefs: "gear",
  share: "export", hub: "hub", project: "folder-open", tools: "code",
};
// Describe controls with static labels so a search can also find settings that have not been loaded yet.
const TERMS = {
  diagnostics: "질문 소요 시간 응답 속도 진단 성능 기록 지연 느림 대화 시간 DB SQL LLM",
  mail: "아웃룩 Outlook 메일 동기화 PST OST 이메일",
  sync: "자동 동기화 병렬 동기화 동시 실행 주기 동기화 간격",
  search: "의미검색 임베딩 벡터 색인 모델 GPU",
  pictures: "이미지 사진 캡처 OCR 인식 그림 읽기",
  talk: "도표 그래프 표 다이어그램 양식",
  chat: "동시 질문 병렬 대화",
  schedule: "달력 일정 예약 작업",
  wiki: "예약 점검 용량 확정 초안", network: "프록시 네트워크",
  live: "브라우저 진단 웹사이트 Edge 엣지 Chrome 크롬 실시간 웹 읽기 시작 대기 DevTools", ai: "기본 모델 연결 테스트 Claude Code OpenCode API 키 로그인", answers: "기본 모드 자동 재시도 세션 유지 문서 양식 템플릿 서식 글쓰기 딥리서치",
  screen: "메인 메뉴 위치 밀도 테마 밝게 어둡게 다크 모드 본문 너비 글줄 구문 색 키워드 맨 아래로",
  storage: "계정 폴더 옮기기", share: "비밀번호 공유 링크 접속 포트", backup: "내보내기 가져오기 복원",
};
export function destinations() {
  return SECTIONS.filter(([id]) => id !== "backup" || app.FEATURES.backup)
    .map(([id, title, text]) => ({ group: "설정", title, glyph: SECTION_ICON[id], words: text + (TERMS[id] || ""), open: () => open(id) }));
}
// The backup card: what the server last said, and what this window is waiting for.
const noBackups = () => ({ id: null, list: null, run: null, every: null, error: null, withReports: false, withSettings: false,
  made: false, restoring: null, restored: null, folders: 0, info: null, scanText: "", scan: null, scanError: null, scanning: false });
let backups = noBackups(), watching = null;
let head = null, headFor = "";
let data = null, loadError = null, saveError = null, test = null, draft = null, diagnosis = "";

export function init(given) {
  app = given;
  for (const [id, title, sentence] of SECTIONS) {
    const card = h("div", { class: "card set-card" });
    const heading = h("h2", { id: `set-${id}-h`, tabindex: "-1" }, title);
    const lead = sentence ? h("p", { class: "help" }, sentence) : h("p", { class: "help" });
    secs[id] = { card, heading, lead, el: h("section", { class: "set-sec", id: `set-${id}`, "aria-labelledby": `set-${id}-h` },
      heading, lead, card) };
  }
  ({ ai, answers, talk, tools, screen, project: projectCard, backup: backupCard, storage: storageEl } = Object.fromEntries(
    Object.entries(secs).map(([id, { card }]) => [id, card])));
  secs.backup.el.hidden = true;
  buildMore(secs.more.card);
  performanceCard(secs.diagnostics.card);
  stats = statsCard(app, secs.stats.card);
  fill(secs.schedule.card, btn("예약 작업 열기", () => app.go("agent", app.state.id, { tab: "jobs" }), { glyph: "clock" }));
  const accessEl = h("div", { class: "card set-card", "data-key": "set-access-card" });
  secs.share.card.before(accessEl);
  access = accessCard(app, accessEl);
  cardsBox = h("div");
  connCards = connectionsCard(app, cardsBox, { detail: showDetail,
    registrationLabels: { claude_code: "Claude Code", opencode: "OpenCode" } });
  chatCard(app, secs.chat.card);
  syncCard(app, secs.sync.card);
  app.openSyncSettings = () => open("sync");
  shares = shareCard(app, secs.share.card);
  relay = hubCard(app, secs.hub.card);
  network = netCard(app, secs.network.card);
  live = liveCard(app, secs.live.card);
  app.openBrowserCheck = () => { open("live"); live.check(); };  // the "진단 실행" button of a failure text (ui.withDiagnosis)
  subworkCard(app, secs.agent.card);
  ext = extCard(app, secs.ext.card);
  search = searchCard(app, secs.search.card);
  wikiSize = wikiCard(app, secs.wiki.card);
  secs.wiki.el.append(autoConfirmCard(app));
  secs.answers.el.append(formats.card(app));
  secs.answers.el.append(koguardCard(app));  // 언어 점검: its own card, saved at once
  sessions = h("div", { class: "card set-card", "data-key": "session-card" });
  secs.answers.el.append(sessions);  // 대화 세션 유지: its own card, saved at once
  organize = organizeCard(app, secs.organize.card);
  app.openOrganizeSettings = () => open("organize");
  bindPictures(app);
  catalog = catalogCard(app, secs.catalog.card);
  pictures = pictureCard(app, secs.pictures.card);
  app.openNetworkSettings = () => open("network");
  app.openExtSettings = () => open("ext");
  app.openShareSettings = () => open("share");
  app.openSemanticSettings = () => open("search");
  storage = storageCard(storageEl, () => (app.state.id ? app.base() : null));
  const accountEl = h("div", { class: "card set-card", "data-key": "acct-card" });
  secs.storage.el.append(accountEl);
  accountInfo = accountCard(accountEl);
  prefsBackup = settingsBackupCard(secs.prefs.card);
  bar = h("div", { class: "set-bar", role: "region", "aria-label": "저장하지 않은 변경" });
  bar.hidden = true;
  index = navigation();
  root = document.getElementById("v-settings");
  scroller = h("div", { class: "scroll pg pg-set", tabindex: "-1", role: "region", "aria-label": "설정 내용" },
    h("div", { class: "set-layout" }, index, h("div", { class: "set-main" },
      h("header", { class: "pagehead" }, h("div", { class: "pagehead-text" }, groupTitle, countLine)), resultList,
      SECTIONS.map(([id]) => secs[id].el), bar)));
  root.append(scroller);
  showGroup(0);
  app.pane("settings", index, scroller.firstElementChild, { rail: false });
  scroller.addEventListener("focusin", keepClear);
  scroller.addEventListener("scroll", () => requestAnimationFrame(follow), { passive: true });
  buildScreen();
}

// 기준 and the tools that are not in the menu: on a phone and in the rail this is how they are reached.
const TOOL_ROWS = [["review", "기준", "AI가 답할 때 따르는 계산식과 표 연결"],
  ["evals", "답변 평가", "평가 문항을 만들어 답이 맞는지 확인합니다"],
  ["sql", "SQL", "읽어 둔 데이터를 SELECT 문으로 직접 조회합니다"]];

function buildMore(card) {
  const glyphs = { review: "list-check", evals: "gauge", sql: "code" };
  fill(card, TOOL_ROWS.filter(([view]) => view === "review" || (app.advanced() && (view !== "evals" || app.FEATURES.evals)))
    .map(([view, label, help]) => h("button", { type: "button", class: "set-tool", "data-tool": view,
      "data-key": `set-open-${view}`, onclick: () => app.go(view) },
    icon(glyphs[view]), h("span", { class: "set-name" }, label, view === "review" && h("span", { class: "chip warn set-count", hidden: true })),
    h("span", { class: "help" }, help), icon("right", "chev"))));
}

// 고급 기능 표시 moved: the rows of the tools, and the switch itself when it was another window that moved it.
export function advanced() {
  buildMore(secs.more.card);
  paintCounts();
  advancedSwitch.setChecked(app.advanced());
  syntaxSwitch?.setChecked(app.syntax());
}

// From the old address of a hidden screen: the page at its switch.
export function showAdvanced() {
  requestAnimationFrame(() => {
    jump("screen");
    advancedSwitch.focus({ preventScroll: true });
  });
}

// How many 기준 wait for a decision, on their row.
export function paintCounts() {
  const count = app.undecided();
  const chip = secs.more?.card.querySelector(".set-count");
  if (!chip) return;
  chip.hidden = !count;
  chip.textContent = `확인 필요 ${count}`;
}

// A row of the index; from 기준 and the other views of 설정 it goes to this page first.
let wanted = null;
function open(id) {
  if (app.state.view === "settings") { jump(id); return; }
  wanted = id;
  app.go("settings");
}

function unmark() {
  for (const link of index.querySelectorAll(".set-link")) link.removeAttribute("aria-current");
}

// Sections load independently. Keep the selected heading at the top as the cards above it
// change size, until the reader moves away. A smooth scroll would keep its old destination.
let watchingJump = null;
function jump(id) {
  watchingJump?.abort();
  const section = secs[id];
  if (!section) return;
  showGroup(groupFor(id));
  loadSection(id);
  const { el, heading } = section;
  const request = new AbortController();
  watchingJump = request;
  const align = () => {
    if (request.signal.aborted || app.state.view !== "settings" || el.hidden) return;
    el.scrollIntoView({ block: "start", behavior: "instant" });
    follow();
  };
  const stop = () => request.abort();
  const watch = new ResizeObserver(align);
  for (const other of Object.values(secs)) {
    watch.observe(other.el);
    if (other === section) break;
  }
  request.signal.addEventListener("abort", () => {
    watch.disconnect();
    if (watchingJump === request) watchingJump = null;
  }, { once: true });
  for (const type of ["wheel", "touchstart", "pointerdown", "keydown"]) {
    scroller.addEventListener(type, stop, { signal: request.signal, capture: true, passive: true });
  }
  heading.addEventListener("blur", stop, { signal: request.signal });
  heading.focus({ preventScroll: true });
  align();
}

// The link of the section being read is marked.
function follow() {
  if (app.state.view !== "settings") return;
  const edge = scroller.getBoundingClientRect().top + 96;
  const here = SECTIONS.map(([id]) => id).filter((id) => !secs[id].el.hidden && !secs[id].el.classList.contains("outside-group") && secs[id].el.getBoundingClientRect().top <= edge).pop()
    || SECTIONS.find(([id]) => !secs[id].el.hidden && !secs[id].el.classList.contains("outside-group"))?.[0];
  for (const link of index.querySelectorAll(".set-link")) {
    if (link.getAttribute("data-key") !== `set-go-${here}`) link.removeAttribute("aria-current");
    else if (!link.hasAttribute("aria-current")) {
      link.setAttribute("aria-current", "true");
      const pane = link.closest(".pn") || index;
      if (link.offsetWidth) {
        const b = pane.getBoundingClientRect(), l = link.getBoundingClientRect();
        if (l.top < b.top) pane.scrollTop += l.top - b.top;
        else if (l.bottom > b.bottom) pane.scrollTop += l.bottom - b.bottom;
      }
    }
  }
}

// The bar of unsaved changes sticks to the bottom: a field that has the focus is never left behind it.
function keepClear() {
  const focused = document.activeElement;
  if (bar.hidden || !focused || !scroller.contains(focused) || bar.contains(focused)) return;
  const field = focused.getBoundingClientRect(), over = bar.getBoundingClientRect();
  if (field.bottom > over.top && field.top < over.bottom) scroller.scrollTop += field.bottom - over.top + 8;
}

// The connection belongs to the computer, not to a project: only the unsaved choice is dropped.
// AI settings belong to this machine, not to a project: an unsaved choice survives a switch.
// What the backup card shows is of one project.
export function reset() {
  connCards?.checkRegistration();
  clearTimeout(watching);
  watching = null;
  backups = noBackups();
  if (index) showGroup(0);
}

export const testing = () => !!test?.running;

let pendingLoads = new Map(), sectionObserver;
function loadSection(id) {
  const start = pendingLoads.get(id);
  if (!start) return;
  pendingLoads.delete(id);
  sectionObserver?.unobserve(secs[id].el);
  start();
}
export function leave() {
  network?.forgetPassword();
  prefsBackup?.forgetPassword();
  watchingJump?.abort();
  sectionObserver?.disconnect();
  pendingLoads.clear();
  unmark();
  clearTimeout(sessionTimer);
}

export async function enter() {
  const id = wanted;
  wanted = null;
  requestAnimationFrame(() => { if (id) jump(id); follow(); });
  paintBackups();
  showGroup(id ? groupFor(id) : selectedGroup, !!id);
  sectionObserver?.disconnect();
  pendingLoads = new Map(Object.entries({
    mail: () => mailSettings(app, secs.mail.card),
    stats: () => stats.load(), backup: loadBackups, ai: () => connCards.load(), answers: loadSessions,
    storage: () => { storage.load(); accountInfo.load(); }, prefs: () => prefsBackup.load(),
    share: () => { access.load(); shares.load(); }, hub: () => relay.load(), network: () => network.load(),
    ext: () => ext.load(), search: () => search.load(), catalog: () => catalog.load(),
    wiki: () => { wikiSize.load(); }, organize: () => organize.load(), pictures: () => pictures.load(),
  }));
  if (typeof IntersectionObserver === "function") {
    sectionObserver = new IntersectionObserver((entries) => {
      for (const entry of entries) if (entry.isIntersecting) loadSection(entry.target.id.slice(4));
    }, { root: scroller, rootMargin: "180px 0px" });
    for (const key of pendingLoads.keys()) sectionObserver.observe(secs[key].el);
    if (id) loadSection(id);
  } else for (const key of pendingLoads.keys()) loadSection(key);
  try {
    const [settings, last] = await Promise.all([app.api("/api/settings"), app.api("/api/settings/test")]);
    data = settings;
    test = last;
    loadError = null;
  } catch (error) {
    loadError = error;
  }
  if (app.state.view === "settings") {
    paintLimits();
    paintAi();
    follow();
  }
  app.schedule();
}

// The header differs by mode and names the project in app mode: it is rebuilt when either changes.
function paintHead() {
  const wanted = `${app.state.mode} ${app.state.id}`;
  if (wanted === headFor) return;
  headFor = wanted;
  const next = viewhead({ title: "설정", actions: [
    btn("빠른 이동", () => app.findSettings(), { kind: "small", glyph: "search",
      attrs: { "data-key": "find-setting", "aria-haspopup": "dialog" } }),
  ] });
  if (head) head.replaceWith(next);
  else root.prepend(next);
  head = next;
}

export function paint() {
  paintHead();
  paintLimits();
  paintAi();
  paintTools();
  paintProject();
  paintBackups();
  syncChoices();
  follow();
}

// --- what is saved and what is chosen on screen -------------------------------------------------

const savedBackend = () => data.settings.backend || data.choice.backend || "opencode";  // with nothing found, that card shows
const savedModel = (id) => data.settings[id]?.model || "";
const savedEffort = (id) => data.settings[id]?.effort || "";
const backendOf = (id) => data.backends.find((b) => b.id === id);
// Numbered evidence is on unless the settings say false. A server that does not echo the key leaves
// what this window last saved.
let citeKept = null;
const savedCite = () => (typeof data.settings.cite === "boolean" ? data.settings.cite : citeKept ?? true);
const savedFollowups = () => data.settings.followups !== false;
const MODES = [["auto", "자동"], ["light", "가벼운"], ["normal", "보통"], ["deep", "깊은"]];
// 설정 › 답변 › 시간 제한 (settings.time_limits, seconds; null: 제한 없음): one row per wait (waits.ITEMS).
const UNITS = [["s", "초", 1], ["m", "분", 60], ["h", "시간", 3600]];
const limitItems = () => data?.time_limit_items?.items || [];
const limitFixed = () => data?.time_limit_items?.fixed || [];
// Rows whose numbers are the sub-workers' own settings (waits.LINKED; 설정 › 에이전트 shows the same): typed here,
// saved by the row's own 저장 through PUT /api/subwork/settings (not with the bar of unsaved changes).
const limitLinked = () => data?.time_limit_items?.linked || [];
const linkedTyped = {};  // field key -> what was typed and is not saved yet
const linkedText = (field) => (field.key in linkedTyped ? linkedTyped[field.key] : String(field.value));
const linkedProblem = (field) => {
  const typed = linkedText(field).trim();
  if (field.choices) return field.choices.some(([id]) => id === typed) ? "" : `${field.label}: 고를 수 없는 값입니다.`;
  if (!/^\d+$/.test(typed) || Number(typed) < field.least || Number(typed) > field.most) {
    return `${field.label}: ${num(field.least)}부터 ${num(field.most)}까지의 정수입니다.`;
  }
  return "";
};
const linkedChanges = (row) => Object.fromEntries(row.fields.filter((f) => f.key in linkedTyped && linkedText(f).trim() !== String(f.value))
  .map((f) => [f.key, f.choices ? linkedText(f).trim() : Number(linkedText(f).trim())]));
const limitForm = (seconds, count = false) => {
  if (count) return seconds === null || seconds === undefined ? { none: true, amount: "", unit: "n" } : { none: false, amount: String(seconds), unit: "n" };
  if (seconds === null || seconds === undefined) return { none: true, amount: "", unit: "m" };
  const [id, , size] = [...UNITS].reverse().find(([, , n]) => seconds % n === 0) || UNITS[0];
  return { none: false, amount: String(seconds / size), unit: id };
};
const isCount = (item) => item.unit === "count";
const savedLimits = () => Object.fromEntries(limitItems().map((item) => [item.id, limitForm(data.settings.time_limits?.[item.id] ?? null, isCount(item))]));
const limitSeconds = (form) => {
  if (form.none) return null;
  const typed = String(form.amount).trim();
  if (!/^\d+$/.test(typed)) return NaN;
  return Number(typed) * (form.unit === "n" ? 1 : UNITS.find(([id]) => id === form.unit)?.[2] || 1);
};
const limitsBody = (forms) => Object.fromEntries(limitItems().map((item) => [item.id, limitSeconds(forms[item.id] || { none: true })]));
const limitsDirty = () => !!draft?.time_limits && JSON.stringify(limitsBody(draft.time_limits)) !== JSON.stringify(limitsBody(savedLimits()));
const plainSeconds = (n) => (n % 86400 === 0 ? `${n / 86400}일` : n % 3600 === 0 ? `${n / 3600}시간` : n % 60 === 0 ? `${n / 60}분` : `${n}초`);
const limitProblem = (item, form) => {
  const n = limitSeconds(form);
  if (n === null) return "";
  if (!Number.isSafeInteger(n)) return `${item.label}: 숫자(정수)로 적거나 '제한 없음'을 고르세요.`;
  const said = (x) => (isCount(item) ? `${num(x)}회` : plainSeconds(x));
  if (n < item.least || n > item.most) return `${item.label}: ${said(item.least)}부터 ${said(item.most)}까지입니다.`;
  return "";
};
const limitsProblem = () => (draft?.time_limits ? limitItems().map((item) => limitProblem(item, draft.time_limits[item.id] || { none: true })).find(Boolean) || "" : "");
const savedMode = () => (MODES.some(([id]) => id === data.settings.answer_mode) ? data.settings.answer_mode : "auto");
const savedCache = () => data.settings.answer_cache === true;
// 설정 › 답변 › 자동 재시도 횟수 (settings.answer_retries, 0 to 50, 0 = off): typed as text, compared as a number.
const savedRetries = () => String(Number.isInteger(data.settings.answer_retries) ? data.settings.answer_retries : 20);
const retriesProblem = () => (draft && /^\d{1,2}$/.test(String(draft.answer_retries).trim()) && Number(draft.answer_retries) <= 50 ? ""
  : "자동 재시도 횟수는 0부터 50까지의 정수여야 합니다 (0은 재시도 안 함).");
const answerKeys = () => ({ answer_mode: draft.answer_mode, answer_cache: draft.answer_cache,
  ...(retriesProblem() ? {} : { answer_retries: Number(draft.answer_retries) }),
  ...(limitItems().length ? { time_limits: limitsBody(draft.time_limits) } : {}) });
// 설정 › 대화 › 길이 제한 (settings.length): 0 is 제한 없음. Typed as text, compared as numbers.
const LENGTH_MAX = { answer_chars: 50_000_000, history_turns: 100_000 };
const savedLength = () => {
  const l = data.settings.length || {};
  return { mode: l.mode === "custom" ? "custom" : "none", answer_chars: String(l.answer_chars || 0),
    history_turns: String(l.history_turns || 0) };
};
const lengthNumber = (value) => (/^\d+$/.test(String(value).trim()) ? Number(String(value).trim()) : NaN);
const lengthBody = (l) => ({ mode: l.mode, answer_chars: lengthNumber(l.answer_chars), history_turns: lengthNumber(l.history_turns) });
const lengthDirty = () => !!draft.length && JSON.stringify(lengthBody(draft.length)) !== JSON.stringify(lengthBody(savedLength()));
const LENGTH_NAMES = { answer_chars: "답 글자 수", history_turns: "이전 대화 수" };
// 모델 한도 직접 입력 (settings.context_windows, "<backend>|<model>" -> tokens; 0 deletes one): only the changed ones are sent.
const WINDOW_MOST = 100_000_000;
const savedWindow = (key) => String(data.settings.context_windows?.[key] || "");
const windowValue = (typed) => (String(typed).trim() === "" ? 0 : lengthNumber(typed));
const windowsBody = () => Object.fromEntries(Object.entries(draft.windows || {})
  .filter(([key, typed]) => windowValue(typed) !== windowValue(savedWindow(key))).map(([key, typed]) => [key, windowValue(typed)]));
const windowsDirty = () => Object.keys(windowsBody()).length > 0;
const windowProblem = () => (draft && Object.values(windowsBody()).some((n) => !Number.isSafeInteger(n) || n < 0 || n > WINDOW_MOST)
  ? `모델 한도는 0부터 ${num(WINDOW_MOST)}까지의 정수로 적습니다. 0이나 빈칸은 직접 입력한 값을 지웁니다.` : "");
// What both ways of saving send besides the connection.
const savedBody = () => {
  const windows = windowsBody();
  return { cite: draft.cite, followups: draft.followups, chat_mode: draft.chat_mode, visuals: draft.visuals,
    visual_types: draft.visual_types, visual_max: draft.visual_max, ...answerKeys(), length: lengthBody(draft.length),
    ...(Object.keys(windows).length ? { context_windows: windows } : {}) };
};
const lengthProblem = () => {
  if (!draft?.length) return "";
  const body = lengthBody(draft.length);
  for (const [name, most] of Object.entries(LENGTH_MAX)) {
    const n = body[name];
    if (!Number.isSafeInteger(n) || n < 0 || n > most) return `${LENGTH_NAMES[name]}는 0부터 ${num(most)}까지의 정수로 적습니다.`;
  }
  return "";
};
const savedVisuals = () => levelOr(data.settings.visuals);
const savedTypes = () => typesOr(data.settings.visual_types);
const savedMax = () => maxOr(data.settings.visual_max);
// 대화 › 기본 모드: how a new conversation starts (자료 질문 unless the settings say 일반 대화).
const savedChatMode = () => (data.settings.chat_mode === "plain" ? "plain" : "data");

function ensureDraft() {
  if (draft || !data) return;
  draft = { backend: savedBackend(), models: {}, custom: {}, efforts: {}, agreed: {}, cite: savedCite(), followups: savedFollowups(),
    answer_mode: savedMode(), answer_cache: savedCache(), answer_retries: savedRetries(), time_limits: savedLimits(),
    length: savedLength(), windows: {},
    visuals: savedVisuals(), visual_types: savedTypes(), visual_max: savedMax(), chat_mode: savedChatMode() };
  for (const backend of data.backends) {
    draft.models[backend.id] = savedModel(backend.id);
    draft.custom[backend.id] = false;
    draft.efforts[backend.id] = savedEffort(backend.id);
    draft.agreed[backend.id] = {};
  }
  draft.direct = directDraft();
}

// --- the direct connection's own fields: what is saved, what is typed ---------------------------

const directBackend = () => data.backends.find((b) => b.id === "direct");
const savedDirect = () => directBackend()?.direct || {};
const directDraft = () => {
  const d = savedDirect();
  return { base_url: d.base_url || "", models: (d.models || []).join("\n"), model: d.model || "", ca_file: d.ca_file || "",
    header: d.header || "", allow_http: !!d.allow_http, effort: !!d.effort, secret: "", replacing: false };
};
const modelLines = (text) => text.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
// The part of the fields that is saved by PUT /api/settings/direct.
const directBody = (d) => ({ base_url: d.base_url.trim(), models: modelLines(d.models), model: d.model || null,
  ca_file: d.ca_file.trim() || null, header: d.header.trim() || null, allow_http: d.allow_http, effort: d.effort });
const directFieldsDirty = () => !!draft.direct && JSON.stringify(directBody(draft.direct)) !== JSON.stringify(directBody(directDraft()));
// Only while direct is the chosen connection: what was typed for it before switching away is not saved.
const directDirty = () => draft.backend === "direct" && !!draft.direct && (directFieldsDirty() || !!draft.direct.secret);
const directConsented = (d = savedDirect()) => !!d.host && d.consent?.host === d.host;
const directProblem = () => {
  const ids = modelLines(draft.direct.models);
  const bad = ids.find((id) => !MODEL_ID.test(id));
  if (bad) return `모델 ID는 영문·숫자와 . _ : / @ - 로 200자까지입니다: ${bad.slice(0, 40)}`;
  if (new Set(ids).size !== ids.length) return "같은 모델 ID가 두 번 들어 있습니다.";
  if (ids.length > MAX_DIRECT_MODELS) return `모델 ID는 ${MAX_DIRECT_MODELS}개까지입니다.`;
  return "";
};

// The connection (backend and model) is what a connection test proves; the evidence choice is not.
const connectionDirty = () => draft.backend !== savedBackend() || draft.models[draft.backend].trim() !== savedModel(draft.backend)
  || directDirty() || (draft.efforts[draft.backend] || "") !== savedEffort(draft.backend);
const dirty = () => connectionDirty() || draft.cite !== savedCite() || draft.followups !== savedFollowups()
  || draft.answer_mode !== savedMode() || draft.answer_cache !== savedCache() || String(draft.answer_retries).trim() !== savedRetries() || limitsDirty()
  || lengthDirty() || windowsDirty()
  || draft.visuals !== savedVisuals() || JSON.stringify(draft.visual_types) !== JSON.stringify(savedTypes()) || draft.visual_max !== savedMax()
  || draft.chat_mode !== savedChatMode();
const modelError = () => {
  if (draft.backend === "direct") return draft.direct ? directProblem() : "";
  const model = draft.models[draft.backend].trim();
  const strict = backendOf(draft.backend)?.model_pattern;  // Claude Code: lower-case, 2 to 80 characters
  if (strict) return model && !new RegExp(`^(?:${strict})$`).test(model) ? backendOf(draft.backend).model_format : "";
  return model && !MODEL_ID.test(model) ? "모델 ID는 영문·숫자와 . _ : / @ - 로 200자까지입니다." : "";
};

function chipFor(backend) {
  const chip = (tone, word) => h("span", { class: `chip ${tone}`.trim() },
    tone === "good" && icon("tick"), tone === "crit" && icon("warn"), word);
  if (backend.id === "claude_api") return backend.found ? chip("good", "사용 가능") : chip("", "인증 없음");
  if (backend.id === "direct") return directChip(backend, chip);
  if (backend.app) return appChip(backend, chip);
  if (!backend.found) return chip("", "설치 안 됨");
  if (!backend.supported) return chip("crit", backend.version ? `지원 안 함 (${backend.version.split(".")[0]}.x)` : "버전 확인 실패");
  const proof = proofOf(backend);
  if (proof?.ok) return chip("good", `사용 가능 · ${backend.version}`);
  if (proof) return chip("crit", proof.failed.includes("P4") ? "제한 확인 실패" : "연결 테스트 실패");
  if (backend.checking) return chip("", "연결 확인 중…");
  return chip("", "확인 전 · 바로 사용 가능");
}

function appChip(backend, chip) {
  if (!backend.found) return chip("", backend.reason && !backend.version ? "사용할 수 없음" : "설치 안 됨");
  if (!backend.supported) return chip("crit", "지원 안 함");
  if (backend.login === "none") return chip("warn", "로그인 필요");
  if (!backend.login || backend.login === "cloud") return chip("crit", "사용할 수 없음");
  if (!backend.consented) return chip("warn", "전송 동의 필요");
  const proof = proofOf(backend);
  if (proof?.ok) return chip("good", `사용 가능 · ${backend.version}`);
  if (proof) return chip("crit", proof.failed.includes("P4") ? "제한 확인 실패" : "연결 테스트 실패");
  if (backend.checking) return chip("", "연결 확인 중…");
  return chip("", "확인 전 · 바로 사용 가능");
}

function directChip(backend, chip) {
  const d = backend.direct || {};
  if (!backend.found) return chip("", "OpenCode 필요");
  if (!backend.supported) return chip("crit", backend.version ? `지원 안 함 (${backend.version.split(".")[0]}.x)` : "버전 확인 실패");
  if (!d.base_url || !(d.models || []).length) return chip("", "주소·모델 필요");
  if (d.secret?.stale) return chip("warn", "API 키 다시 입력");
  if (!directConsented(d)) return chip("warn", "전송 동의 필요");
  const proof = proofOf(backend);
  if (proof?.ok) return chip("good", `사용 가능 · ${d.host}`);
  if (proof) return chip("crit", "연결 테스트 실패");
  if (backend.checking) return chip("", "연결 확인 중…");
  return chip("", "확인 전 · 바로 사용 가능");
}

// A test result holds for the model it ran with, so an unsaved model has none.
const proofOf = (backend) => (draft.models[backend.id].trim() === savedModel(backend.id)
  && !(backend.id === "direct" && directDirty()) ? backend.proof : null);

// --- AI connection ------------------------------------------------------------------------------

let slots = null;

function paintAi() {
  if (!data) {
    slots = null;
    fill(ai, loadError
      ? [errorCallout(loadError, "설정을 불러오지 못했습니다."), h("div", { class: "row" }, btn("다시 시도", enter))]
      : [h("p", { class: "help" }, "이 컴퓨터에서 쓸 수 있는 연결을 찾는 중입니다."), skeleton()]);
    fill(answers, skeleton());
    fill(secs.conversation.card, skeleton());
    fill(talk, skeleton());
    paintBar();
    return;
  }
  ensureDraft();
  if (!slots) {
    slots = { error: h("div"), choices: h("fieldset", { class: "options-list" }), detail: h("div", { class: "stack" }),
      test: h("div"), footer: h("div", { class: "block" }) };
    slots.more = h("details", { class: "ai-more", "data-key": "ai-more" }, summary("연결 주소·키·로그인 설정"),
      h("p", { class: "help" }, "고른 연결을 여기서 바꿔 저장하면 그 연결이 기본 연결로 저장됩니다."), slots.choices, slots.detail, slots.test);
    fill(ai, slots.error, cardsBox, slots.more, slots.footer);
  }
  fill(slots.error, data.file_error && callout("warn", h("p", null, data.file_error)));
  paintChoices();
  // Not while someone is typing a model ID here.
  if (!(slots.detail.contains(document.activeElement) && document.activeElement.matches("input[type=text], input[type=password], input[type=number], textarea"))) paintDetail();
  paintTest();
  paintAnswers();
  paintConversation();
  paintTalk();
  paintFooter();
}

// A card's 자세히: the panel of that connection (address, key, login, consent) below the cards.
function showDetail(id) {
  if (!data || !slots) return;
  ensureDraft();
  draft.backend = id;
  slots.more.open = true;
  paintAi();
  slots.more.scrollIntoView({ block: "nearest" });
}

function paintChoices() {
  fill(slots.choices, h("legend", { class: "sr" }, "연결 방식"), data.backends.filter((b) => b.id === "opencode" || b.id === "direct" || b.app || b.id === savedBackend()).map((backend) =>
    h("label", { class: "option" },
      h("input", { type: "radio", name: "backend", value: backend.id, checked: backend.id === draft.backend,
        "data-key": `backend-${backend.id}`, onchange: () => { draft.backend = backend.id; saveError = null; paintAi(); } }),
      h("span", { class: "text" }, h("b", null, backend.label), h("span", { class: "line" }, backend.app ? appCard(backend) : CARDS[backend.id])),
      h("span", { class: "tags" },
        h("span", { class: backend.external ? "chip warn" : "chip" }, backend.external ? "외부 전송" : "OpenCode 설정에 따름"),
        chipFor(backend)))));
}

function executableRow(backend) {
  if (backend.found && backend.supported) {
    return h("div", { class: "found" }, h("p", { class: "found-line" }, icon("tick"), `찾았습니다 · 버전 ${backend.version}`),
      backend.path && h("p", { class: "mono small", lang: "en", translate: "no" }, backend.path),
      h("details", null, summary("자세히"),
        h("p", { class: "small muted" }, backend.source === "env" ? "ASKDB_OPENCODE_BIN 으로 지정한 파일" : "PATH 에서 찾은 파일")));
  }
  return callout("warn", [
    h("p", null, backend.reason),
    !backend.found && h("p", { class: "small" }, "이 컴퓨터에 OpenCode가 설치되어 있어야 합니다."),
    !backend.found && h("details", null, summary("다른 위치에 설치했다면"),
      h("p", { class: "small" }, "터미널에서 ASKDB_OPENCODE_BIN 을 지정한 뒤 askdb web 을 다시 시작하세요.")),
    backend.path && h("p", { class: "mono", lang: "en", translate: "no" }, backend.path),
  ]);
}

function modelField(backend) {
  const id = backend.id;
  const problem = h("p", { class: "error", id: "model-error" }, modelError());
  problem.hidden = !modelError();
  const typed = (e) => {
    draft.models[id] = e.target.value;
    problem.textContent = modelError();
    problem.hidden = !modelError();
    e.target.setAttribute("aria-invalid", String(!!modelError()));
    paintChoices();
    paintTest();
    paintFooter();
  };
  const input = (extra) => h("input", { type: "text", id: "model-id", value: draft.models[id], maxlength: "200", autocomplete: "off",
    spellcheck: "false", "aria-describedby": "model-error", "data-key": "model-id", oninput: typed, ...extra });
  if (id === "claude_api") {
    return h("div", { class: "field" }, h("label", { for: "model-id" }, "모델"), input({ placeholder: "claude-opus-5-5" }),
      h("p", { class: "help" }, "비워 두면 기본 모델을 씁니다."), problem);
  }
  const listed = backend.models;
  const saved = savedModel(id);
  const options = saved && !listed.includes(saved) ? [saved, ...listed] : listed;
  const custom = draft.custom[id] || (draft.models[id] && !options.includes(draft.models[id]));
  const select = h("select", { id: "model", "data-key": "model", onchange: (e) => {
    draft.custom[id] = e.target.value === CUSTOM;
    draft.models[id] = draft.custom[id] ? "" : e.target.value;
    paintAi();
    if (draft.custom[id]) document.getElementById("model-id")?.focus();
  } },
  h("option", { value: "" }, "기본 모델 (OpenCode 설정)"),
  options.map((m) => h("option", { value: m }, m)),
  h("option", { value: CUSTOM }, "직접 입력…"));
  select.value = custom ? CUSTOM : draft.models[id];
  return [
    h("div", { class: "field" }, h("label", { for: "model" }, "모델"), select,
      listed.length > 0 && h("p", { class: "help" }, "목록은 OpenCode가 알려 준 그대로입니다.")),
    custom && h("div", { class: "field" }, h("label", { for: "model-id" }, "모델 ID"), input({ placeholder: "provider/model" }), problem),
    backend.supported && !listed.length && callout("info", h("p", null, "모델 목록을 가져오지 못했습니다. 기본 모델을 쓰거나 모델 ID를 직접 입력하세요.")),
  ];
}

function paintDetail() {
  const backend = data.backends.find((b) => b.id === draft.backend);
  const again = btn("다시 확인", (e) => busy(e.currentTarget, async () => {
    try {
      data = await app.api("/api/settings?refresh=1");
      await app.loadStatus();
      models.stale();
      app.paintShell();
    } catch (error) {
      saveError = error;
    }
  }).then(paintAi), { kind: "small", glyph: "sync", attrs: { "data-key": "refresh" } });
  fill(slots.detail,
    backend.id === "opencode" ? [executableRow(backend), modelField(backend)]
      : backend.id === "direct" ? [executableRow(backend), directForm()] : backend.app ? appDetail(backend) : [
        !backend.found && callout("warn", h("p", null, backend.reason)), modelField(backend)],
    windowsBox(backend),
    h("div", { class: "notes" },
      h("p", { class: "help" }, backend.destination),
      h("details", null, summary("전송되는 내용"),
        h("p", { class: "help" }, "자료 원본 파일은 보내지 않습니다. 질문, askdb가 실행한 조회의 결과, 문서에서 찾은 구절이 전송됩니다."))),
    h("div", { class: "row" }, again, diagnosisButton()), diagnosisBlock());
}

// 모델 한도: each listed model's context window, where the number came from, and a number of the person's own.
let windowsOpen = false;
function windowsBox(backend) {
  const windows = Object.entries(backend.windows || {});
  if (!windows.length) return null;
  const problem = h("p", { class: "error", id: "windows-error", role: "alert" }, windowProblem());
  problem.hidden = !problem.textContent;
  const rows = windows.map(([model, w], i) => {
    const key = `${backend.id}|${model}`;
    if (!(key in draft.windows)) draft.windows[key] = savedWindow(key);
    const id = `win-${i}`;
    const said = w?.tokens > 0 ? [windowSource(w), w.note].filter(Boolean).join(" · ") : (w?.note || UNKNOWN_WINDOW);
    return h("li", { class: "win-row" },
      h("div", { class: "win-head" }, h("span", { class: "mono win-model", lang: "en", translate: "no" }, model),
        windowChip(w) || h("span", { class: "chip" }, "알 수 없음")),
      h("p", { class: "help win-said", id: `${id}-help` }, said),
      h("div", { class: "field win-field" },
        h("label", { for: id }, "모델 한도 직접 입력 (토큰, 0은 지우기)"),
        h("input", { type: "number", class: "input", id, min: "0", max: String(WINDOW_MOST), step: "1", inputmode: "numeric",
          value: draft.windows[key], placeholder: "직접 입력", "data-key": `window-${backend.id}-${model}`,
          "aria-describedby": `${id}-help windows-error`,
          oninput: (e) => {
            draft.windows[key] = e.target.value;
            problem.textContent = windowProblem();
            problem.hidden = !problem.textContent;
            saveError = null;
            paintFooter();
          } })));
  });
  return h("details", { class: "set-windows", "data-key": "windows", open: windowsOpen,
    ontoggle: (e) => { windowsOpen = e.currentTarget.open; } },
  summary("모델 한도 (한 번에 읽을 수 있는 양)", { "data-key": "windows-toggle" }),
  h("p", { class: "help" }, "직접 입력한 값이 있으면 그 값을 먼저 씁니다. 모델이 실제로 읽을 수 있는 양보다 크게 적으면 한도 오류가 날 수 있습니다."),
  h("ul", { class: "win-list" }, rows), problem);
}

// --- an app connection: the vendor's own program, signed in by the person on this PC ------------

function appDetail(backend) {
  const id = backend.id;
  const installed = backend.found && backend.supported;
  const effort = h("select", { id: "app-effort", "data-key": "app-effort",
    onchange: (e) => { draft.efforts[id] = e.target.value; paintFooter(); } },
  h("option", { value: "" }, "기본값"), backend.efforts.map((level) => h("option", { value: level }, `${models.effortLabel(level)} (${level})`)));
  effort.value = draft.efforts[id];
  const consentShown = installed && backend.login_label && !backend.consented && backend.consent_text;
  return [
    installed && h("div", { class: "found" },
      h("p", { class: "found-line" }, icon("tick"),
        `찾았습니다 · 버전 ${backend.version}${backend.login_label ? ` · ${backend.login_label}` : ""}`),
      backend.path && h("p", { class: "mono small", lang: "en", translate: "no" }, backend.path),
      whereLines(backend)),
    !installed && backend.path && h("div", { class: "found" },
      h("p", { class: "small" }, backend.located ? "찾은 파일 (아직 실행하지 않았습니다)" : "찾은 파일"),
      h("p", { class: "mono small", lang: "en", translate: "no" }, backend.path), whereLines(backend)),
    !installed && !backend.path && whereLines(backend),
    envBox(backend),
    backend.reason && !consentShown && !(backend.env && !backend.env.consented && !backend.env.gone)
      && callout("warn", h("p", { "data-key": "app-reason" }, backend.reason)),
    foundByLine(backend),
    discoveryLines(backend),
    (backend.managed || []).length > 0 && h("details", null, summary("관리자 설정"),
      h("p", { class: "small" }, "이 PC에는 관리자가 넣어 둔 이 앱의 관리 설정이 있습니다. API 키나 다른 연결 경로를 지정하지 않는 경우에만 사용할 수 있습니다."),
      backend.managed.map((path) => h("p", { class: "mono small", lang: "en", translate: "no" }, path))),
    binField(backend),
    !backend.found && h("details", null, summary(`${backend.label} 설치 방법`),
      h("p", { class: "small" }, "askdb는 아무것도 설치하지 않습니다. 터미널에서 직접 설치하고 로그인한 뒤 ‘다시 확인’을 누르세요."),
      codeBlock(backend.install, { key: `install-${id}` })),
    appModelField(backend),
    h("div", { class: "field" }, h("label", { for: "app-effort" }, "추론 강도"), effort),
    consentBox(backend),
    widerBox(backend),
    h("p", { class: "help" }, APP_FINE_PRINT),
  ];
}

// The company environment: variable names (never values) and where they send; used only after the person agrees.
function envBox(backend) {
  const env = backend.env;
  if (!env) return null;
  const id = backend.id;
  const mono = (text) => h("span", { class: "mono", lang: "en", translate: "no" }, text);
  if (env.gone) {
    return h("div", { class: "stack consent", "data-key": "app-env" },
      h("p", { class: "small" }, "이전에 동의한 이 PC의 환경 변수가 지금은 없습니다. 본인 로그인으로 씁니다."),
      h("div", { class: "row" }, btn("동의 기록 지우기", (e) => busy(e.currentTarget, () => sendEnv(id, { revoke: true })),
        { kind: "quiet small", attrs: { "data-key": "app-env-revoke" } })));
  }
  const lines = [
    h("p", { class: "small" }, h("b", null, "설정된 변수: "), env.names.map((name, i) => [i ? ", " : "", mono(name)])),
    h("p", { class: "small" }, h("b", null, "전송 주소: "), env.origins.map((origin, i) => [i ? ", " : "", mono(origin)])),
    h("p", { class: "small" }, env.text),
    env.warnings.map((line) => h("p", { class: "small warn-text" }, icon("warn"), h("span", null, line))),
  ];
  if (env.consented) {
    return h("div", { class: "stack consent", "data-key": "app-env" },
      h("p", { class: "found-line" }, icon("tick"), "이 PC의 환경 그대로 사용합니다."), ...lines,
      h("div", { class: "row" }, btn("동의 철회", (e) => busy(e.currentTarget, () => sendEnv(id, { revoke: true })),
        { kind: "quiet small", attrs: { "data-key": "app-env-revoke" } })));
  }
  return h("div", { class: "stack consent", role: "group", "aria-label": "이 PC의 환경 변수", "data-key": "app-env" },
    h("h3", null, "이 PC의 환경 변수가 설정되어 있습니다"),
    env.problem && callout("warn", h("p", null, env.problem)), ...lines,
    h("div", { class: "row" }, btn("이 환경 그대로 사용", (e) => busy(e.currentTarget,
      () => sendEnv(id, { names: env.names, origins: env.origins })), { kind: "small", attrs: { "data-key": "app-env-consent" } })));
}

async function sendEnv(id, body) {
  try {
    data = await app.api("/api/settings/app/env", "POST", { backend: id, ...body });
    saveError = null;
    await app.loadStatus();
    models.stale();
  } catch (error) {
    saveError = error;
  }
  paintAi();
}

// The executable askdb found by asking the person's shells, and saved: the method and the exact path.
function foundByLine(backend) {
  const by = backend.found_by;
  if (!by) return null;
  return h("div", { class: "stack", "data-key": "app-found-by" },
    h("p", { class: "small" }, icon("tick"), ` ${by.label} · 자동으로 저장했습니다`),
    h("p", { class: "mono small", lang: "en", translate: "no" }, by.path),
    by.replaced && h("p", { class: "small warn-text" }, icon("warn"),
      h("span", null, "전에 저장한 경로를 더 이상 쓸 수 없어 다시 찾았습니다: ", h("span", { class: "mono" }, by.replaced))));
}

// The last resort: what askdb asked cmd/PowerShell/the login shell, each command and its answer.
let discoveryTimer = null;
function discoveryLines(backend) {
  const found = backend.discovery;
  if (!found) return null;
  if (found.running && !discoveryTimer) {
    discoveryTimer = setTimeout(async () => {
      discoveryTimer = null;
      try { data = await app.api("/api/settings"); } catch (error) { saveError = error; }
      paintAi();
    }, 2000);
  }
  return h("div", { class: "stack", "data-key": "app-discovery" },
    found.running ? h("p", { class: "small muted" }, "터미널(cmd/PowerShell/셸)에 claude 위치를 물어보는 중…")
      : found.summary && h("p", { class: "small" }, found.summary),
    (found.methods || []).length > 0 && h("details", { open: !found.found && !found.running }, summary("물어본 방법과 결과"),
      found.methods.map((method) => h("div", { class: "stack" },
        h("p", { class: "small" }, h("b", null, method.label), " — ", method.result),
        h("p", { class: "mono small", lang: "en", translate: "no" }, method.command),
        (method.candidates || []).map((item) => h("p", { class: "small" }, item.ok ? "통과: " : "거절: ",
          h("span", { class: "mono", lang: "en", translate: "no" }, item.path), item.why ? ` — ${item.why}` : ""))))));
}

// How the program was found on Windows: the place, what is started instead of a .cmd, and what was passed over.
function whereLines(backend) {
  const where = backend.where;
  if (!where) return null;
  return h("div", { class: "stack" },
    where.origin && h("p", { class: "small muted" }, where.origin),
    where.shim && h("p", { class: "small" }, "npm 실행 파일(.cmd)을 cmd.exe 없이 직접 실행합니다: ",
      h("span", { class: "mono", lang: "en", translate: "no" }, where.shim)),
    where.launch && h("p", { class: "mono small", lang: "en", translate: "no" }, where.launch.join("  ")),
    where.skipped.length > 0 && h("details", null, summary(`건너뛴 위치 ${where.skipped.length}곳`),
      where.skipped.map((item) => h("div", { class: "stack" },
        h("p", { class: "mono small", lang: "en", translate: "no" }, item.path), h("p", { class: "small" }, item.why)))),
    (where.desktop || []).length > 0 && h("details", null, summary("Claude 데스크톱 앱 (실행하지 않음)"),
      where.desktop.map((path) => h("p", { class: "mono small", lang: "en", translate: "no" }, path))),
    (where.searched || []).length > 0 && h("details", { "data-key": "app-searched" }, summary(`찾아본 위치 ${where.searched.length}곳`),
      where.searched.map((path) => h("p", { class: "mono small", lang: "en", translate: "no" }, path))));
}

// The executable named by hand: checked by its --version (never through a shell) before it is saved.
function binField(backend) {
  const id = backend.id;
  const input = h("input", { type: "text", id: "app-bin", value: backend.bin || "", maxlength: "1000", autocomplete: "off",
    spellcheck: "false", placeholder: "C:\\Users\\…\\.local\\bin\\claude.exe", "aria-describedby": "app-bin-help", "data-key": "app-bin" });
  const set = (path) => { input.value = path; };
  const filters = osInfo().kind === "windows" ? [{ name: "실행 파일", patterns: ["*.exe", "*.cmd"] }] : null;
  return h("div", { class: "field" }, h("label", { for: "app-bin" }, "실행 파일 경로"),
    h("div", { class: "dl-inline" }, input,
      pickButtons({ kind: "file", key: "app-bin", title: "실행 파일 선택", filters, initial: () => input.value.trim(), onPick: set })),
    h("p", { class: "help", id: "app-bin-help" }, `비워 두면 자동으로 찾습니다. 터미널에서 \`where.exe ${backend.command}\` 로 나온 .exe 경로를 넣으면 버전을 확인한 뒤 저장합니다. (${backend.variable} 환경 변수가 있으면 그것이 먼저입니다.)`),
    h("div", { class: "row" },
      btn("확인하고 저장", (e) => busy(e.currentTarget, () => sendBin(id, input.value.trim())), { kind: "small", attrs: { "data-key": "app-bin-save" } }),
      backend.bin && btn("지우기", (e) => busy(e.currentTarget, () => sendBin(id, null)), { kind: "quiet small", attrs: { "data-key": "app-bin-clear" } }),
      btn("다시 찾아보기", (e) => busy(e.currentTarget, async () => {
        try {
          data = await app.api("/api/settings?refresh=1");
          saveError = null;
        } catch (error) {
          saveError = error;
        }
        paintAi();
      }), { kind: "quiet small", glyph: "sync", attrs: { "data-key": "app-bin-search" } })));
}

async function sendBin(id, path) {
  try {
    data = await app.api("/api/settings/app/bin", "POST", { backend: id, path });
    saveError = null;
    await app.loadStatus();
    models.stale();
    app.paintShell();
  } catch (error) {
    saveError = error;
  }
  paintAi();
}

// The model: the account's default (no --model), the aliases the program names, or a full model ID typed in.
const testWord = (backend, model) => {
  const ok = (backend.model_proofs || {})[model];
  return ok === true ? " · 테스트 통과" : ok === false ? " · 테스트 실패" : "";
};

function appModelField(backend) {
  const id = backend.id;
  const listed = backend.models || [];
  const saved = savedModel(id);
  const options = saved && !listed.includes(saved) ? [saved, ...listed] : listed;
  const custom = draft.custom[id] || (draft.models[id] && !options.includes(draft.models[id]));
  const problem = h("p", { class: "error", id: "model-error" }, modelError());
  problem.hidden = !modelError();
  const select = h("select", { id: "model", "data-key": "model", "aria-describedby": "model-help", onchange: (e) => {
    draft.custom[id] = e.target.value === CUSTOM;
    draft.models[id] = draft.custom[id] ? "" : e.target.value;
    paintAi();
    if (draft.custom[id]) document.getElementById("model-id")?.focus();
  } },
  h("option", { value: "" }, `계정의 기본 모델 (모델을 지정하지 않음)${testWord(backend, "")}`),
  options.map((m) => h("option", { value: m }, `${m}${listed.includes(m) ? " (최신 모델 별칭)" : ""}${testWord(backend, m)}`)),
  h("option", { value: CUSTOM }, "모델 ID 직접 입력…"));
  select.value = custom ? CUSTOM : draft.models[id];
  const input = h("input", { type: "text", id: "model-id", value: draft.models[id], maxlength: "200", autocomplete: "off",
    spellcheck: "false", placeholder: "claude-…", "aria-describedby": "model-error", "data-key": "model-id", oninput: (e) => {
      draft.models[id] = e.target.value;
      problem.textContent = modelError();
      problem.hidden = !modelError();
      e.target.setAttribute("aria-invalid", String(!!modelError()));
      paintChoices();
      paintTest();
      paintFooter();
    } });
  return [
    h("div", { class: "field" }, h("label", { for: "model" }, "모델"), select,
      h("p", { class: "help", id: "model-help" }, "모델은 연결 테스트 전에도 고를 수 있습니다. 고른 모델은 --model 로 앱에 전달됩니다. 연결 테스트는 고른 모델로 실행되며, 해 보지 않았거나 모델을 바꾼 뒤에도 질문할 수 있습니다. 이 계정에서 쓸 수 없는 모델이면 질문할 때 알려 드립니다.")),
    custom && h("div", { class: "field" }, h("label", { for: "model-id" }, "모델 ID"), input, problem),
    !(backend.found && backend.supported) && h("p", { class: "small muted", "data-key": "model-note" },
      "앱을 아직 쓸 수 없어도 모델은 미리 고를 수 있습니다. 목록의 별칭은 앱을 찾으면 앱이 알려 주는 것으로 바뀝니다."),
  ];
}

// Wider use: each feature by its own switch and consent, with the caps and the usage counter.
function widerBox(backend) {
  const wider = backend.wider;
  if (!wider) return null;
  const id = backend.id;
  const usage = wider.usage || {};
  const why = !backend.consented ? "먼저 위의 데이터 전송에 동의해야 켤 수 있습니다." : "";
  const caps = wider.caps;
  const hour = h("input", { type: "number", min: "1", max: "1000", step: "1", value: String(caps.hour), id: "cap-hour", "data-key": "cap-hour", class: "input" });
  const day = h("input", { type: "number", min: "1", max: "1000", step: "1", value: String(caps.day), id: "cap-day", "data-key": "cap-day", class: "input" });
  const line = `최근 1시간 ${usage.hour || 0}회 · 24시간 ${usage.day || 0}회 · 자동 작업 ${usage.wider_hour || 0}/${caps.hour}회(시간) ${usage.wider_day || 0}/${caps.day}회(하루)`;
  return h("div", { class: "stack consent", role: "group", "aria-labelledby": "wider-title" },
    h("h3", { id: "wider-title" }, "더 넓게 쓰기"),
    h("p", { class: "small" }, wider.text),
    why && h("p", { class: "small muted", id: "wider-why" }, why),
    wider.features.map((feature) => featureRow(id, feature, wider.states[feature.id], why)),
    h("div", { class: "row" },
      h("label", { for: "cap-hour", class: "small" }, "시간당 최대"), hour,
      h("label", { for: "cap-day", class: "small" }, "하루 최대"), day,
      btn("한도 저장", (e) => busy(e.currentTarget, () => sendWider(id, { caps: { hour: Number(hour.value), day: Number(day.value) } })),
        { kind: "quiet small", attrs: { "data-key": "cap-save" } })),
    h("p", { class: "small", "data-key": "app-usage", "aria-live": "polite" }, line),
    usage.running && h("p", { class: "small" }, `지금 실행 중: ${usage.running}${usage.waiting ? ` · 대기 ${usage.waiting}건` : ""}`),
    !usage.running && usage.waiting > 0 && h("p", { class: "small" }, `대기 ${usage.waiting}건 (다른 askdb 창의 요청이 끝나기를 기다리는 중)`),
    usage.backoff && callout("warn", h("p", null, `${usage.backoff.why}: 자동 작업을 ${usage.backoff.until}까지 멈췄습니다. 다시 시도하지 않습니다.`)),
    !wider.limit_known && h("p", { class: "small muted" }, "이 앱은 사용 한도 알림을 askdb가 읽지 못합니다. 위 한도로만 멈춥니다."));
}

function featureRow(id, feature, state, why) {
  const on = !!state?.on;
  const box = h("input", { type: "checkbox", "data-key": `wider-agree-${feature.id}` });
  const switchOn = btn(on ? "끄기" : "동의하고 켜기", (e) => busy(e.currentTarget, () => sendWider(id,
    on ? { feature: feature.id, on: false } : { feature: feature.id, on: true, agreed: box.checked })),
  { kind: on ? "quiet small" : "small", attrs: { "data-key": `wider-${feature.id}`, disabled: !on,
    "aria-describedby": why ? "wider-why" : null } });
  box.addEventListener("change", () => { if (!on) switchOn.disabled = !!why || !box.checked; });
  return h("div", { class: "stack" },
    h("p", null, h("b", null, feature.label), " · ", on ? "켜짐" : "꺼짐"),
    h("p", { class: "small muted" }, feature.help),
    !on && h("label", { class: "check" }, box, h("span", null, "위 내용(본인 한도 차감, 서비스 약관 적용)을 확인했고 이 기능에 동의합니다.")),
    h("div", { class: "row" }, switchOn));
}

async function sendWider(id, body) {
  try {
    data = await app.api("/api/settings/app/wider", "POST", { backend: id, ...body });
    saveError = null;
  } catch (error) {
    saveError = error;
  }
  paintAi();
}

// The consent of design §12.3: the words come from the server, which keeps their version.
function consentBox(backend) {
  const text = backend.consent_text;
  if (!text) return null;
  const id = backend.id;
  const agreed = draft.agreed[id];
  const paragraphs = text.paragraphs.map(([title, body]) => h("p", { class: "small" }, h("b", null, title), ": ", body));
  if (backend.consented) {
    return h("div", { class: "stack consent" },
      h("p", { class: "found-line" }, icon("tick"), "데이터 전송에 동의했습니다."),
      h("details", null, summary("동의한 내용"), h("p", { class: "small" }, h("b", null, text.title)), paragraphs),
      h("div", { class: "row" }, btn("동의 철회", (e) => busy(e.currentTarget, () => sendConsent(id, { revoke: true })),
        { kind: "quiet small", attrs: { "data-key": "app-revoke" } })));
  }
  const give = btn("전송에 동의", (e) => busy(e.currentTarget, () => sendConsent(id, { login: backend.login, boxes: agreed })),
    { kind: "small", attrs: { "data-key": "app-consent" } });
  const sync = () => { give.disabled = !text.boxes.every(([box]) => agreed[box]); };
  sync();
  return h("div", { class: "stack consent", role: "group", "aria-label": text.title },
    h("h3", null, text.title), paragraphs,
    text.warning && h("p", { class: "small warn-text" }, icon("warn"), h("span", null, text.warning)),
    text.boxes.map(([box, words]) => h("label", { class: "check" },
      h("input", { type: "checkbox", checked: !!agreed[box], "data-key": `app-box-${box}`,
        onchange: (e) => { agreed[box] = e.target.checked; sync(); } }),
      h("span", null, words))),
    h("div", { class: "row" }, give));
}

async function sendConsent(id, body) {
  try {
    data = await app.api("/api/settings/app/consent", "POST", { backend: id, ...body });
    draft.agreed[id] = {};
    saveError = null;
    await app.loadStatus();
    models.stale();
    app.paintShell();
  } catch (error) {
    saveError = error;
    data = await app.api("/api/settings").catch(() => data);
  }
  paintAi();
}

// The citation switch is saved with the connection choice (one bar of unsaved changes for both).
function paintAnswers() {
  if (!data || !draft) return;
  const active = document.activeElement;
  // the switch repaints itself
  if (answers.contains(active) && ["cite", "followups", "answer-cache", "answer-mode", "chat-mode-data", "chat-mode-plain"].includes(active.getAttribute("data-key"))) return;
  if (answers.contains(active) && active.getAttribute("data-key")?.startsWith("limit-")) return;  // being typed or chosen
  const modeSelect = h("select", { id: "answer-mode", "data-key": "answer-mode", "aria-describedby": "answer-mode-help",
    onchange: (e) => { draft.answer_mode = e.target.value; saveError = null; paintFooter(); } },
  MODES.map(([id, label]) => h("option", { value: id }, label)));
  modeSelect.value = draft.answer_mode;
  const limits = limitsTable();
  fill(answers,
    switchControl({ label: "근거 번호 표시", checked: draft.cite, key: "cite", describedby: "cite-help",
      onchange: (next) => { draft.cite = next; saveError = null; paintFooter(); } }),
    h("p", { class: "help", id: "cite-help" }, "켜면 답의 문장 옆에 [1] 같은 근거 번호를 표시합니다."),
    h("details", null, summary("자세히"),
      h("p", { class: "help" }, "켜면 문서 조각에 번호를 붙여 보내고, 답의 문장 옆에 [1] 같은 근거 번호를 표시하도록 요청합니다. 끄면 질문에 붙는 문구가 0.7.0과 같아지며 근거 목록은 계속 보입니다.")),
    switchControl({ label: "후속 질문 제안", checked: draft.followups, key: "followups", describedby: "followups-help",
      onchange: (next) => { draft.followups = next; saveError = null; paintFooter(); } }),
    h("p", { class: "help", id: "followups-help" }, "마지막 답 아래에 이어서 물어볼 질문을 3개까지 보입니다. 누르면 바로 보냅니다."),
    h("div", { class: "field" }, h("label", { for: "answer-mode" }, "답 방식 기본값"), modeSelect,
      h("p", { class: "help", id: "answer-mode-help" }, "자동은 질문을 보고 방식을 고릅니다. 가벼운은 검사 일부를 건너뛰어 빨리 답하고, 깊은은 보조가 나눠 조사해 모델을 더 여러 번 부릅니다. 대화마다 따로 고를 수도 있습니다.")),
    switchControl({ label: "같은 질문 다시 보기", checked: draft.answer_cache, key: "answer-cache", describedby: "answer-cache-help",
      onchange: (next) => { draft.answer_cache = next; saveError = null; paintFooter(); } }),
    h("p", { class: "help", id: "answer-cache-help" }, "같은 프로젝트에서 10분 안에 똑같은 질문을 하고 자료가 그대로면 이전 답을 바로 보여 줍니다. 꺼 두면 늘 새로 답합니다."),
    limits,
    h("h3", { class: "set-group" }, "새 대화"),
    segment("chat-mode", "기본 모드", [["data", "자료 질문"], ["plain", "일반 대화"]], draft.chat_mode,
      (value) => { draft.chat_mode = value; saveError = null; paintFooter(); },
      "새 대화를 어떤 방식으로 시작할지 정합니다. 등록한 자료가 하나도 없으면 일반 대화로 시작합니다."));
}

// 설정 › 답변 › 시간 제한: a row per wait, each 제한 없음 or a number with its unit, and what happens when it is reached.
function limitsTable() {
  const problem = h("p", { class: "error", id: "limits-error", role: "alert" }, limitsProblem());
  problem.hidden = !problem.textContent;
  const changed = () => { saveError = null; problem.textContent = limitsProblem(); problem.hidden = !problem.textContent; paintFooter(); };
  const setAll = (forms) => { document.activeElement?.blur?.(); draft.time_limits = forms; paintAnswers(); paintFooter(); };
  const rows = limitItems().map((item) => {
    const form = draft.time_limits[item.id] || (draft.time_limits[item.id] = limitForm(item.default, isCount(item)));
    const id = `limit-${item.id}`;
    const none = h("input", { type: "checkbox", id: `${id}-none`, "data-key": `${id}-none`, checked: form.none,
      onchange: (e) => { form.none = e.target.checked; if (!form.none && !form.amount) { Object.assign(form, limitForm(item.default ?? (isCount(item) ? 50 : Math.max(item.least, 600)), isCount(item))); form.none = false; } paintAnswers(); changed(); } });
    const amount = h("input", { type: "text", inputmode: "numeric", id: `${id}-amount`, "data-key": `${id}-amount`, value: form.amount,
      disabled: form.none, "aria-label": `${item.label} 값`, size: 6,
      oninput: (e) => { form.amount = e.target.value; changed(); } });
    const unit = isCount(item) ? h("span", null, "회") : h("select", { id: `${id}-unit`, "data-key": `${id}-unit`, disabled: form.none, "aria-label": `${item.label} 단위`,
      onchange: (e) => { form.unit = e.target.value; changed(); } }, UNITS.map(([u, word]) => h("option", { value: u }, word)));
    if (!isCount(item)) unit.value = form.unit;
    return h("tr", null, h("th", { scope: "row" }, item.label),
      h("td", null, h("label", { class: "check" }, none, "제한 없음"), " ", amount, " ", unit),
      h("td", { class: "help" }, `닿으면: ${item.reached}`));
  });
  const linked = limitLinked().map((row) => linkedRow(row));
  const fixed = limitFixed().map((item) => h("tr", { class: "fixed" }, h("th", { scope: "row" }, item.label),
    h("td", null, `${item.value} · 변경 불가`), h("td", { class: "help" }, item.why)));
  const retryError = h("p", { class: "error", id: "retries-error", role: "alert" }, retriesProblem());
  retryError.hidden = !retryError.textContent;
  const retries = h("input", { type: "text", inputmode: "numeric", id: "answer-retries", "data-key": "answer-retries", size: 3,
    value: String(draft.answer_retries), "aria-describedby": "answer-retries-help",
    oninput: (e) => { draft.answer_retries = e.target.value; saveError = null; retryError.textContent = retriesProblem(); retryError.hidden = !retryError.textContent; paintFooter(); } });
  return h("div", { class: "field" },
    h("h3", { class: "set-group", id: "limits-title" }, "시간 제한과 한도"),
    h("div", { class: "field" }, h("label", { for: "answer-retries" }, "자동 재시도 횟수 "), retries, " 회",
      h("p", { class: "help", id: "answer-retries-help" }, "'Request timed out' 같은 일시적인 오류(시간 초과, 연결 끊김, 서버 5xx·과부하, 빈 응답)로 답변이 끝나면 2초에서 30초까지 늘려 가며 같은 질문을 다시 보냅니다. "
        + "로그인·한도(429)·사용 제한 위반·중지, 이미 외부 도구로 쓰기가 일어난 질문은 다시 보내지 않습니다. 0은 재시도 안 함(0~50). 재시도에 쓰는 시간은 아래 '전체 답변' 제한까지, 제한이 없으면 30분까지입니다."),
      retryError),
    h("p", { class: "help" }, "모델과 도구의 응답은 기본으로 끝까지 기다리고, 질문 하나의 모델 차례와 도구 호출 수도 기본으로 제한이 없습니다. "
      + "제한이 없으면 헷갈린 모델이 오래 돌며 비용이 늘 수 있으니, 상태 표시줄의 횟수를 보고 필요하면 중지를 누르세요. 같은 조회가 반복되면 알려 줍니다."),
    h("div", { class: "actions" },
      btn("모두 제한 없음", () => setAll(Object.fromEntries(limitItems().map((i) => [i.id, limitForm(null, isCount(i))])))),
      btn("기본값으로", () => setAll(Object.fromEntries(limitItems().map((i) => [i.id, limitForm(i.default, isCount(i))]))))),
    h("table", { class: "limits", "aria-labelledby": "limits-title" },
      h("thead", null, h("tr", null, h("th", { scope: "col" }, "항목"), h("th", { scope: "col" }, "제한"), h("th", { scope: "col" }, "닿으면"))),
      h("tbody", null, ...rows, ...linked, ...fixed)),
    problem);
}

// One row of limitLinked: its fields (a count or a choice) and a 저장 of its own.
function linkedRow(row) {
  const note = h("p", { class: "error", role: "alert", id: `limit-${row.id}-error` });
  let failed = "";  // what the last save said
  const save = btn("저장", async (event) => {
    const changes = linkedChanges(row);
    if (!Object.keys(changes).length) return;
    await busy(event.currentTarget, async () => {
      try {
        const saved = await app.api("/api/subwork/settings", "PUT", changes);
        for (const field of row.fields) field.value = saved[field.key];  // every row that shows these values
        for (const other of limitLinked()) for (const field of other.fields) if (field.key in saved) field.value = saved[field.key];
        for (const field of row.fields) delete linkedTyped[field.key];
        failed = "";
        toast("저장했습니다.");
      } catch (error) {
        failed = error.message;
      }
    });
    refresh();
  }, { kind: "small", attrs: { "data-key": `limit-${row.id}-save` } });
  const refresh = () => {
    const problem = row.fields.map(linkedProblem).find(Boolean) || "";
    save.disabled = !!problem || !Object.keys(linkedChanges(row)).length;
    note.textContent = problem || failed;
    note.hidden = !note.textContent;
  };
  const controls = row.fields.map((field) => {
    const id = `limit-${row.id}-${field.key}`;
    const control = field.choices
      ? h("select", { id, "data-key": id, "aria-label": `${row.label} ${field.label}`,
        onchange: (e) => { linkedTyped[field.key] = e.target.value; refresh(); } },
      field.choices.map(([value, word]) => h("option", { value, selected: linkedText(field) === value }, word)))
      : h("input", { type: "text", inputmode: "numeric", id, "data-key": id, size: 5, value: linkedText(field),
        "aria-label": `${row.label} ${field.label}`, oninput: (e) => { linkedTyped[field.key] = e.target.value; refresh(); } });
    return h("span", { class: "linked-field" }, h("label", { for: id }, `${field.label} `), control, field.unit ? ` ${field.unit}` : "");
  });
  refresh();
  return h("tr", { class: "linked" }, h("th", { scope: "row" }, row.label),
    h("td", null, ...controls.flatMap((control, i) => (i ? [" · ", control] : [control])), " ", save, note),
    h("td", { class: "help" }, `닿으면: ${row.reached}. 설정 › 에이전트와 같은 값입니다`));
}

// 설정 › 대화 › 길이 제한: saved with the connection choice, like the citation switch (one bar of unsaved changes).
function paintConversation() {
  if (!data || !draft) return;
  const card = secs.conversation.card;
  const active = document.activeElement;
  if (card.contains(active) && active.getAttribute("data-key")?.startsWith("length-")) return;  // being typed or chosen
  const l = draft.length;
  const problem = h("p", { class: "error", id: "length-error", role: "alert" }, lengthProblem());
  problem.hidden = !problem.textContent;
  const changed = () => {
    problem.textContent = lengthProblem();
    problem.hidden = !problem.textContent;
    saveError = null;
    paintFooter();
  };
  const number = (name, label, help) => h("div", { class: "field" },
    h("label", { for: `length-${name}` }, label),
    h("input", { type: "number", class: "input", id: `length-${name}`, min: "0", max: String(LENGTH_MAX[name]), step: "1",
      inputmode: "numeric", value: l[name], "data-key": `length-${name}`, "aria-describedby": `length-${name}-help length-error`,
      oninput: (e) => { l[name] = e.target.value; changed(); } }),
    h("p", { class: "help", id: `length-${name}-help` }, help));
  const custom = h("div", { class: "stack", id: "length-custom", hidden: l.mode !== "custom" },
    number("answer_chars", "답 글자 수 (0은 제한 없음)", "답이 이 글자 수를 넘으면 줄이고, 줄였다고 답 끝에 적습니다."),
    number("history_turns", "이전 대화 수 (0은 제한 없음)", "질문할 때 함께 보내는 앞의 질문과 답의 개수입니다."));
  const mode = (value, word) => h("label", { class: "option" },
    h("input", { type: "radio", name: "length-mode", value, checked: l.mode === value, "data-key": `length-mode-${value}`,
      onchange: () => { l.mode = value; custom.hidden = value !== "custom"; changed(); } }),
    h("span", null, word));
  fill(card,
    h("fieldset", { class: "options-list" }, h("legend", { class: "label" }, "길이 제한"),
      mode("none", "제한 없음"), mode("custom", "직접 입력")),
    custom,
    h("p", { class: "help" }, "제한 없음으로 두어도 모델이 한 번에 읽을 수 있는 양(모델 한도)은 정해져 있습니다. 대화가 그보다 길어지면 앞부분 대화를 자동으로 요약해 이어가고, 원래 대화는 그대로 남습니다. 모델마다의 한도는 AI 연결에서 보고 직접 입력할 수 있습니다."),
    problem);
}

// 시각화 기본 포함 (askdb/visuals.py): saved with the same bar. A conversation may choose its own in the question
// window (the 시각화 chip beside 범위).
function paintTalk() {
  if (!data || !draft) return;
  if (talk.contains(document.activeElement) && (document.activeElement.name === "visuals" || document.activeElement.closest(".vp-settings"))) return;  // they repaint themselves
  const rows = settingsRows(draft, () => { saveError = null; paintFooter(); });
  fill(talk,
    segment("visuals", "시각화 모드", [["auto", WORDS.auto], ["always", WORDS.always], ["less", WORDS.less], ["off", WORDS.off]], draft.visuals,
      (next) => { draft.visuals = next; saveError = null; paintTalkHelp(); paintFooter(); }, null),
    h("p", { class: "help", id: "visuals-help" }, LEVEL_HELP[draft.visuals]),
    rows,
    h("details", null, summary("자세히"),
      h("p", { class: "help" }, "자동: 답을 다 쓴 뒤 앱이 수치·절차·일정·메시지·상태를 읽어 알맞은 그림을 직접 그립니다. AI를 다시 부르지 않고, 값은 결과와 답에 있는 것만 씁니다. 많이: 기준을 낮춰 그림을 더 만듭니다. 적게: 가장 쓸모 있는 그림 하나만 만듭니다."),
      h("p", { class: "help" }, "끄기: 그림을 만들지 않습니다. 답 아래 '시각화 만들기'나 표의 '그래프로' 같은 버튼으로 그때그때 만들 수 있습니다."),
      h("p", { class: "help" }, "AI에게는 모드에 맞는 짧은 안내가 함께 갑니다. 답의 근거에서 어떤 그림이 왜 만들어졌는지 볼 수 있습니다.")));
  talk.rows = rows;
}
function paintTalkHelp() {
  const help = talk.querySelector("#visuals-help");
  if (help) help.textContent = LEVEL_HELP[draft.visuals];
  talk.rows?.sync();
}

// --- the direct connection: address, key, models ------------------------------------------------

let modelsReport = null;  // what 목록 불러오기 last said: { note } or { error }

function directForm() {
  const d = draft.direct;
  const problem = h("p", { class: "error", id: "direct-models-error" }, directProblem());
  problem.hidden = !problem.textContent;
  const defaults = h("select", { id: "direct-model", "data-key": "direct-model",
    onchange: (e) => { d.model = e.target.value; after(); } });
  // The default model can only be one of the ids typed above: rebuilt as they are typed.
  const syncDefaults = () => {
    const ids = [...new Set(modelLines(d.models))];
    if (d.model && !ids.includes(d.model)) d.model = "";
    defaults.replaceChildren(h("option", { value: "" }, "첫 번째 모델"), ...ids.map((id) => h("option", { value: id }, id)));
    defaults.value = d.model;
  };
  const after = () => { syncLoad(); paintChoices(); paintTest(); paintFooter(); };
  const text = (name, label, extra = {}, help = null) => h("div", { class: "field" },
    h("label", { for: `direct-${name}` }, label),
    h("input", { type: "text", id: `direct-${name}`, value: d[extra.field || name], autocomplete: "off", spellcheck: "false",
      "data-key": `direct-${name}`, "aria-describedby": help ? `direct-${name}-help` : null, maxlength: "500",
      oninput: (e) => { d[extra.field || name] = e.target.value; after(); }, ...extra.attrs }),
    help && h("p", { class: "help", id: `direct-${name}-help` }, help));
  const list = h("textarea", { id: "direct-models", rows: "4", spellcheck: "false", autocomplete: "off", class: "input mono",
    "data-key": "direct-models", "aria-describedby": "direct-models-help direct-models-error", "aria-invalid": String(!!problem.textContent),
    oninput: (e) => {
      d.models = e.target.value;
      problem.textContent = directProblem();
      problem.hidden = !problem.textContent;
      e.target.setAttribute("aria-invalid", String(!!problem.textContent));
      syncDefaults();
      after();
    } });
  list.value = d.models;
  syncDefaults();
  // The server reads the list with what is saved, so a changed address or key must be saved first.
  const loadHelp = h("span", { class: "small muted", id: "direct-load-help" });
  const loadButton = btn("목록 불러오기", (e) => busy(e.currentTarget, () => loadModels(list, syncDefaults)).then(after),
    { kind: "small", attrs: { "data-key": "direct-load", "aria-describedby": "direct-load-help" } });
  function syncLoad() {
    const saved = savedDirect();
    const base = JSON.stringify([d.base_url.trim(), d.header.trim(), d.ca_file.trim(), d.allow_http, !!d.secret]);
    const kept = JSON.stringify([saved.base_url || "", saved.header || "", saved.ca_file || "", !!saved.allow_http, false]);
    const unsaved = base !== kept || !saved.base_url;
    loadButton.disabled = unsaved;
    loadHelp.textContent = unsaved ? "주소와 키를 저장한 뒤에 불러올 수 있습니다." : "저장된 주소와 키로 서버에 묻습니다.";
  }
  syncLoad();
  return h("div", { class: "stack direct" },
    text("base_url", "주소", { attrs: { placeholder: "https://llm.example.com/v1", inputmode: "url", name: "direct-url" } },
      "API 경로(…/v1 처럼)까지 적습니다. 주소에 키나 비밀번호를 넣지 마세요."),
    secretField(),
    text("header", "키를 보낼 헤더", { attrs: { placeholder: "Authorization" } },
      "비워 두면 Authorization: Bearer <키> 로 보냅니다. 서버가 다른 헤더 이름을 요구할 때만 적습니다."),
    h("div", { class: "field" },
      h("label", { for: "direct-models" }, "모델 ID (한 줄에 하나)"), list,
      h("p", { class: "help", id: "direct-models-help" }, "서버가 알려 주는 모델 ID를 그대로 적습니다."),
      problem,
      h("div", { class: "row" }, loadButton, loadHelp),
      modelsReport?.error && h("p", { class: "error", role: "alert" }, modelsReport.error),
      modelsReport?.note && h("p", { class: "help", role: "status" }, modelsReport.note)),
    h("div", { class: "field" }, h("label", { for: "direct-model" }, "기본 모델"), defaults),
    caField(text("ca_file", "CA 파일 경로 (선택)", { attrs: { placeholder: "~/certs/company-ca.pem" } },
      "조직 인증서로 서명된 서버일 때 [파일 선택…]으로 .pem 파일을 고르거나 전체 경로를 적습니다.")),
    h("div", { class: "field" },
      switchControl({ label: "내부망 http 허용", checked: d.allow_http, key: "direct-http", describedby: "direct-http-warning",
        onchange: (next) => { d.allow_http = next; paintAi(); } }),
      h("p", { class: "help warn-text", id: "direct-http-warning" }, icon("warn"), HTTP_WARNING)),
    h("div", { class: "field" },
      switchControl({ label: "추론 강도 단계 보내기 (서버가 지원할 때만)", checked: d.effort, key: "direct-effort",
        describedby: "direct-effort-help", onchange: (next) => { d.effort = next; after(); } }),
      h("p", { class: "help", id: "direct-effort-help" }, "켜면 질문 입력창에서 추론 강도를 고를 수 있습니다. 서버가 모르는 항목이면 오류가 날 수 있으니 끄고 쓰세요.")));
}

// The CA file box with its 파일 선택… (the chosen path goes through the box's own input event, like typing).
function caField(field) {
  const input = field.querySelector("input");
  const row = h("div", { class: "dl-inline" });
  input.replaceWith(row);
  row.append(input, ...pickButtons({ kind: "file", key: "direct-ca_file", title: "CA 파일 선택",
    filters: [{ name: "인증서", patterns: ["*.pem", "*.crt", "*.cer"] }], initial: () => input.value.trim(),
    onPick: (path) => { input.value = path; input.dispatchEvent(new Event("input")); } }));
  return field;
}

function secretField() {
  const d = draft.direct;
  const secret = savedDirect().secret || {};
  const stored = secret.present && !secret.stale && !d.replacing;
  if (stored) {
    const last = typeof secret.last4 === "string" && secret.last4 ? ` ••••${secret.last4.slice(-4)}` : "";
    return h("div", { class: "field", role: "group", "aria-labelledby": "direct-key-label" },
      h("span", { class: "label", id: "direct-key-label" }, "API 키"),
      h("div", { class: "row" }, h("span", { class: "mono", "data-key": "direct-key-saved" }, `저장됨${last}`),
        btn("바꾸기", () => { d.replacing = true; paintDetail(); document.getElementById("direct-key")?.focus(); },
          { kind: "small", attrs: { "data-key": "direct-key-change" } }),
        btn("지우기", clearSecret, { kind: "small", attrs: { "data-key": "direct-key-clear" } })));
  }
  return h("div", { class: "field" },
    h("label", { for: "direct-key", id: "direct-key-label" }, "API 키"),
    h("input", { type: "password", id: "direct-key", value: d.secret, autocomplete: "new-password", spellcheck: "false",
      "data-key": "direct-key", "aria-describedby": "direct-key-help", maxlength: "2000", name: "direct-key",
      oninput: (e) => { d.secret = e.target.value; paintChoices(); paintTest(); paintFooter(); } }),
    secret.stale && h("p", { class: "error", id: "direct-key-stale", role: "status" }, "주소가 바뀌어 API 키를 다시 입력해야 합니다"),
    h("p", { class: "help", id: "direct-key-help" }, "저장하면 이 컴퓨터에만 보관하고 화면에는 다시 보여 주지 않습니다. 키가 필요 없는 서버라면 비워 두세요."),
    d.replacing && btn("바꾸기 취소", () => { d.replacing = false; d.secret = ""; paintAi(); },
      { kind: "quiet small", attrs: { "data-key": "direct-key-cancel" } }));
}

async function clearSecret() {
  if (!await confirmDialog({ title: "API 키 지우기", text: "저장된 API 키를 지웁니다. 지운 뒤에는 키를 다시 입력해야 이 서버를 쓸 수 있습니다.",
    ok: "지우기", danger: true })) return;
  try {
    await app.api("/api/settings/direct/secret", "DELETE");
    data = await app.api("/api/settings");
    draft.direct.replacing = false;
    draft.direct.secret = "";
    saveError = null;
    toast("API 키를 지웠습니다");
    await app.loadStatus();
    models.stale();
    app.paintShell();
  } catch (error) {
    saveError = error;
  }
  paintAi();
}

async function loadModels(list, syncDefaults) {
  const d = draft.direct;
  try {
    const found = (await app.api("/api/settings/direct/models", "POST", {})).models || [];
    d.models = found.join("\n");
    list.value = d.models;
    syncDefaults();
    modelsReport = { note: found.length ? `${found.length}개를 불러왔습니다. 저장해야 적용됩니다.` : "서버가 모델을 알려 주지 않았습니다. 직접 입력하세요." };
  } catch (error) {
    modelsReport = { error: error.message };
  }
  paintAi();
}

// The consent dialog: nothing is sent to a host before this was answered yes for it.
function askConsent(host) {
  return new Promise((resolve) => {
    let answer = false;
    const yes = h("button", { type: "submit", class: "btn primary", "data-key": "consent-yes" }, "동의하고 사용");
    const dialog = openDialog({
      title: "데이터 전송 동의",
      body: [h("p", null, consentText(host))],
      footer: [btn("취소", () => dialog.close(), { attrs: { autofocus: true, "data-key": "consent-no" } }), yes],
      onSubmit: async () => {
        if (yes.disabled) return;
        yes.disabled = true;
        dialog.setError(null);
        try {
          await app.api("/api/settings/direct/consent", "POST", { host });
          answer = true;
          dialog.close();
        } catch (error) {
          dialog.setError(error);
          yes.disabled = false;
        }
      },
      onClose: () => resolve(answer),
    });
  });
}

// Terminal-free `askdb doctor`: make it, read it, copy it, send it to whoever helps.
const diagnosisButton = () => btn("문제 진단 결과 만들기", (e) => busy(e.currentTarget, async () => {
  try {
    diagnosis = (await app.api("/api/doctor", "POST", {})).text;
    saveError = null;
  } catch (error) {
    saveError = error;
  }
}).then(paintAi), { kind: "small", attrs: { "data-key": "diagnose" } });

function diagnosisBlock() {
  return h("div", { class: "stack notes" },
    h("details", null, summary("연결이 안 될 때"),
      h("p", { class: "help" }, "‘문제 진단 결과 만들기’를 눌러 나온 내용을 복사해 보내 주세요. 비밀값과 주소는 가려지지만 보내기 전에 확인하세요.")),
    diagnosis && codeBlock(diagnosis, { key: "diagnosis" }));
}

// --- connection test ----------------------------------------------------------------------------

function stepRow(step) {
  const glyph = step.state === "run" ? h("span", { class: "spin" }) : step.state === "ok" ? icon("tick")
    : step.state === "fail" ? icon("x") : icon("ring");
  return h("li", { class: step.state },
    h("div", { class: "line" }, h("span", { class: "state", "aria-hidden": "true" }, glyph),
      h("span", { class: "step-name" }, `${step.code} ${step.label}`, h("span", { class: "muted small" }, ` · ${STATE_WORDS[step.state]}`))),
    step.state === "fail" && step.hint && callout("crit", h("p", null, step.hint)),
    step.state === "fail" && step.detail && h("details", null, summary("자세히", { "data-key": `detail-${step.code}` }),
      codeBlock(step.detail)));
}

let said = "";

const atOnce = h("select", { class: "input at-once", "aria-label": "동시에 테스트할 모델 수", "data-key": "at-once" },
  [1, 2, 3, 4, 5, 6].map((n) => h("option", { value: String(n), selected: n === 3 }, `${n}개씩`)));

function modelRow(model) {
  const glyph = model.state === "run" ? h("span", { class: "spin" }) : model.state === "ok" ? icon("tick")
    : model.state === "fail" ? icon("x") : icon("ring");
  return h("li", { class: model.state },
    h("div", { class: "line" }, h("span", { class: "state", "aria-hidden": "true" }, glyph),
      h("span", { class: "step-name" }, model.id, h("span", { class: "muted small" },
        ` · ${STATE_WORDS[model.state]}${model.state === "run" && model.step ? ` (${model.step})` : ""}`))),
    model.reason && h("p", { class: "small muted" }, model.reason));
}

async function startAll() {
  saveError = null;
  try {
    if (dirty() && !await save()) return;
    const listed = await app.api("/api/models?refresh=1");
    const count = listed.models?.length || 0;
    if (!count) throw new Error(listed.error || listed.reason || "OpenCode가 알려 준 모델이 없습니다.");
    if (!await confirmDialog({ title: "전체 모델 테스트", ok: "테스트 시작",
      text: `모델 ${count}개를 ${atOnce.value}개씩 테스트합니다. 모델마다 짧은 테스트 요청이 그 모델로 전송되며(연습용 데이터 사용), `
        + "사용량이나 비용이 생길 수 있습니다." })) return;
    await app.api("/api/settings/test/all", "POST", { concurrency: Number(atOnce.value) });
    await poll();
    app.schedule();
  } catch (error) {
    saveError = error;
    paintFooter();
  }
}

function paintTest() {
  if (!slots) return;
  const backend = data.backends.find((b) => b.id === draft.backend);
  if (backend.id !== "opencode" && backend.id !== "direct" && !backend.app) { fill(slots.test); slots.test.className = ""; return; }
  const direct = backend.id === "direct";
  // Nothing is sent before consent: with unsaved changes the save asks for it first.
  const unconsented = direct && !connectionDirty() && !directConsented(backend.direct);
  const empty = direct && !connectionDirty() && !(backend.direct?.base_url && backend.direct?.models?.length);
  const reason = backend.app && backend.reason && !backend.consent_text ? backend.reason
    : !backend.supported ? (backend.app ? backend.reason || `${backend.label}를 먼저 설치하세요.` : "OpenCode를 먼저 설치하세요.")
    : backend.app && !backend.consented && !backend.consent_text ? backend.reason || "로그인 상태를 확인한 뒤 ‘다시 확인’을 누르세요."
    : unconsented || (backend.app && !backend.consented) ? "먼저 데이터 전송 동의가 필요합니다."
    : empty ? "주소와 모델 ID를 입력하고 저장하세요." : "";
  slots.test.className = "block";
  const running = testing();
  const every = test?.all;
  const proof = proofOf(backend);
  const result = test?.result;
  const steps = test?.steps?.length ? test.steps : running ? (direct ? [...DIRECT_STEPS, ...STEPS] : STEPS).map(([code, label]) => ({ code, label, state: "wait" })) : [];
  const current = steps.find((s) => s.state === "run");
  const done = every?.filter((m) => m.state !== "wait" && m.state !== "run").length;
  said = current ? `${current.label} 확인 중` : every && running ? `모델 ${every.length}개 중 ${done}개 확인` : "";
  const live = slots.test.querySelector(".live") || h("p", { class: "sr live", "aria-live": "polite" });
  const passed = !running && !connectionDirty() && proof?.ok;
  fill(slots.test,
    h("h3", null, "연결 테스트"),
    proofSwitch(),
    memoLine(backend),
    proofProblem(backend, proof),
    h("p", { class: "help" }, backend.app
      ? "이 앱이 askdb의 조회 도구만 쓰도록 제한되는지 확인합니다. 본인 계정으로 짧은 요청을 한 번 보냅니다(연습용 데이터 사용)."
      : direct
      ? "입력한 주소에 연결되는지, 키가 맞는지, 모델이 있는지 확인한 뒤 OpenCode가 askdb의 조회 도구만 쓰도록 제한되는지 확인합니다. 모델에 짧은 요청을 한 번 보냅니다(연습용 데이터 사용)."
      : "OpenCode가 askdb의 조회 도구만 쓰도록 제한되는지 확인합니다. 모델에 짧은 요청을 한 번 보냅니다(연습용 데이터 사용)."),
    h("div", { class: "row" },
      running ? btn("중지", (e) => busy(e.currentTarget, stopTest), { glyph: "stop", attrs: { "data-key": "test" } })
        : btn("연결 테스트", (e) => busy(e.currentTarget, startTest), { attrs: {
          "data-key": "test", disabled: !!reason || !!modelError(), title: reason || null,
          "aria-describedby": reason ? "test-reason" : null } }),
      !running && !backend.app && btn("전체 모델 테스트", (e) => busy(e.currentTarget, startAll), { attrs: {
        "data-key": "test-all", disabled: !!reason || !!modelError(), title: reason || null } }),
      !running && !backend.app && atOnce,
      reason && h("span", { class: "small muted", id: "test-reason" }, reason),
      unconsented && backend.supported && btn("전송 동의…", (e) => busy(e.currentTarget, consentNow),
        { kind: "small", attrs: { "data-key": "consent-open" } })),
    live,
    steps.length > 0 && h("ol", { class: "steplist" }, steps.map(stepRow)),
    every && h("p", { class: "small" }, `모델 ${every.length}개 · 통과 ${every.filter((m) => m.state === "ok").length}`
      + ` · 실패 ${every.filter((m) => m.state === "fail").length} · 남음 ${every.length - done}`),
    every && h("ol", { class: "steplist allmodels" }, every.map(modelRow)),
    test?.error && callout("crit", h("p", { class: "message" }, test.error)),
    result?.error && callout("crit", h("p", { class: "message" }, result.error)),
    passed && callout("good", [h("p", null, "연결을 확인했습니다. 결과는 저장되어 다시 시작해도 유지됩니다. 이제 질문할 수 있습니다."),
      h("p", { class: "small muted" }, `${when(proof.at)} 확인`)],
    { action: btn("질문하러 가기", () => app.go("ask"), { kind: "small", attrs: { "data-key": "to-ask" } }) }),
    !running && proof && !proof.ok && !steps.length && callout("crit",
      h("p", null, "지난 연결 테스트를 통과하지 못했습니다. 다시 실행하세요.")),
    test?.report && h("div", { class: "row" },
      btn("진단 결과 복사", (e) => copyText(test.report, null), { kind: "quiet small", glyph: "copy", attrs: { "data-key": "report" } }),
      h("span", { class: "small muted" }, "비밀값과 주소는 가려져 있습니다.")));
  if (live.textContent !== said) live.textContent = said;
}

// '연결 확인 없이 바로 사용' (on by default): saved at once, it is not part of the connection's draft.
function proofSwitch() {
  return h("div", { class: "field" },
    switchControl({ label: "연결 확인 없이 바로 사용", checked: data.settings.proof_skip !== false, key: "proof-skip",
      describedby: "proof-skip-help", onchange: async (next) => {
        data = await app.api("/api/settings", "PUT", { proof_skip: next });
        await app.loadStatus();
        models.stale();
        app.paintShell();
        paintAi();
      } }),
    h("p", { class: "help", id: "proof-skip-help" }, data.proof_protects || ""));
}

// Where this connection's state is kept, when it was last checked, and why it is asked for again.
function memoLine(backend) {
  const memo = backend.memo;
  if (!memo) return null;
  return h("p", { class: "small muted", "data-key": "proof-memo" },
    `저장 위치: ${memo.path}${memo.at ? ` · 마지막 확인 ${when(memo.at)}` : ""}`,
    memo.why && h("span", { class: "warn-text" }, ` · 다시 묻는 이유: ${memo.why}`));
}

// A failed check: an app connection stops until '그래도 사용'; the others only warn.
function proofProblem(backend, proof) {
  if (!proof || proof.ok || connectionDirty()) return null;
  const why = proof.reason || (proof.failed || []).join(", ") || "?";
  if (!backend.app) return callout("warn", h("p", null, `연결 확인에 실패했습니다: ${why}. 질문은 할 수 있습니다.`));
  if (backend.overridden) {
    return callout("warn", h("p", null, `연결 확인에 실패했지만 '그래도 사용'을 골라 쓰고 있습니다: ${why}.`),
      { action: btn("사용 멈추기", (e) => busy(e.currentTarget, () => override(backend.id, false)),
        { kind: "small", attrs: { "data-key": "proof-override-off" } }) });
  }
  return callout("crit", h("p", null, `연결 확인에 실패했습니다: ${why}. 이 연결은 잠금이 확인되지 않아 사용을 멈췄습니다.`),
    { action: btn("그래도 사용", (e) => busy(e.currentTarget, async () => {
      if (await confirmDialog({ title: "그래도 사용", ok: "그래도 사용",
        text: "잠금(askdb의 조회 도구만 쓰기)이 확인되지 않은 연결입니다. 매 실행의 검사는 그대로 하지만, 이 확인 없이 씁니다." })) {
        await override(backend.id, true);
      }
    }), { kind: "small", attrs: { "data-key": "proof-override" } }) });
}

async function override(id, on) {
  try {
    data = await app.api("/api/settings/override", "POST", { backend: id, on });
    saveError = null;
    await app.loadStatus();
    models.stale();
    app.paintShell();
  } catch (error) {
    saveError = error;
  }
  paintAi();
}

async function consentNow() {
  if (await askConsent(savedDirect().host)) {
    try {
      data = await app.api("/api/settings");
      await app.loadStatus();
      models.stale();
      app.paintShell();
    } catch (error) {
      saveError = error;
    }
  }
  paintAi();
}

async function startTest() {
  saveError = null;
  try {
    if (dirty() && !await save()) return;
    await app.api("/api/settings/test", "POST");
    test = { running: true, steps: [], result: null, report: null, error: null };
    paintAi();
    app.schedule();
  } catch (error) {
    saveError = error;
    paintFooter();
  }
}

async function stopTest() {
  try {
    await app.api("/api/settings/test/cancel", "POST");
    await poll();
  } catch (error) {
    app.fail(error);
  }
}

// Called by the app's polling while a test runs.
export async function poll() {
  const was = test?.running;
  test = await app.api("/api/settings/test");
  if (!test.running) {
    if (was && test.saved) models.savedToast(app, test.saved);  // a pass made it the default: said once
    data = await app.api("/api/settings");
    await app.loadStatus();
    models.stale();
    app.paintShell();
    if (app.state.view === "settings") paintAi();
  } else if (app.state.view === "settings" && data) {
    ensureDraft();
    paintTest();
    paintFooter();
  }
}

// --- saving -------------------------------------------------------------------------------------

function paintFooter() {
  if (!slots) return;
  fill(slots.footer,
    h("p", { class: "help" }, "평가 결과는 연결 방식과 모델마다 다릅니다. 바꾼 뒤에는 askdb eval 을 다시 실행하세요."));
  paintBar();
}

// 되돌리기: what was typed or switched and not saved is dropped; the saved state shows again.
function revert() {
  draft = null;
  saveError = null;
  modelsReport = null;
  ensureDraft();
  paintAi();
}

// The bar of unsaved changes: sticky at the bottom of the page while something differs from what is saved.
function paintBar() {
  const changed = !!data && !!draft && dirty();
  if (!changed && !saveError) {
    if (bar.contains(document.activeElement)) {  // the focus goes to the connection, not to the page
      (root.querySelector("[data-key=test]") || ai.querySelector("input:checked"))?.focus({ preventScroll: true });
    }
    bar.hidden = true;
    fill(bar);
    return;
  }
  const chosen = backendOf(draft.backend);
  const thenTest = changed && connectionDirty() && chosen.supported
    && (draft.backend === "opencode" || draft.backend === "direct" || (!!chosen.app && chosen.consented));
  const wasHidden = bar.hidden;
  bar.hidden = false;
  fill(bar,
    saveError && callout("crit", h("p", { class: "message" }, saveError.message)),
    h("div", { class: "row" },
      h("p", { class: "grow" }, changed ? "저장하지 않은 변경이 있습니다." : "저장하지 못했습니다."),
      btn("되돌리기", revert, { attrs: { "data-key": "revert", disabled: testing() || !changed } }),
      btn(thenTest ? "저장하고 테스트" : "저장", (e) => busy(e.currentTarget, async () => {
        saveError = null;
        try {
          if (await save() && thenTest) await startTest();
        } catch (error) {
          saveError = error;
        }
      }).then(paintAi), { kind: "primary", attrs: {
        "data-key": "save", disabled: !changed || testing() || !!modelError() || !!lengthProblem() || !!windowProblem() || !!limitsProblem() || !!retriesProblem() } })));
  if (wasHidden) keepClear();
}

// The direct connection is saved in steps: its fields, the key, the consent for the host, then the choice.
async function saveDirect() {
  const d = draft.direct;
  const fail = (error) => { saveError = error; paintFooter(); return false; };
  if (!d.base_url.trim()) return fail(new Error("주소를 입력하세요."));
  if (directProblem()) return fail(new Error(directProblem()));
  try {
    if (directFieldsDirty()) data = await app.api("/api/settings/direct", "PUT", directBody(d));
    if (d.secret) {
      await app.api("/api/settings/direct/secret", "PUT", { secret: d.secret });
      d.secret = "";
      d.replacing = false;
    }
    data = await app.api("/api/settings");
    const saved = savedDirect();
    if (!directConsented(saved) && !await askConsent(saved.host)) {
      Object.assign(draft.direct, directDraft());
      saveError = new Error("전송에 동의하지 않아 직접 연결을 쓰지 않습니다. 입력한 내용은 저장했습니다.");
      paintAi();
      return false;
    }
    data = await app.api("/api/settings", "PUT", { backend: "direct", ...savedBody() });
    if (typeof data.settings.cite !== "boolean") citeKept = draft.cite;
  } catch (error) {
    saveError = error;
    paintAi();
    return false;
  }
  draft = null;
  modelsReport = null;
  test = test && { ...test, steps: [], result: null, report: null, error: null };
  ensureDraft();
  toast("AI 연결을 바꿨습니다");
  await app.loadStatus();
  models.stale();
  app.paintShell();
  paintAi();
  return true;
}

async function save() {
  if (draft.backend === "direct") return saveDirect();
  const model = draft.models[draft.backend].trim() || null;
  try {
    data = await app.api("/api/settings", "PUT",
      { backend: draft.backend, ...savedBody(),
        [draft.backend]: backendOf(draft.backend).app ? { model, effort: draft.efforts[draft.backend] || null } : { model } });
    if (typeof data.settings.cite !== "boolean") citeKept = draft.cite;
  } catch (error) {
    saveError = error;
    paintFooter();
    return false;
  }
  draft = null;
  test = test && { ...test, steps: [], result: null, report: null, error: null };
  ensureDraft();
  toast("AI 연결을 바꿨습니다");
  await app.loadStatus();
  models.stale();
  app.paintShell();
  paintAi();
  return true;
}

// --- tools, screen, project ---------------------------------------------------------------------

// One setting as a row: its name and a sentence on the left, the segment on the right.
const CHOICE = { "mode-setting": "mode", theme: "theme", density: "density", kinds: "kinds", kindIcons: "kindIcons", "menu-pos": "menuPos" };
const segment = (name, label, options, checked, onchange, help) => h("div", { class: "set-row", role: "radiogroup",
  "aria-labelledby": `set-${name}-label` },
h("div", { class: "set-label" }, h("span", { class: "label", id: `set-${name}-label` }, label), help && h("p", { class: "help" }, help)),
h("div", { class: "seg" }, options.map(([value, word]) => h("label", null,
  h("input", { type: "radio", name, value, checked: value === checked, "data-key": `${name}-${value}`,
    "data-choice": CHOICE[name] || null, onchange: () => onchange(value) }),
  h("span", null, word)))));

function paintTools() {
  const mcp = app.state.project?.mcp;
  fill(tools,
    mcp ? [h("div", { class: "stack" }, h("h3", null, "1. 연결"), codeBlock(mcp.opencode, { key: "mcp-connect" })),
      h("div", { class: "stack" }, h("h3", null, "2. 확인"), codeBlock("opencode mcp list", { key: "mcp-check" }),
        h("p", { class: "help" }, "목록에 askdb가 보이면 됩니다."))] : skeleton());
}

let advancedSwitch = null;
let syntaxSwitch = null;

// 중요 키워드 색 강조: the choice (app.js keeps it), its controls and a sample drawn by keywords.decorate.
const KW_MODES = [["off", "끄기"], ["model", "모델 표시만"], ["auto", "자동 + 모델 표시"]];
const KW_STRENGTHS = [["low", "낮음"], ["normal", "보통"], ["high", "높음"]];
const KW_SAMPLE = "결론: 3분기 매출은 {{n:12.5%}} 늘었지만 {{k:반품}} 1,240건은 {{w:근거 확인 필요}}합니다. {{t:orders}} 테이블의 KPI 기준입니다.";
const KW_HELP = "답과 위키 글에서 수치, 경고, 결론 같은 중요한 말에 색을 입히며, 복사되는 글자는 그대로입니다.";
let kw = null;  // {row, sample, kinds: {n,w,d,t: switch}, cells: switch}

function keywordRow() {
  const now = app.keywords();
  const choose = (change) => {
    const next = { ...app.keywords(), ...change(app.keywords()) };
    app.setKeywords(next);
    syncKeywords();
  };
  const kinds = Object.fromEntries(keywords.TOGGLED.map((kind) => [kind, switchControl({ label: keywords.KIND_WORDS[kind],
    checked: now.kinds[kind], key: `kw-kind-${kind}`,
    onchange: (next) => choose((prefs) => ({ kinds: { ...prefs.kinds, [kind]: next } })) })]));
  const cells = switchControl({ label: "표 셀에도 자동 표시", checked: now.cells, key: "kw-cells", describedby: "kw-cells-help",
    onchange: (next) => choose(() => ({ cells: next })) });
  const sample = h("p", { class: "kw-sample", "data-key": "kw-sample", "aria-label": "미리 보기" });
  const row = h("div", { class: "set-kw" },
    segment("kw-mode", "중요 키워드 색 강조", KW_MODES, now.mode, (mode) => choose(() => ({ mode })), KW_HELP),
    segment("kw-strength", "강조 강도", KW_STRENGTHS, now.strength, (strength) => choose(() => ({ strength }))),
    h("div", { class: "set-row", role: "group", "aria-label": "강조할 종류" },
      h("div", { class: "set-label" }, h("span", { class: "label" }, "강조할 종류"),
        h("p", { class: "help" }, "핵심어는 켜 둔 동안 늘 표시합니다.")),
      h("div", { class: "kw-kinds" }, Object.values(kinds))),
    h("div", { class: "set-row" }, cells,
      h("p", { class: "help", id: "kw-cells-help" }, "끄면 표 칸에는 모델이 표시한 말만 색이 입혀집니다.")),
    sample);
  kw = { row, sample, kinds, cells };
  syncKeywords();
  return row;
}

// The controls and the sample as the choice is now (also after another window changed it).
export function syncKeywords() {
  if (!kw) return;
  const now = app.keywords();
  const off = now.mode === "off";
  for (const radio of kw.row.querySelectorAll("input[type=radio]")) {
    radio.checked = radio.value === (radio.name === "kw-mode" ? now.mode : now.strength);
    if (radio.name === "kw-strength") radio.disabled = off;
  }
  for (const [kind, control] of Object.entries(kw.kinds)) {
    control.setChecked(now.kinds[kind]);
    control.disabled = off;
  }
  kw.cells.setChecked(now.cells);
  kw.cells.disabled = now.mode !== "auto";
  kw.sample.replaceChildren(...[keywords.decorate(KW_SAMPLE)].flat());
}

// Also here: the sidebar's own line is not on a phone, nor on a folded sidebar.
let versionLine = null;

function paintVersion() {
  const version = app.state.status?.version;
  versionLine.textContent = version ? `askdb 버전 ${version}` : "";
}

function buildScreen() {
  advancedSwitch = switchControl({ label: "고급 기능 표시", checked: app.advanced(), key: "advanced",
    describedby: "advanced-help", onchange: (next) => app.setAdvanced(next) });
  syntaxSwitch = switchControl({ label: "코드 문법 색", checked: app.syntax(), key: "syntax",
    describedby: "syntax-help", onchange: (next) => app.setSyntax(next) });
  // 창 전환 시 맨 아래로 (scrollbottom.js): on unless switched off; read by ask.js each time a conversation is shown.
  const bottomSwitch = switchControl({ label: "창 전환 시 맨 아래로", checked: app.pref("scrollBottom") !== false,
    key: "scroll-bottom", describedby: "scroll-bottom-help", onchange: (next) => app.setPref("scrollBottom", !!next) });
  limits = h("div", { class: "notes" });
  limits.hidden = true;
  versionLine = h("p", { class: "help num" });
  paintVersion();
  const notices = btn("오픈 소스 라이선스", () => openNotices().catch(app.fail), { kind: "quiet small", attrs: { "data-key": "notices" } });
  // The density radios change it through app.chooseDensity; app.js keeps every data-choice=density radio checked.
  fill(screen,
    segment("theme", "테마", [["auto", "시스템"], ["light", "밝게"], ["dark", "어둡게"]], "auto", (value) => app.chooseTheme(value)),
    segment("mode-setting", "화면 모드", [["auto", "자동"], ["desktop", "데스크톱"], ["app", "앱"]], "auto",
      (value) => app.chooseMode(value), "자동은 창 너비에 맞춥니다. 데스크톱을 선택해도 창이 900픽셀보다 좁아지면 잠시 앱 화면으로 전환됩니다."),
    segment("menu-pos", "메인 메뉴 위치", [["bar", "왼쪽"], ["side", "목록 위"]], app.pref("menuPos"),
      (value) => { app.setPref("menuPos", value); app.paintShell(); },
      "데스크톱에서 메뉴와 목록을 나란히 두거나 이전처럼 위아래로 배치합니다. Ctrl+B로 목록을 접고 펼칩니다."),
    segment("density", "밀도", [["standard", "보통"], ["compact", "촘촘하게"]], app.choices().density || "standard",
      (value) => app.chooseDensity(value), "촘촘하게는 데스크톱 화면에서 한 화면에 더 많은 줄을 보여 줍니다."),
    ...width.settingRows(segment, switchControl),
    segment("kinds", "이름 색 구분", [["on", "켜기"], ["off", "끄기"]], app.kinds() ? "on" : "off",
      (value) => app.setKinds(value === "on"),
      "폴더, 노트, 대화, 자료의 이름을 종류마다 다른 색으로 보여 줍니다. 끄면 한 가지 색이 되며, 종류는 아이콘과 글자 굵기로도 구분됩니다."),
    segment("kindIcons", "아이콘 크기/굵기", [["normal", "보통"], ["bold", "크고 굵게"]], app.pref("kindIcons"),
      (value) => app.setKindIcons(value), "목록 앞의 종류 아이콘을 키우고 선을 굵게 합니다."),
    keywordRow(),
    h("div", { class: "set-row set-advanced" }, bottomSwitch,
      h("p", { class: "help", id: "scroll-bottom-help" },
        "다른 대화나 화면에 갔다가 돌아오면 대화의 맨 아래(가장 최근 내용)를 보여 줍니다. 끄면 보던 자리로 돌아갑니다. 답이나 딥리서치가 진행 중일 때 맨 아래에 있으면 새 내용을 따라 내려갑니다.")),
    h("div", { class: "set-row set-advanced" }, syntaxSwitch,
      h("p", { class: "help", id: "syntax-help" },
        "코드, SQL, 파일 미리보기에 문법 색을 입힙니다. 끄면 모두 한 가지 색으로 보이며, 복사되는 글자는 같습니다.")),
    h("div", { class: "set-row set-advanced" }, advancedSwitch,
      h("p", { class: "help", id: "advanced-help" },
        "SQL 화면, 답의 SQL 문, 답변 평가를 보여 줍니다. 화면에서 숨길 뿐이며 접근을 막지는 않습니다.")),
    limits, versionLine, h("div", { class: "row" }, notices, btn("화면 배치 기본값으로", () => {
      app.chooseTheme("auto");
      app.chooseDensity("standard");
      app.setPref("menuPos", "bar");
      app.setPref("sideW", {});
      app.setPref("panelW", null);
      app.chooseMode("auto");
      syncChoices();
      toast("테마와 화면 모드, 밀도, 메뉴 위치, 목록 너비를 초기화했습니다.");
    }, { kind: "small", attrs: { "data-key": "reset-layout" } })));
}

// The licences of what the app carries (libpff-python, LGPL), as plain text.
async function openNotices() {
  const { notices } = await app.api("/api/notices");
  const dialog = openDialog({
    title: "오픈 소스 라이선스",
    body: notices.map((n) => h("details", { open: n === notices[0] }, summary(n.name),
      h("pre", { class: "notice-text", tabindex: "0" }, n.text))),
    footer: [btn("닫기", () => dialog.close())],
  });
}

// The server's setting, shown for reference only; nothing until the conversations are loaded.
function paintLimits() {
  paintVersion();
  const limit = app.state.chats?.max_asks;
  fill(limits, limit && [h("p", { class: "help num" }, `동시 답변 ${limit}개`),
    h("details", null, summary("자세히"), h("p", { class: "help" }, "서버 설정 ASKDB_MAX_ASKS 의 값이며, 여기서는 바꿀 수 없습니다."))]);
  limits.hidden = !limit;
}

function syncChoices() {
  const { mode, theme, density } = app.choices();
  const now = { theme, "mode-setting": mode, "menu-pos": app.pref("menuPos"), density: density || "standard", ...width.choices(),
    kinds: app.kinds() ? "on" : "off", kindIcons: app.pref("kindIcons") };
  for (const radio of screen.querySelectorAll("input[type=radio]")) {
    if (Object.hasOwn(now, radio.name)) radio.checked = radio.value === now[radio.name];
  }
  syncKeywords();
}

function paintProject() {
  const project = app.state.project;
  if (!project) { fill(projectCard, skeleton()); return; }
  const rows = [["프로젝트 폴더", project.root], ["기준 파일", project.overrides_path]].flatMap(([label, value], i) => {
    const cell = h("dd", { class: "mono", lang: "en", translate: "no" }, displayText(value));
    return [h("dt", null, label), cell, h("dd", { class: "act" },
      btn("복사", () => copyText(displayText(value), cell), { kind: "small", glyph: "copy", attrs: { "aria-label": `${label} 복사`, "data-key": `path-${i}` } }),
      revealButton(value, { select: i === 1, key: `path-${i}-open` }))];
  });
  const shown = project.name || project.id;
  secs.project.lead.textContent = `${shown} · 이름과 프로젝트 폴더, 기준 파일의 위치입니다.`;
  const nameRows = [h("dt", null, "이름"), h("dd", null, shown), h("dd", { class: "act" },
    btn("이름 바꾸기", () => renameDialog(project), { kind: "small", attrs: { "data-key": "rename-project" } }))];
  fill(projectCard, h("dl", { class: "pairs" }, nameRows, rows),
    app.state.mode === "app" && h("div", { class: "row" },
      btn("새 프로젝트", app.newProject, { glyph: "plus", attrs: { "data-key": "new-project" } })));
}

// 이름 바꾸기: only what is shown changes; the folder, the addresses and the backups' file names stay.
function renameDialog(project) {
  const input = h("input", { type: "text", id: "rename-name", maxlength: "64", value: project.name || project.id,
    autocomplete: "off", spellcheck: "false", "aria-describedby": "rename-help" });
  const yes = h("button", { type: "submit", class: "btn primary" }, "바꾸기");
  const dialog = openDialog({
    title: "프로젝트 이름 바꾸기",
    body: h("div", { class: "field" }, h("label", { for: "rename-name" }, "새 이름"), input,
      h("p", { class: "help", id: "rename-help" }, `띄어쓰기를 쓸 수 있습니다. 폴더 이름(${project.id})과 주소는 그대로입니다.`)),
    footer: [btn("취소", () => dialog.close()), yes],
    onSubmit: () => busy(yes, async () => {
      dialog.setError(null);
      const problem = nameProblem(input.value);
      if (problem) {
        dialog.setError(new Error(problem));
        return;
      }
      try {
        await app.api(`${app.base(project.id)}/name`, "PUT", { name: normalizeName(input.value) });
      } catch (error) {
        dialog.setError(error);
        return;
      }
      dialog.close();
      await Promise.all([app.loadStatus(), app.loadProject()]).catch(app.fail);
      app.render();
      toast("이름을 바꿨습니다");
    }),
  });
  input.select();
}

// --- backup and restore -------------------------------------------------------------------------

// Reads the list, the state of this project's backup and its setting; looks again while one runs.
async function loadBackups() {
  const id = app.state.id;
  if (!app.FEATURES.backup || !id) return;
  const mine = backups;
  try {
    const [list, run, auto, place] = await Promise.all([app.api("/api/backups"), app.api(`${app.base(id)}/backup`),
      app.api(`${app.base(id)}/backup/auto`), app.api("/api/data").catch(() => null)]);
    if (mine !== backups || id !== app.state.id) return;
    Object.assign(backups, { id, list, run, every: auto.every, info: place?.backup || null, error: null });
  } catch (error) {
    if (mine !== backups || id !== app.state.id) return;
    backups.error = error;
  }
  await settle();
  paintBackups();
  watch();
}

// Says what ended since the last look.
async function settle() {
  const { run, list } = backups;
  if (backups.made && run && !run.running) {
    backups.made = false;
    if (!run.error) toast("백업했습니다");
  }
  if (backups.restoring && list && !list.restore.running) {
    const name = backups.restoring;
    backups.restoring = null;
    if (!list.restore.error) {
      await app.loadStatus().catch(app.fail);
      backups.restored = name;
      backups.folders = list.restore.folder_sources || 0;
      app.paintShell();
      if (!backups.folders) toast(RESTORED);  // with folder sources the callout says it (and where to go on)
    }
  }
}

function watch() {
  const { list, scan } = backups;
  const running = backups.run?.running || list?.restore.running || list?.carry?.running || list?.checking?.length
    || scan?.checking?.length;
  if (!running || watching || app.state.view !== "settings") return;
  watching = setTimeout(async () => {
    watching = null;
    if (app.state.view !== "settings") return;
    if (backups.scan?.checking?.length) await scanFolder(backups.scan.folder);
    loadBackups();
  }, 1000);
}

// A control that is pressed, re-painted and perhaps disabled for a while must not leave the focus on the page
// body: `want` names it, and the next paint of the card (or the heading of the section, when the control is not
// there yet) takes the focus back, unless the person has moved on by then.
let want = null;
function wantFocus(key) {
  want = key;
  const off = new AbortController();
  const drop = () => { want = null; off.abort(); };
  addEventListener("pointerdown", drop, { signal: off.signal, capture: true });
  addEventListener("keydown", drop, { signal: off.signal, capture: true });
}

function holdFocus() {
  if (!want) return;
  const active = document.activeElement;
  if (active && active !== document.body && active.isConnected && !active.disabled) return;
  const found = backupCard.querySelector(`[data-key="${CSS.escape(want)}"]`);
  if (found && !found.disabled) {
    want = null;
    found.focus({ preventScroll: true });
  } else {
    secs.backup.heading.focus({ preventScroll: true });
  }
}

async function makeBackup() {
  wantFocus("backup-now");
  try {
    const reply = await app.api(`${app.base()}/backup`, "POST", { with_reports: backups.withReports, with_settings: backups.withSettings });
    if (reply.settings_file) toast(`설정 백업도 만들었습니다: ${reply.settings_file}`);
    if (reply.settings_error) toast(reply.settings_error);
    backups.made = true;
    if (backups.withSettings) prefsBackup.load();
    await loadBackups();
  } catch (error) {
    app.fail(error);
  }
}

async function chooseEvery(value) {
  try {
    backups.every = (await app.api(`${app.base()}/backup/auto`, "PUT", { every: value })).every;
    toast("자동 백업 설정을 바꿨습니다");
  } catch (error) {
    app.fail(error);
  }
  paintBackups();
}

async function deleteBackup(item) {
  const sure = await confirmDialog({ title: "백업 삭제", ok: "삭제", danger: true,
    text: `${backupName(item)} · ${when(item.created_at)} 백업을 삭제합니다. 되돌릴 수 없습니다.` });
  if (!sure) return;
  try {
    await app.api("/api/backups", "DELETE", { file: item.file });
    await loadBackups();
  } catch (error) {
    app.fail(error);
  }
}

// One backup in words, where there is no table.
export const backupLine = (item) => [when(item.created_at), backupName(item), KINDS[item.kind] || item.kind,
  bytes(item.bytes)].join(" · ");

// 다른 PC로 내보내기…: a bundle of this project (design §7.1). The folder field starts at the backup folder; a
// folder typed there goes to the server first (POST /api/backups/target, which checks it and answers a token), and
// the export is asked for with that token: no request carries the folder itself.
function exportDialog() {
  const first = backups.list?.folder || "";
  const base = app.base();
  const wait = (ms) => new Promise((done) => setTimeout(done, ms));
  let closed = false;
  const boxes = EXPORT_WITH.map(([key, text, on]) => [key, h("input", { type: "checkbox", checked: on, "data-key": `export-${key}` }), text]);
  const input = h("input", { type: "text", id: "export-folder", value: first, autocomplete: "off", spellcheck: "false",
    "data-key": "export-folder" });
  const result = h("div", { class: "dl-export-done", role: "status" });
  const go = h("button", { type: "submit", class: "btn primary" }, "내보내기");
  const dialog = openDialog({
    title: "다른 PC로 내보내기",
    body: h("div", { class: "stack" },
      h("div", { class: "stack" }, boxes.map(([, box, text]) => h("label", { class: "check" }, box, h("span", null, text)))),
      h("div", { class: "field" }, h("label", { for: "export-folder" }, "내보낼 폴더"),
        h("div", { class: "dl-inline" }, input, pickButtons({ kind: "folder", key: "export-folder", title: "내보낼 폴더",
          initial: () => input.value.trim(), onPick: (path) => { input.value = path; } }))),
      EXPORT_NOT_IN.map((text) => h("p", { class: "help" }, text)),
      result),
    footer: [btn("닫기", () => dialog.close()), go],
    onClose: () => { closed = true; },
    onSubmit: () => busy(go, async () => {
      dialog.setError(null);
      fill(result, h("p", null, "내보내는 중…"));
      const body = { with: Object.fromEntries(boxes.map(([key, box]) => [key, box.checked])) };
      const wanted = input.value.trim();
      try {
        if (wanted && wanted !== first) body.place = (await app.api("/api/backups/target", "POST", { folder: wanted })).place;
        await app.api(`${base}/export`, "POST", body);
        let state;
        do {
          await wait(800);
          state = await app.api(`${base}/backup`);
        } while (state.running && !closed);
        if (state.running) return;
        if (state.error) throw new Error(`내보내지 못했습니다. ${state.error}`);
        if (!state.export) throw new Error("내보낸 파일을 확인하지 못했습니다. 백업 목록을 확인하세요.");
        const { file, bytes: size } = state.export;
        const folder = displayText(state.export.folder), sep = osInfo().sep;
        fill(result, h("p", null, `내보냈습니다: ${folder}${sep}${file} (${bytes(size ?? 0)})`),
          h("div", { class: "row" }, copyButton(folder, null, "export-copy", "폴더 경로 복사"),
            revealButton(displayText(`${folder}${sep}${file}`), { select: true, key: "export-open" })));
        loadBackups();
      } catch (error) {
        fill(result);
        dialog.setError(error);
      }
    }),
  });
}

// What this view does once the server has taken a restore.
async function watchRestore(name) {
  Object.assign(backups, { restoring: name, restored: null });
  await loadBackups();
}

// Also the way in from the first screen, which has no project: `onDone(name)` then waits for it.
export function restoreDialog(item, { onDone = watchRestore, place = null } = {}) {
  const taken = new Set((app.state.status?.projects || []).map((p) => (p.name || p.id).normalize("NFC").toLowerCase()));
  const stem = `${Array.from(backupName(item)).slice(0, 56).join("")} 복원`;
  let suggested = stem;
  for (let n = 2; taken.has(suggested.toLowerCase()); n += 1) suggested = `${stem} ${n}`;
  const input = h("input", { type: "text", id: "restore-name", maxlength: "64", value: suggested, autocomplete: "off",
    spellcheck: "false", "aria-describedby": "restore-help restore-folder" });
  const folder = h("p", { class: "help", id: "restore-folder" });
  const paintFolder = () => { folder.textContent = `폴더 이름: ${folderOf(input.value)}`; };
  paintFolder();
  input.addEventListener("input", paintFolder);
  const yes = h("button", { type: "submit", class: "btn primary" }, "복원");
  const dialog = openDialog({
    title: "새 프로젝트로 복원",
    body: h("div", { class: "field" }, h("label", { for: "restore-name" }, "새 프로젝트 이름"), input,
      h("p", { class: "help", id: "restore-help" },
        `${when(item.created_at)} 백업(${backupName(item)})을 새 프로젝트로 풉니다. 지금 있는 프로젝트는 바뀌지 않습니다.`), folder),
    footer: [btn("취소", () => dialog.close()), yes],
    onSubmit: () => busy(yes, async () => {
      dialog.setError(null);
      const problem = nameProblem(input.value);
      if (problem) {
        dialog.setError(new Error(problem));
        return;
      }
      const name = normalizeName(input.value);
      let made;
      try {
        made = await app.api("/api/backups/restore", "POST", place ? { file: item.file, name, place } : { file: item.file, name });
      } catch (error) {
        dialog.setError(error);
        return;
      }
      wantFocus(`restore-${item.file}`);
      dialog.close();
      await onDone(made.id);  // the folder name: addresses use it
    }),
  });
}

// What 검사 found, in words.
function checkLine(item, running) {
  if (running) return h("p", { class: "bk-meta", role: "status" }, "검사하는 중…");
  if (!item.checked) return null;
  return h("p", { class: "bk-meta", role: "status" },
    item.checked.ok ? "검사했습니다: 이상 없음" : "검사했습니다: 파일이 깨졌습니다",
    !item.checked.ok && item.checked.error && ` (${item.checked.error})`);
}

async function checkBackup(item, place) {
  try {
    await app.api("/api/backups/check", "POST", place ? { file: item.file, place } : { file: item.file });
  } catch (error) {
    app.fail(error);
    return;
  }
  if (place) await scanFolder(backups.scan.folder);
  await loadBackups();
}

// A backup is a row: when, what kind, where it is, and on the right what can be done with it. `place` is the token
// of a scanned folder (then there is no 삭제 here).
function backupRow(item, { place = null, restoreRunning = false, checking = [] } = {}) {
  const key = `${place ? "scan-" : ""}${item.file}`, name = `${backupName(item)} ${when(item.created_at)} 백업`;
  const running = checking.includes(item.file);
  return h("li", { class: "bk-row" },
    h("div", { class: "bk-info" },
      h("p", { class: "bk-line" }, h("b", { class: "num" }, when(item.created_at)),
        h("span", { class: item.kind === "upgrade" ? "chip info" : "chip" }, KINDS[item.kind] || item.kind),
        item.where === "local" && h("span", { class: "chip" }, "이 컴퓨터")),
      h("p", { class: "bk-meta num" }, [backupName(item), bytes(item.bytes), item.askdb && `askdb ${item.askdb}`].filter(Boolean).join(" · ")),
      checkLine(item, running)),
    h("div", { class: "bk-acts" },
      btn("검사", () => checkBackup(item, place), { kind: "small", attrs: { disabled: running,
        "aria-label": `${name} 검사`, "data-key": `check-${key}` } }),
      btn("새 프로젝트로 복원…", () => restoreDialog(item, { place }), { kind: "small", attrs: {
        disabled: restoreRunning, "data-key": `restore-${key}` } }),
      !place && (item.kind === "manual" || item.kind === "export") && btn("삭제", () => deleteBackup(item), { kind: "quiet small", attrs: {
        "aria-label": `${name} 삭제`, "data-key": `delete-${item.file}` } })));
}

function backupList(items, options) {
  return [h("ul", { class: "bk-list", "aria-label": "백업 목록", "data-scroll": options.place ? "scanned" : "backups" },
    items.map((item) => backupRow(item, options))),
  h("p", { class: "help" }, CHECK_SAYS)];
}

// --- 백업 폴더 (design §6.1) ----------------------------------------------------------------------

async function saveFolder(body) {
  backups.info = await call(BACKUP_FOLDER, "PUT", body);
  await loadBackups();
}

async function chooseKeep(value) {
  try {
    backups.info = await call(BACKUP_FOLDER, "PUT", { keep: value });
    toast("자동 백업 설정을 바꿨습니다");
  } catch (error) {
    app.fail(error);
  }
  paintBackups();
}

const notMoved = (count) => `지금 있는 백업 ${count}개는 옮기지 않습니다. 이전 폴더에 그대로 있습니다: `;

// 바꾸기…: the field and result of the 저장 위치 dialog, with the purpose "backup".
function folderDialog(info) {
  const field = folderField({ purpose: "backup", label: "백업 폴더", onChange: sync, onEnter: () => yes.click() });
  const yes = h("button", { type: "submit", class: "btn primary", disabled: true }, "저장");
  const dialog = openDialog({
    title: "백업 폴더 바꾸기",
    body: h("div", { class: "stack" },
      h("p", { class: "help" }, notMoved(backups.list?.backups.length ?? 0), h("span", { class: "mono", lang: "en", translate: "no" }, displayText(info.folder))),
      field.node),
    footer: [btn("취소", () => dialog.close()), yes],
    onSubmit: () => busy(yes, async () => {
      await field.ensure();
      if (!field.ready()) return;
      try {
        await saveFolder({ folder: field.value(), keep: info.keep, accept: field.accept() });
      } catch (error) {
        if (error.data?.report) field.show(error.data.report);
        else field.say(callout("crit", h("p", { class: "message" }, error.message)));
        return;
      }
      dialog.close();
      toast("백업 폴더를 바꿨습니다.");
    }),
  });
  function sync() {
    yes.disabled = !field.ready();
  }
}

async function backupDefault(info) {
  const sure = await confirmDialog({ title: "기본으로", ok: "기본으로",
    text: `${notMoved(backups.list?.backups.length ?? 0)}${info.folder}` });
  if (!sure) return;
  try {
    await saveFolder({ folder: null, keep: info.keep });
    toast("백업 폴더를 바꿨습니다.");
  } catch (error) {
    app.fail(error);
  }
}

async function carryNow() {
  try {
    await app.api("/api/backups/carry", "POST", {});
  } catch (error) {
    app.fail(error);
  }
  await loadBackups();
}

function folderBlock(list) {
  const info = backups.info;
  if (!info) return null;
  const carry = list.carry || {};
  const select = h("select", { id: "backup-keep", "data-key": "backup-keep", onchange: (e) => chooseKeep(Number(e.target.value)) },
    KEEPS.map((n) => h("option", { value: String(n) }, String(n))));
  select.value = String(info.keep);
  const waiting = info.spooled || 0;
  return h("div", { class: "bk-folder" },
    h("h3", null, "백업 폴더"),
    pathLine(info.folder, "backup-folder"),
    h("p", { class: "dl-meta", role: "status" }, info.available
      ? `연결됨${typeof info.free === "number" ? ` · 남은 공간 ${bytes(info.free)}` : ""}` : "연결할 수 없음"),
    h("div", { class: "row" },
      btn("바꾸기…", () => folderDialog(info), { attrs: { "data-key": "backup-change" } }),
      info.custom && btn("기본으로", () => backupDefault(info), { attrs: { "data-key": "backup-default" } })),
    h("label", { class: "bk-keep", for: "backup-keep" }, "자동 백업은 최근 ", select, "개를 남깁니다."),
    waiting > 0 && callout("warn", h("p", null, info.available
      ? `이 컴퓨터에 만들어 둔 백업 ${waiting}개가 아직 백업 폴더로 옮겨지지 않았습니다.`
      : `백업 폴더에 연결할 수 없어 이 컴퓨터에 ${waiting}개를 만들어 두었습니다. 연결되면 옮깁니다.`),
    { action: btn("지금 옮기기", () => carryNow(), { kind: "small", attrs: { disabled: !!carry.running, "data-key": "backup-carry" } }) }),
    carry.running && h("p", { class: "help", role: "status" }, "옮기는 중입니다…"),
    info.available && carry.error && h("p", { class: "dl-problem" }, icon("warn"), h("span", null, `옮기지 못했습니다. ${carry.error}`)),
    carry.kept?.length > 0 && h("p", { class: "dl-note" }, icon("info"),
      h("span", null, `이름은 같지만 내용이 다른 파일이 백업 폴더에 있어 ${carry.kept.length}개는 이 컴퓨터에 남겼습니다.`)));
}

// --- 다른 폴더의 백업에서 복원 (design §6.3) ----------------------------------------------------------

async function scanFolder(text) {
  const wanted = (text ?? backups.scanText).trim();
  if (!wanted) return;
  backups.scanning = true;
  backups.scanError = null;
  paintBackups();
  try {
    backups.scan = await app.api("/api/backups/scan", "POST", { folder: wanted });
  } catch (error) {
    backups.scan = null;
    backups.scanError = error;
  }
  backups.scanning = false;
  paintBackups();
  watch();
}

function scanBlock(list) {
  const input = h("input", { type: "text", id: "backup-scan", value: backups.scanText, autocomplete: "off", spellcheck: "false",
    "data-key": "backup-scan", oninput: (e) => { backups.scanText = e.target.value; },
    onkeydown: (e) => { if (e.key === "Enter") { e.preventDefault(); scanFolder(); } } });
  const { scan } = backups;
  return h("div", { class: "bk-scan" },
    h("h3", null, "다른 폴더의 백업에서 복원"),
    h("div", { class: "field" }, h("label", { for: "backup-scan" }, "백업 파일이 있는 폴더"),
      h("div", { class: "dl-inline" }, input,
        pickButtons({ kind: "folder", key: "backup-scan", title: "백업 파일이 있는 폴더", initial: () => backups.scanText,
          onPick: (path) => { backups.scanText = path; scanFolder(path); } }),
        btn("찾기", () => scanFolder(), { attrs: { disabled: backups.scanning, "data-key": "backup-scan-go" } }))),
    backups.scanning && h("p", { class: "help", role: "status" }, "찾는 중…"),
    backups.scanError && callout("crit", h("p", { class: "message" }, backups.scanError.message)),
    scan && h("p", { class: "dl-meta" }, pathText(scan.folder, { key: "backup-scan-folder", reveal: "folder" })),
    scan && (scan.backups.length
      ? backupList(scan.backups, { place: scan.place, restoreRunning: !!list.restore.running, checking: scan.checking || [] })
      : h("p", { class: "help", role: "status" }, NO_BACKUPS_HERE)));
}

function paintBackups() {
  const shown = app.FEATURES.backup && !!app.state.id;
  secs.backup.el.hidden = !shown;
  if (!shown) secs.backup.link.hidden = true;
  if (!shown) return;
  const { list, run, every, error } = backups;
  if (!list || backups.id !== app.state.id) {
    fill(backupCard, error ? [errorCallout(error, "백업 정보를 불러오지 못했습니다."),
      h("div", { class: "row" }, btn("다시 시도", loadBackups))] : skeleton());
    return;
  }
  const restore = list.restore;
  const select = h("select", { id: "backup-every", "data-key": "backup-every",
    onchange: (e) => chooseEvery(e.target.value) },
  PERIODS.map(([value, word]) => h("option", { value }, word)));
  select.value = every;
  fill(backupCard,
    folderBlock(list),
    h("div", { class: "row" },
      btn("지금 백업", (e) => busy(e.currentTarget, makeBackup), { attrs: { disabled: run.running, "data-key": "backup-now" } }),
      h("label", { class: "check" },
        h("input", { type: "checkbox", checked: backups.withReports, "data-key": "backup-reports",
          onchange: (e) => { backups.withReports = e.target.checked; } }),
        h("span", null, "리포트 파일 포함")),
      h("label", { class: "check" },
        h("input", { type: "checkbox", checked: backups.withSettings, "data-key": "backup-settings",
          onchange: (e) => { backups.withSettings = e.target.checked; } }),
        h("span", null, "설정 포함 (따로 한 파일, API 키 제외)"))),
    h("div", { class: "row" },
      btn("다른 PC로 내보내기…", () => exportDialog(), { attrs: { "data-key": "backup-export" } })),
    run.running && h("p", { class: "help", role: "status" }, "백업하는 중입니다…"),
    run.error && callout("crit", h("p", { class: "message" }, `백업하지 못했습니다. ${run.error}`)),
    error && errorCallout(error),
    h("div", { class: "field" }, h("label", { for: "backup-every" }, "자동 백업"), select,
      h("p", { class: "help" }, "자동 백업은 askdb가 켜져 있고 이 프로젝트가 쉬고 있을 때 만듭니다.")),
    restore.running && h("p", { class: "help", role: "status" }, `${restore.title || restore.name} 으로 복원하는 중입니다…`),
    restore.error && callout("crit", h("p", { class: "message" }, `복원하지 못했습니다. ${restore.error}`)),
    backups.restored && callout("good", h("p", null, `${app.projectName(backups.restored)}: ${backups.folders > 0 ? IMPORTED(backups.folders) : RESTORED}`), {
      role: "status",
      action: [backups.folders > 0 && btn("자료 폴더 연결", () => repointDialog(app.base(backups.restored)),
        { kind: "small", attrs: { "data-key": "connect-restored" } }),
      btn("열기", () => app.go(null, backups.restored), { kind: "small", attrs: { "data-key": "open-restored" } })] }),
    list.backups.length
      ? backupList(list.backups, { restoreRunning: !!restore.running, checking: list.checking || [] })
      : h("p", { class: "help" }, "아직 백업이 없습니다."),
    scanBlock(list));
  holdFocus();
}

// --- 대화 세션 유지 (askdb/keepsession.py): saved at once, apart from the connection's draft ----------

const IDLE = [[10, "10분"], [30, "30분"], [60, "1시간"], [180, "3시간"], [0, "안 함"]];
let kept = null, sessionTimer = null, sessionError = "";

async function loadSessions() {
  clearTimeout(sessionTimer);
  try {
    kept = await app.api("/api/settings/sessions");
  } catch (error) {
    if (!kept) fill(sessions, errorCallout(error, loadSessions));
    return;
  }
  paintSessions();
  // the live line: looked at again while this screen is open and a server is kept
  if (kept.pool.count && app.state.view === "settings") sessionTimer = setTimeout(loadSessions, 5000);
}

async function sessionChange(work) {
  sessionError = "";
  try {
    await work();
  } catch (error) {
    sessionError = error.message;
  }
  await loadSessions();
}

const saveSession = (change) => sessionChange(() => app.api("/api/settings", "PUT", { keep_session: change }));

function paintSessions() {
  if (!kept) return;
  if (sessions.contains(document.activeElement) && ["INPUT", "SELECT"].includes(document.activeElement.tagName)) return;
  const set = kept.setting;
  const number = (name, label, min, max) => h("div", { class: "field" }, h("label", { for: `session-${name}` }, label),
    h("input", { type: "number", class: "input", id: `session-${name}`, "data-key": `session-${name}`, min: String(min),
      max: String(max), step: "1", inputmode: "numeric", value: String(set[name]),
      onchange: (e) => { e.target.blur(); saveSession({ [name]: Number(e.target.value) }); } }));
  const idle = h("select", { id: "session-idle", "data-key": "session-idle",
    onchange: (e) => { e.target.blur(); saveSession({ idle_min: Number(e.target.value) }); } },
  IDLE.map(([value, word]) => h("option", { value: String(value) }, word)));
  idle.value = String(set.idle_min);
  fill(sessions,
    switchControl({ label: "대화 세션 유지", checked: set.on, key: "keep-session", describedby: "keep-session-help",
      onchange: (next) => saveSession({ on: next }) }),
    h("p", { class: "help", id: "keep-session-help" },
      `대화 하나, 노트 하나, 깊이 조사 하나마다 AI 프로그램의 대화를 이어 씁니다. 다음 질문에는 새 내용만 보내 더 빠릅니다. 대화 기록은 AI 프로그램이 자기 폴더(~/.claude, ~/.codex, OpenCode 데이터 폴더)에 저장하며 업무 자료가 들어 있습니다. askdb는 이 기록을 백업·내보내기·공유에 넣지 않고, 대화를 지우면 함께 지우며, ${num(set.days)}일 뒤 지웁니다.`),
    sessionError && h("p", { class: "error", role: "alert" }, sessionError),
    h("div", { class: "row" }, h("p", { class: "grow num", "data-key": "session-count" }, `저장된 세션 ${num(kept.count)}개`),
      btn("지우기", async (e) => {
        const button = e.currentTarget;
        if (!await confirmDialog({ title: "저장된 세션 지우기", ok: "지우기", danger: true,
          text: "AI 프로그램 폴더의 대화 기록을 지웁니다. 다음 질문은 새 세션으로 시작합니다." })) return;
        await busy(button, () => sessionChange(async () => {
          const done = (await app.api("/api/settings/sessions/clear", "POST")).cleared;
          toast(done.missing ? `지웠습니다. 기록 파일을 찾지 못한 세션이 ${num(done.missing)}개 있습니다.` : "저장된 세션을 지웠습니다");
        }));
      }, { kind: "small", attrs: { "data-key": "session-clear", disabled: !kept.count } })),
    number("servers", "켜 둘 세션 서버 수", 1, 20),
    h("div", { class: "field" }, h("label", { for: "session-idle" }, "놀면 종료"), idle),
    number("memory_mb", "메모리 한도 (MB)", 512, 65536),
    h("div", { class: "row" }, h("p", { class: "grow num", "data-key": "session-live" },
      `켜 둔 세션 ${num(kept.pool.count)}개 · 약 ${num(kept.pool.mb)} MB`),
      btn("모두 종료", (e) => busy(e.currentTarget, () => sessionChange(
        () => app.api("/api/settings/sessions/stop", "POST"))), { kind: "small",
        attrs: { "data-key": "session-stop", disabled: !kept.pool.count } })),
    h("p", { class: "help" }, "세션 서버가 꺼져도 잃는 것은 없습니다. 다음 질문은 지금까지의 대화를 담아 새 세션으로 시작합니다."),
    h("p", { class: "help" }, "서버 설정은 세션마다 프로그램을 켜 두는 OpenCode에만 해당합니다. Claude Code와 Codex는 켜 두는 프로그램이 없습니다."));
}
