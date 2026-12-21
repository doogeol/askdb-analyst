// 위키: AI 초안을 한꺼번에 확정한다. The sidebar box (banner, progress, undo), the dialog that chooses the drafts, and
// the 설정 card for confirming new AI pages at once. Everything the server sends is text or attributes.
import { h, fill, btn, busy, bytes, errorCallout, num, openDialog, searchBox, skeleton, switchControl, toast, when } from "./ui.js";

const KINDS = { term: "용어", rule: "규칙", topic: "주제", source: "자료 개요", note: "노트" };
const KIND_ORDER = ["term", "rule", "topic", "source", "note"];
const SHOWN = 500;       // rows drawn at most; selection always covers every row of the filter
const POLL_MS = 700;
const PREVIEW = 5;
const SCOPES = [["all", "모든 초안"], ["folder", "폴더"], ["kind", "종류"], ["source", "자료"], ["pick", "직접 고르기"]];
const SORTS = [["kind", "종류"], ["folder", "폴더"], ["source", "자료"], ["size", "크기"], ["changed", "고친 날"]];
const collator = new Intl.Collator("ko");
const fold = (text) => String(text ?? "").normalize("NFC").toLowerCase();
const isDraft = (p) => p.status === "draft" && p.ai && p.kind !== "index";
const kindWord = (kind) => KINDS[kind] || "노트";
const sourceWord = (source) => source || "자료 없음";
// askdb's own folders by the word the tree shows for them; a person's folder by its name
const FOLDER_WORDS = { terms: "용어", rules: "규칙", topics: "주제", sources: "자료 개요" };
const folderWord = (folder) => FOLDER_WORDS[folder] || folder || "최상위";

const dismissed = new Map();   // project id -> the draft count the person put aside (memory only)

// --- the sidebar box ----------------------------------------------------------------------------

export function createConfirm({ app, data, reload, open }) {
  const el = h("div", { class: "wcf-box", "data-key": "wk-confirm-box", hidden: true });
  let job = null, turn = -1, project = null, watched = false, sig = "", token = 0, resumed = -1;

  const base = () => `${app.base()}/wiki`;
  const drafts = () => (data()?.pages || []).filter(isDraft).length;

  function sync() {   // a new project turn forgets the old project's job
    if (turn === app.state.turn) return;
    turn = app.state.turn;
    project = app.state.id;
    job = null;
    watched = false;
    sig = "";
    token += 1;
  }

  function track(next) {
    sync();
    job = next;
    if (job?.state === "running") { watched = true; poll(); }
    render();
  }

  function poll() {
    const mine = ++token, at = app.state.turn;
    const step = async () => {
      if (mine !== token || at !== app.state.turn || !el.isConnected) return;
      let reply;
      try {
        reply = await app.api(`${base()}/confirm`);
      } catch (error) {
        if (mine === token && at === app.state.turn) toast(error.message || String(error));
        return;
      }
      if (mine !== token || at !== app.state.turn || !el.isConnected) return;
      job = reply.job;
      render();
      if (job?.state === "running") { setTimeout(step, POLL_MS); return; }
      if (job && watched) finished(job);
      watched = false;
    };
    setTimeout(step, POLL_MS);
  }

  function finished(done) {
    reload();
    if (done.mode === "undo") {
      toast(`초안 ${num(done.undone || 0)}개로 되돌렸습니다`);
      return;
    }
    toast(`확정 ${num(done.confirmed || 0)}개 · 건너뜀 ${num(done.skipped_count || 0)}개`,
      done.undoable ? { action: { label: "되돌리기", onclick: () => undo(done) } } : {});
  }

  async function undo(done) {
    try {
      const reply = await app.api(`${base()}/confirm/undo`, "POST", { id: done.id });
      track(reply.job);
    } catch (error) {
      toast(error.message || String(error));
    }
  }

  function showResult(done) {
    const undone = done.mode === "undo";
    const skipped = done.skipped || [];
    const dialog = openDialog({
      title: undone ? "되돌린 결과" : "확정 결과",
      body: [
        h("p", { "data-key": "wcf-result-line" }, undone
          ? `초안으로 되돌림 ${num(done.undone || 0)} · 건너뜀 ${num(done.skipped_count || 0)}`
          : `확정 ${num(done.confirmed || 0)} · 건너뜀 ${num(done.skipped_count || 0)}`),
        skipped.length ? h("ul", { class: "wcf-skipped" }, skipped.map((s) => h("li", null,
          btn(s.title || s.path, () => { dialog.close(); open(s.path); }, { kind: "quiet small", attrs: { "data-key": "wcf-skipped-open" } }),
          h("span", { class: "help" }, s.word || s.reason || "")))) : null,
        skipped.length < (done.skipped_count || 0)
          ? h("p", { class: "help" }, `나머지 ${num(done.skipped_count - skipped.length)}개는 목록에 없습니다.`) : null,
      ],
      footer: [btn("닫기", () => dialog.close(), { attrs: { "data-key": "wcf-result-close" } })],
    });
  }

  function render() {
    sync();
    const n = drafts();
    const key = JSON.stringify([project, job && [job.id, job.state, job.done, job.total, job.undoable, job.confirmed, job.undone], n,
      dismissed.get(project) === n]);
    if (key === sig) return;
    sig = key;
    const parts = [];
    if (job?.state === "running") {
      const word = job.mode === "undo" ? "되돌리는 중" : "초안 확정 중";
      parts.push(h("div", { class: "wcf-run", role: "status" },
        h("span", null, `${word} ${num(job.done || 0)}/${num(job.total || 0)}`),
        h("progress", { max: String(job.total || 1), value: String(job.done || 0), "aria-label": word })));
    } else {
      if (job) {
        const undone = job.mode === "undo";
        parts.push(h("div", { class: "wcf-last" },
          h("p", { class: "help" }, undone
            ? `초안 ${num(job.undone || 0)}개로 되돌렸습니다`
            : `확정 ${num(job.confirmed || 0)}개 · 건너뜀 ${num(job.skipped_count || 0)}개`),
          h("div", { class: "wcf-acts" },
            job.undoable && btn(`방금 확정한 ${num(job.confirmed || 0)}개 되돌리기`, () => undo(job), { kind: "small", attrs: { "data-key": "wk-confirm-undo" } }),
            btn("결과 보기", () => showResult(job), { kind: "quiet small", attrs: { "data-key": "wk-confirm-result" } }))));
      }
      if (n > 0 && dismissed.get(project) !== n) {
        parts.push(h("div", { class: "wcf-banner" },
          h("p", null, `초안 ${num(n)}개가 있습니다`),
          h("div", { class: "wcf-acts" },
            btn("모두 확정…", () => openConfirmDialog(), { kind: "primary small", attrs: { "data-key": "wk-confirm-open" } }),
            btn("나중에", () => { dismissed.set(project, n); render(); }, { kind: "quiet small", attrs: { "data-key": "wk-confirm-later" } }))));
      }
    }
    el.hidden = !parts.length;
    fill(el, parts);
  }

  async function resume() {
    const at = app.state.turn;
    if (resumed === at) return;
    resumed = at;
    try {
      const reply = await app.api(`${base()}/confirm`);
      if (at !== app.state.turn) return;
      // a finished job is shown (with its 되돌리기) only for a day: after that it is no longer "방금"
      const fresh = reply.job && (reply.job.state === "running" || Date.now() - Date.parse(reply.job.finished || "") < 86_400_000);
      if (fresh && !job) track(reply.job);
    } catch { /* the box simply shows nothing */ }
  }

  function openConfirmDialog() {
    openDraftDialog({ app, base: base(), after: (next) => track(next) });
  }

  function paint() {
    sync();
    render();
    resume();
  }

  return { el, paint };
}

// --- the dialog ---------------------------------------------------------------------------------

function openDraftDialog({ app, base, after }) {
  let rows = null;
  const at = app.state.turn;
  const st = { scope: "all", value: { folder: "", kind: "", source: "" }, term: "", sort: "kind", picked: new Set(), last: null };

  const head = h("div", { class: "wcf" });
  const submit = h("button", { type: "submit", class: "btn primary", disabled: true, "data-key": "wk-confirm-submit" }, "초안 0개 확정");
  const dialog = openDialog({
    title: "초안 확정", wide: true, cls: "wcf-dlg",
    body: head,
    footer: [btn("취소", () => dialog.close(), { attrs: { "data-key": "wcf-cancel" } }), submit],
    onSubmit: () => send(),
  });
  fill(head, skeleton());

  app.api(`${base}/confirm/drafts`).then((reply) => {
    if (at !== app.state.turn) return;
    rows = reply.drafts || [];
    build();
  }).catch((error) => { fill(head, errorCallout(error, "초안 목록을 불러오지 못했습니다.")); });

  let scopeBox, pickBox, countLine, previewLine, listBox, sortSelect, filter, controlsReady = false;
  let chosen = [], shown = [];

  const folders = () => {
    const set = new Set();
    for (const r of rows) {
      const parts = (r.folder || "").split("/").filter(Boolean);
      parts.forEach((_, i) => set.add(parts.slice(0, i + 1).join("/")));
      if (!parts.length) set.add("");
    }
    return [...set].sort((a, b) => collator.compare(a, b));
  };
  const kinds = () => KIND_ORDER.filter((k) => rows.some((r) => (KINDS[r.kind] ? r.kind : "note") === k));
  const sources = () => [...new Set(rows.map((r) => r.source || ""))].sort((a, b) => collator.compare(a, b));
  const optionsOf = (scope) => (scope === "folder" ? folders().map((v) => [v, folderWord(v)])
    : scope === "kind" ? kinds().map((v) => [v, kindWord(v)]) : sources().map((v) => [v, sourceWord(v)]));

  const inScope = (r) => {
    if (st.scope === "folder") {
      const f = st.value.folder;
      return f === "" ? (r.folder || "") === "" : r.folder === f || (r.folder || "").startsWith(`${f}/`);
    }
    if (st.scope === "kind") return (KINDS[r.kind] ? r.kind : "note") === st.value.kind;
    if (st.scope === "source") return (r.source || "") === st.value.source;
    return true;
  };
  const matches = (r) => {
    const q = fold(st.term).trim();
    return !q || fold(r.title).includes(q) || fold(r.path).includes(q);
  };
  const order = (a, b) => {
    const byTitle = collator.compare(a.title || a.path, b.title || b.path);
    const kindIndex = (r) => { const i = KIND_ORDER.indexOf(r.kind); return i < 0 ? KIND_ORDER.length : i; };
    switch (st.sort) {
      case "folder": return collator.compare(a.folder || "", b.folder || "") || byTitle;
      case "source": return collator.compare(a.source || "", b.source || "") || byTitle;
      case "size": return (b.bytes || 0) - (a.bytes || 0) || byTitle;
      case "changed": return (b.changed || 0) - (a.changed || 0) || byTitle;
      default: return kindIndex(a) - kindIndex(b) || byTitle;
    }
  };

  function compute() {
    shown = rows.filter((r) => inScope(r) && matches(r)).sort(order);
    chosen = st.scope === "pick" ? shown.filter((r) => st.picked.has(r.path)) : shown;
  }

  function build() {
    if (!rows.length) {
      fill(head, h("p", null, "확정할 초안이 없습니다."));
      return;
    }
    st.value.folder = folders()[0] ?? "";
    st.value.kind = kinds()[0] ?? "";
    st.value.source = sources()[0] ?? "";
    scopeBox = h("fieldset", { class: "wcf-scope" });
    pickBox = h("div", { class: "wcf-pickbox" });
    filter = searchBox({ label: "제목으로 좁히기", placeholder: "제목으로 좁히기", key: "wcf-filter",
      oninput: (value) => { st.term = value; paintResults(); } });
    sortSelect = h("select", { class: "wcf-sort", "aria-label": "정렬", "data-key": "wcf-sort",
      onchange: () => { st.sort = sortSelect.value; paintResults(); } },
    SORTS.map(([v, w]) => h("option", { value: v, selected: v === st.sort }, w)));
    countLine = h("p", { class: "wcf-count", "aria-live": "polite", "data-key": "wcf-count" });
    previewLine = h("p", { class: "help wcf-preview" });
    listBox = h("div", { class: "wcf-listbox", "data-scroll": "wcf-list" });
    fill(head, scopeBox, pickBox,
      h("div", { class: "wcf-tools" }, filter, h("label", { class: "wcf-sortlabel" }, h("span", null, "정렬"), sortSelect)),
      countLine, previewLine, listBox);
    controlsReady = true;
    paintScope();
    paintResults();
  }

  function paintScope() {
    fill(scopeBox, h("legend", null, "확정할 범위"),
      h("div", { class: "seg" }, SCOPES.map(([value, word]) => h("label", null,
        h("input", { type: "radio", name: "wcf-scope", value, checked: st.scope === value, "data-key": `wcf-scope-${value}`,
          onchange: () => { st.scope = value; st.last = null; paintScope(); paintResults(); } }),
        h("span", null, word)))));
    if (st.scope === "folder" || st.scope === "kind" || st.scope === "source") {
      const name = { folder: "폴더", kind: "종류", source: "자료" }[st.scope];
      const select = h("select", { "aria-label": name, "data-key": `wcf-pick-${st.scope}`,
        onchange: () => { st.value[st.scope] = select.value; paintResults(); } },
      optionsOf(st.scope).map(([v, w]) => h("option", { value: v, selected: v === st.value[st.scope] }, w)));
      fill(pickBox, select);
    } else {
      fill(pickBox);
    }
  }

  function range(index, value) {
    const other = st.last === null ? -1 : shown.findIndex((r) => r.path === st.last);
    const [a, b] = other < 0 ? [index, index] : [Math.min(index, other), Math.max(index, other)];
    for (let i = a; i <= b; i += 1) st.picked[value ? "add" : "delete"](shown[i].path);
  }

  function paintResults() {
    if (!controlsReady) return;
    compute();
    const n = chosen.length;
    countLine.textContent = `확정할 페이지 ${num(n)}개`;
    previewLine.textContent = n
      ? chosen.slice(0, PREVIEW).map((r) => r.title || r.path).join(", ") + (n > PREVIEW ? ` 외 ${num(n - PREVIEW)}개` : "")
      : "";
    submit.disabled = n === 0;
    submit.textContent = `초안 ${num(n)}개 확정`;
    const pick = st.scope === "pick";
    const all = pick && shown.length > 0 && shown.every((r) => st.picked.has(r.path));
    const some = pick && shown.some((r) => st.picked.has(r.path));
    const header = pick && shown.length ? h("label", { class: "wcf-all" },
      (() => {
        const box = h("input", { type: "checkbox", checked: all, "data-key": "wcf-select-all",
          onclick: () => { for (const r of shown) st.picked[box.checked ? "add" : "delete"](r.path); st.last = null; paintResults(); } });
        box.indeterminate = some && !all;
        return box;
      })(),
      h("span", null, `보이는 ${num(shown.length)}개 모두 고르기`)) : null;
    const items = shown.slice(0, SHOWN).map((r, i) => {
      const id = `wcf-r${i}`;
      const meta = [kindWord(r.kind), folderWord(r.folder), sourceWord(r.source), bytes(r.bytes || 0),
        r.changed ? when(new Date(r.changed * 1000).toISOString()) : ""].filter(Boolean).join(" · ");
      const title = r.title || r.path;
      const box = pick ? h("input", { type: "checkbox", id, checked: st.picked.has(r.path), "aria-label": `${title} 고르기`,
        "data-key": `wcf-item-${i}`,
        onclick: (e) => {
          if (e.shiftKey && st.last !== null) range(i, box.checked);
          else st.picked[box.checked ? "add" : "delete"](r.path);
          st.last = r.path;
          paintResults();
        } }) : null;
      return h("li", { class: "wcf-item" }, box,
        h("div", { class: "wcf-text" }, h(pick ? "label" : "span", { class: "wcf-title", for: pick ? id : null }, title),
          h("span", { class: "wcf-meta" }, meta)));
    });
    fill(listBox, header,
      shown.length ? h("ul", { class: "wcf-list", role: "list", "aria-label": "확정 후보" }, items)
        : h("p", { class: "help" }, rows.length && !st.term ? "이 범위에 초안이 없습니다." : "조건에 맞는 초안이 없습니다."),
      shown.length > SHOWN ? h("p", { class: "help" }, `${num(shown.length - SHOWN)}개 더 있습니다 · 제목으로 좁히세요`) : null);
  }

  async function send() {
    if (!rows || !chosen.length) return;
    dialog.setError(null);
    await busy(submit, async () => {
      try {
        const reply = await app.api(`${base}/confirm`, "POST", { items: chosen.map((r) => ({ path: r.path, sha: r.sha })) });
        dialog.close();
        if (at === app.state.turn) after(reply.job);
      } catch (error) {
        dialog.setError(error);
      }
    });
  }
}

// --- 설정 card ----------------------------------------------------------------------------------

export function autoConfirmCard(app) {
  const card = h("div", { class: "card set-card", "data-key": "set-wiki-confirm" });
  const ENDPOINT = "/api/settings/wiki/confirm";

  async function load() {
    fill(card, skeleton());
    let now;
    try {
      now = await app.api(ENDPOINT);
    } catch (error) {
      fill(card, errorCallout(error, "위키 확정 설정을 불러오지 못했습니다."), btn("다시 시도", load, { attrs: { "data-key": "set-wiki-confirm-retry" } }));
      return;
    }
    fill(card,
      h("h3", null, "AI 페이지 확정"),
      switchControl({ label: "AI가 만든 새 페이지를 바로 확정", checked: !!now.auto, key: "set-wiki-confirm-auto", describedby: "set-wiki-confirm-help",
        onchange: async (next) => {
          const saved = await app.api(ENDPOINT, "PUT", { auto: next });
          toast(saved.auto ? "새 AI 페이지를 바로 확정합니다." : "새 AI 페이지를 초안으로 저장합니다.");
        } }),
      h("p", { class: "help", id: "set-wiki-confirm-help" },
        "켜 두면 위키 만들기가 새로 만든 페이지를 초안 없이 확정 상태로 저장합니다. 사람이 고친 문서는 덮어쓰지 않고, 새 내용은 갱신 대기로 따로 보여 줍니다. 끄면 예전처럼 AI 초안으로 저장합니다."));
  }

  load();
  return card;
}
