// 설정 > 접속 및 공유 (design wiki share §2.7): whether this PC may serve links, in which mode (개인 IP · 테일스케일 · 일반 오픈 공유),
// on which address, and every live link with its address, copy button, QR code and access code.
import { h, fill, btn, callout, errorCallout, openDialog, confirmDialog, switchControl, skeleton, toast, num } from "./ui.js";
import { WARNINGS, EXPIRIES, timeBlock, addressWarning, accessCode } from "./wikishare.js";
import { addressLine } from "./qrcode.js";
import { modeBlock, firewallNote, selfTest, keepFresh, HTTP_NOTE } from "./sharemode.js";

export function shareCard(app, card) {
  const modeState = {};
  let now = null, failed = null, watching = false;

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

  // `quiet`: a refresh nobody asked for (the window came back, a minute passed): a failure is not shown over a good screen.
  async function load(quiet = false) {
    try {
      const found = await app.api("/api/share");
      if (now && found.addr_version !== now.addr_version) toast("공유 주소가 바뀌었습니다. 링크 주소를 확인하세요.", { ms: 6000 });
      now = found;
      failed = null;
    } catch (error) { if (!quiet || !now) failed = error; }
    paint();
    if (!watching) {  // once the card has been opened: look again when the window is used and every minute
      watching = true;
      keepFresh(() => load(true), { alive: () => card.isConnected, shown: () => card.offsetParent !== null });
    }
  }

  function consent() {
    const yes = h("button", { type: "submit", class: "btn primary", "data-key": "set-share-agree" }, "이해했습니다, 켜기");
    const dialog = openDialog({ title: "링크로 공유 켜기", body: WARNINGS.map((line) => h("p", null, line)),
      footer: [btn("취소", () => dialog.close(), { attrs: { autofocus: true } }), yes],
      onSubmit: () => { dialog.close(); send("/api/share", "PUT", { enabled: true, consent: true }, "링크 공유를 켰습니다."); },
      onClose: () => paint() });
  }

  function paint() {
    if (failed) { fill(card, errorCallout(failed, "공유 설정을 불러오지 못했습니다."), btn("다시 시도", load)); return; }
    if (!now) { fill(card, skeleton()); return; }
    if (!now.allowed) { fill(card, callout("info", h("p", null, now.why))); return; }
    const onoff = switchControl({ label: "링크로 공유 허용", checked: now.enabled, key: "set-share",
      onchange: (next) => (next ? consent() : send("/api/share", "PUT", { enabled: false }, "링크 공유를 껐습니다.")) });
    const modes = modeBlock(app, now, { reload: load, paint, key: "set-mode", state: modeState });
    const options = [now.mode === "tailscale" ? null : hostBlock(), expiryBlock()];
    if (!now.enabled) {
      fill(card, onoff, h("p", { class: "help" }, "켜면 노트·대화·대시보드를 이 PC가 여는 링크로 보낼 수 있습니다. 링크는 직접 만듭니다."), modes, ...options);
      return;
    }
    const usable = now.addresses.some((item) => item.ip === now.address);
    const chosen = now.addresses.find((item) => item.ip === now.address);
    const better = now.addresses.find((item) => item.recommended);
    const radios = h("fieldset", { class: "stack wk-share-addr" }, h("legend", null, "이 PC의 주소에서 고르기"),
      h("p", { class: "help" }, "이 PC가 링크를 여는 어댑터입니다. 위에 직접 적은 주소가 있으면 링크에는 그 주소가 적히고, 여기서 고른 주소로 접속을 받습니다."),
      now.address_auto && h("p", { class: "help", "data-key": "set-share-auto" }, "주소를 직접 고르지 않았습니다. 이 PC의 주소가 바뀌면 추천 주소로 자동으로 따라갑니다."),
      now.addresses.map((item) => h("label", { class: "check" },
        h("input", { type: "radio", name: "share-address", value: item.ip, checked: item.ip === now.address,
          disabled: !item.usable, "data-key": "set-share-address", onchange: () => send("/api/share", "PUT", { address: item.ip }) }),
        h("span", null, `${item.ip} · ${item.label}`,
          item.warning && h("span", { class: "help" }, ` — ${item.warning}`),
          item.adapter && h("span", { class: "help" }, ` · 어댑터 ${item.adapter}${item.gateway ? " · 게이트웨이 있음" : ""}${item.dns_suffix ? ` · ${item.dns_suffix}` : ""}`)))),
      !now.addresses.length && h("p", { class: "help" }, "공유할 수 있는 주소가 없습니다. 위 칸에 내 개인 주소를 직접 적을 수도 있습니다."));
    const port = h("input", { type: "number", min: 1024, max: 65535, value: now.port, "data-key": "set-share-port",
      "aria-label": "포트", onchange: () => send("/api/share", "PUT", { port: Number(port.value) }) });
    const apply = async (call, done) => {
      try { await call(); if (done) toast(done); } catch (error) { toast(error.message || String(error), { ms: 8000 }); }
      await load();
    };
    const row = (link) => {
      const books = `/api/projects/${encodeURIComponent(link.project)}/wiki/shares`;
      return h("li", { class: "wk-share-link" },
        h("p", null, h("strong", null, link.title), ` · ${link.kind === "chat" ? "대화 · " : link.kind === "dashboard" ? "대시보드 · " : ""}${link.project_name || link.project} · ${link.expired ? "기한 지남" : link.running ? "열림" : "멈춤"} · 열린 횟수 ${num(link.opens)}${link.coded ? " · 접근 코드 있음" : ""}`),
        link.url && addressLine(app, link.url, "set-share"),
        timeBlock(app, link, books, apply),
        addressWarning(link, { readdress: () => app.api(`${books}/${link.id}/readdress`, "POST", {}).then((got) => got.url),
          remake: () => apply(() => app.api(`${books}/${link.id}/rotate`, "POST", {}), "새 주소로 링크를 만들었습니다. 공유 창에서 주소를 복사하세요."), done: load }),
        accessCode(app, link, books, apply, now.mode),
        link.expired && h("p", { class: "help" }, "다시 열려면 그 노트(또는 대화·대시보드)의 공유 창에서 '다시 열기'를 누르세요."),
        link.url && h("a", { class: "btn small", href: link.url, target: "_blank", rel: "noopener noreferrer", "data-key": "set-share-open-here" }, "이 주소로 열어 보기"),
        !link.expired && btn("끄기", () => send(`${books}/${link.id}`, "DELETE").then(load),
          { kind: "small danger", attrs: { "data-key": "set-share-revoke", "aria-label": `${link.title} 링크 끄기` } }));
    };
    const alive = now.links.filter((link) => !link.expired), ended = now.links.filter((link) => link.expired);
    const stopped = alive.some((link) => !link.running);
    fill(card, onoff, modes, ...options, h("div", { class: "block stack" },
      now.problem && callout("warn", h("p", null, now.problem)),
      now.clock_unsure && btn("시계 확인(지금 시각이 맞습니다)", () => send("/api/share/clock", "POST", {}), { attrs: { "data-key": "set-share-clock" } }),
      now.mode === "personal" && now.address && !usable && callout("warn", h("p", null, `고른 주소 ${now.address} 가 지금은 이 PC에 없습니다.`)),
      now.mode === "personal" && chosen && chosen.group === "virtual" && !now.host && callout("warn", [h("p", null,
        `고른 주소 ${chosen.ip} 는 가상 어댑터(${chosen.adapter || "이름 없음"})의 주소입니다. 다른 사람이 열 수 없을 수 있습니다.`),
      better && h("div", { class: "row" }, btn(`${better.ip} (개인 PC 주소)로 바꾸기`, () => send("/api/share", "PUT", { address: better.ip }),
        { kind: "small primary", attrs: { "data-key": "set-share-use-personal" } }))]),
      now.mode === "personal" && radios, h("label", { class: "row" }, "포트", port),
      now.listening_port && now.listening_port !== now.port && callout("info", h("p", { "data-key": "set-share-port-moved" },
        `${now.port}번 포트를 다른 프로그램이 쓰고 있어 ${now.listening_port}번으로 열었습니다. 링크 주소에는 ${now.listening_port}번이 적힙니다.`)),
      h("p", { class: "help" }, `다른 사람의 PC에서 이 PC의 ${now.listening_port || now.port}번 포트(TCP)에 닿아야 링크가 열립니다. 같은 사내 네트워크나 VPN에 있어야 하고, 방화벽이 이 포트를 막으면 열리지 않습니다.`),
      firewallNote(now.firewall, "set-share-firewall"),
      selfTest(app, "/api/share/selftest", "set-share-test"),
      h("h3", null, `살아 있는 링크 ${num(alive.length)}개`),
      alive.length ? h("ul", { class: "wk-share-links" }, alive.map(row)) : h("p", { class: "help" }, "만든 링크가 없습니다."),
      ended.length > 0 && h("h3", null, `기한이 지난 링크 ${num(ended.length)}개 (일주일 동안 보입니다)`),
      ended.length > 0 && h("ul", { class: "wk-share-links" }, ended.map(row)),
      stopped && h("p", { class: "help" }, "askdb를 다시 열면 링크는 멈춰 있습니다. 다시 켜야 열립니다."),
      h("div", { class: "row" },
        stopped && btn("모두 다시 켜기", async () => {
          if (await confirmDialog({ title: "모두 다시 켜기", ok: "다시 켜기", text: "멈춘 링크가 모두 다시 열립니다." })) send("/api/share/start", "POST", {});
        }, { attrs: { "data-key": "set-share-start" } }),
        now.running && btn("모두 멈추기", () => send("/api/share/stop", "POST", {}, "모든 링크를 멈췄습니다."),
          { attrs: { "data-key": "set-share-stop" } }))));
  }

  // The first thing on the card: the address the person's links say (any IP or host name; format only is checked here).
  function hostBlock() {
    const field = h("input", { type: "text", class: "wk-share-host-input", value: now.host || "", maxlength: 253, spellcheck: false,
      autocomplete: "off", placeholder: "예: 10.12.34.56 또는 pc-name.company.local", "aria-label": "내 개인 IP / 주소 (직접 입력)",
      "data-key": "set-share-host" });
    const save = () => send("/api/share", "PUT", { host: field.value.trim() }, field.value.trim() ? "공유 주소를 저장했습니다." : "직접 입력한 주소를 지웠습니다.");
    return h("div", { class: "wk-share-host" },
      h("label", { class: "stack" }, h("strong", null, "내 개인 IP / 주소 (직접 입력)"), field),
      h("div", { class: "row" }, btn("저장", save, { kind: "small primary", attrs: { "data-key": "set-share-host-save" } }),
        now.host && btn("지우기", () => send("/api/share", "PUT", { host: "" }, "직접 입력한 주소를 지웠습니다."),
          { kind: "small", attrs: { "data-key": "set-share-host-clear" } })),
      h("p", { class: "help" }, "다른 사람이 이 PC에 접속할 때 쓰는 내 IP 주소나 PC 이름입니다. http://, 경로, 포트는 적지 않습니다. 적으면 새 링크마다 이 주소로 만들어집니다."),
      now.shown_host && h("p", { "data-key": "set-share-shown" }, `공유 주소: ${now.shown_host}${now.host ? " (직접 입력)" : ""}`),
      (now.host_notes || []).map((line) => callout("warn", h("p", null, line))));
  }

  function expiryBlock() {
    const stored = now.stored_expiry || now.default_expiry;
    const old = ["8h", "3d", "30d"].includes(stored) ? [[stored, `${stored} (이전 설정)`]] : [];  // still valid, no longer offered
    const select = h("select", { "data-key": "set-share-default-expiry", "aria-label": "기본 기한",
      onchange: () => send("/api/share", "PUT", { default_expiry: select.value }, "기본 기한을 바꿨습니다.") },
    [...EXPIRIES, ...old, ...(now.allow_unlimited ? [["unlimited", "끄기 전까지"]] : [])].map(([value, label]) => h("option", { value, selected: value === stored }, label)));
    const unlimited = switchControl({ label: "무기한 링크 허용", checked: now.allow_unlimited, key: "set-share-unlimited",
      onchange: (next) => send("/api/share", "PUT", next ? { allow_unlimited: true } : { allow_unlimited: false, default_expiry: stored === "unlimited" ? "7d" : stored }) });
    return h("div", { class: "stack" },
      h("label", { class: "row" }, "새 링크의 기본 기한", select), unlimited,
      now.mode === "open" && h("p", { class: "help" }, "일반 오픈 공유에서는 새 링크의 기본 기한이 1일입니다. 위 선택은 다른 방식에서 쓰입니다."),
      h("p", { class: "help" }, "켜면 공유 창에서 '끄기 전까지'를 고를 수 있습니다. 그래도 링크는 askdb를 닫으면 멈추고 다시 켜야 열립니다. 끄기 전까지 열린 링크는 링크를 아는 모든 사람이 계속 볼 수 있으니, 꼭 필요할 때만 켜세요."),
      h("p", { class: "help" }, "링크의 기한은 공유 창이나 아래 목록에서 나중에 늘리거나 줄일 수 있고, 주소는 그대로입니다. 접속 시험은 이 PC에서 연결되는지만 확인합니다."));
  }

  return { load };
}
