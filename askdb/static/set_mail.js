// Opt-in for an individual PST. Only an explicit manual approval and a completed countdown set the sync flag.
import { h, btn, fill, openDialog, confirmDialog, busy, toast, errorCallout } from "./ui.js";

const warning = "Outlook을 잠깐 닫았다가 다시 엽니다. 저장하지 않은 초안이 있으면 Outlook이 저장할지 묻고 응답이 없으면 건너뜁니다. "
  + "닫혀 있는 동안에는 새 메일과 미리 알림을 받지 못하고 추가 기능도 함께 꺼집니다. "
  + "IT 관리 정책에서 자동 종료를 허용하는 PC에서만 켜세요. 강제로 끝내지는 않습니다.";
const options = [["minimized", "최소화"], ["previous", "이전 창 상태"], ["tray", "알림 영역 (기존 설정에 따라)"]];
const reopenSelect = (value, inherit = false) => h("select", { "aria-label": "다시 열 때 Outlook 창", "data-key": "mail-close-reopen" },
  (inherit ? [["", "메일 설정 따르기"], ...options] : options).map(([id, text]) => h("option", { value: id, selected: id === value }, text)));

export async function mailSettings(app, card) {
  try {
    const info = await app.api("/api/outlook-close");
    if (!info.windows) {
      fill(card, h("p", { class: "help" }, "자동 종료는 Windows의 클래식 Outlook에서만 지원합니다."));
      return;
    }
    const config = info.settings;
    const allow = h("input", { type: "checkbox", checked: config.allow, "data-key": "mail-close-allow" });
    const idle = h("input", { type: "number", min: 1, max: 240, value: config.idle_minutes, "data-key": "mail-close-idle" });
    const from = h("input", { type: "time", value: config.window?.from || "", "aria-label": "허용 시작", "data-key": "mail-close-start" });
    const to = h("input", { type: "time", value: config.window?.to || "", "aria-label": "허용 종료", "data-key": "mail-close-to" });
    const reopen = reopenSelect(config.reopen);
    async function save() {
      const next = { allow: allow.checked, idle_minutes: Number(idle.value), reopen: reopen.value,
        window: from.value || to.value ? { from: from.value, to: to.value } : null };
      if (next.allow) {
        if (!await confirmDialog({ title: "Outlook 자동 종료 허용", text: warning, ok: "이 PC에서 허용" })) return;
        next.agree = true;
      }
      try {
        await app.api("/api/outlook-close", "PUT", next);
        toast("메일 설정을 저장했습니다.");
        await mailSettings(app, card);
      } catch (error) { toast(error.message, { ms: 8000 }); }
    }
    fill(card, h("div", { class: "stack" },
      h("p", null, "기본은 꺼짐입니다. Outlook을 닫지 않으려면 ‘Outlook 앱에서 읽기’를 고르세요."),
      h("label", { class: "row" }, allow, "Outlook 자동 종료 허용"),
      h("p", { class: "help" }, "허용한 뒤 자료 화면에서 PST 파일별로 켜야 합니다. 작성 중인 창이나 보낼 메일이 있으면 건너뜁니다."),
      h("label", { class: "row" }, "자동 동기화는 PC를 쓰지 않은 지", idle, "분 뒤에만"),
      h("div", { class: "row" }, "자동 종료 허용 시간대", from, "부터", to, "까지"),
      h("p", { class: "help" }, "두 시각을 비우면 시간 제한이 없습니다. 자정을 넘길 수 있습니다."),
      h("label", { class: "row" }, "다시 열 때 Outlook 창", reopen),
      btn("메일 설정 저장", (e) => busy(e.currentTarget, save), { attrs: { "data-key": "mail-close-save" } })));
  } catch (error) { fill(card, errorCallout(error, "메일 설정을 불러오지 못했습니다.")); }
}

export function sourceClose(app, source) {
  const state = source.outlook_close;
  const on = !!(state?.on && state.consent_at);
  async function edit() {
    const base = app.base();
    const always = h("input", { type: "checkbox", checked: on && state.always, "data-key": "pst-always" });
    const reopen = reopenSelect(state?.reopen || "", true);
    const save = async (enabled) => {
      try {
        await app.api(`${base}/sources/${encodeURIComponent(source.name)}/outlook-close`, "POST", enabled
          ? { on: true, agree: true, always: always.checked, reopen: reopen.value || null } : { on: false });
        dialog.close();
        await app.loadProject();
        app.render();
        toast(enabled ? "이 PST 파일에만 적용했습니다." : "이 자료의 자동 종료를 껐습니다.");
      } catch (error) { dialog.setError(error); }
    };
    const dialog = openDialog({ title: "동기화할 때 Outlook을 잠깐 닫기",
      body: h("div", { class: "stack" }, h("strong", null, source.file), h("p", null, warning),
        h("p", { class: "help" }, "설정 › 메일에서 먼저 허용하세요. 이 PST 파일이 잠겼을 때에만 적용됩니다."),
        h("label", { class: "row" }, always, "이 자료는 물어보지 않고 진행"),
        h("p", { class: "help" }, "이 항목을 선택해야 예약 동기화에서도 닫을 수 있습니다."),
        h("label", { class: "row" }, "다시 열 때 Outlook 창", reopen)),
      footer: [
        btn("취소", () => dialog.close(), { attrs: { "data-key": "pst-close-cancel", autofocus: true } }),
        on && btn("이 자료 끄기", (e) => busy(e.currentTarget, () => save(false)), { attrs: { "data-key": "pst-close-off" } }),
        btn("동의하고 켜기", (e) => busy(e.currentTarget, () => save(true)), { kind: "primary", attrs: { "data-key": "pst-close-agree" } })] });
  }
  return btn(`동기화할 때 Outlook을 잠깐 닫기 · ${on ? "켜짐" : "꺼짐"}`, edit, { kind: "quiet small",
    attrs: { "data-key": `pst-close-${source.name}` } });
}

function choose(needed) {
  return new Promise((resolve) => {
    let answer = null;
    const dialog = openDialog({ title: "Outlook을 닫고 동기화할까요?",
      body: h("div", { class: "stack" }, h("p", null, warning),
        h("ul", null, needed.map((s) => h("li", null, s.file)))),
      footer: [btn("취소", () => dialog.close(), { attrs: { autofocus: true, "data-key": "pst-ask-cancel" } }),
        btn("닫지 않고 동기화", () => { answer = false; dialog.close(); }, { attrs: { "data-key": "pst-ask-keep" } }),
        btn("닫고 동기화", () => { answer = true; dialog.close(); }, { attrs: { "data-key": "pst-ask-close" } })],
      onClose: () => resolve(answer) });
  });
}

function countdown() {
  return new Promise((resolve) => {
    let left = 5;
    const line = h("p", { role: "status" }, "5초 뒤 Outlook을 닫습니다.");
    const dialog = openDialog({ title: "Outlook 닫기", body: line,
      footer: btn("취소", () => dialog.close(), { attrs: { autofocus: true, "data-key": "pst-countdown-cancel" } }),
      onClose: () => { clearInterval(timer); resolve(left === 0 ? true : null); } });
    const timer = setInterval(() => {
      if (!line.isConnected || document.hidden) { clearInterval(timer); dialog.close(); resolve(null); return; }
      if (--left === 0) { clearInterval(timer); dialog.close(); }
      else line.textContent = `${left}초 뒤 Outlook을 닫습니다.`;
    }, 1000);
  });
}

export async function beforeSync(app, only) {
  const known = app.state.project?.sources || [];
  if (!known.some((s) => s.outlook_close?.on && (!only || only.includes(s.name)))) return false;
  const query = new URLSearchParams();
  for (const name of only || []) query.append("source", name);
  let info;
  try { info = await app.api(`${app.base()}/outlook-close?${query}`); }
  catch { toast("Outlook 상태를 확인할 수 없어 닫지 않고 진행합니다."); return false; }
  if (info.reasons?.length) { toast(info.reasons.join(" · ")); return false; }
  if (!info.available || !info.needed?.length) return false;
  if (document.hidden) return null;
  const answer = info.always || await choose(info.needed);
  return answer ? countdown() : answer;
}
