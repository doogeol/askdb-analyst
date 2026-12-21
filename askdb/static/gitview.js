// History and whole files of a git source, as askdb reads them from the repository.
//   logCard(app, item, key)   commits, each opening to its real diff
//   codeCard(app, item, key)  a committed file, 500 lines at a time
//   browser(app, names)       the 비교 view's "Git 기록 · 파일": source, version, file
import { h, btn, callout, errorCallout, skeleton, copyText, fill, lineBlock, num as safeNum } from "./ui.js";
import { langOf } from "./code.js";
import * as diffView from "./diff.js";

const url = (app, source, what, query) =>
  `${app.base()}/sources/${encodeURIComponent(source)}/git/${what}?${new URLSearchParams(query)}`;
const num = (n) => safeNum(Number(n));

export function logCard(app, item, key) {
  const box = h("div", { class: "card show-card git-log" });
  const commits = [...item.commits], open = new Map();  // sha -> node
  let more = item.more, problem = null;

  const toggle = async (commit, button) => {
    const slot = button.parentElement.lastElementChild;
    const expanded = button.getAttribute("aria-expanded") === "true";
    button.setAttribute("aria-expanded", String(!expanded));
    slot.hidden = expanded;
    if (expanded || open.has(commit.sha)) return;
    open.set(commit.sha, slot);
    fill(slot, skeleton());
    try {
      const query = { rev: commit.sha, ...(item.path ? { path: commit.path || item.path } : {}) };
      const found = await app.api(url(app, item.source, "commit", query));
      fill(slot, diffView.answer(found, `${key}-${commit.sha.slice(0, 12)}`));
    } catch (error) {
      open.delete(commit.sha);
      fill(slot, errorCallout(error));
    }
  };

  const older = async () => {
    problem = null;
    try {
      const found = await app.api(url(app, item.source, "log",
        { rev: item.rev, path: item.path, skip: item.skip + commits.length }));
      commits.push(...found.commits);
      more = found.more;
    } catch (error) {
      problem = error;
    }
    paint();
  };

  const row = (commit, i) => {
    const slot = open.get(commit.sha) || h("div", { class: "git-diff", hidden: true });
    return h("li", null,
      h("button", { type: "button", class: "git-commit", "data-key": `${key}-commit-${i}`,
        "aria-expanded": String(!slot.hidden), onclick: (e) => toggle(commit, e.currentTarget) },
      h("span", { class: "mono git-sha" }, commit.sha.slice(0, 7)),
      h("span", { class: "git-subject" }, commit.subject, commit.merge ? " (병합)" : ""),
      h("span", { class: "help" }, `${commit.author} · ${String(commit.at).slice(0, 10)}`)),
      slot);
  };

  function paint() {
    fill(box,
      h("p", { class: "git-head mono" }, `${item.source} · ${item.rev || "HEAD"}${item.path ? ` · ${item.path}` : ""} 커밋 ${num(commits.length)}개`),
      commits.length ? h("ol", { class: "git-commits" }, commits.map(row))
        : callout("info", h("p", null, "커밋이 없습니다.")),
      more && h("p", { class: "help" }, "더 오래된 커밋이 있습니다."),
      !more && item.shallow && h("p", { class: "help" }, "askdb가 받아 둔 범위까지만 보입니다. 더 오래된 커밋은 저장소에 있을 수 있습니다."),
      problem && errorCallout(problem),
      more && btn("이전 커밋 더 보기", older, { kind: "small", attrs: { "data-key": `${key}-older` } }));
  }
  paint();
  return box;
}

export function codeCard(app, item, key) {
  const box = h("div", { class: "card show-card git-code" });
  let data = item, problem = null;

  const turn = async (start) => {
    problem = null;
    try {
      data = await app.api(url(app, item.source, "file", { rev: data.sha, path: item.path, from: start }));
    } catch (error) {
      problem = error;
    }
    paint();
  };

  function paint() {
    const block = lineBlock(data.text.split("\n"), { from: data.from, lang: langOf(data.path) });
    block.setAttribute("role", "region");
    block.setAttribute("aria-label", `${data.path} 내용`);
    const paged = data.total > data.page;
    fill(box,
      h("div", { class: "show-cap" },
        h("span", { class: "mono show-name" }, `${data.source}/${data.path} · 커밋 ${data.sha.slice(0, 7)} · ${num(data.total)}행`),
        h("span", { class: "dv-state same", title: "이 커밋 시점의 파일 전체입니다. 무엇이 추가·삭제됐는지는 표시하지 않습니다." }, "전체 파일 · 변경 표시 없음"),
        btn("복사", () => copyText(data.text), { kind: "quiet small", glyph: "copy", attrs: { "data-key": `${key}-copy` } })),
      block,
      paged && h("p", { class: "help" }, `파일이 길어 ${num(data.page)}행씩 보여 줍니다. 지금 ${num(data.from)}–${num(data.to)}행입니다.`),
      problem && errorCallout(problem),
      paged && h("div", { class: "row" },
        btn("앞", () => turn(Math.max(1, data.from - data.page)),
          { kind: "small", glyph: "left", attrs: { "data-key": `${key}-prev`, disabled: data.from <= 1 } }),
        btn("다음", () => turn(data.to + 1),
          { kind: "small", glyph: "right", attrs: { "data-key": `${key}-next`, disabled: data.to >= data.total } })));
  }
  paint();
  return box;
}

export function browser(app, names) {
  const out = h("div", { class: "git-out" });
  const list = h("datalist", { id: "git-paths" });
  const source = h("select", { class: "input", "aria-label": "Git 자료", "data-key": "git-source" },
    names.map((n) => h("option", { value: n }, n)));
  const rev = h("select", { class: "input", "aria-label": "브랜치, 태그, 커밋", "data-key": "git-rev" });
  const path = h("input", { type: "text", class: "input mono grow", list: "git-paths", "aria-label": "파일 경로",
    placeholder: "파일 경로 (비우면 전체 기록)", "data-key": "git-path" });
  let loaded = "", seq = 0;

  const paths = async () => {
    try {
      const found = await app.api(url(app, source.value, "paths", { rev: rev.value }));
      fill(list, found.paths.map((p) => h("option", { value: p })));
    } catch (error) {
      fill(out, errorCallout(error));
    }
  };

  const load = async () => {
    if (loaded === source.value) return;
    const name = source.value;
    try {
      const found = await app.api(`${app.base()}/sources/${encodeURIComponent(name)}/git`);
      if (name !== source.value) return;
      loaded = name;
      const option = (value, label) => h("option", { value }, label);
      fill(rev, option("", "현재 브랜치 (HEAD)"),
        h("optgroup", { label: "브랜치 · 태그" }, found.refs.map((r) => option(r.name, r.name))),
        h("optgroup", { label: "커밋" }, found.commits.map((c) =>
          option(c.sha, `${c.sha.slice(0, 7)} ${c.subject} · ${String(c.committed_at).slice(0, 10)}`))));
      paths();
    } catch (error) {
      fill(out, errorCallout(error));
    }
  };

  const show = async (what) => {
    const mine = ++seq, file = path.value.trim(), name = source.value;
    if (what === "file" && !file) return fill(out, callout("info", h("p", null, "파일 경로를 고르세요.")));
    fill(out, skeleton());
    try {
      const found = await app.api(url(app, name, what, { rev: rev.value, path: file }));
      if (mine !== seq) return;
      const card = what === "log" ? logCard(app, found, "git-log")
        : what === "file" ? codeCard(app, found, "git-file") : diffView.answer(found, "git-commit");
      fill(out, card);
    } catch (error) {
      if (mine === seq) fill(out, errorCallout(error));
    }
  };

  source.addEventListener("change", () => { loaded = ""; path.value = ""; fill(out); load(); });
  rev.addEventListener("change", paths);
  const button = (label, what) => btn(label, () => show(what), { kind: "small", attrs: { "data-key": `git-${what}` } });
  const box = h("details", { class: "git-browser" },
    h("summary", { "data-key": "git-open" }, "Git 기록 · 파일 보기"),
    h("div", { class: "row git-form" }, source, rev, path, list,
      button("기록", "log"), button("파일 보기", "file"), button("이 커밋의 변경", "commit")),
    out);
  box.addEventListener("toggle", () => { if (box.open) load(); });
  return box;
}
