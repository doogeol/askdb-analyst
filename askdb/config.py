"""A project is one directory: sources, human-reviewed semantics, warehouse, outputs."""
from __future__ import annotations

import re
from pathlib import Path

import yaml

OVERRIDES_TEMPLATE = """\
# 사람이 검수하는 파일입니다. sync는 이 파일을 절대 덮어쓰지 않습니다.
# status: reviewed 로 표시한 항목만 에이전트가 '확정 정의'로 취급합니다.

rules: []
#  - "매출에는 취소·환불 주문을 포함하지 않는다."

tables: {}
#  model.sales__orders:
#    description: "주문 원장"
#    grain: "주문 1건"
#    refresh: "매일 sync"
#    status: reviewed

columns: {}
#  model.sales__orders.status:
#    description: "주문 상태"
#    allowed_values: "paid, cancelled, refunded"
#    status: reviewed

joins: []
#  - left: model.sales__orders.customer_id
#    right: model.sales__customers.customer_id
#    relationship: many_to_one
#    status: reviewed        # rejected 로 두면 추정 조인을 제거합니다

metrics: []
#  - name: daily_revenue
#    description: "일 매출"
#    sql: |
#      SELECT order_date, sum(amount) AS revenue
#      FROM model.sales__orders WHERE status = 'paid' GROUP BY 1 ORDER BY 1
#    status: draft
"""


def slug(text: str) -> str:
    """Identifier-safe name that keeps Korean and other unicode letters."""
    out = re.sub(r"\W+", "_", text.strip()).strip("_").lower()
    if not out:
        return "x"
    return f"_{out}" if out[0].isdigit() else out


class Project:
    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()
        self.config_path = self.root / "project.yaml"
        self.warehouse = self.root / "warehouse.duckdb"
        self.semantic = self.root / "semantic"
        self.overrides = self.semantic / "overrides.yml"
        self.generated = self.semantic / "generated.yml"
        self.models = self.semantic / "models"
        self.repos = self.root / "repos"
        self.sites = self.root / "sites"
        self.artifacts = self.root / "artifacts"
        self.evals = self.root / "evals.yml"
        self.chats = self.root / "chats"

    def init(self) -> None:
        self.models.mkdir(parents=True, exist_ok=True)
        if not self.config_path.exists():
            self.save({"sources": []})
        if not self.overrides.exists():
            self.overrides.write_text(OVERRIDES_TEMPLATE, encoding="utf-8", newline="\n")
        ignore = self.root / ".gitignore"
        if not ignore.exists():
            ignore.write_text("warehouse.duckdb*\nrepos/\nsites/\nartifacts/\nchats/\n",
                              encoding="utf-8", newline="\n")

    def load(self) -> dict:
        if not self.config_path.exists():
            raise SystemExit(f"프로젝트가 아닙니다: {self.root}  (먼저 `askdb init`)")
        return yaml.safe_load(self.config_path.read_text(encoding="utf-8")) or {"sources": []}

    def save(self, data: dict) -> None:
        self.config_path.write_text(
            yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8", newline="\n")

    def load_overrides(self) -> dict:
        """The five sections, each of the right container type, plus what was wrong."""
        data = {}
        if self.overrides.exists():
            try:
                data = yaml.safe_load(self.overrides.read_text(encoding="utf-8")) or {}
            except yaml.YAMLError as exc:
                raise SystemExit(f"overrides.yml 형식 오류: {exc}") from None
        sections = {"rules": list, "tables": dict, "columns": dict, "joins": list, "metrics": list}
        problems = []
        if not isinstance(data, dict):
            data, problems = {}, ["overrides.yml: 최상위가 매핑이 아님"]
        problems += [f"{key}: 알 수 없는 항목" for key in data if key not in sections]
        out = {}
        for key, kind in sections.items():
            value = data.get(key) or kind()
            if not isinstance(value, kind):
                problems.append(f"{key}: {'매핑' if kind is dict else '목록'}이 아님")
                value = kind()
            out[key] = value
        return {**out, "problems": problems}
