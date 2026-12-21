// 위키 만들기 한계 (docs/wiki-build-limits.md): the list of what the build can and cannot do, the person's own numbers,
// and the check of the chosen sources before a build. Everything comes from the server (askdb/wiki_build_limits.py)
// and is shown as text; nothing here decides a limit.
import { h, fill, btn, busy, openDialog, callout, errorCallout, skeleton, toast, num, summary } from "./ui.js";

const STATE_WORDS = { read: "읽음", partly: "일부만 읽음", not_read: "읽지 않음", at_risk: "읽지만 주의" };
const STATE_KIND = { read: "good", partly: "warn", not_read: "crit", at_risk: "info" };
const STATE_ORDER = ["not_read", "partly", "at_risk", "read"];
const BASIS_WORDS = { code: "코드", measured: "측정", assumed: "가정" };
const BASIS_HELP = {
  code: "코드의 상수나 코드를 돌려 본 결과입니다.",
  measured: "합성 자료로 잰 값입니다(실제 문서·업무 PC가 아닙니다).",
  assumed: "가정한 값입니다(잰 적이 없습니다).",
};

const base = (app) => `${app.base()}/wiki/limits`;

// --- the check of the sources ------------------------------------------------------------------------------------

function stateChip(state) {
  return h("span", { class: `chip ${STATE_KIND[state] || ""} wl-state`.trim(), "data-state": state }, STATE_WORDS[state] || state);
}

function partsWords(row) {
  if (!row.parts_total) return "";
  return row.parts >= row.parts_total ? `${num(row.parts_total)}부분` : `${num(row.parts)} / ${num(row.parts_total)}부분`;
}

function documentRow(report, row, { onExclude, onAuthoritative }) {
  const words = row.reasons.map((id) => report.reasons?.[id] || id);
  const actions = h("div", { class: "wl-actions" });
  const done = (text) => fill(actions, h("span", { class: "wl-done" }, text));
  const run = (button, work, text) => busy(button, async () => {
    try {
      await work();
      done(text);
    } catch (error) {
      toast(error?.message || "처리하지 못했습니다.");
    }
  });
  if (onExclude && row.state !== "not_read") {
    actions.append(btn("빼기", (event) => run(event.currentTarget, () => onExclude({ source: row.source, path: row.path }), "뺐습니다"),
      { kind: "small", attrs: { "data-key": `wl-exclude-${row.source}/${row.path}`, "aria-label": `${row.path} 빼기` } }));
  }
  if (onAuthoritative && row.reasons.includes("duplicate")) {
    actions.append(btn("기준 자료로", (event) => run(event.currentTarget, () => onAuthoritative(row.source), "기준 자료로 정했습니다"),
      { kind: "small", attrs: { "data-key": `wl-authoritative-${row.source}`, "aria-label": `${row.source}을 기준 자료로` } }));
  }
  return h("li", { class: "wl-doc", "data-state": row.state },
    h("div", { class: "wl-doc-head" }, stateChip(row.state), h("span", { class: "wl-path" }, `${row.source}/${row.path}`)),
    h("p", { class: "wl-reasons" }, words.join(" · ")),
    (row.same_as || partsWords(row)) && h("p", { class: "wl-meta" }, [row.same_as && `같은 내용: ${row.same_as}`, partsWords(row)].filter(Boolean).join(" · ")),
    actions.children.length ? actions : null);
}

// The counts per state and, under 자세히, the documents with their reasons. `report` is what POST .../wiki/limits/check
// answers. `onExclude({source, path})` and `onAuthoritative(source)` may return a promise.
export function sourceCheck(app, report, { onExclude, onAuthoritative } = {}) {
  const summaryOf = report.summary || {};
  const chips = STATE_ORDER.map((state) => h("li", { class: "wl-count", "data-state": state },
    stateChip(state), h("span", { class: "wl-number" }, num(summaryOf[state] || 0))));
  const rows = report.documents || [];
  const list = rows.length
    ? h("ul", { class: "wl-docs" }, rows.map((row) => documentRow(report, row, { onExclude, onAuthoritative })))
    : h("p", { class: "help" }, "주의할 문서가 없습니다.");
  const cap = summaryOf.cap ? `문서 하나에서 ${num(summaryOf.cap)}부분까지 읽습니다.` : "";
  const more = report.more > 0 ? h("p", { class: "help" }, `외 ${num(report.more)}개는 목록에 싣지 않았습니다. 위 숫자에는 들어 있습니다.`) : null;
  return h("section", { class: "wl-check", "aria-label": "자료 점검" },
    h("p", { class: "wl-lead" }, `고른 자료의 파일 ${num(summaryOf.documents || 0)}개를 살펴봤습니다. ${cap}`.trim()),
    h("ul", { class: "wl-counts" }, chips),
    summaryOf.pictures ? h("p", { class: "help" }, `그림·사진 ${num(summaryOf.pictures)}개는 위키가 읽지 않습니다.`) : null,
    h("details", { class: "wl-more" }, summary("자세히"), list, more));
}

// --- the dialog --------------------------------------------------------------------------------------------------

function basisChip(basis) {
  return h("span", { class: `chip edge wl-basis`, title: BASIS_HELP[basis] || "", "data-basis": basis }, BASIS_WORDS[basis] || basis);
}

function groupTable(group, rows) {
  const head = ["한계", "값", "넘으면 무슨 일이 생기나", "피하는 방법", "확인"];
  return h("section", { class: "wl-group", "aria-labelledby": `wl-g-${group.id}` },
    h("h3", { id: `wl-g-${group.id}` }, group.name),
    h("div", { class: "wl-scroll", tabindex: "0", role: "region", "aria-label": group.name + " 표", "data-keyscroll": "" },
      h("table", { class: "wl-table" },
        h("thead", null, h("tr", null, head.map((name) => h("th", { scope: "col" }, name)))),
        h("tbody", null, rows.map((row) => h("tr", { "data-id": row.id },
          h("th", { scope: "row", class: "wl-what" }, row.what),
          h("td", { class: "wl-value" }, row.value),
          h("td", null, row.over),
          h("td", null, row.avoid),
          h("td", null, basisChip(row.basis))))))));
}

function mineBlock(mine) {
  if (!mine) return callout("info", "자료를 동기화하면 이 자리에 내 자료의 숫자가 나옵니다.", { head: "내 자료" });
  return callout("info", h("ul", { class: "wl-mine" }, (mine.lines || []).map((line) => h("li", null, line))), { head: "내 자료" });
}

export function openLimits(app, { sources } = {}) {
  const body = h("div", { class: "wl-body stack" }, skeleton());
  const checked = h("div", { class: "wl-checked" });
  const dialog = openDialog({
    title: "위키 만들기 한계", wide: true, cls: "wl-dialog", body,
    footer: btn("닫기", () => dialog.close(), { kind: "primary" }),
  });
  async function check(button) {
    await busy(button, async () => {
      try {
        const report = await app.api(`${base(app)}/check`, "POST", sources ? { sources } : {});
        fill(checked, sourceCheck(app, report));
      } catch (error) {
        fill(checked, errorCallout(error, "점검하지 못했습니다"));
      }
    });
  }
  (async () => {
    try {
      const found = await app.api(base(app));
      const note = found.measured ? h("p", { class: "help" }, "'측정'은 합성 자료로 잰 값입니다(실제 문서·업무 PC가 아닙니다).") : null;
      fill(body,
        h("p", { class: "help" }, "위키를 만들 때 코드가 실제로 지키는 한계입니다. 값은 코드에서 읽어 옵니다."),
        mineBlock(found.mine),
        h("div", { class: "wl-checkbar" },
          btn("내 자료 점검하기", (event) => check(event.currentTarget), { kind: "small", attrs: { "data-key": "wl-check" } }),
          h("span", { class: "help" }, "모델을 쓰지 않고, 빠지거나 일부만 읽히는 문서를 미리 찾습니다.")),
        checked, note,
        found.groups.map((group) => groupTable(group, found.limits.filter((row) => row.group === group.id))));
    } catch (error) {
      fill(body, errorCallout(error, "한계를 불러오지 못했습니다"));
    }
  })();
  return dialog;
}
