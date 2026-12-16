// 설정 › 외부 도구: external MCP servers (외부 도구(MCP)) and skills (스킬), the chat's picker, the
// '물어보고 실행' question, and the 근거 lines of an answer. Everything that comes from outside (tool names,
// descriptions, skill text, server messages, arguments) is put on the page as text nodes only.
import { btn, busy, bytes, callout, codeBlock, confirmDialog, dataTable, errorCallout, fill, h, icon, openDialog,
  openMenu, summary, switchControl, toast, when } from "./ui.js";
import { pickButtons } from "./picker.js";

const URL_ = "/api/ext";
const KINDS = [["stdio", "이 PC에서 실행 (stdio)", "이 PC의 프로그램을 실행해 연결합니다."],
  ["http", "주소로 연결 (HTTP)", "주소로 요청을 보내 연결합니다."]];
const TRANSPORTS = [["auto", "자동"], ["streamable", "streamable HTTP"], ["sse", "SSE"]];
const PREFIXES = [["", "없음"], ["Bearer ", "Bearer"], ["Basic ", "Basic"], ["Token ", "Token"]];
const SOURCES = [["vault", "비밀 저장소"], ["inherit", "이 PC의 값"]];
const MODES = [["off", "사용 안 함"], ["ask", "물어보고 실행"], ["auto", "자동 실행"]];
const FLAGS = { destructive: ["되돌릴 수 없을 수 있음", "crit"], maybe_destructive: ["되돌릴 수 없을 수 있음 (표시 없음)", "crit"],
  open_world: ["외부와 통신", "crit"], changes: ["무언가를 바꿈", "warn"], hidden: ["숨은 문자 있었음", "warn"],
  suspicious: ["지시처럼 보이는 문장", "crit"], huge_schema: ["입력 형식이 너무 큼", "warn"] };
const AUTO_TEXT = "자동 실행: 호출할 때마다 묻지 않습니다. 읽기 전용 도구에만 쓸 수 있습니다.";
const HTTP_WARN = "http 주소는 암호화되지 않습니다. 같은 망의 누구나 요청과 헤더 값을 볼 수 있습니다. 믿을 수 있는 내부망에서만 켜세요.";
const NO_VALUES = "값은 가져오지 않습니다. 비밀 저장소에 직접 적으세요.";
const SKILL_NOTICE = "이 스킬의 글은 질문과 함께 AI 연결로 보내집니다. askdb는 스킬 안의 스크립트를 실행하지 않습니다. 지침과 참고 파일 목록만 씁니다.";
const OUTCOME = { ok: "완료", error: "도구가 오류를 돌려줌", refused: "실행 안 함", failed: "실패", timeout: "시간 초과" };
const HOW = { picked: "직접 고름", mentioned: "@로 부름", default: "기본으로 켬", match: "질문과 관련" };
const SKILL_MODE = { full: "전체 글", index: "설명만", cut: "앞부분만", changed: "폴더가 바뀌어 쓰지 않음" };

// The chat's picker hears when the settings card changed something.
const listeners = new Set();
const notify = () => listeners.forEach((listener) => listener());

const chips = (list) => list.map(([label, kind]) => h("span", { class: `chip ${kind || ""}`.trim() }, label));
const commandLine = (stdio) => h("span", { class: "row ext-args" },
  h("code", { class: "mono", translate: "no" }, stdio.command),
  (stdio.args || []).map((arg) => h("code", { class: "chip mono", translate: "no" }, arg)));
const plain = (text, key) => h("div", { class: "set-licence ext-text", tabindex: "0", role: "region",
  "aria-label": key, "data-scroll": key }, text);

// --- 설정 › 외부 도구 ---------------------------------------------------------------------------

export function extCard(app, card) {
  let data = null, loadError = null, audit = null, backupResult = null;
  const errors = new Map();     // server or skill id (or "card") -> the last refusal shown in its row
  const stderrs = new Map();    // server id -> what the server wrote while its tools were fetched
  const opened = new Set();     // ids of rows the person opened
  const secretDrafts = new Map();  // "sid:which:name" -> typed, not yet saved
  const fileInput = h("input", { type: "file", accept: ".json,application/json", hidden: true,
    "aria-label": "백업 파일 고르기", onchange: () => importBackup() });

  const take = (view) => {
    data = { policy: view.policy, servers: view.servers, skills: view.skills };
    notify();
  };
  const fail = (key, error) => { errors.set(key, error); };
  // One request of a row: its refusal is shown in that row, the card repainted either way.
  async function act(button, key, work) {
    const run = async () => {
      try {
        errors.delete(key);
        await work();
      } catch (error) { fail(key, error); }
    };
    if (button) await busy(button, run); else await run();
    paint();
  }

  // --- the server form (서버 추가 / 편집) ---------------------------------------------------------

  function serverDialog(server) {
    const s = server?.stdio, x = server?.http;
    const form = { name: server?.name || "", kind: server?.kind || "stdio", command: s?.command || "",
      args: s?.args?.length ? [...s.args] : [""], env: (s?.env || []).map((e) => ({ ...e })), cwd: s?.cwd || "",
      url: x?.url || "", transport: x?.transport || "auto", headers: (x?.headers || []).map((e) => ({ ...e })),
      allow_http: !!x?.allow_http, concurrency: server?.concurrency || 1 };
    const box = h("div", { class: "stack ext-form" });
    const field = (key, label, value, set, extra = {}, help = null, choose = null) => h("div", { class: "field" },
      h("label", { for: `ext-f-${key}` }, label),
      h("input", { type: "text", id: `ext-f-${key}`, "data-key": `ext-f-${key}`, value, spellcheck: "false",
        autocomplete: "off", maxlength: "1000", "aria-describedby": help ? `ext-f-${key}-help` : null,
        oninput: (e) => set(e.target.value), ...extra }),
      choose && h("div", { class: "row" }, choose),
      help && h("p", { class: "help", id: `ext-f-${key}-help` }, help));
    const chosen = (name) => (path) => { form[name] = path; paintForm(); };
    const select = (key, label, options, value, set) => [
      h("label", { for: key, class: "sr" }, label),
      h("select", { id: key, "data-key": key, onchange: (e) => set(e.target.value) },
        options.map(([id, text]) => h("option", { value: id, selected: id === value }, text)))];
    const remove = (key, label, list, i) => btn(null, () => { list.splice(i, 1); paintForm(); }, {
      kind: "quiet iconbtn small", glyph: "x", attrs: { "aria-label": label, "data-key": key } });
    const add = (key, label, list, item, focus) => btn(label, () => {
      list.push(item);
      paintForm();
      box.querySelector(`[data-key="${focus(list.length - 1)}"]`)?.focus();
    }, { kind: "quiet small", glyph: "plus", attrs: { "data-key": key } });
    const rowInput = (key, label, value, set, extra = {}) => [h("label", { for: key, class: "sr" }, label),
      h("input", { type: "text", class: "input grow", id: key, "data-key": key, value, spellcheck: "false",
        autocomplete: "off", maxlength: "1000", oninput: (e) => set(e.target.value), ...extra })];

    const stdioPart = () => [
      field("command", "실행 명령", form.command, (v) => { form.command = v; },
        { placeholder: "/usr/local/bin/my-server", translate: "no" },
        "프로그램의 경로나 이름입니다. 셸을 거치지 않고 바로 실행합니다.",
        pickButtons({ kind: "file", key: "ext-f-command", title: "실행 파일 선택",
          initial: () => form.command.trim(), onPick: chosen("command") })),
      h("fieldset", { class: "stack", "aria-describedby": "ext-f-args-help" }, h("legend", { class: "label" }, "인자"),
        h("p", { class: "help", id: "ext-f-args-help" }, "한 칸에 인자 하나씩 적습니다. 셸 명령 한 줄이 아닙니다."),
        form.args.map((arg, i) => h("div", { class: "row ext-line" },
          rowInput(`ext-f-arg-${i}`, `인자 ${i + 1}`, arg, (v) => { form.args[i] = v; }, { translate: "no" }),
          remove(`ext-f-arg-x-${i}`, `인자 ${i + 1} 빼기`, form.args, i))),
        h("div", { class: "row" }, add("ext-f-arg-add", "인자 추가", form.args, "", (i) => `ext-f-arg-${i}`))),
      h("fieldset", { class: "stack", "aria-describedby": "ext-f-env-help" }, h("legend", { class: "label" }, "환경 변수"),
        h("p", { class: "help", id: "ext-f-env-help" },
          "적은 이름만 프로그램에 넘깁니다. 비밀 저장소: 값을 등록한 뒤 이 화면에서 적습니다. 이 PC의 값: askdb가 가진 같은 이름의 값을 넘깁니다."),
        form.env.map((item, i) => h("div", { class: "row ext-line" },
          rowInput(`ext-f-env-${i}`, `환경 변수 ${i + 1} 이름`, item.name, (v) => { item.name = v; },
            { placeholder: "API_KEY", maxlength: "100", translate: "no" }),
          select(`ext-f-env-src-${i}`, `환경 변수 ${i + 1} 값의 출처`, SOURCES, item.source, (v) => { item.source = v; }),
          remove(`ext-f-env-x-${i}`, `환경 변수 ${i + 1} 빼기`, form.env, i))),
        h("div", { class: "row" }, add("ext-f-env-add", "환경 변수 추가", form.env, { name: "", source: "vault" },
          (i) => `ext-f-env-${i}`))),
      field("cwd", "작업 폴더 (선택)", form.cwd, (v) => { form.cwd = v; }, { translate: "no" },
        "비워 두면 빈 임시 폴더에서 시작합니다.",
        pickButtons({ kind: "folder", key: "ext-f-cwd", title: "작업 폴더 선택",
          initial: () => form.cwd.trim(), onPick: chosen("cwd") }))];

    const httpPart = () => [
      field("url", "주소", form.url, (v) => { form.url = v; }, { inputmode: "url", placeholder: "https://example.com/mcp", translate: "no" }),
      h("div", { class: "field" }, h("label", { for: "ext-f-transport" }, "전송 방식"),
        h("select", { id: "ext-f-transport", "data-key": "ext-f-transport", onchange: (e) => { form.transport = e.target.value; } },
          TRANSPORTS.map(([id, text]) => h("option", { value: id, selected: id === form.transport }, text)))),
      h("fieldset", { class: "stack", "aria-describedby": "ext-f-hdr-help" }, h("legend", { class: "label" }, "헤더"),
        h("p", { class: "help", id: "ext-f-hdr-help" }, "이름과 값 앞에 붙일 말만 적습니다. 값은 등록한 뒤 비밀 저장소에 적습니다."),
        form.headers.map((item, i) => h("div", { class: "row ext-line" },
          rowInput(`ext-f-hdr-${i}`, `헤더 ${i + 1} 이름`, item.name, (v) => { item.name = v; },
            { placeholder: "Authorization", maxlength: "100", translate: "no" }),
          select(`ext-f-hdr-pre-${i}`, `헤더 ${i + 1} 값 앞에 붙일 말`, PREFIXES, item.prefix, (v) => { item.prefix = v; }),
          remove(`ext-f-hdr-x-${i}`, `헤더 ${i + 1} 빼기`, form.headers, i))),
        h("div", { class: "row" }, add("ext-f-hdr-add", "헤더 추가", form.headers, { name: "", prefix: "" },
          (i) => `ext-f-hdr-${i}`))),
      h("label", { class: "check" }, h("input", { type: "checkbox", checked: form.allow_http, "data-key": "ext-f-allow-http",
        "aria-describedby": "ext-f-allow-help", onchange: (e) => { form.allow_http = e.target.checked; } }),
      h("span", null, "내부망 http 허용")),
      h("p", { class: "help", id: "ext-f-allow-help" }, HTTP_WARN)];

    function paintForm() {
      fill(box,
        field("name", "이름", form.name, (v) => { form.name = v; }, { maxlength: "60" }),
        h("fieldset", { class: "stack" }, h("legend", { class: "label" }, "종류"),
          KINDS.map(([id, label, help]) => h("label", { class: "check" },
            h("input", { type: "radio", name: "ext-kind", value: id, checked: form.kind === id, "data-key": `ext-kind-${id}`,
              onchange: () => { form.kind = id; paintForm(); } }),
            h("span", null, label), h("span", { class: "small muted" }, help)))),
        form.kind === "stdio" ? stdioPart() : httpPart(),
        h("div", { class: "field" }, h("label", { for: "ext-f-conc" }, "동시 호출 수"),
          h("select", { id: "ext-f-conc", "data-key": "ext-f-conc", "aria-describedby": "ext-f-conc-help",
            onchange: (e) => { form.concurrency = Number(e.target.value); } },
          [1, 2, 3, 4].map((n) => h("option", { value: String(n), selected: n === form.concurrency }, String(n)))),
          h("p", { class: "help", id: "ext-f-conc-help" }, "이 서버에 한꺼번에 보낼 수 있는 호출 수입니다 (1~4).")));
    }

    const payload = () => {
      const base = { name: form.name.trim(), kind: form.kind, concurrency: form.concurrency };
      if (form.kind === "stdio") {
        return { ...base, command: form.command.trim(), args: form.args.filter((a) => a !== ""),
          env: form.env.filter((e) => e.name.trim()).map((e) => ({ name: e.name.trim(), source: e.source })),
          cwd: form.cwd.trim() || null };
      }
      return { ...base, url: form.url.trim(), transport: form.transport, allow_http: form.allow_http,
        headers: form.headers.filter((e) => e.name.trim()).map((e) => ({ name: e.name.trim(), prefix: e.prefix })) };
    };

    paintForm();
    const save = h("button", { type: "submit", class: "btn primary", "data-key": "ext-f-save" }, server ? "저장" : "추가");
    const dialog = openDialog({
      title: server ? `서버 편집: ${server.name}` : "서버 추가", wide: true, body: box,
      footer: [btn("취소", () => dialog.close()), save],
      onSubmit: () => busy(save, async () => {
        try {
          const view = server ? await app.api(`${URL_}/servers/${server.id}`, "PUT", payload())
            : await app.api(`${URL_}/servers`, "POST", payload());
          take(view);
          if (view.id) opened.add(view.id);
          dialog.close();
          toast(server ? "서버 설정을 저장했습니다. 바뀐 부분이 있으면 도구 목록을 다시 가져와 확인하세요." : "서버를 추가했습니다. 도구 목록을 가져와 확인하세요.");
          paint();
        } catch (error) { dialog.setError(error); }
      }),
    });
  }

  // --- 설정 파일에서 가져오기 -------------------------------------------------------------------

  async function importDialog() {
    let path = "", found = null;
    const picked = new Set();
    const box = h("div", { class: "stack" });
    const go = h("button", { type: "submit", class: "btn primary", "data-key": "ext-imp-go", disabled: true }, "선택한 서버 가져오기");
    let dialog = null;
    let candidates = [];
    try { candidates = (await app.api(`${URL_}/import/candidates`)).files || []; } catch { candidates = []; }

    async function scan(button) {
      await busy(button, async () => {
        try {
          dialog.setError(null);
          found = await app.api(`${URL_}/import/scan`, "POST", { path });
          picked.clear();
          for (const s of found.servers) if (!s.problems.length) picked.add(s.name);
        } catch (error) { found = null; dialog.setError(error); }
      });
      paintImport();
    }
    const serverLine = (s) => {
      const id = `ext-imp-${found.servers.indexOf(s)}`;
      const names = s.kind === "stdio" ? (s.env || []).map((e) => e.name) : (s.headers || []).map((e) => e.name);
      return h("li", { class: "stack ext-item" },
        h("label", { class: "check" },
          h("input", { type: "checkbox", id, "data-key": id, checked: picked.has(s.name), disabled: s.problems.length > 0,
            onchange: (e) => { if (e.target.checked) picked.add(s.name); else picked.delete(s.name); go.disabled = !picked.size; } }),
          h("span", { class: "label" }, s.name), h("span", { class: "chip" }, s.kind === "stdio" ? "이 PC에서 실행" : "주소로 연결")),
        s.kind === "stdio" ? commandLine({ command: s.command || "", args: s.args || [] })
          : h("code", { class: "mono", translate: "no" }, s.url || ""),
        names.length > 0 && h("p", { class: "small" }, `${s.kind === "stdio" ? "환경 변수" : "헤더"} 이름: `,
          names.map((n, i) => [i ? ", " : "", h("code", { class: "mono", translate: "no" }, n)])),
        names.length > 0 && h("p", { class: "help" }, NO_VALUES),
        s.problems.map((p) => h("p", { class: "error" }, p)));
    };
    function paintImport() {
      fill(box,
        candidates.length > 0 && h("div", { class: "stack" }, h("p", { class: "label" }, "이 PC에서 찾은 설정 파일"),
          h("div", { class: "row" }, candidates.map((c, i) => btn(`${c.label} · ${c.path}`, (e) => { path = c.path; paintImport(); scan(e.currentTarget); },
            { kind: "small", attrs: { "data-key": `ext-imp-c-${i}` } })))),
        h("div", { class: "field" }, h("label", { for: "ext-imp-path" }, "설정 파일 경로"),
          h("div", { class: "row" },
            h("input", { type: "text", class: "input grow", id: "ext-imp-path", "data-key": "ext-imp-path", value: path,
              spellcheck: "false", autocomplete: "off", translate: "no", "aria-describedby": "ext-imp-help",
              oninput: (e) => { path = e.target.value; } }),
            pickButtons({ kind: "file", key: "ext-imp-path", title: "설정 파일 선택",
              initial: () => path.trim(), onPick: (got) => { path = got; paintImport(); } }),
            btn("읽기", (e) => scan(e.currentTarget), { kind: "small", attrs: { "data-key": "ext-imp-scan" } })),
          h("p", { class: "help", id: "ext-imp-help" }, "파일을 읽기만 합니다. 서버를 실행하지 않습니다.")),
        found && h("div", { class: "stack" },
          h("p", { class: "small muted" }, `형식: ${found.format}`),
          h("ul", { class: "stack ext-list", "aria-label": "찾은 서버" }, found.servers.map(serverLine))));
      go.disabled = !picked.size;
    }
    paintImport();
    dialog = openDialog({
      title: "설정 파일에서 가져오기", wide: true, body: box,
      footer: [btn("취소", () => dialog.close()), go],
      onSubmit: () => busy(go, async () => {
        try {
          const view = await app.api(`${URL_}/import`, "POST", { path, names: [...picked] });
          take(view);
          dialog.close();
          toast(`서버 ${view.added}개를 가져왔습니다. 비밀 값을 적고 도구 목록을 가져와 확인하세요.`);
          paint();
        } catch (error) { dialog.setError(error); }
      }),
    });
  }

  // --- 내보내기 / 백업 파일 ---------------------------------------------------------------------

  async function exportFile(button) {
    await act(button, "card", async () => {
      const made = await app.api(`${URL_}/export`);
      const link = h("a", { href: URL.createObjectURL(new Blob([JSON.stringify(made, null, 1)], { type: "application/json" })),
        download: "askdb-external-tools.json", hidden: true });
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
      toast("내보냈습니다. 비밀 값과 허용은 들어가지 않습니다.");
    });
  }

  async function importBackup() {
    const file = fileInput.files[0];
    fileInput.value = "";
    if (!file) return;
    await act(null, "card", async () => {
      let given;
      try { given = JSON.parse(await file.text()); } catch { throw new Error("JSON 파일을 읽을 수 없습니다."); }
      const view = await app.api(`${URL_}/backup`, "POST", { data: given });
      take(view);
      backupResult = { added: view.added, skipped: view.skipped || [] };
    });
  }

  // --- one server -------------------------------------------------------------------------------

  async function fetchTools(server, button) {
    const stdio = server.kind === "stdio";
    const text = stdio
      ? ["이 PC에서 이 프로그램을 실행합니다: ", commandLine(server.stdio),
        server.resolved && h("span", { class: "small muted" }, ` (${server.resolved})`), ". 믿을 수 있는 프로그램인지 확인하세요."]
      : ["이 주소로 연결합니다: ", h("code", { class: "mono", translate: "no" }, server.http.url)];
    const ok = await confirmDialog({ title: "도구 목록 가져오기", text, ok: stdio ? "실행하고 가져오기" : "연결하고 가져오기" });
    if (!ok) return;
    await act(button, server.id, async () => {
      const got = await app.api(`${URL_}/servers/${server.id}/fetch`, "POST", { confirm: true });
      data.servers = data.servers.map((s) => (s.id === server.id ? got.server : s));
      stderrs.set(server.id, got.stderr || "");
      notify();
      toast("도구 목록을 가져왔습니다. 내용을 확인하세요.");
    });
  }

  async function setMode(server, tool, select) {
    const mode = select.value;
    if (mode === "auto" && !(await confirmDialog({ title: "자동 실행", text: AUTO_TEXT, ok: "자동 실행 켜기" }))) {
      select.value = tool.chosen;
      return;
    }
    const body = mode === "auto" ? { tool: tool.name, mode, confirm_auto: true } : { tool: tool.name, mode };
    await act(null, server.id, async () => take(await app.api(`${URL_}/servers/${server.id}/mode`, "PUT", body)));
  }

  const flowBlock = (server) => h("ul", { class: "stack ext-flow" }, server.data_flow.map((line) => h("li", null, line)));

  function secretRow(server, secret) {
    const key = `${server.id}:${secret.which}:${secret.name}`;
    const id = `ext-sec-${server.id}-${secret.which}-${secret.name}`;
    const save = async (button) => act(button, server.id, async () => {
      take(await app.api(`${URL_}/servers/${server.id}/secret`, "PUT",
        { which: secret.which, name: secret.name, value: secretDrafts.get(key) || "" }));
      secretDrafts.delete(key);
      toast(`${secret.name} 값을 비밀 저장소에 저장했습니다.`);
    });
    return h("div", { class: "row ext-line" },
      h("label", { for: id, class: "mono" }, secret.name),
      h("span", { class: `chip ${secret.present ? "good" : "warn"}` }, secret.present ? "저장됨" : "없음"),
      h("input", { type: "password", class: "input grow", id, "data-key": id, autocomplete: "new-password", spellcheck: "false",
        value: secretDrafts.get(key) || "", "aria-describedby": `ext-sec-help-${server.id}`,
        placeholder: secret.present ? "새 값으로 바꾸기" : "값", maxlength: "8000",
        oninput: (e) => secretDrafts.set(key, e.target.value),
        onkeydown: (e) => { if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); save(e.currentTarget.nextElementSibling); } } }),
      btn("저장", (e) => save(e.currentTarget), { kind: "small", attrs: { "data-key": `${id}-save` } }),
      secret.present && btn("지우기", (e) => act(e.currentTarget, server.id, async () => {
        take(await app.api(`${URL_}/servers/${server.id}/secret`, "PUT", { which: secret.which, name: secret.name, clear: true }));
      }), { kind: "quiet small", attrs: { "data-key": `${id}-clear`, "aria-label": `${secret.name} 값 지우기` } }));
  }

  const diffBlock = (diff) => diff && [
    diff.added?.length > 0 && h("p", null, "새 도구: ", diff.added.map((n, i) => [i ? ", " : "", h("code", { class: "mono" }, n)])),
    diff.removed?.length > 0 && h("p", null, "없어진 도구: ", diff.removed.map((n, i) => [i ? ", " : "", h("code", { class: "mono" }, n)])),
    (diff.changed || []).map((c) => h("div", { class: "stack" },
      h("p", null, h("code", { class: "mono" }, c.name), ` · 바뀐 곳: ${(c.what || []).join(", ")}`),
      h("div", { class: "ext-diff" },
        h("div", { class: "stack" }, h("span", { class: "small muted" }, "이전 설명"), plain(c.before || "", `${c.name} 이전 설명`)),
        h("div", { class: "stack" }, h("span", { class: "small muted" }, "지금 설명"), plain(c.after || "", `${c.name} 지금 설명`)))))];
  const diffEmpty = (diff) => !diff || (!diff.added?.length && !diff.removed?.length && !diff.changed?.length);
  const identityText = (identity) => [identity?.name, identity?.version].filter(Boolean).join(" ") || "(이름 없음)";

  function toolBlock(server, tool, i) {
    const id = `ext-mode-${server.id}-${i}`;
    const canPick = server.acknowledged && !tool.blocked;
    const options = MODES.filter(([mode]) => mode !== "auto" || tool.auto_ok || tool.chosen === "auto");
    return h("li", { class: "stack ext-tool" },
      h("div", { class: "row" }, h("code", { class: "mono ext-name", translate: "no" }, tool.name),
        tool.title && h("span", { class: "muted" }, tool.title),
        tool.read_only && h("span", { class: "chip good" }, "읽기 전용"),
        chips((tool.flags || []).filter((f) => FLAGS[f]).map((f) => FLAGS[f]))),
      h("p", { class: "ext-desc" }, tool.description || "(설명 없음)"),
      tool.blocked && h("p", { class: "error" }, tool.blocked),
      tool.why && !tool.blocked && h("p", { class: "small muted" }, tool.why),
      h("div", { class: "row" },
        h("label", { for: id, class: "small" }, "사용 방식"),
        h("select", { id, "data-key": id, disabled: !canPick && tool.chosen === "off",
          "aria-describedby": tool.read_only ? `${id}-hint` : null, onchange: (e) => setMode(server, tool, e.target) },
        options.map(([mode, label]) => h("option", { value: mode, selected: tool.chosen === mode,
          disabled: mode !== "off" && !canPick }, label))),
        tool.mode !== tool.chosen && tool.chosen !== "off" && !tool.why
          && h("span", { class: "small muted" }, `지금은 '${MODES.find(([m]) => m === tool.mode)?.[1] || tool.mode}'으로 동작합니다.`)),
      tool.read_only && tool.chosen === "off" && h("p", { class: "help", id: `${id}-hint` }, "읽기 전용 — 켜도 됩니다(직접 고르세요)"),
      tool.auto_why && !tool.blocked && h("p", { class: "small muted" }, tool.auto_why),
      h("details", null, summary("입력 형식", { "data-key": `${id}-schema` }), codeBlock(JSON.stringify(tool.schema, null, 2))));
  }

  function serverBody(server) {
    const review = server.review;
    const changed = review && (review.identity_before || !diffEmpty(review.diff));
    const drift = server.drift;
    const stderr = stderrs.get(server.id);
    return [
      h("div", { class: "stack" },
        server.kind === "stdio" ? [
          h("p", { class: "small muted" }, "실행 명령과 인자"), commandLine(server.stdio),
          h("p", { class: "small" }, server.resolved ? ["찾은 프로그램: ", h("code", { class: "mono", translate: "no" }, server.resolved)]
            : h("span", { class: "error" }, "실행할 프로그램을 이 PC에서 찾을 수 없습니다.")),
          server.stdio.cwd && h("p", { class: "small" }, "작업 폴더: ", h("code", { class: "mono" }, server.stdio.cwd)),
          server.stdio.env?.length > 0 && h("p", { class: "small" }, "환경 변수: ", server.stdio.env.map((e, i) =>
            [i ? ", " : "", h("code", { class: "mono" }, e.name), ` (${e.source === "inherit" ? "이 PC의 값" : "비밀 저장소"})`])),
        ] : [
          h("p", { class: "small muted" }, "주소"), h("code", { class: "mono", translate: "no" }, server.http.url),
          h("p", { class: "small" }, `전송 방식: ${TRANSPORTS.find(([t]) => t === server.http.transport)?.[1] || server.http.transport}`
            + (server.http.allow_http ? " · 내부망 http 허용" : "")),
        ],
        h("p", { class: "small muted" }, `동시 호출 수 ${server.concurrency}`)),
      server.policy && callout("warn", h("p", null, server.policy)),
      server.problem && !server.policy && h("p", { class: "small" }, h("span", { class: "chip warn" }, "아직 못 씀"), " ", server.problem),
      server.secrets.length > 0 && h("div", { class: "stack" }, h("p", { class: "label" }, "비밀 값"),
        h("p", { class: "help", id: `ext-sec-help-${server.id}` },
          "값은 이 PC의 비밀 저장소에만 저장되고 화면에 다시 나오지 않습니다. 실행 명령이나 주소가 바뀌면 다시 적어야 합니다."),
        server.secrets.map((secret) => secretRow(server, secret))),
      server.acknowledged && callout("info", flowBlock(server), { head: "이 PC 밖으로 나가는 것" }),
      h("div", { class: "row" },
        btn(review ? "도구 목록 다시 가져오기" : "도구 목록 가져오기", (e) => fetchTools(server, e.currentTarget),
          { kind: "small", glyph: "sync", attrs: { "data-key": `ext-fetch-${server.id}` } }),
        btn("편집", () => serverDialog(server), { kind: "quiet small", glyph: "edit", attrs: { "data-key": `ext-edit-${server.id}` } }),
        btn("삭제", (e) => removeServer(server, e.currentTarget), { kind: "quiet small", glyph: "trash", attrs: { "data-key": `ext-del-${server.id}` } })),
      errors.has(server.id) && h("div", { role: "alert" }, errorCallout(errors.get(server.id))),
      stderr && h("details", null, summary("서버가 남긴 메시지", { "data-key": `ext-err-${server.id}` }), codeBlock(stderr)),
      review && h("p", { class: "small muted" }, `서버: ${identityText(review.identity)} · 가져온 때 ${when(review.fetched_at)}`),
      review?.instructions && h("details", null, summary("서버의 안내문", { "data-key": `ext-ins-${server.id}` }),
        plain(review.instructions, `${server.name} 안내문`)),
      (changed || drift) && callout("warn", [
        review?.identity_before && h("p", null, `서버 이름·버전: ${identityText(review.identity_before)} → ${identityText(review.identity)}`),
        changed && diffBlock(review.diff),
        drift && h("p", null, "실행 중에 서버가 다른 목록을 보냈습니다 — 다시 가져와 확인하세요"
          + (drift.seen_at ? ` (${when(drift.seen_at)})` : "")),
        drift?.identity && h("p", null, `실행 중에 알린 이름·버전: ${identityText(drift.identity)}`),
        drift && diffBlock(drift.diff),
      ], { head: "도구 설명이 바뀌었습니다" }),
      review && !server.acknowledged && consentBlock(server),
      review && server.acknowledged && h("div", { class: "row" }, h("span", { class: "chip good" }, "동의함"),
        btn("동의 철회", (e) => act(e.currentTarget, server.id, async () => {
          take(await app.api(`${URL_}/servers/${server.id}/revoke`, "POST", {}));
        }), { kind: "quiet small", attrs: { "data-key": `ext-revoke-${server.id}` } })),
      review && (review.tools.length
        ? h("div", { class: "stack" }, h("p", { class: "label" }, `도구 ${review.tools.length}개`),
          h("p", { class: "help" }, "처음에는 모두 '사용 안 함'입니다. 쓸 도구만 직접 고르세요. 설명은 서버가 보낸 글 그대로입니다."),
          h("ul", { class: "stack ext-list", "aria-label": `${server.name}의 도구` }, review.tools.map((t, i) => toolBlock(server, t, i))))
        : h("p", { class: "help" }, "서버가 알린 도구가 없습니다.")),
    ];
  }

  function consentBlock(server) {
    const id = `ext-ack-${server.id}`;
    const agree = btn("동의", (e) => act(e.currentTarget, server.id, async () => {
      take(await app.api(`${URL_}/servers/${server.id}/ack`, "POST", { confirm: true }));
    }), { kind: "small primary", attrs: { "data-key": `${id}-go`, disabled: true } });
    return h("div", { class: "consent stack" },
      h("p", { class: "label" }, "이 PC 밖으로 나가는 것"),
      flowBlock(server),
      h("label", { class: "check" }, h("input", { type: "checkbox", id, "data-key": id,
        onchange: (e) => { agree.disabled = !e.target.checked; } }),
      h("span", null, "위 내용을 읽었고 이 서버를 쓰는 데 동의합니다")),
      h("div", { class: "row" }, agree));
  }

  async function removeServer(server, button) {
    const ok = await confirmDialog({ title: "서버 삭제", text: `'${server.name}' 서버와 비밀 저장소의 값을 지웁니다.`, ok: "삭제", danger: true });
    if (ok) await act(button, server.id, async () => take(await app.api(`${URL_}/servers/${server.id}`, "DELETE")));
  }

  const rowState = (item) => (item.problem ? h("span", { class: "chip warn" }, "아직 못 씀") : h("span", { class: "chip good" }, "사용 가능"));

  const serverRow = (server) => h("details", { class: "ext-row", open: opened.has(server.id),
    ontoggle: (e) => { if (e.currentTarget.open) opened.add(server.id); else opened.delete(server.id); } },
  summary(h("span", { class: "row" }, h("span", { class: "label" }, server.name),
    h("span", { class: "chip" }, server.kind === "stdio" ? "이 PC에서 실행" : "주소로 연결"), rowState(server)),
  { "data-key": `ext-row-${server.id}` }),
  h("div", { class: "stack" }, serverBody(server)));

  // --- skills -----------------------------------------------------------------------------------

  const skillPreview = (found, key) => [
    h("p", null, h("span", { class: "label" }, found.name), found.license && h("span", { class: "small muted" }, ` · ${found.license}`)),
    found.description && h("p", { class: "ext-desc" }, found.description),
    h("p", { class: "small muted" }, h("code", { class: "mono" }, found.path), ` · ${bytes(found.size || 0)}`),
    (found.warnings || []).length > 0 && callout("warn", h("ul", null, found.warnings.map((w) => h("li", null, w)))),
    h("details", null, summary(`파일 ${found.files.length}개`, { "data-key": `${key}-files` }),
      h("ul", { class: "stack ext-files" }, found.files.map((f) => h("li", { class: "row" },
        h("code", { class: "mono" }, f.path), h("span", { class: "small muted" }, bytes(f.size || 0)),
        f.kind === "skill" && h("span", { class: "chip" }, "지침"),
        f.kind === "script" && h("span", { class: "chip warn" }, "실행하지 않음"))))),
    h("p", { class: "label" }, "SKILL.md 전체"),
    plain(found.body || "", `${key} 전체 글`)];

  function skillDialog() {
    let path = "", found = null, agreed = false;
    const box = h("div", { class: "stack" });
    const go = h("button", { type: "submit", class: "btn primary", "data-key": "ext-sk-go", disabled: true }, "추가");
    let dialog = null;
    const look = (button) => busy(button, async () => {
      try {
        dialog.setError(null);
        found = await app.api(`${URL_}/skills/preview`, "POST", { path });
      } catch (error) { found = null; dialog.setError(error); }
      agreed = false;
      paintSkill();
    });
    function paintSkill() {
      fill(box,
        h("div", { class: "field" }, h("label", { for: "ext-sk-path" }, "스킬 폴더 경로"),
          h("div", { class: "row" },
            h("input", { type: "text", class: "input grow", id: "ext-sk-path", "data-key": "ext-sk-path", value: path,
              spellcheck: "false", autocomplete: "off", translate: "no", "aria-describedby": "ext-sk-help",
              oninput: (e) => { path = e.target.value; if (found) { found = null; agreed = false; paintSkill(); } } }),
            pickButtons({ kind: "folder", key: "ext-sk-path", title: "스킬 폴더 선택",
              initial: () => path.trim(), onPick: (got) => { path = got; found = null; agreed = false; paintSkill(); } }),
            btn("확인", (e) => look(e.currentTarget), { kind: "small", attrs: { "data-key": "ext-sk-look" } })),
          h("p", { class: "help", id: "ext-sk-help" }, "SKILL.md 가 있는 폴더입니다. 읽기만 하고 아무것도 실행하지 않습니다.")),
        found && skillPreview(found, "ext-sk"),
        found && h("div", { class: "consent stack" }, callout("info", h("p", null, SKILL_NOTICE)),
          h("label", { class: "check" }, h("input", { type: "checkbox", checked: agreed, "data-key": "ext-sk-agree",
            onchange: (e) => { agreed = e.target.checked; go.disabled = !agreed; } }), h("span", null, "읽었고 동의합니다"))));
      go.disabled = !(found && agreed);
    }
    paintSkill();
    dialog = openDialog({
      title: "스킬 폴더 추가", wide: true, body: box,
      footer: [btn("취소", () => dialog.close()), go],
      onSubmit: () => busy(go, async () => {
        if (!found || !agreed) return;
        try {
          const view = await app.api(`${URL_}/skills`, "POST", { path: found.path, hash: found.hash, consent: true });
          take(view);
          dialog.close();
          toast("스킬을 추가했습니다.");
          paint();
        } catch (error) { dialog.setError(error); }
      }),
    });
  }

  async function skillText(skill) {
    let text;
    try { text = await app.api(`${URL_}/skills/${skill.id}/text`); } catch (error) { fail(skill.id, error); paint(); return; }
    const need = text.changed || !skill.consented;
    let agreed = false;
    const go = h("button", { type: "submit", class: "btn primary", disabled: true, "data-key": "ext-skt-go" }, "동의");
    const dialog = openDialog({
      title: `스킬: ${skill.name}`, wide: true,
      body: [
        text.changed && callout("warn", h("p", null, "등록한 뒤 폴더 내용이 바뀌었습니다. 바뀐 글을 읽고 다시 동의해야 씁니다."), { head: "스킬 내용이 바뀌었습니다" }),
        skillPreview({ ...skill, ...text, path: skill.path, size: skill.size }, `ext-skt-${skill.id}`),
        need && h("div", { class: "consent stack" }, callout("info", h("p", null, SKILL_NOTICE)),
          h("label", { class: "check" }, h("input", { type: "checkbox", "data-key": "ext-skt-agree",
            onchange: (e) => { agreed = e.target.checked; go.disabled = !agreed; } }), h("span", null, "읽었고 동의합니다"))),
      ],
      footer: [btn("닫기", () => dialog.close()), need && go],
      onSubmit: () => busy(go, async () => {
        if (!need || !agreed) return;
        try {
          // A changed folder is read again first: the consent names the content just shown.
          if (text.changed) await app.api(`${URL_}/skills/${skill.id}/refresh`, "POST", {});
          take(await app.api(`${URL_}/skills/${skill.id}/consent`, "POST", { hash: text.hash }));
          dialog.close();
          toast("동의했습니다.");
          paint();
        } catch (error) { dialog.setError(error); }
      }),
    });
  }

  const skillRow = (skill) => h("details", { class: "ext-row", open: opened.has(skill.id),
    ontoggle: (e) => { if (e.currentTarget.open) opened.add(skill.id); else opened.delete(skill.id); } },
  summary(h("span", { class: "row" }, h("span", { class: "label" }, skill.name), rowState(skill),
    skill.default_on && h("span", { class: "chip accent" }, "기본")), { "data-key": `ext-krow-${skill.id}` }),
  h("div", { class: "stack" },
    skill.description && h("p", { class: "ext-desc" }, skill.description),
    h("p", { class: "small muted" }, h("code", { class: "mono" }, skill.path),
      ` · ${bytes(skill.size || 0)} · 파일 ${(skill.files || []).length}개${skill.scripts ? " · 스크립트 있음(실행하지 않음)" : ""}`),
    (skill.warnings || []).length > 0 && callout("warn", h("ul", null, skill.warnings.map((w) => h("li", null, w)))),
    skill.problem && h("p", { class: "small" }, h("span", { class: "chip warn" }, "아직 못 씀"), " ", skill.problem),
    switchControl({ label: "모든 질문에 기본으로 쓰기", checked: !!skill.default_on, key: `ext-kdef-${skill.id}`,
      describedby: `ext-kdef-help-${skill.id}`,
      onchange: async (next) => { take(await app.api(`${URL_}/skills/${skill.id}`, "PUT", { default_on: next })); paint(); } }),
    h("p", { class: "help", id: `ext-kdef-help-${skill.id}` }, "켜면 질문마다 이 스킬의 글이 함께 갑니다. 끄면 고르거나 @이름으로 부를 때, 또는 질문과 관련 있어 보일 때만 갑니다."),
    h("div", { class: "row" },
      btn("전체 글 보기", () => skillText(skill), { kind: "small", glyph: "doc", attrs: { "data-key": `ext-ktext-${skill.id}` } }),
      btn("다시 읽기", (e) => act(e.currentTarget, skill.id, async () => {
        take(await app.api(`${URL_}/skills/${skill.id}/refresh`, "POST", {}));
      }), { kind: "quiet small", glyph: "sync", attrs: { "data-key": `ext-kref-${skill.id}` } }),
      btn("삭제", async (e) => {
        const button = e.currentTarget;
        if (await confirmDialog({ title: "스킬 삭제", text: `'${skill.name}' 스킬을 목록에서 뺍니다. 폴더는 지우지 않습니다.`, ok: "삭제", danger: true })) {
          await act(button, skill.id, async () => take(await app.api(`${URL_}/skills/${skill.id}`, "DELETE")));
        }
      }, { kind: "quiet small", glyph: "trash", attrs: { "data-key": `ext-kdel-${skill.id}` } })),
    errors.has(skill.id) && h("div", { role: "alert" }, errorCallout(errors.get(skill.id)))));

  // --- 호출 기록 --------------------------------------------------------------------------------

  async function loadAudit() {
    try { audit = (await app.api(`${URL_}/audit`)).lines || []; } catch (error) { audit = error; }
    paint();
  }
  const auditTable = () => {
    if (audit === null) return h("p", { class: "help" }, "불러오는 중");
    if (audit instanceof Error) return errorCallout(audit);
    if (!audit.length) return h("p", { class: "help" }, "아직 호출한 적이 없습니다.");
    return dataTable({ columns: ["시각", "서버", "도구", "결과", "누가", "보낸 크기", "받은 크기"],
      rows: audit.map((line) => [when(line.at), line.server || "", line.tool || "", OUTCOME[line.outcome] || line.outcome || "",
        line.by || "", bytes(line.arg_bytes || 0), bytes(line.result_bytes || 0)]) },
    { label: "외부 도구 호출 기록", key: "ext-audit", first: 50, card: false });
  };

  // --- the card ---------------------------------------------------------------------------------

  function banner() {
    const p = data.policy;
    return [
      p.error && callout("crit", h("p", null, p.error)),
      !p.error && p.disabled && callout("warn", h("p", null, "관리 설정이 외부 도구를 쓰지 못하게 합니다.")),
      !p.error && p.skills_disabled && callout("warn", h("p", null, "관리 설정이 스킬을 쓰지 못하게 합니다.")),
      p.force_ask && callout("info", h("p", null, "관리 설정에 따라 '자동 실행' 도구도 호출할 때마다 묻습니다.")),
      p.limits && Object.values(p.limits).some(Boolean)
        && callout("info", h("p", null, "관리 설정의 허용 목록에 있는 서버·명령·주소만 쓸 수 있습니다.")),
    ];
  }

  function paint() {
    if (!data) {
      fill(card, loadError ? errorCallout(loadError) : h("p", { class: "help" }, "불러오는 중"));
      return;
    }
    fill(card, h("div", { class: "stack" },
      banner(),
      errors.has("card") && h("div", { role: "alert" }, errorCallout(errors.get("card"))),
      backupResult && callout(backupResult.skipped.length ? "warn" : "good", [
        h("p", null, `${backupResult.added}개를 가져왔습니다. 가져온 서버와 스킬은 다시 확인하고 동의해야 씁니다.`),
        backupResult.skipped.length > 0 && h("ul", null, backupResult.skipped.map((s) => h("li", null, s)))]),
      h("section", { class: "stack", "aria-labelledby": "ext-mcp-h" },
        h("h3", { id: "ext-mcp-h", class: "label" }, "외부 도구 (MCP)"),
        h("p", { class: "help" }, "AI가 답하면서 부를 수 있는 바깥 프로그램이나 서버입니다. 도구마다 직접 켜야 쓰이고, 대화에서 고른 질문에만 쓰입니다."),
        data.servers.length ? h("div", { class: "stack ext-rows" }, data.servers.map(serverRow))
          : h("p", { class: "help" }, "등록한 서버가 없습니다."),
        h("div", { class: "row" },
          btn("서버 추가", () => serverDialog(null), { kind: "small", glyph: "plus", attrs: { "data-key": "ext-add" } }),
          btn("설정 파일에서 가져오기", () => importDialog().catch((e) => { fail("card", e); paint(); }),
            { kind: "quiet small", glyph: "folder-open", attrs: { "data-key": "ext-import" } }),
          btn("내보내기", (e) => exportFile(e.currentTarget), { kind: "quiet small", glyph: "export",
            attrs: { "data-key": "ext-export", "aria-describedby": "ext-export-help" } }),
          btn("가져오기(백업 파일)", () => fileInput.click(), { kind: "quiet small", glyph: "down", attrs: { "data-key": "ext-backup" } }),
          fileInput),
        h("p", { class: "help", id: "ext-export-help" }, "내보낸 파일에는 비밀 값과 허용은 들어가지 않습니다. 다른 PC에서 가져오면 다시 확인하고 동의합니다.")),
      h("section", { class: "stack", "aria-labelledby": "ext-skill-h" },
        h("h3", { id: "ext-skill-h", class: "label" }, "스킬"),
        h("p", { class: "help" }, "질문과 함께 AI에게 주는 지침 묶음(SKILL.md 가 있는 폴더)입니다."),
        data.skills.length ? h("div", { class: "stack ext-rows" }, data.skills.map(skillRow))
          : h("p", { class: "help" }, "등록한 스킬이 없습니다."),
        h("div", { class: "row" }, btn("스킬 폴더 추가", () => skillDialog(), { kind: "small", glyph: "folder-plus", attrs: { "data-key": "ext-skill-add" } }))),
      h("details", { open: opened.has("audit"), ontoggle: (e) => {
        if (e.currentTarget.open) { opened.add("audit"); loadAudit(); } else opened.delete("audit");
      } }, summary("호출 기록", { "data-key": "ext-audit-open" }),
      h("p", { class: "help" }, "인자와 결과 내용은 기록하지 않습니다."),
      opened.has("audit") && auditTable())));
  }

  return {
    async load() {
      try {
        take(await app.api(URL_));
        loadError = null;
      } catch (error) { loadError = error; }
      if (opened.has("audit")) { loadAudit(); return; }
      paint();
    },
  };
}

// --- the chat's picker ----------------------------------------------------------------------------

export function composerButton(app, getChat, isPlain = () => false) {
  let choices = null, last = 0, loading = null;
  const picks = new Map();  // chat id -> { tools: Set, skills: Set }; in memory only, a new chat starts empty
  const badge = h("span", { class: "count accent ext-count", "aria-hidden": "true", hidden: true });
  const node = h("button", { type: "button", class: "btn quiet iconbtn small ext-pick", "aria-label": "외부 도구·스킬",
    "data-tip": "외부 도구·스킬", "data-key": "ext-pick", "aria-haspopup": "menu", hidden: true,
    onclick: () => openPicker() }, icon("plug"), badge);

  const mine = (cid = getChat()) => {
    if (!picks.has(cid)) picks.set(cid, { tools: new Set(), skills: new Set() });
    return picks.get(cid);
  };
  const live = (cid = getChat()) => {
    const p = picks.get(cid);
    if (!p) return { tools: [], skills: [] };
    // 일반 대화 offers no external tool (skills stay).
    const tools = isPlain() ? [] : [...p.tools].filter((n) => !choices || choices.tools.some((t) => t.expose === n));
    const skills = [...p.skills].filter((k) => !choices || choices.skills.some((s) => s.id === k && !s.default_on));
    return { tools, skills };
  };

  function paint() {
    const { tools, skills } = live();
    const count = tools.length + skills.length;
    node.hidden = !choices || (!choices.tools.length && !choices.skills.length);
    badge.hidden = !count;
    badge.textContent = String(count);
    node.setAttribute("aria-label", count ? `외부 도구·스킬 (${count}개 고름)` : "외부 도구·스킬");
  }

  async function refresh() {
    if (loading) return loading;
    loading = (async () => {
      try {
        choices = await app.api(`${URL_}/choices`);
        last = Date.now();
      } catch { /* the button stays as it was */ }
      loading = null;
      paint();
    })();
    return loading;
  }

  const toSettings = () => (app.openExtSettings ? app.openExtSettings() : app.go("settings"));

  async function openPicker(focusKey) {
    if (!choices) await refresh();
    if (!choices) return;
    const p = mine();
    const toggle = (set, value, key) => {
      if (set.has(value)) set.delete(value); else set.add(value);
      paint();
      openPicker(key);  // the menu closed on the choice: open again on the same row
    };
    const items = [
      { label: "이 대화에서 사용할 외부 도구", disabled: true, key: "ext-pk-head" },
      ...(isPlain() ? [{ label: "일반 대화에서는 외부 도구를 쓰지 않습니다", disabled: true, key: "ext-pk-plain" }]
        : choices.tools.length ? choices.tools.map((t, i) => ({
        label: `${t.tool} · ${t.server_name}`, sub: t.title || null, hint: t.mode === "ask" ? "물어보고 실행" : null,
        check: true, checked: p.tools.has(t.expose), key: `ext-pk-t${i}`,
        onSelect: () => toggle(p.tools, t.expose, `ext-pk-t${i}`) }))
        : [{ label: choices.disabled ? "관리 설정이 외부 도구를 끄고 있습니다" : "쓸 수 있는 외부 도구가 없습니다 — 설정에서 켜기",
          icon: "gear", key: "ext-pk-none", disabled: !!choices.disabled, onSelect: toSettings }]),
      "sep",
      ...(choices.skills.length ? choices.skills.map((s, i) => ({
        label: `스킬 · ${s.name}`, sub: s.description || null, hint: s.default_on ? "기본" : null,
        check: true, checked: s.default_on || p.skills.has(s.id), disabled: s.default_on, key: `ext-pk-s${i}`,
        tip: s.default_on ? "모든 질문에 기본으로 쓰는 스킬입니다 (설정에서 바꿉니다)" : null,
        onSelect: () => toggle(p.skills, s.id, `ext-pk-s${i}`) }))
        : [{ label: "등록한 스킬이 없습니다 — 설정에서 추가", icon: "gear", key: "ext-pk-noskill", onSelect: toSettings }]),
      "sep",
      { label: "설정 › 외부 도구 열기", icon: "gear", key: "ext-pk-settings", onSelect: toSettings },
    ];
    openMenu(node, items);
    if (focusKey) document.getElementById("menu")?.querySelector(`[data-key="${focusKey}"]`)?.focus({ preventScroll: true });
  }

  listeners.add(() => { refresh(); });
  addEventListener("focus", () => { if (Date.now() - last > 60000) refresh(); });
  setTimeout(refresh, 0);

  return {
    node, paint, refresh,
    // What the question of the chat in front sends: only keys that have something.
    body(cid = getChat()) {
      const { tools, skills } = live(cid);
      const out = {};
      if (tools.length) out.ext_tools = tools;
      if (skills.length) out.skills = skills;
      return out;
    },
    // A new chat got its id: what was picked for it goes with it, and the next new chat starts empty.
    carry(from, to) {
      if (picks.has(from)) picks.set(to, picks.get(from));
      picks.delete(from);
    },
  };
}

// --- '물어보고 실행': the question before a call ----------------------------------------------------

export function pendingWatcher(app, getChat, isRunning = () => false) {
  const node = h("div", { class: "stack ext-pending", "aria-live": "polite" });
  let on = false, timer = null, empty = 0;
  const shownIds = new Map();  // pending id -> its card
  const remember = new Map();  // pending id -> the checkbox state (kept across repaints)

  async function answer(item, allow, button) {
    await busy(button, async () => {
      try {
        await app.api(`${URL_}/pending/${item.id}`, "POST", { allow, remember: allow && !!remember.get(item.id), chat: item.chat });
      } catch (error) {
        if (error.status !== 409) { toast(error.message); return; }  // 409: it already ended
      }
      shownIds.get(item.id)?.remove();
      shownIds.delete(item.id);
    });
  }

  function cardOf(item) {
    const id = `ext-pd-${item.id}`;
    const allowBtn = btn("허용", (e) => answer(item, true, e.currentTarget), { kind: "small primary", attrs: { "data-key": `${id}-yes` } });
    const box = h("div", { class: "card pad stack ext-ask", role: "alertdialog", "aria-labelledby": `${id}-h`, "aria-describedby": `${id}-d` },
      h("p", { class: "label", id: `${id}-h` }, "외부 도구를 실행할까요?"),
      h("p", { id: `${id}-d` }, h("span", { class: "muted" }, "서버 "), h("span", null, item.server || ""),
        h("span", { class: "muted" }, " · 도구 "), h("code", { class: "mono" }, item.tool || "")),
      h("pre", { class: "set-licence ext-text", tabindex: "0", role: "region", "aria-label": "보낼 인자" }, item.args || "(인자 없음)"),
      h("label", { class: "check" }, h("input", { type: "checkbox", "data-key": `${id}-remember`,
        onchange: (e) => remember.set(item.id, e.target.checked) }), h("span", null, "이 대화에서 이 도구는 다시 묻지 않기")),
      h("div", { class: "row" }, allowBtn, btn("거부", (e) => answer(item, false, e.currentTarget), { kind: "small", attrs: { "data-key": `${id}-no` } })));
    return box;
  }

  async function poll() {
    timer = null;
    if (!on || document.hidden) return;
    const cid = getChat();
    let list = [];
    try {
      list = cid && cid !== "new" ? (await app.api(`${URL_}/pending?chat=${encodeURIComponent(cid)}`)).pending || [] : [];
    } catch { list = []; }
    if (!on) return;
    const ids = new Set(list.filter((item) => item.chat === cid).map((item) => item.id));
    for (const [id, box] of shownIds) if (!ids.has(id)) { box.remove(); shownIds.delete(id); remember.delete(id); }
    for (const item of list) {
      if (item.chat !== cid || shownIds.has(item.id)) continue;
      const box = cardOf(item);
      shownIds.set(item.id, box);
      node.append(box);
      box.querySelector("button")?.focus({ preventScroll: true });
    }
    empty = list.length || isRunning() ? 0 : empty + 1;
    if (empty >= 3) { watch(false); return; }  // nothing waits and no question runs: stop asking
    timer = setTimeout(poll, 1000);
  }

  function watch(next) {
    on = !!next;
    empty = 0;
    clearTimeout(timer);
    timer = null;
    if (on) poll();
    else { for (const box of shownIds.values()) box.remove(); shownIds.clear(); remember.clear(); }
  }

  document.addEventListener("visibilitychange", () => { if (on && !document.hidden && !timer) poll(); });
  return { node, watch, watching: () => on };
}

// --- the 근거 panel ----------------------------------------------------------------------------------

function basisSection(key, title, content) {
  return h("section", { class: "basis-sec", "aria-labelledby": key }, h("h3", { id: key }, title), content);
}

// The 외부 도구 and 적용한 스킬 sections of an answer, or an empty list.
export function basisSections(entry) {
  const out = [];
  const calls = Array.isArray(entry.ext_calls) ? entry.ext_calls : [];
  const skills = Array.isArray(entry.skills_applied) ? entry.skills_applied : [];
  if (calls.length) {
    out.push(basisSection(`basis-x-${entry.id}`, "외부 도구", h("ul", { class: "basis-tables" }, calls.map((call, i) =>
      h("li", { class: "basis-table" },
        h("code", { class: "basis-name", translate: "no" }, `${call.server || "?"} · ${call.tool || "?"}`),
        h("span", { class: "basis-desc" }, [OUTCOME[call.outcome] || call.outcome, call.by]
          .filter(Boolean).join(" · ")),
        h("span", { class: "basis-meta" }, [call.result_bytes ? `결과 ${bytes(call.result_bytes)}` : null,
          call.redacted ? "비밀 값은 가린 뒤 보냄" : null, call.reason].filter(Boolean).join(" · ")),
        call.args && h("details", null, summary("보낸 인자", { "data-key": `basis-x-${entry.id}-${i}` }),
          h("pre", { class: "set-licence ext-text" }, call.args)))))));
  }
  if (skills.length) {
    out.push(basisSection(`basis-k-${entry.id}`, "적용한 스킬", h("ul", { class: "basis-tables" }, skills.map((skill) =>
      h("li", { class: "basis-table" },
        h("span", { class: "basis-name" }, skill.name || skill.id || ""),
        h("span", { class: "basis-meta" }, [HOW[skill.how] || skill.how, SKILL_MODE[skill.mode] || skill.mode]
          .filter(Boolean).join(" · ")))))));
  }
  return out;
}
