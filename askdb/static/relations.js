// Bounded graph analysis. Missing links cannot become a bridge between two real notes.
import { h, btn, num, openDialog } from "./ui.js";

export function analyse(network) {
  const byId = new Map(), broken = [], oneWay = [], groups = [];
  for (const [id, title, missing] of network.nodes) {
    byId.set(id, { id, title, missing, inbound: new Set(), outbound: new Set(), near: new Set() });
  }
  for (const [a, b, count] of network.edges) {
    const from = byId.get(a), to = byId.get(b);
    if (!from || !to || from === to) continue;
    if (to.missing) { broken.push({ from, to, count }); continue; }
    from.outbound.add(b); to.inbound.add(a);
    from.near.add(b); to.near.add(a);
  }
  const nodes = [...byId.values()].filter((n) => !n.missing);
  for (const node of nodes) {
    for (const id of node.outbound) if (!node.inbound.has(id)) oneWay.push([node, byId.get(id)]);
  }
  const rank = (a, b) => b.inbound.size - a.inbound.size || b.near.size - a.near.size || a.title.localeCompare(b.title, "ko");
  const hubs = nodes.filter((n) => n.near.size).sort(rank);
  const seen = new Set();
  for (const node of hubs) {
    if (seen.has(node.id)) continue;
    const group = [node];
    seen.add(node.id);
    for (let i = 0; i < group.length; i++) {
      for (const id of group[i].near) if (!seen.has(id)) { group.push(byId.get(id)); seen.add(id); }
    }
    groups.push(group);
  }
  groups.sort((a, b) => b.length - a.length);
  return { byId, nodes, hubs, broken, oneWay, groups, orphans: nodes.filter((n) => !n.near.size) };
}

export function shortest(model, from, to) {
  const previous = new Map([[from, null]]), queue = [from];
  if (!model.byId.has(from) || !model.byId.has(to)) return [];
  for (let i = 0; i < queue.length; i++) {
    const id = queue[i];
    if (id === to) {
      const path = [];
      for (let at = id; at != null; at = previous.get(at)) path.push(model.byId.get(at));
      return path.reverse();
    }
    for (const near of model.byId.get(id).near) {
      if (previous.has(near)) continue;
      previous.set(near, id); queue.push(near);
    }
  }
  return [];
}

const tip = (text) => h("p", { class: "help" }, text);
const small = (label, run) => btn(label, run, { kind: "small" });

export function analysisPanel(network, { choose, highlight, suggest }) {
  const model = analyse(network);
  const { hubs, groups, oneWay, broken, orphans, nodes } = model;
  const link = (n) => h("button", { type: "button", class: "wk-blbtn", onclick: () => choose(n) }, n.title);
  const mark = (list) => small("강조", () => highlight(list.map((n) => n.id)));
  const block = (title, text, rows, cells) => {
    const body = h("tbody");
    let end = 0;
    const more = small("더 보기", () => {
      for (const r of rows.slice(end, end + 30)) body.append(h("tr", null, cells(r).map((v) => h("td", null, v))));
      end += 30;
      more.hidden = end >= rows.length;
    });
    const section = h("details", { ontoggle: () => { if (section.open && !end) more.click(); } },
      h("summary", null, `${title} ${num(rows.length)}건`), tip(text),
      h("table", { class: "wg-table", "aria-label": title }, body), more);
    return section;
  };
  const all = (label, index) => h("select", { class: "input", "aria-label": label },
    nodes.map((n, i) => h("option", { value: n.id, selected: i === index }, n.title)));
  const from = all("시작 노트", 0), to = all("도착 노트", 1), chain = h("div", { role: "status", class: "row" });
  const trace = () => {
    const path = shortest(model, from.value, to.value);
    highlight(path.map((n) => n.id));
    chain.replaceChildren(...(path.length ? path.flatMap((n, i) => i ? [" → ", link(n)] : [link(n)]) : ["두 노트를 잇는 경로가 없습니다."]));
  };
  return h("div", { class: "wg-analysis" },
    network.cut && tip("분석 범위를 줄였습니다. 선택한 노트 주변에서 다시 확인하세요."),
    tip("연결된 노트의 수와 다른 노트에서 참조한 횟수를 셉니다. 강조는 현재 그림에 있는 노트에 적용합니다."),
    block("중심 노트", "다른 노트가 많이 가리키는 순서입니다. 중심 노트의 내용과 근거를 먼저 확인하세요.", hubs,
      (n) => [link(n), `이웃 ${num(n.near.size)}개 · 역링크 ${num(n.inbound.size)}개`, mark([n])]),
    block("고립 노트", "실제 노트로 이어지는 링크가 없습니다. 관련 글에 [[노트 이름]]을 추가하세요.", orphans,
      (n) => [link(n), small("AI에게 연결 묻기", () => suggest(n)), mark([n])]),
    block("끊긴 링크", "대상 노트가 없습니다. 왼쪽 노트에서 표기를 고치거나 새 노트를 만드세요.", broken,
      (edge) => [link(edge.from), `${edge.to.title} · ${num(edge.count)}회`, small("노트 만들기", () => choose(edge.to)), mark([edge.from, edge.to])]),
    block("한 방향 링크", "왼쪽에서 오른쪽으로만 가리킵니다. 돌아올 길이 필요하면 반대쪽에도 링크를 추가하세요.", oneWay,
      ([a, b]) => [link(a), "→", link(b), mark([a, b])]),
    block("연결 묶음", "링크를 따라 서로 오갈 수 있는 노트입니다. 관련 묶음 사이에 연결을 추가할 수 있습니다.", groups,
      (group) => [link(group[0]), `${num(group.length)}개 · ${group.slice(1, 4).map((n) => n.title).join(", ")}`, mark(group)]),
    nodes.length > 1 && h("details", null, h("summary", null, "최단 경로"), tip("화살표 방향에 관계없이 두 노트 사이에서 가장 짧은 길을 찾습니다."),
      h("div", { class: "row" }, from, "→", to, small("경로 찾기", trace)), chain), small("강조 해제", () => highlight([])));
}

// Only structured references and explicit markers become nodes. No model call or background query.
export function answerNetwork(entry) {
  const nodes = new Map(), edges = new Map(), owners = new Map();
  const add = (id, kind, title, source) => {
    if (!nodes.has(id)) nodes.set(id, { id, kind, title, source, links_in: 0, links_out: 0 });
    return nodes.get(id);
  };
  const connect = (a, b, label) => {
    const key = JSON.stringify([a.id, b.id, label]);
    if (a === b || edges.has(key)) return;
    edges.set(key, { from: a.id, to: b.id, label, count: 1 });
    a.links_out++; b.links_in++;
  };
  const root = add("answer", "answer", "이 답변");
  const evidence = Array.isArray(entry.evidence) && entry.evidence.length ? entry.evidence : entry.sources || [];
  for (const ref of evidence.slice(0, 200)) {
    if (!ref || (!ref.path && ref.kind !== "sql")) continue;
    const kind = ref.source === "wiki" ? "note" : ref.kind === "sql" || Number.isInteger(ref.table) ? "table" : "document";
    const title = String(ref.spec || ref.path || "결과 표").slice(0, 160);
    const node = add(JSON.stringify([kind, ref.source, ref.path, ref.table]), kind, title, ref);
    connect(root, node, "인용함");
    if (ref.owner) {
      const owner = String(ref.owner).slice(0, 40);
      connect(add("owner:" + owner, "owner", owner), node, "담당");
      if (owners.has(owner)) connect(owners.get(owner), node, "같은 담당");
      else owners.set(owner, node);
    }
  }
  const text = String(entry.text || "").slice(0, 60000);
  for (const part of text.split(/\n/)) {
    if (nodes.size >= 300) break;
    const found = [];
    for (const match of part.matchAll(/(?:^|\s)@(\p{L}[\p{L}0-9_.-]{0,38})|(?:^|\s)#([\p{L}0-9_-]{1,40})|\*\*([^*\n]{1,50})\*\*|\[\[([^\]\n]{1,80})\]\]/gu)) {
      const title = match[1] || match[2] || match[3] || match[4], kind = match[1] ? "owner" : match[2] ? "issue" : match[3] ? "concept" : "note";
      const node = add(kind + ":" + title, kind, title);
      connect(root, node, "언급함");
      found.push(node);
      if (found.length >= 15 || nodes.size >= 300) break;
    }
    for (const node of found) if (node.kind === "owner") {
      for (const other of found) if (other.kind === "issue") connect(node, other, "같은 줄에 언급");
    }
  }
  const degree = (n) => n.links_in + n.links_out;
  const ranked = [...nodes.values()].filter((n) => n !== root).sort((a, b) => degree(b) - degree(a));
  return { nodes: [root, ...ranked], edges: [...edges.values()].sort((a, b) => (a.from === root.id) - (b.from === root.id)) };
}

export function saveRelations(app, graph) {
  const byId = new Map(graph.nodes.map((n) => [n.id, n.title]));
  const rows = graph.edges.slice(0, 500).map((e) => [byId.get(e.from), e.label, byId.get(e.to)]);
  const input = h("input", { class: "input", value: "답변의 연결 관계", maxlength: 120, "aria-label": "노트 제목" });
  const button = h("button", { type: "submit", class: "btn primary" }, "저장");
  const project = app.state.id;
  const dialog = openDialog({ title: "연결 관계를 노트로 저장",
    body: [tip(`제목과 관계가 담긴 표 ${num(rows.length)}행을 위키에 새로 저장합니다. 이름과 경로가 포함될 수 있습니다.`), input],
    footer: [small("취소", () => dialog.close()), button], onSubmit: async () => {
      if (button.disabled || app.state.id !== project) return;
      button.disabled = true;
      try {
        const result = await app.api(`${app.base()}/wiki/graph/note`, "POST", { title: input.value, rows });
        if (app.state.id !== project) return;
        dialog.close();
        app.wikiChanged();
        app.go("wiki", project, { rest: result.path.split("/") });
      } catch (error) { dialog.setError(error); }
      finally { button.disabled = false; }
    } });
}
