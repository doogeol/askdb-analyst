// One project at a time. Turning recording off never implies erasing the old records.
import { h, fill, btn, confirmDialog, errorCallout, switchControl, toast } from "./ui.js";

export const PRIVACY = "이 PC에만 저장합니다. 질문·답·노트의 내용은 기록하지 않습니다.";

export function statsCard(app, card) {
  let turn = 0;
  async function load(changes) {
    const base = app.base(), mine = ++turn;
    card.inert = true;
    try {
      const path = `${base}/stats/settings`;
      const settings = changes ? await app.api(path, "POST", changes) : await app.api(path);
      if (mine !== turn || app.base() !== base) return;
      const on = switchControl({ key: "stats-on", label: "이 프로젝트의 통계 기록", checked: settings.enabled,
        onchange: (enabled) => load({ enabled }) });
      const days = h("select", { class: "input", "data-key": "stats-days", "aria-label": "통계 보관 기간",
        onchange: () => load({ days: Number(days.value) }) },
      [90, 180, 400, 0].map((n) => h("option", { value: String(n), selected: settings.days === n }, n ? `${n}일` : "기간 제한 없음")));
      const erase = btn("지금 지우기", async () => {
        if (await confirmDialog({ title: "통계 기록 삭제", text: "이 프로젝트의 통계와 활동 기록을 모두 지울까요? 대화와 노트는 그대로 남습니다.",
          ok: "기록 지우기", danger: true }) && base === app.base()) await load({ clear: true });
      }, { kind: "small danger", attrs: { "data-key": "stats-clear" } });
      fill(card, h("p", null, PRIVACY), on, h("label", { class: "row" }, "보관 기간", days),
        h("p", { class: "help" }, "보관 기간이 지나거나 기록이 30MB를 넘으면 오래된 기록부터 지웁니다. 기록을 꺼도 이전 통계는 남습니다."),
        h("p", { class: "help" }, "프로젝트 백업에는 기록이 포함됩니다. 다른 PC로 내보낼 때는 포함되지 않습니다."),
        h("div", { class: "row" }, btn("통계 보기", () => app.go("stats")), erase));
      if (changes) toast(changes.clear ? "통계 기록을 지웠습니다." : "통계 기록 설정을 저장했습니다.");
    } catch (error) {
      if (mine === turn && app.base() === base) fill(card, errorCallout(error), btn("다시 시도", () => load()));
    } finally {
      if (mine === turn) card.inert = false;
    }
  }
  return { load: () => load() };
}
