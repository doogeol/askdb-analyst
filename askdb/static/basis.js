// The 근거 panel of an answer (design-ask-dashboard §A1): how old the data was, the tables the answer
// read, the documents it was given, and, with 고급 기능 표시, its SQL. One panel, filled when first opened.
import { h, fill, btn, summary, num } from "./ui.js";

export const timeText = (iso) => String(iso || "").slice(0, 16).replace("T", " ");

// Whether there is anything for the panel to hold. `parts.sql` is false while 고급 기능 표시 is off.
export const has = (entry, parts) => !!(entry.basis || parts.documents.length
  || (parts.sql && (entry.sql || entry.queries?.length)) || parts.tokens || entry.artifact
  || (entry.sql && !entry.error));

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

function section(key, title, ...content) {
  const found = content.flat().filter(Boolean);
  return found.length > 0 && h("section", { class: "basis-sec", "aria-labelledby": key },
    h("h3", { id: key }, title), found);
}

// parts: {documents: [nodes], sql: bool, code(text, key), open(sql), tokens: string|null}
export function fillPanel(panel, entry, parts) {
  const queries = parts.sql ? entry.queries || [] : [];
  const sql = parts.sql && entry.sql;
  fill(panel,
    entry.basis?.synced_at && h("p", { class: "basis-time" }, `자료 기준 ${timeText(entry.basis.synced_at)}`),
    section(`basis-t-${entry.id}`, "표", tables(entry)),
    section(`basis-d-${entry.id}`, "문서", parts.documents),
    section(`basis-s-${entry.id}`, "SQL",
      sql && [parts.code(entry.sql, `${entry.id}-sql`),
        h("div", { class: "row" }, btn("SQL 화면에서 열기", () => parts.open(entry.sql), { kind: "small", glyph: "table" }))],
      queries.length > 0 && h("details", { open: !entry.sql },
        summary(`중간 조회 ${num(queries.length)}개`, { "data-key": `${entry.id}-queries` }),
        queries.map((q, i) => parts.code(q, `${entry.id}-q${i}`)))),
    parts.tokens && h("p", { class: "how-tokens" }, parts.tokens),
    // a path on this computer: not part of a page that is printed or saved as PDF to be handed on
    entry.artifact && h("div", { class: "basis-file" }, h("p", { class: "how-tokens" }, "리포트 파일"),
      parts.code(entry.artifact, `${entry.id}-artifact`, "")));
}
