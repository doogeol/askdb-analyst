// The wiki of a git repository source (gitwiki.py): one line on its card with 다시 확인, and the
// switch 위키도 받기 (on by default; it exists only to turn the wiki off for this one source).
import { h, btn, busy, fill, num, switchControl, toast, when } from "./ui.js";

const REASONS = { none: "저장소에 위키가 없거나 비어 있습니다", denied: "권한" };

// "위키: 있음 · 12쪽 · 마지막 갱신 오늘 14:02" and the like.
export function wikiWords(state) {
  if (!state) return "";
  if (state.status === "off") return "위키: 받지 않음";
  if (state.status === "unknown") return "위키: 아직 확인 전 · 다음 동기화 때 확인합니다";
  if (state.status === "ok" || state.stale) {
    const parts = [`위키: ${state.stale ? "이전 사본" : "있음"}`, `${num(state.pages || 0)}쪽`];
    if (state.updated_at) parts.push(`마지막 갱신 ${when(state.updated_at)}`);
    if (state.stale) parts.push(`갱신하지 못함 (${state.reason || "연결 안 됨"})`);
    return parts.join(" · ");
  }
  const why = state.reason || REASONS[state.status] || "";
  return `위키: ${state.word || "확인하지 못함"}${why ? ` (${why})` : ""}`;
}

export function wikiLine(app, source) {
  const state = source.wiki_state;
  if (source.type !== "github" || !state) return null;
  const key = (part) => `wiki-${part}-${source.name}`;
  const words = h("span", { "data-key": key("state") }, wikiWords(state));
  const result = h("span", { class: "small muted", role: "status", "aria-live": "polite" });
  const send = async (body) => {
    const base = app.base();
    const got = await app.api(`${base}/sources/${encodeURIComponent(source.name)}/wiki`, "POST", body);
    if (base !== app.base()) return null;
    await app.loadProject();
    app.render();
    return got.source;
  };
  const check = state.status !== "off" && btn("다시 확인", async () => {
    fill(result, "확인하는 중…");
    try {
      await busy(check, async () => {
        const got = await send({ recheck: true });
        if (got?.wiki_state) toast(wikiWords(got.wiki_state));
      });
    } catch (error) {
      fill(result, error.message || String(error));
    }
  }, { kind: "small quiet", attrs: { "data-key": key("check"), "aria-label": `${source.name} 위키 다시 확인` } });
  const toggle = switchControl({ label: "위키도 받기", checked: state.status !== "off", key: key("fetch"),
    describedby: key("help"),
    onchange: async (next) => {
      await send({ fetch: next });
      toast(next ? "위키도 받습니다. 다음 동기화 때 읽습니다." : "이 자료의 위키는 받지 않습니다.");
    } });
  return h("div", { class: "src-extra live-box", "data-wiki": state.status },
    h("div", { class: "row small muted num" }, words, check, result),
    toggle,
    h("p", { class: "help", id: key("help") }, "git 저장소의 위키(별도 저장소)를 함께 받아 이 자료의 ‘위키’ 폴더로 읽습니다."));
}
