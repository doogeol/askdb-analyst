// Fit (docs/design-responsive.md): the action row of fit.css and its 더보기 button. No imports, so any module may
// use it. Nothing is measured: which controls fold is decided by the box width in CSS, so typing never moves the row.

// Marks the children of `row` with their priority and wires `more` (a <button>, put before `closeOn`).
// primary / secondary: selectors; every other child (not aria-hidden) is tertiary. A child added later is tertiary
// unless it matches. Returns { close }.
export function actionRow(row, { primary = "", secondary = "", more, closeOn } = {}) {
  row.classList.add("arow");
  const mark = () => {
    for (const child of row.children) {
      if (child.getAttribute("aria-hidden") === "true" || child === more) continue;
      const pri = primary && child.matches(primary) ? "1" : secondary && child.matches(secondary) ? "2" : "3";
      if (child.getAttribute("data-pri") !== pri) child.setAttribute("data-pri", pri);
    }
  };
  more.classList.add("arow-more");
  more.setAttribute("data-pri", "1");
  more.setAttribute("aria-expanded", "false");
  if (!more.getAttribute("aria-label")) more.setAttribute("aria-label", "옵션 더보기");
  const word = more.querySelector(".cb-text");
  const open = () => row.hasAttribute("data-open");
  function set(on) {
    row.toggleAttribute("data-open", on);
    more.setAttribute("aria-expanded", String(on));
    more.setAttribute("aria-label", on ? "옵션 접기" : "옵션 더보기");
    more.setAttribute("data-tip", on ? "옵션 접기" : "옵션 더보기");
    if (word) word.textContent = on ? "접기" : "더보기";
  }
  more.addEventListener("click", () => {
    set(!open());
    if (open()) {
      const first = [...row.querySelectorAll(':scope > [data-pri="2"], :scope > [data-pri="3"]')]
        .find((el) => el !== more && el.getClientRects().length && !el.disabled);
      first?.focus();  // and into sight: the composer may scroll
    }
  });
  // Esc in the open row closes it and goes back to 더보기; the view's own Esc (stop the answer) does not see it.
  row.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || !open() || e.defaultPrevented) return;
    if (document.querySelector("#menu:not([hidden]), .pop")) return;  // a chip's own menu closes first
    e.stopPropagation();
    e.preventDefault();
    set(false);
    more.focus({ preventScroll: true });
  });
  closeOn?.addEventListener("click", () => { if (open()) set(false); });
  closeOn ? row.insertBefore(more, closeOn) : row.append(more);
  mark();
  new MutationObserver(mark).observe(row, { childList: true });
  return { close: () => set(false) };
}
