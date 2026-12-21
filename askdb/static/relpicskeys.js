// 관련 그림 · 표: the parts that need no page (keys of the large view, copied text, caption words). No import, no
// document: tests run them in a bare JavaScript engine.

// `{{img:<id>}}` as the server writes it; any other `{{img:…}}` is taken out as well (the server already checked them).
export const MARKER = /\{\{\s*img\s*:\s*#?([^}\s]*)\s*\}\}/gi;

export const WHY = { model: "모델이 언급", evidence: "근거와 같은 쪽", text: "설명과 일치" };

export const items = (entry) => (Array.isArray(entry?.related) ? entry.related : [])
  .filter((i) => i && typeof i === "object" && typeof i.id === "string");

export const pictureMap = (entry) => new Map(items(entry).filter((i) => i.kind === "image").map((i) => [i.id.toLowerCase(), i]));

export const label = (item) => String(item?.caption || item?.alt || "").trim();

// "12쪽" or "슬라이드 3"; "" when the place has no number.
export function where(item) {
  const loc = item?.locator || {};
  if (!Number.isInteger(loc.page) || loc.page <= 0) return "";
  return loc.unit === "슬라이드" ? `슬라이드 ${loc.page}` : `${loc.page}쪽`;
}

// 문서명 · 12쪽: the caption line of an item.
export const placeWords = (item) => [String(item?.doc?.name || ""), where(item),
  item?.doc?.repo, item?.doc?.branch, item?.doc?.commit?.slice(0, 12)].filter(Boolean).join(" · ");

// The answer as copied text: a known picture becomes [그림: <caption>], any other marker goes.
export function plainText(entry) {
  const known = pictureMap(entry);
  return String(entry?.text ?? "").replace(MARKER, (_, id) => {
    const item = known.get(String(id).toLowerCase());
    return item ? `[그림: ${label(item) || placeWords(item) || "그림"}]` : "";
  });
}

const STEP = 40, MOST = 6, RATE = 1.25;

// The keys of the large view: state {index, count, zoom, x, y} -> {state, action}; action is "close", "none" or
// "render". Arrows turn pictures at zoom 1 (no wrap) and pan when zoomed; + - 0 zoom; Home/End first/last.
export function viewerKey(state, key) {
  const s = { index: 0, count: 0, zoom: 1, x: 0, y: 0, ...state };
  const last = Math.max(0, s.count - 1);
  const zoomed = s.zoom > 1;
  const go = (index) => {
    const to = Math.max(0, Math.min(last, index));
    return to === s.index ? { state: s, action: "none" } : { state: { ...s, index: to, zoom: 1, x: 0, y: 0 }, action: "render" };
  };
  const pan = (dx, dy) => ({ state: { ...s, x: s.x + dx, y: s.y + dy }, action: "render" });
  switch (key) {
    case "Escape": return { state: s, action: "close" };
    case "ArrowRight": return zoomed ? pan(STEP, 0) : go(s.index + 1);
    case "ArrowLeft": return zoomed ? pan(-STEP, 0) : go(s.index - 1);
    case "ArrowDown": return zoomed ? pan(0, STEP) : { state: s, action: "none" };
    case "ArrowUp": return zoomed ? pan(0, -STEP) : { state: s, action: "none" };
    case "Home": return go(0);
    case "End": return go(last);
    case "+": case "=": {
      const zoom = Math.min(MOST, s.zoom * RATE);
      return zoom === s.zoom ? { state: s, action: "none" } : { state: { ...s, zoom }, action: "render" };
    }
    case "-": {
      if (!zoomed) return { state: s, action: "none" };
      const zoom = s.zoom / RATE;
      return zoom <= 1 + 1e-9 ? { state: { ...s, zoom: 1, x: 0, y: 0 }, action: "render" } : { state: { ...s, zoom }, action: "render" };
    }
    case "0":
      return zoomed || s.x || s.y ? { state: { ...s, zoom: 1, x: 0, y: 0 }, action: "render" } : { state: s, action: "none" };
    default: return { state: s, action: "none" };
  }
}
