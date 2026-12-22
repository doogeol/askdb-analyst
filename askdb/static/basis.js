// The 근거 panel of an answer (design-ask-dashboard §A1): how old the data was, the tables the answer
// read, the documents it was given, and, with 고급 기능 표시, its SQL. One panel, filled when first opened.
import { h, fill, btn, summary, num, seconds, withDiagnosis } from "./ui.js";
import * as keywords from "./keywords.js";
import { block as perfBlock } from "./perfline.js";
import { claimsSection } from "./spectrust.js";
import { answeredBy, switchedFrom } from "./connections.js";
import { noticeLine as koguardNotice } from "./koguard.js";
import { basisSections } from "./extensions.js";
import { basisLines as visualPlanLines, hasPlan } from "./visualplan.js";
import { WORDS as VISUAL_WORDS } from "./visuals.js";

export const timeText = (iso) => String(iso || "").slice(0, 16).replace("T", " ");

// Whether there is anything for the panel to hold. `parts.sql` is false while 고급 기능 표시 is off.
// Pages the answer read live (`basis.live`, design-live-web §9): the ones that were read, or with `all` every line.
export const livePages = (entry, all = false) => (Array.isArray(entry.basis?.live) ? entry.basis.live : [])
  .filter((line) => (all || line.state === "ok") && (all || !line.kind || line.kind === "page")).length;

// An answer of 일반 대화 always has one line to say (with or without data), so the 근거 button is there.
export const PLAIN_NONE = "일반 대화 — 자료 없이 답함";
export const PLAIN_LOOKUP = "일반 대화 — 자료를 찾아보고 답함";
const plainOnly = (entry) => entry.mode === "plain" && !entry.lookup;

// 답 방식 of an answer (entry.mode_info): "자동 → 깊게" under the answer, "자동(깊게)" in the panel.
const RAN = { light: "가볍게", normal: "보통", deep: "깊게" };
const FIXED = { light: "가벼운", normal: "보통", deep: "깊은" };
export const autoLabel = (info) => `자동 → ${RAN[info?.mode] || "보통"}`;

export function modeLine(info) {
  if (!info || !FIXED[info.mode]) return "";
  const n = (key) => (Number.isFinite(info[key]) ? info[key] : 0);
  return [`모드: ${info.asked === "auto" ? `자동(${RAN[info.mode]})` : FIXED[info.mode]}`,
    n("helpers") > 0 && `보조 ${num(n("helpers"))}`, n("failed") > 0 && `보조 ${num(n("failed"))}개 실패`,
    n("calls") > 0 && `모델 호출 ${num(n("calls"))}회`, seconds(Math.round(n("seconds")))].filter(Boolean).join(" · ");
}

export const has = (entry, parts) => !!(entry.assumptions?.length || entry.clarification || entry.mode_info?.helpers > 0 || entry.mode === "plain" || entry.connection || entry.compat || entry.basis?.live?.length || entry.basis || entry.visuals || hasPlan(entry) || parts.documents.length
  || (parts.sql && (entry.sql || entry.queries?.length)) || parts.tokens || entry.artifact || entry.timing?.line || entry.timing?.time_split || entry.trust
  || (entry.sql && !entry.error) || !!entry.koguard?.notice
  || entry.ext_calls?.length || entry.skills_applied?.length || entry.peer_used?.length);

function tableRow(table) {
  const name = `${table.schema}.${table.table}`;
  const rows = typeof table.rows === "number" ? `${num(table.rows)}행` : null;
  return h("li", { class: "basis-table" },
    h("code", { class: "basis-name", translate: "no" }, name),
    table.name && h("span", { class: "basis-desc" }, table.name),
    h("span", { class: "basis-meta" }, [table.source && `자료 ${table.source}`, rows].filter(Boolean).join(" · ")));
}

function tables(entry) {
  const basis = entry.basis;
  if (!basis) {
    // Errors carry none either, and are not old answers.
    return entry.sql && !entry.error && h("p", { class: "basis-note" }, "이 답은 표 정보를 기록하기 전에 만든 답입니다.");
  }
  if (!basis.tables?.length) {
    return h("p", { class: "basis-note" }, entry.sql ? "읽은 표를 확인하지 못했습니다." : "이 답은 표를 조회하지 않았습니다.");
  }
  return h("ul", { class: "basis-tables" }, basis.tables.map(tableRow));
}

// One line per step: "실시간 · 12:03:44 · address" and its title, "사이트 검색 · '검색어' · 3건 · address",
// or "읽지 못함 · reason · address". The address is text only (selectable): nothing opens or fetches it.
const KINDS = { search: "사이트 검색", sitemap: "사이트맵", find: "모아 둔 페이지에서 찾기" };
// A page whose server HTML had no text, opened in the PC's Edge/Chrome (webrender.DRAWN).
export const DRAWN = "자바스크립트로 그려진 페이지: 브라우저로 열어 읽음";
function liveRow(line) {
  const failed = line.state !== "ok";
  const clock = String(line.at || "").slice(11, 19);
  const kind = KINDS[line.kind];
  const what = kind ? [kind, line.query ? `'${line.query}'` : "", !failed && `${num(line.count || 0)}건`] : [];
  return h("li", { class: "basis-table basis-live", "data-state": failed ? "failed" : "ok", "data-kind": line.kind || "page" },
    failed
      ? h("span", { class: "basis-meta" }, [...what, "읽지 못함"].filter(Boolean).join(" · "),
        line.reason && [" · ", withDiagnosis(line.reason)], line.url && ` · ${line.url}`)
      : h("span", { class: "basis-meta" }, (kind ? [...what, clock, line.url] : ["실시간", clock, line.url]).filter(Boolean).join(" · ")),
    !failed && line.title && h("span", { class: "basis-desc" }, line.title),
    !failed && line.rendered === true && h("span", { class: "basis-desc", "data-key": "live-rendered" }, DRAWN));
}

// "12쪽 읽음 · 검색 3번 · 웹 글 34,000자", and when no page was read, that nothing was found and what was tried.
export function liveSummary(summary) {
  if (!summary || typeof summary !== "object") return "";
  const n = (key) => (Number.isFinite(summary[key]) ? summary[key] : 0);
  return [`${num(n("pages"))}쪽 읽음`, n("searches") && `검색 ${num(n("searches"))}번`, n("sitemaps") && `사이트맵 ${num(n("sitemaps"))}번`,
    n("finds") && `모아 둔 페이지 찾기 ${num(n("finds"))}번`, n("rendered") && `브라우저로 연 쪽 ${num(n("rendered"))}`,
    n("chars") && `웹 글 ${num(n("chars"))}자`].filter(Boolean).join(" · ");
}

const live = (entry) => Array.isArray(entry.basis?.live) && entry.basis.live.length > 0 && [
  entry.basis.live_summary && h("p", { class: "basis-note", "data-key": `live-sum-${entry.id}` }, liveSummary(entry.basis.live_summary)),
  entry.basis.live_summary && !entry.basis.live_summary.found
    && h("p", { class: "basis-note" }, "찾는 페이지를 읽지 못했습니다. 아래가 시도한 것입니다."),
  h("ul", { class: "basis-tables" }, entry.basis.live.map(liveRow))];

// One step of the time: "모델 1회차 3.2초 (입력 1,200 · 출력 300 토큰)". Names it does not know are shown as they are.
const secs = (ms) => (ms < 10_000 ? `${(Math.max(0, ms) / 1000).toFixed(1)}초` : seconds(ms / 1000));
const STEP_KIND = { start: "시작", docs: "문서", model: "모델", tool: "도구", post: "후처리", hook: "후처리",
  persist: "저장", wait: "대기" };
const STEP_NAME = { cli_start: "AI 프로그램 시작", mcp_ready: "조회 도구 연결", schema_digest: "데이터 구조 준비",
  docs_search: "문서 검색", closing: "AI 프로그램의 마무리 글 (기다리지 않음)", report_check: "답의 SQL 다시 실행",
  hooks: "후처리 전체 (나란히)", queued: "차례 기다림", cite: "후처리: 근거 번호", svg: "후처리: 그림",
  basis: "후처리: 근거 표", wiki_chat: "후처리: 위키 제안", trust_hook: "후처리: 근거 검증", shows: "후처리: 보여 주기" };
function stepText(step) {
  const time = secs(Number(step.ms) || 0);
  const turn = /^model_turn_(\d+)$/.exec(step.name || "");
  if (step.kind === "model" && turn) {
    const t = step.tokens;
    return `모델 ${turn[1]}회차 ${time}${t ? ` (입력 ${num(t.in || 0)} · 출력 ${num(t.out || 0)} 토큰)` : ""}`;
  }
  const kind = STEP_KIND[step.kind] || step.kind || "";
  const label = STEP_NAME[step.name] || (step.name && step.name !== step.kind ? `${kind} ${step.name}` : kind);
  const tail = [typeof step.n === "number" && `${num(step.n)}문`,
    step.tokens && `입력 ${num(step.tokens.in || 0)} · 출력 ${num(step.tokens.out || 0)} 토큰`].filter(Boolean).join(" · ");
  return `${label} ${time}${tail ? ` (${tail})` : ""}`;
}

// Elapsed wall time, including the queue. These three measurements are disjoint, unlike parallel worker totals.
const TIME_PARTS = [["model", "AI(LLM)"], ["db", "DB"], ["other", "기타"]];
export function timeSplit(split) {
  if (!split || !TIME_PARTS.every(([key]) => Number.isFinite(split[key]) && split[key] >= 0)) return null;
  const total = split.model + split.db + split.other;
  const track = h("div", { class: "split-track", "aria-hidden": "true" });
  const labels = h("div", { class: "split-labels" });
  for (const [key, name] of TIME_PARTS) {
    const value = split[key];
    const text = value > 0 && value < .1 ? "0.1초 미만" : value < 1 ? `${num(value, 1)}초` : seconds(value);
    const segment = h("span", { class: `split-${key}` });
    segment.style.setProperty("--weight", String(total > 0 ? value / total : 0));
    track.append(segment);
    labels.append(h("span", { class: `split-${key}`, "aria-current": split.current === key ? "step" : null }, `${name} ${text}`));
  }
  return h("div", { class: "time-split", role: "group", "aria-label": "작업별 경과 시간" }, track, labels,
    h("span", { class: "split-help" }, "기타에는 프로그램 처리·검색·웹·대기 시간이 포함됩니다."));
}

// The time line of an answer, opened to its steps. Absent for answers made before it was recorded.
function timing(entry) {
  const found = entry.timing;
  if (!found?.line) return null;
  const steps = Array.isArray(found.steps) ? found.steps : [];
  // 예상 vs 실제 (0.8.10, progress.py) and why the estimate changed on the way
  const expected = found.expected?.line ? h("p", { class: "basis-note" }, found.expected.line) : null;
  const changes = (found.expected?.changes || []).map((c) => h("li", null, `${c.at}초에 예상 ${c.from}초 → ${c.to}초: ${c.reason}`));
  const rows = [steps.map((step) => h("li", null, stepText(step))), changes,
    found.session && h("li", { "data-key": `${entry.id}-session` }, sessionText(found.session))];
  const steplist = (steps.length || changes.length || found.session)
    && h("details", { class: "basis-timing" }, summary("단계별 시간", { "data-key": `${entry.id}-timing` }), h("ul", null, rows));
  // 시간 내역 with its numbers (perfline.js) when the answer was timed that way; else the old line.
  if (found.perf?.cats?.length) return h("div", { class: "basis-perf" }, perfBlock(found.perf, { label: "시간 내역" }), expected, steplist);
  if (!steplist) return [h("p", { class: "basis-note" }, found.line), expected];
  return h("details", { class: "basis-timing" }, summary(found.line, { "data-key": `${entry.id}-timing` }), expected, h("ul", null, rows));
}

// 대화 세션 유지: whether this question went on in the chat's kept session.
function sessionText({ state, reason, turn, saved }) {
  if (state !== "resume") return `세션: 새 세션${reason ? ` (${reason})` : ""}`;
  const more = [turn && `${num(turn)}번째`, saved > 0 && `보낸 글 −${num(saved)}자`].filter(Boolean).join(", ");
  return `세션: 이어서${more ? ` (${more})` : ""}`;
}

function section(key, title, ...content) {
  const found = content.flat().filter(Boolean);
  return found.length > 0 && h("section", { class: "basis-sec", "aria-labelledby": key },
    h("h3", { id: key }, title), found);
}

// Which 시각화 note went with the question (askdb/visuals.py), and what of the drawings could not be drawn: how a
// person tells whether a model follows the note.
function visualLine(entry) {
  if (!VISUAL_WORDS[entry.visuals]) return null;
  const check = entry.visual_check || {};
  const failed = Array.isArray(check.failed) ? check.failed.length : 0;
  const more = [check.fixed > 0 && `형식 고침 ${num(check.fixed)}개`, failed > 0 && `그리지 못한 그림 ${num(failed)}개`].filter(Boolean);
  return h("p", { class: "how-tokens" }, `시각화 안내: ${VISUAL_WORDS[entry.visuals]}${more.length ? ` · ${more.join(" · ")}` : ""}`);
}

// The subscribed pages (other PCs' shares) whose excerpts went with the question: names only, and why the answer
// cannot be shared on (askdb/peer_copy.py, `from_peer`).
function peerLines(entry) {
  const used = Array.isArray(entry.peer_used) ? entry.peer_used : [];
  if (!used.length) return null;
  return [h("p", { class: "how-tokens" }, "다른 PC에서 구독한 글을 읽고 답했습니다. 이 답은 공유 링크나 다른 PC 공유로 내보낼 수 없습니다."),
    h("ul", null, used.map((one) => h("li", null, `${one.from} › ${one.title}`)))];
}

// parts: {documents: [nodes], sql: bool, code(text, key), open(sql), tokens: string|null}
export function fillPanel(panel, entry, parts) {
  const queries = parts.sql ? entry.queries || [] : [];
  const sql = parts.sql && entry.sql;
  fill(panel,
    entry.connection && h("p", { class: "basis-conn" }, [answeredBy(entry), switchedFrom(entry)].filter(Boolean).join("\n")),
    entry.mode === "plain" && h("p", { class: "basis-mode" }, plainOnly(entry) ? PLAIN_NONE : PLAIN_LOOKUP),
    // docs/claude-always-run.md: a run in 호환 모드 (arguments the installed program refused, left out)
    typeof entry.compat === "string" && entry.compat && h("p", { class: "basis-compat" }, entry.compat),
    modeLine(entry.mode_info) && h("p", { class: "basis-mode", "data-key": `answer-mode-${entry.id}` }, modeLine(entry.mode_info)),
    entry.basis?.synced_at && h("p", { class: "basis-time" },
      `${entry.basis.live?.length ? "모아 둔 자료 기준" : "자료 기준"} ${timeText(entry.basis.synced_at)}`),
    section(`basis-assumptions-${entry.id}`, "가정", entry.assumptions?.length > 0 &&
      h("ul", null, entry.assumptions.map((a) => h("li", null, keywords.decorate(a))))),
    entry.clarification && section(`basis-history-${entry.id}`, "이전 답변 기록", h("p", null, keywords.decorate(entry.clarification))),
    section(`basis-l-${entry.id}`, "실시간", live(entry)),
    section(`basis-m-${entry.id}`, "시간", timeSplit(entry.timing?.time_split), timing(entry)),
    !plainOnly(entry) && section(`basis-t-${entry.id}`, "표", tables(entry)),
    section(`basis-d-${entry.id}`, "문서", parts.documents),
    basisSections(entry),  // 외부 도구, 적용한 스킬 (extensions.js)
    section(`basis-s-${entry.id}`, "SQL",
      sql && [parts.code(entry.sql, `${entry.id}-sql`),
        h("div", { class: "row" }, btn("SQL 화면에서 열기", () => parts.open(entry.sql), { kind: "small", glyph: "table" }))],
      queries.length > 0 && h("details", { open: !entry.sql },
        summary(`중간 조회 ${num(queries.length)}개`, { "data-key": `${entry.id}-queries` }),
        queries.map((q, i) => parts.code(q, `${entry.id}-q${i}`)))),
    section(`basis-k-${entry.id}`, "언어 점검", koguardNotice(entry)),  // what koguard.py changed, and the original
    section(`basis-p-${entry.id}`, "구독한 자료", peerLines(entry)),
    claimsSection(entry),  // 주장: per-sentence marks of the checks (spectrust.js)
    visualLine(entry),
    visualPlanLines(entry),  // 왜 이 그림이 만들어졌나 (visualplan.js)
    parts.tokens && h("p", { class: "how-tokens" }, parts.tokens),
    // a path on this computer: not part of a page that is printed or saved as PDF to be handed on
    entry.artifact && h("div", { class: "basis-file" }, h("p", { class: "how-tokens" }, "리포트 파일"),
      parts.code(entry.artifact, `${entry.id}-artifact`, "")));
}
