// Outlook 데이터 파일(.pst/.ost): 읽을 폴더와 기간 고르기 (mailbox.py scope_of), 사본 옵션, 자세히.
import { h, num, summary } from "./ui.js";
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
  let dirty = false;
  const rows = folders.map((f) => {
    const box = h("input", { type: "checkbox", "data-key": `${key}-folder`, "data-path": f.path });
    box.checked = chosen ? chosen.some((c) => under(f.path, c)) : !(start?.skip_trash && f.trash);
    const depth = Math.min(5, f.path.split("/").length - 1);
    const label = h("label", { class: `check mail-folder depth-${depth}` }, box,
      h("span", null, f.path.split("/").pop()), h("span", { class: "muted num" }, f.count === null ? "?" : `${num(f.count)}통`),
      f.trash ? h("span", { class: "chip" }, "제외 권장") : null);
    return { f, box, label };
  });
  // A folder takes its subfolders along: checking it checks them, unchecking one unchecks the folders above.
  for (const row of rows) {
    row.box.addEventListener("change", () => {
      dirty = true;
      for (const other of rows) {
        if (row.box.checked && other !== row && under(other.f.path, row.f.path)) other.box.checked = true;
        if (!row.box.checked && other !== row && under(row.f.path, other.f.path)) other.box.checked = false;
      }
      paintEstimate();
    });
  }
  const period = h("select", { "data-key": `${key}-period` },
    ...PERIODS.map(([months, text]) => h("option", { value: String(months) }, text)),
    start?.since ? h("option", { value: "since" }, `${start.since} 이후`) : null);
  period.value = start?.months ? String(start.months) : start?.since ? "since" : "0";
  if (!period.value) period.value = "0";
  period.addEventListener("change", () => { dirty = true; paintEstimate(); });
  const copyBox = h("input", { type: "checkbox", "data-key": `${key}-copy` });
  copyBox.checked = !!copy && !!found.copy_allowed;
  copyBox.addEventListener("change", () => { dirty = true; });
  const estimate = h("p", { class: "small num", "aria-live": "polite" });

  function picked() {
    return rows.filter((r) => r.box.checked && !rows.some((o) => o !== r && o.box.checked && under(r.f.path, o.f.path) && r.f.path !== o.f.path));
  }
  function currentScope() {
    const months = period.value === "since" ? null : Number(period.value) || null;
    const since = period.value === "since" ? start.since : null;
    const all = rows.every((r) => r.box.checked);
    const allButTrash = rows.every((r) => r.box.checked === !r.f.trash) && rows.some((r) => r.f.trash);
    const list = all || allButTrash || found.more ? null : picked().map((r) => r.f.path);
    return { folders: list, months, since, skip_trash: allButTrash };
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
    rows.length ? h("fieldset", { class: "mail-folders" }, h("legend", null, "읽을 폴더"), ...rows.map((r) => r.label)) : null,
    found.more ? h("p", { class: "small muted" }, "폴더가 많아 일부만 보입니다. 고르지 않으면 모든 폴더를 읽습니다.") : null,
    h("label", { class: "field" }, h("span", null, "기간"), period),
    estimate,
    found.copy_allowed ? h("label", { class: "check" }, copyBox,
      h("span", null, `Outlook이 쓰는 중이면 사본(${upload.bytes(found.size)})을 만들어 읽기 (같은 크기의 빈 공간이 필요하고, 동기화가 끝나면 지웁니다)`)) : null);
  return { element, scope: currentScope, copy: () => copyBox.checked && !!found.copy_allowed, dirty: () => dirty };
}
