// The layout probe of the fit tests (design-responsive §7.1). Evaluated in the page; returns a list of
// failures, each { kind, what, box, bound }. Nothing on the page is changed.
(() => {
  const TOL = 1;
  // Boxes that scroll sideways on purpose (each with its reason in tests/browser/test_fit_browser.py).
  const SCROLLERS = ".tablewrap, .tb-list, .wk-toolbar, pre, .codebox, .fit-scroll-x, .code, .cmp-scroll, .deck-stage, .pic-row, .tabs-strip, .seg-scroll";
  // Surfaces that are their own boundary.
  const BOUNDS = "dialog, #menu, .pop, #tip, .toast, [data-fit-bound]";
  const INTERACTIVE = "button, a[href], input:not([type=hidden]), select, textarea, summary, [role=button], [role=tab], [role=switch], [role=menuitem], [role=option]";
  const vw = document.documentElement.clientWidth, vh = innerHeight;
  const out = [];
  const name = (el) => {
    let s = el.tagName.toLowerCase();
    if (el.id) s += "#" + el.id;
    const cls = [...el.classList].slice(0, 3).join(".");
    if (cls) s += "." + cls;
    const key = el.getAttribute("data-key");
    if (key) s += `[data-key=${key}]`;
    const text = (el.getAttribute("aria-label") || el.textContent || "").trim().replace(/\s+/g, " ").slice(0, 24);
    return text ? `${s} "${text}"` : s;
  };
  const rect = (r) => [Math.round(r.left), Math.round(r.top), Math.round(r.right), Math.round(r.bottom)];
  const shown = (el) => {
    if (el.closest("[hidden], [inert], [aria-hidden=true]")) return false;
    if (!el.checkVisibility || !el.checkVisibility({ checkOpacity: false, checkVisibilityCSS: true })) return !el.checkVisibility && el.getClientRects().length > 0;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const clips = (s) => /hidden|clip|auto|scroll/.test(s.overflowX + s.overflowY);
  function boundOf(el) {
    for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
      if (p.matches(BOUNDS)) return p;
      if (clips(getComputedStyle(p))) return p;
    }
    return null;
  }
  // An element that is moved off screen on purpose (a closed drawer) is not on the page.
  const parked = (el) => {
    for (let p = el; p && p !== document.body; p = p.parentElement) {
      const s = getComputedStyle(p);
      if (s.visibility === "hidden" || s.opacity === "0") return true;
    }
    return false;
  };

  // 1. the page never scrolls sideways
  const page = Math.max(document.documentElement.scrollWidth, document.body.scrollWidth);
  if (page > vw + TOL) out.push({ kind: "page-scroll-x", what: `scrollWidth ${page} > ${vw}` });

  // 2. every visible control lies inside its boundary and the viewport (sideways); inside a clipping boundary (up/down)
  for (const el of document.querySelectorAll(INTERACTIVE)) {
    if (!shown(el) || parked(el) || el.closest(SCROLLERS)) continue;
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) continue;
    const bound = boundOf(el);
    if (r.left < -TOL || r.right > vw + TOL) {
      // a control scrolled away inside a box that scrolls sideways is reachable
      if (!(bound && /auto|scroll/.test(getComputedStyle(bound).overflowX))) {
        out.push({ kind: "off-viewport-x", what: name(el), box: rect(r) });
        continue;
      }
    }
    if (bound) {
      const b = bound.getBoundingClientRect(), s = getComputedStyle(bound);
      const scrollsX = /auto|scroll/.test(s.overflowX);
      if (!scrollsX && (r.left < b.left - TOL || r.right > b.right + TOL))
        out.push({ kind: "escapes-x", what: name(el), box: rect(r), bound: name(bound) + " " + rect(b) });
      const cutY = /hidden|clip/.test(s.overflowY);
      if (cutY && (r.top < b.top - TOL || r.bottom > b.bottom + TOL) && r.top < b.bottom && r.bottom > b.top)
        out.push({ kind: "cut-y", what: name(el), box: rect(r), bound: name(bound) + " " + rect(b) });
    }
  }

  // 3. floating surfaces stay inside the viewport
  for (const el of document.querySelectorAll("dialog[open], #menu:not([hidden]), .pop, #tip:not([hidden]), .toast")) {
    if (!shown(el)) continue;
    const r = el.getBoundingClientRect();
    if (r.width === 0) continue;
    if (r.left < -TOL || r.top < -TOL || r.right > vw + TOL || r.bottom > vh + TOL)
      out.push({ kind: "surface-off-screen", what: name(el), box: rect(r) });
  }

  // 4. hidden overflow: a box that cuts its content sideways, unless it scrolls on purpose or says what is cut
  for (const el of document.querySelectorAll("body *")) {
    if (el.closest(SCROLLERS) || !shown(el) || parked(el)) continue;
    if (el.scrollWidth <= el.clientWidth + TOL || el.clientWidth <= 1) continue;  // .sr text is 1 px on purpose
    const s = getComputedStyle(el);
    if (!/hidden|clip/.test(s.overflowX)) continue;
    if (s.textOverflow === "ellipsis") {
      const told = (x) => x && (x.title || x.getAttribute("data-tip") || x.getAttribute("aria-label"));
      if (!told(el) && !told(el.closest(INTERACTIVE + ", [title], [data-tip]"))) out.push({ kind: "clipped-silent", what: name(el), box: rect(el.getBoundingClientRect()) });
      continue;
    }
    // a control cut by its box
    const cut = [...el.querySelectorAll(INTERACTIVE)].find((c) => {
      if (!shown(c)) return false;
      const r = c.getBoundingClientRect(), b = el.getBoundingClientRect();
      return r.width > 0 && (r.right > b.right + TOL || r.left < b.left - TOL);
    });
    if (cut) out.push({ kind: "control-cut", what: name(cut), bound: name(el) });
  }

  // 5. the composer: every control of its row inside the box it paints (::before over rows 5-10)
  const composer = [...document.querySelectorAll(".composer")].find(shown);
  if (composer) {
    const parts = [...composer.querySelectorAll(":scope > .composer-chips, :scope > .composer-tray, :scope > .composer-shots, :scope > .composer-box, .mp-row")].filter(shown);
    if (parts.length) {
      const rs = parts.map((p) => p.getBoundingClientRect());
      const box = { left: Math.min(...rs.map((r) => r.left)), top: Math.min(...rs.map((r) => r.top)),
                    right: Math.max(...rs.map((r) => r.right)), bottom: Math.max(...rs.map((r) => r.bottom)) };
      const row = composer.querySelector(".mp-row");
      const scrolls = /auto|scroll/.test(getComputedStyle(composer).overflowY) && composer.scrollHeight > composer.clientHeight + TOL;
      for (const c of row ? row.children : []) {
        if (!shown(c) || c.matches(".mp-fill")) continue;
        const r = c.getBoundingClientRect();
        if (r.left < box.left - TOL || r.right > box.right + TOL || r.top < box.top - TOL || r.bottom > box.bottom + TOL)
          out.push({ kind: "composer-escape", what: name(c), box: rect(r), bound: rect(box) });
        // below the window: only when the composer cannot be scrolled to it
        if (r.right > vw + TOL || (r.bottom > vh + TOL && !scrolls)) out.push({ kind: "composer-off-screen", what: name(c), box: rect(r) });
      }
      if (row && row.scrollWidth > row.clientWidth + TOL) out.push({ kind: "composer-row-scroll", what: `${row.scrollWidth} > ${row.clientWidth}` });
      for (const line of composer.querySelectorAll(":scope > .composer-note, :scope > .composer-usage, :scope > .composer-hint")) {
        if (!shown(line)) continue;
        const r = line.getBoundingClientRect();
        if (r.right > vw + TOL || line.scrollWidth > line.clientWidth + TOL) out.push({ kind: "composer-line-overflow", what: name(line) });
      }
      const cr = composer.getBoundingClientRect();
      if (cr.bottom > vh + TOL) out.push({ kind: "composer-below-viewport", what: `${Math.round(cr.bottom)} > ${vh}` });
    }
  }
  return out;
})()
