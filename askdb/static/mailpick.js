// Outlook 데이터 파일(.pst/.ost): 읽을 폴더와 기간 고르기 (mailbox.py scope_of), 사본 옵션, 자세히.
import { h, btn, num, summary } from "./ui.js";
import * as upload from "./upload.js";

const PERIODS = [[3, "최근 3개월"], [6, "최근 6개월"], [12, "최근 12개월"], [24, "최근 2년"], [36, "최근 3년"], [0, "전체 기간"]];

// The Windows error number and the path, folded away (pst_open.Blocked.detail).
export function detailBox(detail, key) {
  if (!detail) return null;
  return h("details", { class: "mail-detail", "data-key": key }, summary("자세히"), h("p", { class: "small num" }, detail));
}

// What a scope reads, in words: 폴더 n개 · 최근 12개월.
export function scopeWords(scope) {
  if (!scope) return "";
  const parts = [Array.isArray(scope.folders) ? `폴더 ${num(scope.folders.length)}개` : "모든 폴더",
    scope.skip_trash && "지운 편지함·정크 제외",
    scope.months ? (PERIODS.find(([m]) => m === scope.months)?.[1] || `최근 ${num(scope.months)}개월`)
      : scope.since ? `${scope.since} 이후` : "전체 기간"];
  return parts.filter(Boolean).join(" · ");
}

// found: the answer of POST /sources/mailbox-check. Returns { element, scope(), copy(), dirty() }.
export function mailPicker(found, { scope = null, copy = false, key = "mail" } = {}) {
  const start = scope || found.default_scope || null;
  const folders = found.folders || [];
  const chosen = start && Array.isArray(start.folders) ? start.folders : null;
  const under = (path, parent) => path === parent || path.startsWith(`${parent}/`);
  let dirty = false, pickedFolders = false;
  const rows = folders.map((f) => {
    const box = h("input", { type: "checkbox", "data-key": `${key}-folder`, "data-path": f.path });
    box.checked = chosen ? chosen.some((c) => start.exact ? f.path === c : under(f.path, c)) : !(start?.skip_trash && f.trash);
    const depth = Math.min(5, f.path.split("/").length - 1);
    const label = h("label", { class: `check mail-folder depth-${depth}` }, box,
      h("span", null, f.path.split("/").pop()), h("span", { class: "muted num" }, f.count === null ? "?" : `${num(f.count)}통`),
      f.trash ? h("span", { class: "chip" }, "제외 권장") : null);
    return { f, box, label };
  });
  for (const row of rows) {
    row.box.addEventListener("change", () => {
      dirty = true;
      pickedFolders = true;
      paintEstimate();
    });
  }
  const period = h("select", { "data-key": `${key}-period` },
    ...PERIODS.map(([months, text]) => h("option", { value: String(months) }, text)),
    h("option", { value: "since" }, "이 날짜부터"));
  const since = h("input", { type: "date", "aria-label": "읽기 시작일", "data-key": `${key}-since` });
  since.value = start?.since || "";
  period.value = start?.months ? String(start.months) : start?.since ? "since" : "0";
  if (!period.value) period.value = "0";
  since.hidden = period.value !== "since";
  period.addEventListener("change", () => { dirty = true; since.hidden = period.value !== "since"; paintEstimate(); });
  since.addEventListener("change", () => { dirty = true; });
  const copyBox = h("input", { type: "checkbox", "data-key": `${key}-copy` });
  copyBox.checked = !!copy && !!found.copy_allowed;
  copyBox.addEventListener("change", () => { dirty = true; });
  const estimate = h("p", { class: "small num", "aria-live": "polite" });

  function currentScope() {
    const months = period.value === "since" ? null : Number(period.value) || null;
    const date = period.value === "since" ? since.value : null;
    if (period.value === "since" && !date) throw new Error("읽기 시작일을 고르세요.");
    const list = pickedFolders ? rows.filter((r) => r.box.checked).map((r) => r.f.path) : chosen;
    if (list && !list.length) throw new Error("읽을 메일 폴더를 하나 이상 고르세요.");
    return { folders: list, months, since: date, skip_trash: !pickedFolders && !!start?.skip_trash,
      exact: pickedFolders || !!start?.exact };
  }
  function paintEstimate() {
    const total = found.total || 0;
    const mails = rows.filter((r) => r.box.checked).reduce((sum, r) => sum + (r.f.count || 0), 0);
    const share = total ? mails / total : 1;
    const [low, high] = (found.estimate || [0, 0]).map((s) => Math.max(1, Math.round((s * share) / 60)));
    estimate.textContent = `고른 폴더의 메일 ${num(mails)}통 (전체 ${num(total)}통) · 첫 동기화 예상 ${num(low)}~${num(high)}분`
      + (period.value !== "0" ? " · 기간 밖의 메일은 읽지 않아 더 짧아집니다" : "");
  }
  paintEstimate();
  const element = h("div", { class: "stack mail-pick", "data-key": `${key}-pick` },
    found.big_note ? h("p", null, h("strong", null, found.big_note)) : null,
    rows.length ? h("fieldset", { class: "mail-folders" }, h("legend", null, "읽을 폴더"),
      h("div", { class: "row" }, ...[[true, "표시된 폴더 모두 선택"], [false, "선택 해제"]].map(([checked, label]) =>
        btn(label, () => { for (const row of rows) row.box.checked = checked; pickedFolders = dirty = true; paintEstimate(); },
          { kind: "small" }))), ...rows.map((r) => r.label)) : null,
    found.more ? h("p", { class: "small muted" }, "폴더 목록의 일부만 표시됩니다. 선택을 바꾸면 직접 체크한 폴더만 읽습니다.") : null,
    h("label", { class: "field" }, h("span", null, "기간"), period), since,
    estimate,
    found.copy_allowed ? h("label", { class: "check" }, copyBox,
      h("span", null, `Outlook이 쓰는 중이면 사본(${upload.bytes(found.size)})을 만들어 읽기 (같은 크기의 빈 공간이 필요하고, 동기화가 끝나면 지웁니다)`)) : null);
  return { element, scope: currentScope, copy: () => copyBox.checked && !!found.copy_allowed, dirty: () => dirty };
}
