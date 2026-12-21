// The first pass is local. Optional model calls and each individual page change need a separate press.
import { h, fill, btn, busy, num, openDialog, toast, skeleton, errorCallout } from "./ui.js";

const PAGE = 40;
const help = (text) => h("p", { class: "help" }, text);
const small = (label, run, key, disabled) => btn(label, run, { kind: "small", attrs: { "data-key": key, disabled } });
const row = (...items) => h("div", { class: "row" }, items);
const flagged = (item) => item.flags.length > 0 || item.model === "flagged";
const needs = (item) => !item.model && !item.big && !item.exempt;

export function guideCheck(app, { open, changed, current = "" } = {}) {
  const base = app.base(), project = app.state.id;
  const api = (tail = "", method, data) => app.api(`${base}/wiki/guide/check${tail}`, method, data);
  const connection = app.state.status?.ai?.label || "설정한 AI 연결";
  const header = h("div", { class: "stack" }, skeleton());
  const list = h("div", { class: "stack", "aria-live": "polite" });
  const actions = h("div", { class: "stack" });
  const notice = h("div", { role: "status" });
  let timer, turn = 0, state, closed = false, selected = current ? "current" : "all", position = 0, search = "";
  const dialog = openDialog({ title: "가이드 준수 점검", cls: "wg-check-dialog", wide: true,
    body: [help("이 PC에서 형식·용어·근거 번호를 검사합니다. 점검만으로 노트가 바뀌지 않습니다."), header, notice, actions, list],
    footer: [btn("닫기", () => dialog.close())], onClose: () => { closed = true; clearTimeout(timer); } });
  const alive = () => !closed && app.state.id === project && dialog.form.isConnected;
  const version = () => ({ guide_version: state.guide_version, outline_version: state.outline_version });
  const visit = (item) => {
    dialog.close();
    if (open) open(item.path);
    else app.go("wiki", project, { rest: item.path.split("/") });
  };
  const filtered = () => state.rows.filter((item) =>
    (selected === "current" ? item.path === current : selected === "all" || (selected === "flagged" ? flagged(item)
      : selected === "exempt" ? item.exempt : selected === "pending" ? needs(item) : item.flags.includes(selected)))
    && item.title.toLocaleLowerCase().includes(search));

  async function reload(progress = false) {
    clearTimeout(timer);
    const mine = ++turn;
    try {
      const data = await api(progress ? "?progress=1" : "");
      if (!alive() || mine !== turn) return;
      if (data.job?.running) {
        const job = data.job;
        const n = job.progress?.section;
        fill(header, row(h("p", { role: "status" }, `${job.title} · ${job.stage === "queued" ? "대기 중" : "진행 중"} ${n ? n.join(" / ") : ""}`),
          small("중지", (e) => busy(e.currentTarget, async () => {
            await api("/cancel", "POST", { id: job.id });
            await reload(true);
          }).catch(dialog.setError), "wg-stop-check")));
        fill(actions); fill(list);
        timer = setTimeout(() => reload(true), 1200);
        return;
      }
      if (progress && data.job?.error) fill(notice, help(data.job.error));
      const result = data.job?.result;
      if (progress && result?.kind === "conform") {
        changed?.();
        app.wikiChanged();
        fill(notice, row(help(result.proposed ? "새 초안을 제안했습니다. 기존 문서는 그대로입니다." : "AI 초안을 다시 썼습니다."),
          small(result.proposed ? "새 초안 보기" : "노트 열기", () => visit(result), "wg-open-draft")));
      } else if (progress && result?.kind === "check") {
        fill(notice, help(`점검 완료 · AI 요청 ${num(result.calls)}회 · 판정하지 못한 문서 ${num(result.unreadable || 0)}개`));
      }
      state = data;
      filters();
      render();
    } catch (error) {
      if (alive()) {
        fill(header, errorCallout(error), row(small("다시 시도", () => reload(), "wg-check-retry")));
        fill(list); fill(actions);
      }
    }
  }

  function confirm(text, action, run) {
    const submit = btn(action, (e) => busy(e.currentTarget, async () => {
      if (!alive()) return;
      dialog.setError(null);
      const reply = await run();
      if (!alive()) return;
      list.inert = header.inert = false;
      fill(actions);
      if (!reply?.id) { changed?.(); toast("개요를 저장했습니다."); }
      await reload(!!reply?.id);
    }).catch(dialog.setError), { kind: "primary", attrs: { "data-key": "wg-check-ok" } });
    const back = small("취소", () => {
      list.inert = header.inert = false;
      dialog.setError(null);
      fill(actions);
    }, "wg-check-back");
    list.inert = header.inert = true;
    fill(actions, h("div", { class: "card pad stack" }, h("p", null, text), row(back, submit)));
    back.focus();
  }
  function update(item, action, label, detail) {
    confirm(`‘${item.title}’ ${detail}`, label, () => app.api(`${base}/wiki/pages/${item.path.split("/").map(encodeURIComponent).join("/")}`,
      "POST", { action, sha: item.sha, ...version() }));
  }
  function itemCard(item, index) {
    const key = (name) => `wg-check-${name}-${index}`;
    const text = item.exempt ? "점검 제외" : item.big ? "크기 제한으로 점검하지 못함" :
      item.model === "pass" ? "AI 점검 통과" : item.model === "flagged" ? "AI 확인 필요" : "AI 미점검";
    return h("section", { class: "card pad stack wg-check-item" },
      row(small(item.title, () => visit(item), key("open")), h("span", { class: "help" }, item.status === "reviewed" ? "확정" : "초안", " · ", text)),
      item.grounded === false && help("AI가 근거를 확인하지 못했습니다. 원문과 대조하세요."),
      item.flags.length > 0 && row(item.flags.map((id) => h("span", { class: "chip warn" }, state.words[id] || id))),
      Object.entries(item.sentences || {}).map(([id, phrase]) => phrase && help(`${state.words[id] || id} · ${phrase}`)),
      row(item.exempt ? small("점검에 포함", () => update(item, "include", "다시 포함", "문서를 점검 목록에 다시 넣을까요?"), key("include"))
        : [!item.big && small("가이드에 맞게 다시 쓰기", () => update(item, "conform", "다시 쓰기",
          `문서의 근거 또는 기존 본문을 ${connection}로 보내 작성과 점검을 두 번 요청합니다. ${item.replace ?
            "수정하지 않은 AI 초안은 점검을 통과한 새 초안으로 바뀝니다." : "기존 문서는 유지하고 새 초안을 제안합니다."}`), key("conform")),
        item.item && small("개요에서 빼기", () => update(item, "remove_outline", "개요에서 빼기", "항목을 개요에서 뺄까요? 노트는 그대로 남습니다."), key("remove")),
        small("그대로 두기", () => update(item, "exempt", "점검에서 제외", "문서를 앞으로 점검에서 제외할까요? 나중에 다시 포함할 수 있습니다."), key("exempt"))]));
  }
  const start = (model, max) => {
    const pages = filtered().filter(needs).slice(0, max).map((item) => item.path);
    if (model && !pages.length) return;
    const run = () => api("", "POST", { ...version(), model, ...(model ? { pages, max_calls: pages.length } : {}) });
    if (!model) {
      run().then(() => reload(true)).catch(dialog.setError);
      return;
    }
    confirm(`현재 필터에서 AI 미점검 문서 ${num(pages.length)}개의 본문과 근거 일부를 ${connection}로 보냅니다. 최대 ${num(pages.length)}회 요청합니다. 이름과 같은 정보가 포함될 수 있습니다.`,
      "AI 점검 시작", run);
  };
  let estimate, budget, launch;
  function filters() {
    const opts = [["all", "전체"], ["flagged", "맞지 않는 문서"], ["pending", "AI 미점검"], ["exempt", "점검 제외"],
      ...Object.entries(state.words)];
    if (current) opts.unshift(["current", "이 노트"]);
    const filter = h("select", { class: "input", "aria-label": "점검 결과", "data-key": "wg-check-filter",
      onchange: (e) => { selected = e.target.value; position = 0; render(); } },
    opts.map(([key, title]) => h("option", { value: key, selected: key === selected }, title)));
    const find = h("input", { type: "search", class: "input", value: search, placeholder: "제목 찾기", "aria-label": "제목 찾기",
      oninput: (e) => { search = e.target.value.trim().toLocaleLowerCase(); position = 0; render(); } });
    const counts = state.counts;
    estimate = h("p", { class: "help", role: "status" });
    budget = h("input", { type: "number", value: Math.max(1, state.budget), min: 1, max: state.limit, class: "input",
      "aria-label": "AI 요청 한도", oninput: preview });
    launch = small("AI로 추가 점검", () => start(true, budget.valueAsNumber), "wg-check-model");
    fill(header, h("strong", null, `전체 ${num(counts.pages)}개 · 확인 필요 ${num(counts.flagged)}개 · AI 기록 재사용 ${num(counts.cached)}개`),
      row(filter, find, small("다시 점검", () => start(false), "wg-check-local")),
      row(h("label", { class: "row" }, "AI 요청 한도", budget), launch), estimate);
  }
  function preview() {
    const n = filtered().filter(needs).length;
    const valid = budget.validity.valid && Number.isInteger(budget.valueAsNumber);
    launch.disabled = !n || !valid;
    estimate.textContent = valid ? `지금 고른 범위에서 최대 ${num(Math.min(n, budget.valueAsNumber))}회 요청합니다. 같은 내용의 점검 결과는 다시 씁니다.`
      : `1~${num(state.limit)} 사이의 정수로 정하세요.`;
  }
  function render() {
    preview();
    const rows = filtered();
    if (position >= rows.length) position = 0;
    const move = (delta) => { position += delta; render(); list.scrollIntoView({ block: "start" }); };
    fill(list, !rows.length && help("조건에 맞는 노트가 없습니다. 필터나 제목을 바꿔 보세요."),
      rows.slice(position, position + PAGE).map(itemCard),
      rows.length > PAGE && row(small("이전", () => move(-PAGE), "wg-check-prev", !position),
        `${num(position + 1)}–${num(Math.min(rows.length, position + PAGE))} / ${num(rows.length)}`,
        small("다음", () => move(PAGE), "wg-check-next", position + PAGE >= rows.length)));
  }
  reload();
  return dialog;
}
