// 설정 > 공유 (design wiki share §2.7): whether this PC may serve links, on which address, and every live link.
import { h, fill, btn, callout, errorCallout, openDialog, confirmDialog, switchControl, skeleton, toast, num } from "./ui.js";
import { WARNINGS, EXPIRIES, timeBlock, addressWarning } from "./wikishare.js";

export function shareCard(app, card) {
  let now = null, failed = null;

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

  async function load() {
    try { now = await app.api("/api/share"); failed = null; } catch (error) { failed = error; }
    paint();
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
    const options = [hostBlock(), expiryBlock()];
    if (!now.enabled) {
      fill(card, onoff, h("p", { class: "help" }, "켜면 노트를 이 PC가 여는 링크로 보낼 수 있습니다. 링크는 노트마다 직접 만듭니다."), ...options);
      return;
    }
    const usable = now.addresses.some((item) => item.ip === now.address);
    const chosen = now.addresses.find((item) => item.ip === now.address);
    const better = now.addresses.find((item) => item.recommended);
    const radios = h("fieldset", { class: "stack wk-share-addr" }, h("legend", null, "이 PC의 주소에서 고르기"),
      h("p", { class: "help" }, "이 PC가 링크를 여는 어댑터입니다. 위에 직접 적은 주소가 있으면 링크에는 그 주소가 적히고, 여기서 고른 주소로 접속을 받습니다."),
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
    const row = (link) => h("li", { class: "wk-share-link" },
      h("p", null, h("strong", null, link.title), ` · ${link.kind === "chat" ? "대화 · " : ""}${link.project} · ${link.expired ? "기한 지남" : link.running ? "열림" : "멈춤"} · 열린 횟수 ${num(link.opens)}`),
      timeBlock(app, link, `/api/projects/${encodeURIComponent(link.project)}/wiki/shares`, apply),
      addressWarning(link, () => apply(() => app.api(`/api/projects/${encodeURIComponent(link.project)}/wiki/shares/${link.id}/rotate`, "POST", {}),
        "새 주소로 링크를 만들었습니다. 노트의 공유 창에서 주소를 복사하세요.")),
      link.expired && h("p", { class: "help" }, "다시 열려면 그 노트(또는 대화)의 공유 창에서 '다시 열기'를 누르세요."),
      link.url && h("a", { class: "btn small", href: link.url, target: "_blank", rel: "noopener noreferrer", "data-key": "set-share-open-here" }, "이 주소로 열어 보기"),
      !link.expired && btn("끄기", () => send(`/api/projects/${encodeURIComponent(link.project)}/wiki/shares/${link.id}`, "DELETE").then(load),
        { kind: "small danger", attrs: { "data-key": "set-share-revoke", "aria-label": `${link.title} 링크 끄기` } }));
    const alive = now.links.filter((link) => !link.expired), ended = now.links.filter((link) => link.expired);
    const stopped = alive.some((link) => !link.running);
    const result = h("p", { class: "help", "aria-live": "polite", "data-key": "set-share-test-result" });
    const test = btn("접속 시험", async () => {
      try { const got = await app.api("/api/share/selftest", "POST", {}); result.textContent = got.message; } catch (error) { result.textContent = error.message || String(error); }
    }, { kind: "small", attrs: { "data-key": "set-share-test" } });
    fill(card, onoff, ...options, h("div", { class: "block stack" },
      now.problem && callout("warn", h("p", null, now.problem)),
      now.clock_unsure && btn("시계 확인(지금 시각이 맞습니다)", () => send("/api/share/clock", "POST", {}), { attrs: { "data-key": "set-share-clock" } }),
      now.address && !usable && callout("warn", h("p", null, `고른 주소 ${now.address} 가 지금은 이 PC에 없습니다.`)),
      chosen && chosen.group === "virtual" && !now.host && callout("warn", h("p", null,
        `고른 주소 ${chosen.ip} 는 가상 어댑터(${chosen.adapter || "이름 없음"})의 주소입니다. 다른 사람이 열 수 없을 수 있습니다.`),
      better && h("div", { class: "row" }, btn(`${better.ip} (개인 PC 주소)로 바꾸기`, () => send("/api/share", "PUT", { address: better.ip }),
        { kind: "small primary", attrs: { "data-key": "set-share-use-personal" } }))),
      radios, h("label", { class: "row" }, "포트", port),
      now.listening_port && now.listening_port !== now.port && callout("info", h("p", { "data-key": "set-share-port-moved" },
        `${now.port}번 포트를 다른 프로그램이 쓰고 있어 ${now.listening_port}번으로 열었습니다. 링크 주소에는 ${now.listening_port}번이 적힙니다.`)),
      h("p", { class: "help" }, `다른 사람의 PC에서 이 PC의 ${now.listening_port || now.port}번 포트(TCP)에 닿아야 링크가 열립니다. 같은 사내 네트워크나 VPN에 있어야 하고, 방화벽이 이 포트를 막으면 열리지 않습니다.`),
      h("div", { class: "row" }, test, result),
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
    const select = h("select", { "data-key": "set-share-default-expiry", "aria-label": "기본 기한",
      onchange: () => send("/api/share", "PUT", { default_expiry: select.value }, "기본 기한을 바꿨습니다.") },
    [...EXPIRIES, ...(now.allow_unlimited ? [["unlimited", "무기한"]] : [])].map(([value, label]) => h("option", { value, selected: value === now.default_expiry }, label)));
    const unlimited = switchControl({ label: "무기한 링크 허용", checked: now.allow_unlimited, key: "set-share-unlimited",
      onchange: (next) => send("/api/share", "PUT", next ? { allow_unlimited: true } : { allow_unlimited: false, default_expiry: now.default_expiry === "unlimited" ? "7d" : now.default_expiry }) });
    return h("div", { class: "stack" },
      h("label", { class: "row" }, "새 링크의 기본 기한", select), unlimited,
      h("p", { class: "help" }, "켜면 공유 창에서 '무기한'을 고를 수 있습니다. 무기한 링크는 끄기 전까지 링크를 아는 모든 사람이 계속 볼 수 있으니, 꼭 필요할 때만 켜세요."),
      h("p", { class: "help" }, "링크의 기한은 공유 창이나 아래 목록에서 나중에 늘리거나 줄일 수 있고, 주소는 그대로입니다."));
  }

  return { load };
}
