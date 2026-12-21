// What the share card (설정 › 접속 및 공유) and every share dialog have in common: the three share modes, the firewall
// reminder, the check "다른 PC에서 열리는지 확인", and keeping the screen current when the PC's address changes.
// Everything here only asks the server and shows its answers; nothing is decided on this side.
import { h, fill, btn, callout, codeBlock, toast } from "./ui.js";

export const HTTP_NOTE = "이 주소는 암호화되지 않은 HTTP입니다";
export const OPEN_WARNING = "이 링크를 아는 누구나 볼 수 있습니다 · 암호화되지 않은 HTTP";
const RULE = "New-NetFirewallRule";
const MODES = [
  ["personal", "개인 IP (기본)", "이 PC의 주소 하나로 엽니다. 같은 네트워크(사무실·집)에 있는 사람이 링크로 열 수 있습니다."],
  ["tailscale", "테일스케일 모드", "이 PC의 Tailscale 주소로만 엽니다. 내 tailnet에 로그인된 기기만 열 수 있고, 사무실 네트워크는 열지 않습니다."],
  ["open", "일반 오픈 공유", "링크를 알고 이 PC에 닿을 수 있는 누구나 열 수 있습니다. 모든 어댑터로 열고, 켤 때마다 확인합니다."],
];
function line(label, value) {
  return h("li", null, h("span", { class: "help" }, `${label} `), value || h("span", { class: "help" }, "알 수 없음"));
}

// What the person can read about Tailscale on this PC (the server only looked; it never starts or changes it).
function tailscaleBlock(app, now, { send, reload }) {
  const found = now.tailscale;
  if (!found) return null;
  const ok = found.state === "running" || found.state === "unknown_cli";
  return h("div", { class: "stack wk-tail", "data-key": "wk-tail" },
    callout(ok ? "info" : "warn", h("p", { "data-key": "wk-tail-state" }, found.message)),
    ok && h("ul", { class: "stack wk-tail-facts" },
      line("Tailscale IPv4", h("code", null, found.ip)), line("MagicDNS 이름", found.name && h("code", null, found.name)),
      line("tailnet 이름", found.tailnet && h("span", null, found.tailnet))),
    ok && h("fieldset", { class: "stack" }, h("legend", null, "링크에 쓸 주소"),
      [["name", "이름(MagicDNS)", Boolean(found.name)], ["ip", "Tailscale IP", true]].map(([value, label, usable]) => h("label", { class: "check" },
        h("input", { type: "radio", name: "tail-host", value, disabled: !usable, checked: (now.tailscale_host === "ip" || !found.name ? "ip" : "name") === value,
          "data-key": `wk-tail-host-${value}`, onchange: () => send({ tailscale_host: value }) }), label))),
    h("p", { class: "help" }, found.who || "열 수 있는 사람: 내 tailnet(같은 Tailscale 네트워크)에 로그인된 기기"),
    h("p", { class: "help", "data-key": "wk-tail-note" }, found.note || now.tailscale_note),
    btn("다시 확인", async () => { try { await app.api("/api/share/tailscale"); } catch (error) { toast(error.message || String(error), { ms: 6000 }); } await reload(); },
      { kind: "small", attrs: { "data-key": "wk-tail-recheck" } }));
}

// The mode selector with one line for each, and what belongs to the chosen one. `now`: GET /api/share (or the dialog's list).
// `reload()` fetches again and redraws; `paint()` only redraws.
export function modeBlock(app, now, { reload, paint, key = "wk-mode", state, pending = () => {} }) {
  async function send(body, done) {
    pending(true);
    try { await app.api("/api/share", "PUT", body); if (done) toast(done); } catch (error) {
      if (error.code === "open_confirm") { state.confirming = true; pending(false); paint(); return; }
      toast(error.message || String(error), { ms: 8000 });
    }
    await reload();
    pending(false);
  }
  async function confirmOpen() {
    pending(true);
    try {
      await app.api("/api/share/open-confirm", "POST", { consent: true });
      state.confirming = false;
      await app.api("/api/share", "PUT", { mode: "open" });
    } catch (error) { toast(error.message || String(error), { ms: 8000 }); }
    await reload();
    pending(false);
  }
  const choose = (id) => {
    if (id === now.mode) { state.confirming = false; paint(); return; }
    if (id === "open" && !now.open_confirmed) { state.confirming = true; paint(); return; }
    state.confirming = false;
    send({ mode: id });
  };
  const warning = now.open_warning || OPEN_WARNING;
  const waiting = state.confirming || (now.mode === "open" && !now.open_confirmed);
  const sleep = h("input", { type: "checkbox", checked: now.stop_on_sleep !== false, "data-key": `${key}-sleep`,
    onchange: () => send({ stop_on_sleep: sleep.checked }) });
  return h("div", { class: "stack wk-modes", "data-key": key },
    h("fieldset", { class: "stack" }, h("legend", null, "공유 방식"),
      MODES.map(([id, label, help]) => h("label", { class: "check wk-mode-row" },
        h("input", { type: "radio", name: `${key}-radio`, value: id, checked: (state.confirming ? "open" : now.mode) === id, "data-key": `${key}-${id}`, onchange: () => choose(id) }),
        h("span", null, h("strong", null, label), h("span", { class: "help" }, ` — ${help}`))))),
    waiting && callout("warn", [h("p", { "data-key": `${key}-open-warning` }, warning),
      h("p", null, "링크를 아는 사람이 다른 곳에 전달할 수도 있습니다. 접근 코드를 함께 쓰는 것을 권합니다."),
      h("div", { class: "row" }, btn("이해했습니다, 이번 실행에서 열기", confirmOpen, { kind: "small primary", attrs: { "data-key": `${key}-open-confirm` } }),
        state.confirming && btn("취소", () => { state.confirming = false; paint(); }, { kind: "small" }))]),
    now.mode === "personal" && h("p", { class: "help", "data-key": `${key}-http` }, `${HTTP_NOTE}. 같은 사내망·VPN처럼 믿을 수 있는 네트워크에서만 쓰세요.`),
    now.mode === "tailscale" && tailscaleBlock(app, now, { send, reload }),
    now.mode === "open" && !waiting && callout("warn", [h("p", { "data-key": `${key}-open-state` }, warning),
      h("p", { class: "help" }, "이번 실행에서 확인했습니다. askdb를 다시 켜면 다시 확인합니다.")]),
    h("label", { class: "check" }, sleep, "PC가 잠자기에 들어가면 공유 중지"));
}

// The firewall reminder: lines from the server, the PowerShell rule shown as code. askdb never changes a firewall.
export function firewallNote(lines, key = "wk-firewall") {
  const text = Array.isArray(lines) ? lines : [String(lines || "")];
  return h("div", { class: "stack", "data-key": key }, text.filter(Boolean).map((one) => {
    const at = one.indexOf(RULE);
    return at > 0 ? h("div", { class: "stack" }, h("p", { class: "help" }, one.slice(0, at).trim()), codeBlock(one.slice(at), { key: `${key}-rule` }))
      : h("p", { class: "help" }, one);
  }));
}

// "다른 PC에서 열리는지 확인": the server connects from this PC to the address shown and lists what may still stand in the way.
export function selfTest(app, path, key = "wk-selftest") {
  const result = h("div", { class: "stack", "aria-live": "polite", "data-key": `${key}-result` });
  const run = btn("접속 시험 · 다른 PC에서 열리는지 확인", async () => {
    try {
      const got = await app.api(path, "POST", {});
      fill(result, h("p", { class: got.ok ? "" : "error" }, got.message),
        got.blockers?.length > 0 && h("ul", { class: "stack" }, got.blockers.map((one) => h("li", { class: "help" }, one))));
    } catch (error) { fill(result, h("p", { class: "error" }, error.message || String(error))); }
  }, { kind: "small", attrs: { "data-key": key } });
  return h("div", { class: "stack" }, run, result);
}

// Reload when the window is used again and every 60 s while it is visible, so that an address that changed (Wi-Fi,
// VPN) shows up without a click. `alive()`: false once the card or dialog is gone (then everything is let go);
// `shown()`: false while it is only hidden (nothing is asked then).
export function keepFresh(reload, { alive, shown = () => true }) {
  const run = () => {
    if (!alive()) { stop(); return; }
    if (document.visibilityState === "visible" && shown()) reload();
  };
  const timer = setInterval(run, 60000);
  window.addEventListener("focus", run);
  document.addEventListener("visibilitychange", run);
  function stop() {
    clearInterval(timer);
    window.removeEventListener("focus", run);
    document.removeEventListener("visibilitychange", run);
  }
  return stop;
}
