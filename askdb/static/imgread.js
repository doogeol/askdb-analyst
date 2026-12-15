// 그림 읽기 (docs/design-spec-images.md piece 4): the 설정 card, the per-source dialog, and a picture an answer cites.
// Pictures go to the chosen AI connection only after the person agrees, naming that connection. What a model read
// is never called 검증됨: 미검증, or 기계 대조 통과 at best.
import { h, fill, btn, callout, errorCallout, switchControl, skeleton, toast, num, openDialog } from "./ui.js";

const WHAT = "문서 속 그림(그림 파일, PDF·HTML·Office 문서의 그림)을 그림을 읽는 AI 모델이 한 장씩 보고 종류·설명·구조를 저장합니다. "
  + "저장한 내용은 검색과 답의 근거에 쓰이고, 답에는 그림이 작은 그림과 함께 '모델이 읽음 · 미검증'으로 표시됩니다.";
const POLL_MS = 3000;
const CLASS = { photo: "사진", screenshot: "화면", block: "블록도", flow: "순서도", timing: "타이밍도", schematic: "회로도",
  table: "표 그림", chart: "그래프", scan: "스캔 쪽", decoration: "장식" };

let shell = null;  // the app (settings.js binds it at start): its api() carries the same guards as every request
export const bind = (given) => { shell = given; };
const projectId = () => /^#\/([^/]+)/.exec(location.hash)?.[1] || "";
const base = (id = projectId()) => `/api/projects/${id}/images`;
const range = ([a, b]) => (a === b ? num(a) : `${num(a)}~${num(b)}`);

function estimateLines(est) {
  return h("ul", { class: "help img-est" },
    h("li", null, `대상 그림 ${num(est.pictures)}장 (장식·중복·이미 읽은 그림 제외)`),
    h("li", null, `예상 사용량: 입력 ${range(est.tokens_in)} 토큰, 출력 ${range(est.tokens_out)} 토큰 (추정)`),
    h("li", null, `예상 시간: ${range(est.minutes)}분 (두 장씩, 낮은 우선순위)`));
}

// The one consent: what is sent where, with the numbers. Resolves true when the person agrees.
export function consentDialog(status, { scope, estimate }) {
  return new Promise((resolve) => {
    let answer = false;
    const s = status.support;
    const dialog = openDialog({ title: "그림 읽기 동의", wide: true,
      body: h("div", { class: "stack" },
        h("p", null, h("strong", null, scope)),
        h("p", null, status.text),
        h("dl", { class: "img-where" }, h("dt", null, "보내는 곳"), h("dd", { "data-key": "img-connection" }, s.connection || "(없음)"),
          s.destination && h("dt", null, "연결 설명"), s.destination && h("dd", null, s.destination)),
        estimateLines(estimate),
        h("p", { class: "help" }, `문서당 최대 ${num(status.limits.per_doc)}장 · 한 번에 최대 ${num(status.limits.per_run)}장. 언제든 멈출 수 있고, 읽은 것은 남습니다.`)),
      footer: [btn("취소", () => dialog.close(), { attrs: { autofocus: true } }),
        h("button", { type: "submit", class: "btn primary", "data-key": "img-agree" }, "동의하고 켜기")],
      onSubmit: () => { answer = true; dialog.close(); }, onClose: () => resolve(answer) });
  });
}

async function turnOn(app, status, body, scope, estimate) {
  if (!(await consentDialog(status, { scope, estimate }))) return null;
  return app.api(`${base()}/reading`, "PUT", { ...body, on: true, agree: true, connection: status.support.connection });
}

// --- 설정 › 그림 읽기 --------------------------------------------------------------------------------

export function pictureCard(app, card) {
  let now = null, failed = null, timer = null;

  async function load() {
    clearTimeout(timer);
    if (!app.state.id) { now = null; paint(); return; }
    try { now = await app.api(`${base(app.state.id)}/reading`); failed = null; } catch (error) { failed = error; }
    paint();
    if (now?.job?.state === "running" && app.state.view === "settings") timer = setTimeout(load, POLL_MS);
  }

  async function send(path, method, body, done) {
    try {
      const got = await app.api(`${base(app.state.id)}${path}`, method, body);
      if (got?.support) now = got;
      if (done) toast(done);
    } catch (error) {
      toast(error.message || String(error), { ms: 8000 });
    }
    await load();
  }

  function paint() {
    if (failed) { fill(card, errorCallout(failed, "그림 읽기 상태를 불러오지 못했습니다."), btn("다시 시도", load)); return; }
    if (!app.state.id) { fill(card, h("p", { class: "help" }, "프로젝트를 열면 그림 읽기 상태가 보입니다.")); return; }
    if (!now) { fill(card, skeleton()); return; }
    const s = now.support, c = now.counts, job = now.job, consent = now.consent;
    if (!s.ok) {
      fill(card, h("p", { class: "help" }, WHAT),
        callout("info", [h("p", { "data-key": "img-no-reader" }, "그림을 읽는 모델이 연결되어 있지 않아 그림 읽기는 꺼져 있습니다."),
          s.reason && h("p", { class: "help" }, s.reason)]),
        h("p", { class: "help" }, `그림 ${num(c.pictures)}장은 목록과 그림 속 글자(이 PC의 글자 인식)로만 검색됩니다.`));
      return;
    }
    const stale = Boolean(consent.all || consent.sources.length || consent.docs.length) && !now.consent_current;
    const all = switchControl({ label: "모든 문서에서 그림 읽기", checked: consent.all && !stale, key: "img-all",
      onchange: async (next, element) => {
        if (next) {
          const got = await turnOn(app, now, { all: true }, "이 프로젝트의 모든 문서에서 그림을 읽습니다.", now.estimate_all).catch((e) => { toast(e.message, { ms: 8000 }); return null; });
          if (!got) { element.setChecked(false); return; }
          await send("/reading/start", "POST", {}, "그림 읽기를 시작했습니다. ‘작업’에서 진행을 볼 수 있습니다.");
        } else {
          await send("/reading", "PUT", { all: false, on: false }, "모든 문서에서 그림 읽기를 껐습니다. 읽은 것은 남습니다.");
        }
      } });
    const running = job.state === "running";
    const percent = job.total ? Math.floor((job.done / job.total) * 100) : 0;
    const progress = running && h("div", { class: "stack" },
      h("p", { "data-img": "count" }, `읽는 중 ${num(job.done)}/${num(job.total)}장${job.failed ? ` · 실패 ${num(job.failed)}` : ""}`),
      h("progress", { max: "100", value: String(percent), "aria-label": "그림 읽기 진행" }),
      job.item && h("p", { class: "help" }, job.item));
    const any = consent.all || consent.sources.length > 0 || consent.docs.length > 0;
    const actions = h("div", { class: "row" },
      running && btn("멈추기", () => send("/reading/pause", "POST", {}, "멈췄습니다. 읽은 것은 남습니다."), { kind: "small", attrs: { "data-key": "img-pause" } }),
      !running && any && !stale && c.pending > 0 && btn(job.state === "paused" ? "이어서 읽기" : "지금 읽기",
        () => send("/reading/start", "POST", {}, "그림 읽기를 시작했습니다."), { kind: "small", attrs: { "data-key": "img-start" } }));
    const cap = h("label", { class: "row img-cap" }, "문서당 최대",
      h("input", { type: "number", min: "1", max: String(now.limits.per_doc_most), value: String(now.limits.per_doc), class: "num",
        "data-key": "img-per-doc", "aria-label": "문서당 최대 그림 수",
        onchange: (e) => send("/reading", "PUT", { per_doc: Number(e.target.value), on: false }) }), "장");
    const second = switchControl({ label: "두 번 읽어 맞춰 보기 (사용량 2배)", checked: consent.second, key: "img-second",
      onchange: (next) => send("/reading", "PUT", { second: next, on: false }) });
    fill(card, all, h("p", { class: "help" }, WHAT),
      h("p", { class: "help", "data-key": "img-dest" }, `보내는 곳: ${s.connection}`),
      stale && callout("warn", h("p", null, "동의한 뒤 AI 연결이 바뀌었습니다. 새 연결로 보내려면 다시 켜서 동의하세요.")),
      h("p", { "data-key": "img-counts" }, `그림 ${num(c.pictures)}장 · 읽음 ${num(c.read + c.agreed + c.conflict)} (기계 대조 통과 ${num(c.agreed)}, `
        + `원문과 다름 ${num(c.conflict)}) · 실패 ${num(c.failed)} · 읽지 않기 ${num(c.held)} · 남음 ${num(c.pending)}`
        + (c.over_cap ? ` · 한도 넘음 ${num(c.over_cap)}` : "")),
      c.unsynced > 0 && h("p", { class: "help" }, `읽은 그림 ${num(c.unsynced)}장은 다음 동기화 뒤 검색에 들어갑니다.`),
      !running && any && c.pending > 0 && estimateLines(now.estimate),
      progress, actions, cap, second,
      h("p", { class: "help" }, "자료별로 켜려면 자료 화면에서 자료 메뉴의 ‘그림 읽기…’를 고르세요. 모델이 읽은 내용은 '미검증' 또는 '기계 대조 통과'로만 표시합니다."));
  }

  return { load };
}

// --- one source -----------------------------------------------------------------------------------

export async function sourceDialog(app, sourceName) {
  let status;
  try { status = await app.api(`${base(app.state.id)}/reading`); } catch (error) { toast(error.message, { ms: 8000 }); return; }
  const on = status.consent.all || status.consent.sources.includes(sourceName);
  const s = status.support;
  const body = h("div", { class: "stack" }, h("p", { class: "help" }, WHAT),
    !s.ok ? callout("info", [h("p", null, "그림을 읽는 모델이 연결되어 있지 않습니다."), s.reason && h("p", { class: "help" }, s.reason)])
      : h("p", null, on ? `이 자료의 그림을 읽도록 동의되어 있습니다 (보내는 곳: ${status.consent.connection}).` : "이 자료의 그림은 아직 읽지 않습니다."));
  const dialog = openDialog({ title: `그림 읽기 · ${sourceName}`, body,
    footer: [btn("닫기", () => dialog.close()),
      s.ok && !status.consent.all && btn(on ? "이 자료 끄기" : "이 자료 켜기…", async () => {
        dialog.close();
        try {
          if (on) {
            await app.api(`${base()}/reading`, "PUT", { source: sourceName, on: false });
            toast("이 자료의 그림 읽기를 껐습니다.");
            return;
          }
          const got = await turnOn(app, status, { source: sourceName }, `자료 «${sourceName}» 의 그림을 읽습니다.`, status.estimate_all);
          if (got) {
            await app.api(`${base()}/reading/start`, "POST", {});
            toast("그림 읽기를 시작했습니다. ‘작업’에서 진행을 볼 수 있습니다.");
          }
        } catch (error) { toast(error.message || String(error), { ms: 8000 }); }
      }, { kind: "primary", attrs: { "data-key": "img-source-toggle" } })] });
}

// --- a picture an answer cites ---------------------------------------------------------------------

const fileUrl = (item, entry) => `${base()}/${item.image}/file?source=${encodeURIComponent(item.source)}`
  + (Array.isArray(entry?.only) && entry.only.length ? `&only=${encodeURIComponent(entry.only.join(","))}` : "");

// The words under the picture: 그림 3-5 · 214쪽 · 모델이 읽음 · 미검증 (from the chunk's first line).
export function stamp(item) {
  const head = String(item.spec || "").replace(/^그림\s*/, "");
  const parts = head.split(" · ");
  const grade = /기계 대조 통과/.test(head) ? "모델이 읽음 · 기계 대조 통과" : /원문과 다름/.test(head) ? "모델이 읽음 · 원문과 다름(원문 우선)"
    : /모델이 읽은/.test(head) ? "모델이 읽음 · 미검증" : "그림 속 글자 · 글자 인식";
  return [`그림 ${parts[0] || ""}`.trim(), parts.find((p) => /쪽$/.test(p)), grade].filter(Boolean).join(" · ");
}

export function thumb(item, entry) {
  return h("button", { type: "button", class: "cite-pic", "data-key": `cite-pic-${entry.id}-${item.n}`,
    "aria-label": `${stamp(item)} 크게 보기`, onclick: () => openPicture(item, entry) },
  h("img", { src: fileUrl(item, entry), alt: stamp(item), loading: "lazy", class: "cite-pic-img" }),
  h("span", { class: "cite-pic-stamp" }, stamp(item)));
}

export async function openPicture(item, entry) {
  const box = h("div", { class: "stack" }, skeleton());
  const dialog = openDialog({ title: stamp(item), wide: true, body: box, footer: btn("닫기", () => dialog.close()) });
  let info;
  const only = Array.isArray(entry?.only) && entry.only.length ? `&only=${encodeURIComponent(entry.only.join(","))}` : "";
  try {
    info = await shell.api(`${base()}/${item.image}?source=${encodeURIComponent(item.source)}${only}`);
  } catch (error) {
    fill(box, errorCallout(error, "그림을 불러오지 못했습니다."));
    return;
  }
  const act = async (path, body, done) => {
    try {
      await shell.api(`${base()}/${item.image}/${path}`, "POST", body);
      toast(done);
    } catch (error) { toast(error.message || String(error), { ms: 8000 }); }
  };
  const use = info.uses[0] || {};
  fill(box,
    info.shown ? h("img", { class: "pic-full", src: fileUrl(item, entry), alt: stamp(item) }) : h("p", { class: "help" }, "이 형식은 화면에 보여 줄 수 없습니다."),
    h("p", { "data-key": "pic-grade" }, h("strong", null, info.grade), info.model ? ` · ${info.model}가 읽음` : "",
      info.class_word ? ` · ${info.class_word}` : ""),
    h("p", { class: "help" }, `${use.source}/${use.path}${use.page ? ` · ${use.page}쪽` : ""}${use.caption ? ` · ${use.caption}` : ""}`),
    info.description && h("p", { lang: "ko" }, info.description),
    info.facts.length > 0 && h("ul", { class: "img-facts" }, info.facts.slice(0, 40).map((f) =>
      h("li", { class: f.seen ? null : "img-unseen" }, [f.a && f.b ? `${f.a} → ${f.b}` : f.name,
        f.label ? `: ${f.label}` : "", [f.min, f.typ, f.max].some((v) => v !== null && v !== undefined)
          ? ` (${[f.min, f.typ, f.max].map((v) => (v === null || v === undefined ? "–" : v)).join(" / ")} ${f.unit || ""})` : "",
        f.seen ? "" : " · 그림 글자에서 확인 안 됨", f.agree === false ? " · 대조 불일치" : ""].join("")))),
    info.words && h("details", null, h("summary", null, "그림 속 글자 (글자 인식)"), h("pre", { class: "cite-text" }, info.words)),
    h("p", { class: "help" }, "모델이 읽은 내용은 틀릴 수 있습니다. 숫자는 원문 표·본문과 맞을 때만 믿으세요."),
    h("div", { class: "row" },
      btn("다시 읽기", () => act("again", {}, "다음 그림 읽기 때 다시 읽습니다."), { kind: "small", attrs: { "data-key": "pic-again" } }),
      btn(info.held ? "읽지 않기 해제" : "읽지 않기", () => act("hold", { on: !info.held }, info.held ? "다시 읽을 수 있습니다." : "이 그림은 보내지 않고, 읽은 내용도 다음 동기화에서 뺍니다."),
        { kind: "quiet small", attrs: { "data-key": "pic-hold" } })));
}

export const CLASS_WORDS = CLASS;
