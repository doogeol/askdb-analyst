// Trust screens of spec documents (design spec-trust §10).
// claimsSection(entry) -> Node | null   the 주장 section of the 근거 panel (basis.js calls it)
// The page /spec/trust (web_spectrust.py) runs main() below.
// A mark says what the checks found, never that something is true: the label is always
// "기계 검사 N종 통과 · 사람 확인 없음". Everything from the server reaches the page as text.
import { h, fill, btn, callout, switchControl, num } from "./ui.js";
import * as keywords from "./keywords.js";

const MARKS = {
  ok: ["✔", "통과", "good"], part: ["✔", "일부 통과", "good"], warn: ["⚠", "확인 필요", "warn"], bad: ["✘", "근거와 다름", "crit"],
};
const ALIAS = { "✔": "ok", pass: "ok", ok: "ok", partial: "part", "✔(일부)": "part", part: "part",
  "⚠": "warn", warn: "warn", warning: "warn", "✘": "bad", fail: "bad", bad: "bad", fold: "bad" };
export const markOf = (value) => ALIAS[String(value || "").toLowerCase()] || "warn";
const GRADE_CLASS = { A: "good", B: "accent", C: "warn" };
const QUESTION_KINDS = { field: "필드·값", deps: "선행 조건", proc: "순서", term: "뜻", none: "없음" };

const text = (value) => (typeof value === "string" ? value : value == null ? "" : String(value));
const list = (value) => (Array.isArray(value) ? value : []);
const safeHref = (href) => (/^(\/(?![\/\\])|#)/.test(text(href)) ? href : null);  // not //host nor /\host

// Names of the checks that passed, over the claims of an answer.
export function passedKinds(trust) {
  const names = new Set();
  for (const claim of list(trust?.claims)) {
    if (markOf(claim.mark) === "bad") continue;
    for (const name of list(claim.checks)) names.add(text(name));
  }
  return names;
}

export function label(trust) {
  if (typeof trust?.label === "string" && trust.label.includes("사람 확인 없음")) return trust.label;
  const n = Number.isInteger(trust?.checks) ? trust.checks : passedKinds(trust).size;
  return n > 0 ? `기계 검사 ${num(n)}종 통과 · 사람 확인 없음` : "통과한 기계 검사 없음 · 사람 확인 없음";
}

function pageLink(cite) {
  const where = [cite.section && `§${text(cite.section).replace(/^§/, "")}`, cite.page && `${text(cite.page)}쪽`].filter(Boolean).join(" ");
  if (!where) return null;
  const href = safeHref(cite.href);
  return href ? h("a", { class: "trust-page-link", href }, `${where} 열기`) : h("span", { class: "trust-where" }, where);
}

function citeNode(cite) {
  return h("li", { class: "trust-cite" },
    cite.n != null && h("span", { class: "trust-cite-n" }, `[${text(cite.n)}]`), " ",
    pageLink(cite),
    cite.quote && h("blockquote", { class: "trust-quote", translate: "no" }, h("mark", null, text(cite.quote))));
}

export function markChip(mark) {
  const [glyph, word, kind] = MARKS[markOf(mark)];
  return h("span", { class: `chip ${kind} trust-mark` }, h("span", { "aria-hidden": "true" }, glyph), word);
}

function claimNode(claim, i) {
  const reasons = list(claim.reasons).map(text);
  const cites = list(claim.cites);
  return h("li", { class: `trust-claim m-${markOf(claim.mark)}` },
    h("div", { class: "trust-claim-head" }, markChip(claim.mark), h("p", { class: "trust-claim-text" }, keywords.decorate(text(claim.text)))),
    reasons.length > 0 && h("ul", { class: "trust-reasons" }, reasons.map((r) => h("li", null, r))),
    list(claim.checks).length > 0 && h("p", { class: "trust-checks", "aria-label": "통과한 검사" },
      list(claim.checks).map((c) => h("span", { class: "chip edge" }, text(c)))),
    cites.length > 0 && h("details", { class: "trust-more" }, h("summary", null, `근거 ${num(cites.length)}곳`),
      h("ul", { class: "trust-cites" }, cites.map(citeNode))));
}

// The learner-mode switch: one setting per project, kept by the server.
export function learnerSwitch(project, initial = false, onchange) {
  return switchControl({ label: "학습자 모드", checked: initial, key: "learner",
    describedby: "trust-learner-note", onchange: async (on) => {
      const response = await fetch(`/api/projects/${encodeURIComponent(project)}/spec/learner`, { method: "PUT",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({ on }) });
      if (!response.ok) throw new Error("학습자 모드를 바꾸지 못했습니다.");
      onchange?.(on);
    } });
}

export function claimsSection(entry) {
  const trust = entry?.trust;
  if (!trust || typeof trust !== "object") return null;
  const claims = list(trust.claims);
  const id = `trust-c-${text(entry.id)}`;
  const bad = claims.filter((c) => markOf(c.mark) === "bad").length;
  const weak = claims.filter((c) => ["warn", "part"].includes(markOf(c.mark))).length;
  return h("section", { class: "basis-sec trust-sec", "aria-labelledby": id },
    h("h3", { id }, "주장"),
    h("p", { class: "trust-label" }, label(trust)),
    (bad > 0 || weak > 0) && h("p", { class: "basis-note" },
      [weak > 0 && `일부 미확인 ${num(weak)}`, bad > 0 && `근거와 다른 문장 ${num(bad)}`].filter(Boolean).join(" · ")),
    trust.same_model && h("p", { class: "basis-note" }, "같은 모델이 검사"),
    claims.length > 0 ? h("ul", { class: "trust-claims" }, claims.map(claimNode))
      : h("p", { class: "basis-note" }, "검사한 문장이 없습니다."),
    h("p", { class: "basis-note" }, "표시는 '원문에 그 글자가 있고 다른 모델이 뒷받침한다고 본다'는 뜻입니다. 사람이 확인하지 않았습니다."));
}

// --- the report page ----------------------------------------------------------------------------

function itemNode(item) {
  return h("li", { class: "trust-item" },
    h("p", { class: "trust-q" }, text(item.question)),
    h("dl", { class: "trust-dl" },
      item.gold != null && [h("dt", null, "정답"), h("dd", null, text(item.gold))],
      list(item.routes).length > 0 && [h("dt", null, "일치한 길"), h("dd", null, list(item.routes).map(text).join(", "))],
      item.answer != null && [h("dt", null, "답"), h("dd", null, text(item.answer))],
      item.diff && [h("dt", null, "차이"), h("dd", null, text(item.diff))],
      item.page && [h("dt", null, "쪽"), h("dd", null, `${text(item.page)}쪽`)]));
}

function grid(sections) {
  const kinds = [...new Set(sections.flatMap((s) => Object.keys(s.cells || {})))];
  if (!sections.length) return h("p", { class: "basis-note" }, "등급을 잰 절이 없습니다.");
  const head = h("tr", null, h("th", { scope: "col" }, "절"), kinds.map((k) => h("th", { scope: "col" }, QUESTION_KINDS[k] || k)));
  const body = sections.map((s) => h("tr", null, h("th", { scope: "row" }, `${text(s.id)} ${text(s.title)}`),
    kinds.map((k) => {
      const cell = s.cells?.[k];
      if (!cell) return h("td", null, "–");
      const grade = text(cell.grade) || "–";
      const items = list(cell.items);
      return h("td", null, h("span", { class: `chip ${GRADE_CLASS[grade] || ""} trust-grade` }, `등급 ${grade}`),
        items.length > 0 && h("details", { class: "trust-more" }, h("summary", null, `문항 ${num(items.length)}개`),
          h("ul", { class: "trust-items" }, items.map(itemNode))));
    })));
  return h("div", { class: "trust-scroll", tabindex: "0", role: "region", "aria-label": "절과 질문 종류별 등급" },
    h("table", { class: "trust-grid" }, h("thead", null, head), h("tbody", null, body)));
}

const part = (id, title, ...content) => h("section", { class: "trust-part", "aria-labelledby": id }, h("h2", { id }, title), content);

function verifier(v, roles) {
  const rows = Object.entries(v.by_kind || {});
  return part("tr-v", "검증기 성적",
    Number.isInteger(v.planted) ? h("p", null, `심은 오류 ${num(v.planted)}개 중 ${num(v.caught ?? 0)}개 잡음`
      + (typeof v.false_alarm === "number" ? ` · 헛경보 ${Math.round(v.false_alarm * 100)}%` : "")) : h("p", { class: "basis-note" }, "아직 재지 않았습니다."),
    rows.length > 0 && h("ul", { class: "trust-plain" }, rows.map(([k, r]) => h("li", null, `${k}: ${num(r.caught ?? 0)}/${num(r.planted ?? 0)}`))),
    roles && Object.keys(roles).length > 0 && h("p", null, [roles.answer && `답 모델 ${text(roles.answer)}`, roles.judge && `판정 모델 ${text(roles.judge)}`,
      roles.independence && `독립성: ${text(roles.independence)}`].filter(Boolean).join(" · ")));
}

export function renderReport(root, report, project) {
  const doc = report.doc || {};
  const done = report.ran;
  fill(root,
    h("header", { class: "trust-head" },
      h("h1", null, "신뢰 보고서"),
      h("p", { class: "trust-doc", translate: "no" }, `${text(doc.source)} · ${text(doc.path)}`),
      h("p", { class: "trust-headline" }, done ? text(report.headline) : "아직 자동 시험을 하지 않았습니다 · 사람 확인 없음"),
      h("div", { class: "trust-tools" },
        learnerSwitch(project, report.learner),
        h("p", { class: "basis-note", id: "trust-learner-note" }, "켜면 사실 칸을 먼저 보이고 검사를 통과하지 못한 설명은 접습니다."))),
    callout("info", "등급은 자동으로 만든 조회·근거 질문에서 잰 값입니다. 해석의 옳음을 약속하지 않습니다.", { glyph: null }),
    done && part("tr-g", "절 × 질문 종류", grid(list(report.sections))),
    done && part("tr-u", `미해결 ${num(list(report.unresolved).length)}건`,
      list(report.unresolved).length === 0 ? h("p", { class: "basis-note" }, "없습니다.")
        : h("ul", { class: "trust-items" }, report.unresolved.map((u) => h("li", { class: "trust-item" },
          h("p", { class: "trust-q" }, text(u.question || u.key)),
          h("ul", { class: "trust-cites" }, list(u.readings).map((r) => h("li", { class: "trust-cite" },
            h("strong", null, text(r.route)), ` ${text(r.answer)}`, r.page && ` (${text(r.page)}쪽)`,
            r.quote && h("blockquote", { class: "trust-quote", translate: "no" }, text(r.quote))))))))),
    done && part("tr-c", `모순 ${num(list(report.conflicts).length)}건`,
      list(report.conflicts).length === 0 ? h("p", { class: "basis-note" }, "없습니다.")
        : h("ul", { class: "trust-items" }, report.conflicts.map((c) => h("li", { class: "trust-item" }, text(c.key), ": ", text(c.a), " ↔ ", text(c.b), c.page && ` (${text(c.page)}쪽)`)))),
    done && verifier(report.verifier || {}, report.roles),
    done && Object.keys(report.previous || {}).length > 0 && part("tr-p", "지난 실행과의 차이", h("p", null, text(report.previous.summary || ""))),
    h("div", { class: "row" }, btn("자동 시험 실행", () => {}, { attrs: { "aria-disabled": "true", title: "견적을 먼저 보여 준 뒤 실행합니다" } }),
      h("span", { class: "basis-note" }, text(report.estimate) || "견적은 실행 전에 보입니다.")));
}

async function main() {
  const root = document.getElementById("trust-main");
  const params = new URLSearchParams(location.search);
  const project = params.get("project") || "", doc = params.get("doc") || "";
  if (!project || !doc) return fill(root, callout("crit", "자료를 알 수 없습니다. 자료 목록에서 다시 여세요.", { glyph: null }));
  try {
    const base = `/api/projects/${encodeURIComponent(project)}/spec`;
    const [report, learner] = await Promise.all([
      fetch(`${base}/trust?doc=${encodeURIComponent(doc)}`).then((r) => r.ok ? r.json() : Promise.reject(new Error("보고서를 읽지 못했습니다."))),
      fetch(`${base}/learner`).then((r) => r.json()).catch(() => ({}))]);
    renderReport(root, { ...report, learner: learner.on === true }, project);
  } catch (error) {
    fill(root, callout("crit", error.message || "보고서를 읽지 못했습니다.", { glyph: null }));
  }
}

if (document.body?.classList.contains("trust-page")) main();
