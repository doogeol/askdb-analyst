// 설정 > 공유 (design wiki share §2.7): whether this PC may serve links, on which address, and every live link.
import { h, fill, btn, callout, errorCallout, openDialog, confirmDialog, switchControl, skeleton, toast, num } from "./ui.js";
import { WARNINGS, leftWords } from "./wikishare.js";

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
    if (!now.enabled) {
      fill(card, onoff, h("p", { class: "help" }, "켜면 노트를 이 PC가 여는 링크로 보낼 수 있습니다. 링크는 노트마다 직접 만듭니다."));
      return;
    }
    const usable = now.addresses.some((item) => item.ip === now.address);
    const radios = h("fieldset", { class: "stack wk-share-addr" }, h("legend", null, "공유에 쓰는 주소"),
      now.addresses.map((item) => h("label", { class: "check" },
        h("input", { type: "radio", name: "share-address", value: item.ip, checked: item.ip === now.address,
          disabled: !item.usable, "data-key": "set-share-address", onchange: () => send("/api/share", "PUT", { address: item.ip }) }),
        `${item.ip} · ${item.label}`)),
      !now.addresses.length && h("p", { class: "help" }, "공유할 수 있는 주소가 없습니다."));
    const port = h("input", { type: "number", min: 1024, max: 65535, value: now.port, "data-key": "set-share-port",
      "aria-label": "포트", onchange: () => send("/api/share", "PUT", { port: Number(port.value) }) });
    const links = now.links.map((link) => h("li", { class: "wk-share-link" },
      h("p", null, h("strong", null, link.title), ` · ${link.kind === "chat" ? "대화 · " : ""}${link.project} · ${link.running ? "열림" : "멈춤"} · ${leftWords(link.left)} · 열린 횟수 ${num(link.opens)}`),
      btn("끄기", () => send(`/api/projects/${encodeURIComponent(link.project)}/wiki/shares/${link.id}`, "DELETE").then(load),
        { kind: "small danger", attrs: { "data-key": "set-share-revoke", "aria-label": `${link.title} 링크 끄기` } })));
    const stopped = now.links.some((link) => !link.running);
    fill(card, onoff, h("div", { class: "block stack" },
      now.problem && callout("warn", h("p", null, now.problem)),
      now.address && !usable && callout("warn", h("p", null, `고른 주소 ${now.address} 가 지금은 이 PC에 없습니다.`)),
      radios, h("label", { class: "row" }, "포트", port),
      h("h3", null, `살아 있는 링크 ${num(now.links.length)}개`),
      links.length ? h("ul", { class: "wk-share-links" }, links) : h("p", { class: "help" }, "만든 링크가 없습니다."),
      stopped && h("p", { class: "help" }, "askdb를 다시 열면 링크는 멈춰 있습니다. 다시 켜야 열립니다."),
      h("div", { class: "row" },
        stopped && btn("모두 다시 켜기", async () => {
          if (await confirmDialog({ title: "모두 다시 켜기", ok: "다시 켜기", text: "멈춘 링크가 모두 다시 열립니다." })) send("/api/share/start", "POST", {});
        }, { attrs: { "data-key": "set-share-start" } }),
        now.running && btn("모두 멈추기", () => send("/api/share/stop", "POST", {}, "모든 링크를 멈췄습니다."),
          { attrs: { "data-key": "set-share-stop" } }))));
  }

  return { load };
}
