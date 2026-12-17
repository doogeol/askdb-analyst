// 설정 > 공유 > 접속 주소: the address this askdb answers on now, and opening it from another PC.
import { h, fill, btn, callout, errorCallout, openDialog, confirmDialog, switchControl, skeleton, toast } from "./ui.js";
import { addressLine } from "./qrcode.js";
import { firewallNote, selfTest, keepFresh } from "./sharemode.js";

const FROM_HERE_ONLY = "이 설정은 askdb를 켠 PC에서만 바꿀 수 있습니다.";
const UNTESTED = "업무 PC의 방화벽·보안 정책에서 실제로 열리는지는 아직 확인하지 못했습니다.";
const HTTP_NOTE = "이 주소는 암호화되지 않은 HTTP입니다";
const LOOPBACK_ONLY = "이 PC 안(127.0.0.1)에서만 열려 있습니다. '다른 PC에서 접속 허용'을 켜야 합니다";

export function accessCard(app, card) {
  let now = null, failed = null, restarting = false, watching = false;

  async function send(path, method, body, done) {
    try {
      now = await app.api(path, method, body);
      failed = null;
      if (done) toast(done);
    } catch (error) {
      toast(error.message || String(error), { ms: 8000 });
      await load();
      return;
    }
    paint();
  }

  // `quiet`: a refresh nobody asked for (the window came back, a minute passed).
  async function load(quiet = false) {
    try { now = await app.api("/api/access"); failed = null; } catch (error) { if (!quiet || !now) failed = error; }
    paint();
    if (!watching) {  // the address may change while this window is open (Wi-Fi, VPN): look again when it is used and every minute
      watching = true;
      keepFresh(() => load(true), { alive: () => card.isConnected, shown: () => card.offsetParent !== null });
    }
  }

  function consent() {
    const yes = h("button", { type: "submit", class: "btn primary", "data-key": "set-access-agree" }, "이해했습니다, 켜기");
    const dialog = openDialog({ title: "다른 PC에서 열기 켜기", body: (now.warnings || []).map((line) => h("p", null, line)),
      footer: [btn("취소", () => dialog.close(), { attrs: { autofocus: true } }), yes],
      onSubmit: () => { dialog.close(); send("/api/access", "PUT", { enabled: true, consent: true }, "다른 PC에서 열기를 켰습니다."); },
      onClose: () => paint() });
  }

  // The server goes away and comes back on the same port; reload once it answers again (at most 60 s).
  async function restart() {
    let reply;
    try { reply = await app.api("/api/access/restart", "POST", {}); } catch (error) {
      toast(error.message || String(error), { ms: 8000 });
      return;
    }
    if (!reply?.restart) return;
    restarting = true;
    paint();
    toast("askdb를 다시 시작합니다. 다시 열리면 화면을 새로 고칩니다.");
    // The socket stays open across the restart, so "down" may never be seen: a new app has a new `boot`.
    const bootOf = () => fetch("/api/status", { cache: "no-store" }).then((r) => (r.ok ? r.json() : null))
      .then((data) => data?.data?.boot ?? null).catch(() => null);
    const before = await bootOf();
    for (let i = 0; i < 60; i++) {
      await new Promise((done) => setTimeout(done, 1000));
      const boot = await bootOf();
      if (boot && boot !== before) break;
    }
    location.reload();
  }

  function firewallBlock() {
    return h("div", { class: "stack" }, firewallNote(now.firewall_lines || now.firewall, "set-access-firewall"),
      h("p", { class: "help" }, UNTESTED));
  }

  function paint() {
    if (failed) { fill(card, errorCallout(failed, "접속 주소를 불러오지 못했습니다."), btn("다시 시도", load)); return; }
    if (!now) { fill(card, skeleton()); return; }
    const here = h("div", { class: "stack" },
      h("p", { "data-key": "set-access-local" }, "이 PC에서 여는 주소: ", h("strong", null, now.local_url || "알 수 없음")),
      h("p", { class: "help" }, `지금 ${now.port}번 포트입니다. 원래 쓰던 포트를 다른 프로그램이 쓰고 있으면 비어 있는 포트를 자동으로 고릅니다. `
        + "브라우저에 남은 화면 설정은 주소(포트)를 따라가므로, askdb는 저장 폴더마다 같은 포트를 계속 쓰려고 합니다."));
    if (!now.allowed) { fill(card, here, callout("info", h("p", null, now.why))); return; }
    const off = !now.from_here || restarting;
    const onoff = switchControl({ label: "다른 PC에서 열기 허용", checked: now.enabled, key: "set-access", disabled: off,
      onchange: (next) => (next ? consent() : send("/api/access", "PUT", { enabled: false }, "다른 PC에서 열기를 껐습니다.")) });
    const notHere = !now.from_here && callout("info", h("p", { "data-key": "set-access-not-here" }, FROM_HERE_ONLY));
    if (!now.enabled) {
      fill(card, here, notHere, onoff,
        h("p", { class: "help", "data-key": "set-access-loopback" }, `${LOOPBACK_ONLY}.`),
        h("p", { class: "help" }, "켜면 같은 네트워크의 다른 PC가 접속 키가 든 주소로 이 PC의 askdb를 열 수 있습니다."),
        now.pending && pendingBlock(off), selfTest(app, "/api/access/selftest", "set-access-test"));
      return;
    }
    const choices = now.choices || [];
    const radio = (value, label, extra, disabled) => h("label", { class: "check" },
      h("input", { type: "radio", name: "access-address", value, checked: now.address === value, disabled: disabled || off,
        "data-key": "set-access-address", onchange: () => send("/api/access", "PUT", { address: value }) }),
      h("span", null, label, ...extra));
    const radios = h("fieldset", { class: "stack" }, h("legend", null, "다른 PC가 접속할 이 PC의 주소"),
      now.typed_host && h("p", { class: "help" }, `공유에 직접 적은 내 개인 IP(${now.typed_host})가 이 PC의 주소이면 그 주소를 씁니다.`),
      !now.address && h("p", { class: "help" }, "고르지 않으면 추천 주소를 씁니다."),
      choices.map((item) => radio(item.ip, `${item.ip} · ${item.label}`, [
        item.group === "virtual" && h("span", { class: "help" }, " · 가상 어댑터"),
        item.warning && h("span", { class: "help" }, ` — ${item.warning}`),
        item.adapter && h("span", { class: "help" }, ` · 어댑터 ${item.adapter}`)], !item.usable)),
      !choices.length && h("p", { class: "help" }, "다른 PC가 접속할 수 있는 주소를 찾지 못했습니다."),
      radio(now.all, "모든 어댑터 (0.0.0.0)", []),
      now.address === now.all && now.warn_all && callout("warn", h("p", null, now.warn_all)));
    const urls = now.open_urls?.length ? now.open_urls : now.urls || [];
    const running = now.running && h("div", { class: "stack" },
      h("h3", null, "다른 PC에서 여는 주소"),
      now.open_urls?.length ? h("p", { class: "help" }, "이 주소에는 접속 키가 들어 있습니다. 믿을 수 있는 사람에게만 보내세요.")
        : h("p", { class: "help" }, "접속 키가 든 주소는 askdb를 켠 PC에서만 볼 수 있습니다."),
      urls.length ? h("ul", { class: "stack" }, urls.map((url) => h("li", null, addressLine(app, url, "set-access"))))
        : h("p", { class: "help" }, "열린 주소가 없습니다."),
      h("p", { class: "help", "data-key": "set-access-http" }, `${HTTP_NOTE}. 같은 사내망·VPN처럼 믿을 수 있는 네트워크에서만 쓰세요.`),
      h("div", { class: "row" }, btn("새 접속 키 만들기", async () => {
        if (await confirmDialog({ title: "새 접속 키 만들기", ok: "새로 만들기",
          text: "이미 보낸 주소로는 새로 접속할 수 없고, 이미 접속한 다른 PC도 바로 끊깁니다(이 PC의 창은 그대로)." })) {
          send("/api/access/key", "POST", {}, "새 접속 키를 만들었습니다.");
        }
      }, { attrs: { "data-key": "set-access-key", disabled: off || null } })));
    fill(card, here, notHere, onoff, h("div", { class: "block stack" },
      now.problem && callout("warn", h("p", null, now.problem)),
      now.pending && pendingBlock(off),
      radios, running, firewallBlock(), selfTest(app, "/api/access/selftest", "set-access-test")));
  }

  function pendingBlock(off) {
    return callout("warn", h("p", null, restarting ? "다시 시작하는 중입니다…" : "다시 시작해야 적용됩니다."), {
      action: !restarting && btn("지금 다시 시작", restart, { kind: "small primary", attrs: { "data-key": "set-access-restart", disabled: off || null } }) });
  }

  return { load };
}
