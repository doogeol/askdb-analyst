// 설정 › 네트워크: the proxy for collecting websites. The server never sends back the user or password.
import { btn, busy, callout, fill, h, toast } from "./ui.js";

const URL_ = "/api/settings/proxy";
const MODES = [["auto", "자동 (Windows·환경 변수)", "이 PC의 시스템 프록시 설정(Windows는 자동 구성 스크립트·자동 검색 포함)이나 HTTPS_PROXY 환경 변수를 따릅니다."],
  ["manual", "직접 입력", "아래에 적은 프록시를 씁니다."], ["off", "사용 안 함", "항상 직접 접속합니다."]];
const SCOPE = "웹사이트 자료의 추가 확인과 수집에만 적용됩니다. 내부망 주소로 확인되는 사이트는 직접 접속합니다. "
  + "git(저장소), OpenCode, AI 모델 연결에는 적용되지 않으며 각자의 설정(git config, HTTPS_PROXY 등)을 그대로 씁니다.";

export function netCard(app, card) {
  let saved = null, draft = null, error = "", result = null;

  const values = () => ({ mode: draft.mode, address: draft.address, no_proxy: draft.no_proxy,
    user: draft.mode === "manual" ? draft.user : "", password: draft.mode === "manual" ? draft.password : "", clear: draft.clear });

  function forgetPassword() {
    if (draft) draft.password = "";
    const field = card.querySelector("#net-password");
    if (field) field.value = "";
  }
  const take = (data) => {
    saved = data;
    draft = { mode: data.mode, address: data.address, no_proxy: data.no_proxy, user: "", password: "", clear: false,
      url: draft?.url ?? data.default_url };
  };

  const field = (name, label, type = "text", extra = {}, help = null) => h("div", { class: "field" },
    h("label", { for: `net-${name}` }, label),
    h("input", { type, id: `net-${name}`, "data-key": `net-${name}`, value: type === "password" ? null : draft[name], spellcheck: "false",
      autocomplete: type === "password" ? "new-password" : "off", maxlength: "500",
      "aria-describedby": help ? `net-${name}-help` : null,
      oninput: (e) => { draft[name] = e.target.value; result = null; }, ...extra }),
    help && h("p", { class: "help", id: `net-${name}-help` }, help));

  async function save(button) {
    await busy(button, async () => {
      try {
        take(await app.api(URL_, "PUT", values()));
        error = "";
        toast("네트워크 설정을 저장했습니다.");
      } catch (e) { error = e.message; }
    });
    paint();
  }

  async function check(button) {
    await busy(button, async () => {
      try {
        result = await app.api(`${URL_}/check`, "POST", { ...values(), url: draft.url });
        error = "";
      } catch (e) { error = e.message; result = null; }
    });
    paint();
  }

  function paint() {
    if (!draft) {
      fill(card, error ? h("p", { class: "error", role: "alert" }, error) : h("p", { class: "help" }, "불러오는 중"));
      return;
    }
    const found = saved.detected, now = saved.found;
    const auto = now.script ? `자동 구성 스크립트·자동 검색이 주소마다 정합니다 · 지금 https 예: ${now.proxy || "직접 접속"}`
      : found.http || found.https
        ? `지금 자동으로 찾은 프록시 · http: ${found.http || "없음"} · https: ${found.https || "없음"}`
        : now.note || `지금 자동으로 찾은 프록시가 없습니다.${saved.windows ? "" : " PAC(자동 구성 스크립트)는 Windows에서만 읽습니다."}`;
    fill(card, h("div", { class: "stack" },
      h("p", { class: "help" }, SCOPE),
      h("fieldset", { class: "stack" }, h("legend", { class: "label" }, "프록시"),
        MODES.map(([id, label, help]) => h("label", { class: "row" },
          h("input", { type: "radio", name: "net-mode", value: id, checked: draft.mode === id, "data-key": `net-mode-${id}`,
            onchange: () => { forgetPassword(); draft.mode = id; result = null; paint(); card.querySelector(`[data-key="net-mode-${id}"]`)?.focus(); } }),
          h("span", null, label), h("span", { class: "small muted" }, help)))),
      draft.mode === "auto" && h("p", { class: "help", "data-key": "net-detected" }, auto),
      draft.mode === "manual" && [
        field("address", "프록시 주소 (호스트:포트)", "text", { placeholder: "proxy.example.com:8080" }),
        saved.secret.present && !draft.clear && h("div", { class: "row" },
          h("span", { class: "mono", "data-key": "net-secret-saved" }, "아이디·비밀번호 저장됨"),
          btn("지우기", () => { draft.clear = true; result = null; paint(); }, { kind: "small", attrs: { "data-key": "net-secret-clear" } })),
        field("user", "아이디 (선택)"),
        field("password", "비밀번호 (선택)", "password", {},
          "Basic 인증만 됩니다. 주소를 바꾸면 저장된 비밀번호는 지워집니다. 백업과 내보내기에는 들어가지 않습니다.")],
      draft.mode !== "off" && field("no_proxy", "직접 접속할 주소", "text", { placeholder: "intra.example.com, .corp.local" },
        "프록시를 거치지 않을 호스트나 .도메인을 쉼표로 나눠 적습니다."),
      h("div", { class: "row" }, btn("저장", (e) => save(e.currentTarget), { kind: "small", attrs: { "data-key": "net-save" } })),
      field("url", "접속 확인할 주소", "text", { inputmode: "url", maxlength: "500" },
        "화면에 적힌 설정으로 이 주소를 한 번 읽어 봅니다."),
      h("div", { class: "row" }, btn("접속 확인", (e) => check(e.currentTarget), { kind: "small", attrs: { "data-key": "net-check" } })),
      error && h("p", { class: "error", role: "alert" }, error),
      result && h("div", { role: "status", "data-key": "net-result" },
        callout(result.ok ? "good" : "warn", result.message))));
    // Keep a password typed for a connection check out of the HTML attributes.
    const password = card.querySelector("#net-password");
    if (password) password.value = draft.password;
  }

  return {
    forgetPassword,
    async load() {
      if (draft && (draft.user || draft.password || draft.address !== saved.address || draft.mode !== saved.mode
        || draft.no_proxy !== saved.no_proxy)) return;  // unsaved typing is kept
      try {
        take(await app.api(URL_));
        error = "";
      } catch (e) { error = e.message; }
      paint();
    },
  };
}
