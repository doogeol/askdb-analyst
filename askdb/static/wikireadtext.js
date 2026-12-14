// The words read out of a note's documents and pictures (design wiki more §1.6).
import { h, btn, openDialog, copyText, toast, num } from "./ui.js";
import { assetName, docName } from "./wikiview.js";

const call = (app) => (path, method = "GET", body) => app.api(`${app.base()}/wiki${path}`, method, body);
const say = (error) => toast(error.message || String(error), { ms: 6000 });
const WORD = { pending: "아직 읽지 않았습니다.", empty: "글자가 없습니다.", failed: "읽지 못했습니다.", skipped: "이 PC에서는 읽을 수 없습니다." };

// The stored files a note's text shows: ![alt](../assets/name).
export function shownAssets(rel, text) {
  const out = new Map();
  for (const found of String(text).matchAll(/!\[([^\]\n]{0,300})\]\(([^()\s]{1,500})/g)) {
    const name = assetName(rel, found[2]) || docName(rel, found[2]);
    if (name && !out.has(name)) out.set(name, found[1].replace(/\|\d{1,5}$/, "") || name);
  }
  return [...out];
}

export async function openReadText(app, rel, text) {
  const api = call(app);
  const state = await api("/text");
  const line = !state.engine.available ? state.engine.why
    : `그림 ${num(state.total)}개 중 ${num(state.done)}개 읽음 · ${num(state.failed)}개 실패 · ${num(state.pending)}개 대기`;
  const block = ([name, label]) => {
    const body = h("div", { class: "wk-read-body" }, "읽는 중…");
    const paint = (reply) => {
      body.replaceChildren(reply.text ? h("pre", { class: "wt-preview" }, reply.text)
        : h("p", { class: "help" }, WORD[reply.state] || reply.state),
        h("div", { class: "wk-cm-row" },
          reply.text ? btn("복사", () => copyText(reply.text), { kind: "small" }) : "",
          btn("다시 읽기", () => api(`/assets/${name}/text`, "POST", {}).then(paint).catch(say), { kind: "small" })));
    };
    api(`/assets/${name}/text`).then(paint).catch((error) => { body.textContent = error.message; });
    return h("section", null, h("h3", { class: "wk-ihead" }, `${name.endsWith(".html") ? "HTML 문서" : "그림"} · ${label}`), body);
  };
  const shown = shownAssets(rel, text);
  const run = state.engine.available && state.pending > 0
    && btn("지금 읽기", () => api("/text/run", "POST", {}).then(() => { dialog.close(); toast("그림 속 글자를 읽기 시작했습니다"); }).catch(say));
  const dialog = openDialog({
    title: "그림·HTML 속 글자", wide: true,
    body: [h("p", null, line), state.engine.available && h("p", { class: "muted" }, `글자 인식: ${state.engine.label}. 자동으로 읽은 글자라 틀릴 수 있습니다.`),
      ...(shown.length ? shown.map(block) : [h("p", { class: "muted" }, "이 노트에는 그림이나 HTML 문서가 없습니다.")])].filter(Boolean),
    footer: [run, btn("닫기", () => dialog.close())].filter(Boolean),
  });
}
