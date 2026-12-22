import { h, btn, openDialog } from "./ui.js";

// Preserve the editor DOM, especially pasted tables and image previews, until the choice is explicit.
export function draftDialog({ title, body, action, submit, save, changed, wide = false, shortcut = "저장" }) {
  let previous;
  const cancel = btn("취소", () => { if (allowClose()) dialog.close(); });
  const keep = btn("계속 편집", resume, { kind: "primary" });
  const question = h("div", { class: "draft-discard", hidden: true },
    h("span", { role: "alert" }, "저장하지 않은 내용을 버릴까요?"),
    btn("버리기", () => dialog.close(), { kind: "danger quiet" }), keep);
  const actions = [action, cancel, submit].filter(Boolean);
  function resume() {
    question.hidden = true;
    for (const button of actions) button.hidden = false;
    body.inert = false;
    (previous?.isConnected ? previous : cancel).focus({ preventScroll: true });
  }
  const pending = () => dialog.form.inert || submit.disabled;
  function allowClose() {
    if (pending()) return false;
    if (!question.hidden) { resume(); return false; }
    if (!changed()) return true;
    previous = document.activeElement;
    body.inert = true;
    for (const button of actions) button.hidden = true;
    question.hidden = false;
    keep.focus();
    return false;
  }
  const dialog = openDialog({ title, wide, body, footer: [...actions, question], guard: allowClose,
    onSubmit: () => { if (question.hidden && !pending()) save(); } });
  dialog.form.addEventListener("keydown", e => {
    if (e.key === "Enter" && !e.isComposing && (e.ctrlKey || e.metaKey) && question.hidden && !pending()) {
      e.preventDefault();
      save();
    }
  });
  submit.title = shortcut + " (Ctrl + Enter / ⌘ + Enter)";
  submit.setAttribute("aria-keyshortcuts", "Control+Enter Meta+Enter");
  return dialog;
}
