# Auto visuals: the app draws what the model did not (branch `auto-visuals`)

Owner report (work PC, 0.8.9, 시각화 자동, a weaker company model): "그래프·표·흐름도·다이어그램이 충분히 안
만들어진다. 많이 빠진다." Cause, verified in this worktree:

- `askdb/visuals.py` only sends a note and mends fences. `VISUAL_AUTO` is two lines ("도울 때만"). Nothing is drawn
  from prose by the app.
- `web.py:1271` `plain_hooks = [diagram.extra_hook, htmlapp.extra_hook]`: `visuals.extra_hook` is missing, so
  `VISUAL_RULE_PLAIN` is never sent in 일반 대화.
- `chart.chart_hook` / `diagram.extra_hook` send their rules only on keywords.
- `static/visuals.js autoChart` + `ask.js autoChartNode` (1704): under 자동 the chart is a folded `<details>`
  ("차트로 보기"). Nothing from Markdown tables, lists, procedures, messages, dates.

So with a weak model the answer is prose or a Markdown table and no picture appears. The fix does not depend on the
model: a deterministic planner on the server reads the finished answer and makes the figures itself; the model
hints are strengthened as a second line of help.

## A. Goals, non-goals, contract

Goals
1. Every answer with numbers, a procedure, messages, states, dates, a hierarchy or a schema relation gets a fitting
   figure under 자동, whatever the model wrote. No model call, typical < 50 ms, hard stop 250 ms.
2. Never a made-up value: each number, label and arrow is in `result.rows` or in the answer text (section E).
3. One contract (`entry["visual_plan"]`) read by the page, 근거, exports and dashboard pins.
4. The person stays in control: mode, per-type switches, figure count, '시각화 만들기', per-table quick actions.

Non-goals: no new chart library or dependency; no change to `agent.SYSTEM`/`agent.FORMAT`; no mindmap or waveform
drawing on this branch (categories exist as switches only; a mindmap-like tree is drawn as a top-down ```diagram);
no second model call for repair (다시 그리기 stays as it is); no re-running SQL; old entries are not migrated (they
get a plan when 시각화 만들기 is pressed).

### Contract (exact)

```
entry["visual_plan"] = {
  "v": 1,
  "level": "off" | "less" | "auto" | "always",
  "figures": [Figure],
  "decisions": [{"what": "SQL 결과" | "답의 표 2" | "답의 글" | "모델 그림 1",
                 "made": "선 그래프" | null,
                 "why": "12행, 시간+값 → 선 그래프" | "건너뜀: 1행"}],
  "ms": number,
  "forced": bool
}
Figure = {
  "id": "vp-" + 8 hex,                    # content hash, see C
  "kind": "chart" | "kpi" | "table" | "diagram",
  "type": chart: "line"|"area"|"bar"|"stacked"|"scatter"|"donut"|"histogram"
          kpi: "kpi"   table: "table"
          diagram: "flow"|"tree"|"sequence"|"er"|"timeline"|"state"|"matrix",
  "category": "chart"|"table"|"flow"|"diagram"|"mindmap"|"timeline"|"wave",
  "caption": str,                         # one line, Korean (C: language)
  "source": {"from": "sql"|"md_table"|"list"|"text"|"fence", "n": int, "label": "SQL 결과"|"답의 표 1"|"답의 글"},
  "score": 0..1,
  # by kind
  chart   → "spec": {type, title, x:[labels], series:[{name, values}], xname, xv?, folded?}
  kpi     → "tiles": [{"label", "value"}]                       # 2..6
  table   → "table": {"columns", "rows" (≤30), "bars": [col idx], "spark": [col idx]}
  diagram → "lang": "diagram"|"mermaid", "text": str            # diagram_svg.scene_of(lang, text) succeeds
}
```

Field semantics
- `level`: the level the plan was made at (the entry's `visuals`, mapped; a forced run on a 끄기 conversation says
  `"off"` with `forced: true`).
- `figures`: in display order (rank, section C). Empty list is valid and stored (the decisions still explain why).
- `decisions`: one line per candidate source looked at, made or not, at most 12; `made` is the Korean name of the
  figure type (table below) or null. `what` numbers are 1-based and count as the reader sees them.
- `ms`: wall time of the planner, rounded to 0.1. Not part of the hash; two runs differ only here.
- `forced`: made by the button/route, not by the answer hook.
- `type: "histogram"`: `spec.type` is `"bar"`, `spec.x` are bin labels, values are real counts. `type: "matrix"`:
  `kind` is `"table"`, `type` `"matrix"`, category `table` (a comparison grid is a table, not a drawing).
- `source.n`: 0 for `sql`/`text`; the 0-based number of the Markdown table (`dash_objects.tables` order), list
  block, or drawn fence (`visuals.check_fences` order).
- `table.bars`/`table.spark`: column indexes into `table.columns`; never both for the same column.
- `category` → switch: chart(chart, kpi) · table(table, matrix) · flow(flow) · diagram(tree, sequence, er, state) ·
  timeline(timeline) · mindmap(tree when the mindmap words appear) · wave(reserved, never produced here).

`made` names: line 선 그래프 · area 영역 그래프 · bar 막대 그래프 · stacked 누적 막대 · scatter 산점도 · donut 도넛 ·
histogram 분포 막대 · kpi 숫자 타일 · table 데이터 막대 표 · matrix 비교 표 · flow 흐름도 · tree 구조도 ·
sequence 시퀀스 · er 관계도 · timeline 타임라인 · state 상태 다이어그램.

### Module layout

| File | New/edit | What |
|---|---|---|
| `askdb/visual_plan.py` | new | `plan(text, result, chart, question, level, settings, target=None, want=None, forced=False) -> dict`, `hook`, `export_markdown(entry)`, `figure(entry, n)`, `check_types`, `check_max`, detectors |
| `askdb/visual_hints.py` | new | the notes of section B.6 (`note(level, mode) -> str | None`) |
| `askdb/web_visualplan.py` | new | `routes(ctx)`: registers the answer hook (plain-safe) and the POST route |
| `askdb/static/visualplan.js`, `visualplan.css` | new | figures, buttons, 근거 lines, settings rows |
| `visuals.py`, `backends.py`, `chats.py`, `web.py`, `chat_share.py`, `wiki_apps.py`, `slides.py`, `dash_objects.py`, `ask.js`, `basis.js`, `settings.js`, `visuals.js`, `index.html` | tiny edits | listed in H |

`visual_plan.plan` is pure (arguments in, dict out). Only `hook` and the route read settings
(`backends.load_settings()[0]`).

## B. The planner

Pipeline: `sources → candidates → validate → score → dedupe → cut to max → decisions`.

Sources, in this order: (1) `result` (SQL 결과), (2) Markdown tables of the text (`dash_objects.tables(text)`, i.e.
`md.blocks`), (3) list blocks ('label: number'), (4) prose (fenced code removed first), (5) the model's own fences
and `entry.chart` (read only to suppress duplicates and to build a fallback for a fence that fails).

The hook runs in the "middle" group beside `visuals.answer_hook`, which rewrites `found.text`. To be independent of
order the planner calls `visuals.repair_fences(text)` on its own copy first (pure, idempotent) and never writes
`found.text`.

### B.1 Levels and thresholds

`T` = minimum score to keep a figure; `N` = maximum figures; `min*` = minimum evidence.

| | 적게 `less` | 자동 `auto` | 많이 `always` | forced (button) |
|---|---|---|---|---|
| T | 0.75 | 0.50 | 0.35 | 0.20 |
| N | 1 | `visual_max` (4) | min(8, `visual_max`+2) | 8, or 1 when `target` is given |
| chart min rows | 4 | 2 (before/after) / 3 | 2 | 2 |
| chart max rows drawn | 30 | 60 | 60 (line 500) | 60 (line 500) |
| procedure min steps | 4 | 3 | 3 | 2 |
| arrow chain min nodes | 4 | 3 | 3 | 2 |
| timeline min dates | 4 | 3 | 3 | 2 |
| sequence min messages | 3 | 2 | 2 | 1 |
| state min transitions | 3 | 2 | 2 | 1 |
| tree min nodes / levels | 6 / 2 | 4 / 2 | 3 / 2 | 3 / 1 |
| 'label: number' min items | 4 | 3 | 3 | 2 |
| diagram box cap | 9 | 9 | 12 | 12 |
| prose detectors | procedure, sequence only | all | all | all (or only `want`) |
| KPI tiles | no | yes | yes | yes |
| table with data bars | no | yes | yes | yes |

끄기 `off`: the hook returns `{}` (no plan, nothing shown); only the button makes one.
Per-type switches (`visual_types`) filter by `category` after scoring; forced with `want` ignores the switch for
that one request (the person asked for it explicitly).

### B.2 Column typing (shared by SQL results and Markdown tables)

Read at most 500 rows. For each column:
- **number**: every non-empty cell passes `visuals.to_number` (so "1,234", "12%", "42건" count; 만/억 are refused),
  and the column is not time or id.
- **time**: name matches `TIME_NAME` or every non-empty cell matches `TIME_VALUE` (port both regexes from
  `static/visuals.js`, one definition in `visual_plan.py`, compared by a test). Extra values accepted: `N주차`,
  `YYYYMM`, `YYYY-Wnn`.
- **id**: name matches `(?:^|_)id$|^id_|번호$|코드$` — never a measure, never a category unless it is the only label.
- **ordinal**: values all in one known order (요일 월..일, 1분기..4분기, 상/중/하, 1단계..N단계, age bands `\d+대`).
- **category**: anything else with ≤ 60 distinct values.
- **sensitive**: the same `sensitive_column(name)` the exports use (`wiki_apps`/`chat_share`) — such a column is
  never a label, measure or tile; if the only label column is sensitive, no figure is made ("건너뜀: 민감한 열").
- Unit of a number column: the common suffix/prefix of its text cells (`%`, `원`, `건`, `ms`) or from the header
  (`(%)`, `_pct`, `율`, `비율`); used for "same unit" tests and the caption.

### B.3 SQL result shapes (first match wins per source; then secondary figures)

Let `L` = label columns (time/ordinal/category), `M` = measure columns, `R` = rows.

| # | Shape | Figure | Details |
|---|---|---|---|
| S1 | R=1, 2 ≤ \|M\| ≤ 6 | kpi tiles | label = column name, value = the cell as written. R=1 and \|M\|=1: nothing (the page's own one-number tile) — "건너뜀: 1행" |
| S2 | columns ⊇ {left_table,left_column,right_table,right_column} (also `from_table/from_column/to_table/to_column`, `table/column/ref_table/ref_column`), R ≥ 1 | er | one `A ||--o{ B : "a_col = b_col"` per distinct pair; ≤ 12 entities (most-connected first), rest counted in the caption |
| S3 | \|L\|=1 time, \|M\| ≥ 1, R ≥ 3 (2 at 많이/forced) | line | sorted by time if parseable, else row order; up to 4 measures of one unit and within 50x (D); R > 60: still line (≤ 500 points); area only when the name says 누적/cumulative and all values ≥ 0 |
| S4 | R=2, \|L\|=1, labels look like before/after (전/후, 이전/이후, before/after, 작년/올해, two time values) | bar | row order kept; ≤ 4 measures of one unit → grouped bar |
| S5 | \|L\|=1 category, \|M\|=1, 2 ≤ R ≤ 8, parts-of-whole: name hint `비율|비중|구성|점유|share|ratio|pct|percent|%` or `99 ≤ sum ≤ 101` (or 0.99..1.01), all values ≥ 0 | donut | `chart.fold` to `look chart.donutMax` (6) with 기타; R > 8 → falls to S6 |
| S6 | \|L\|=1 category/ordinal, \|M\| ≥ 1, 2 ≤ R ≤ 60, labels unique | bar | nominal: sorted desc by the first measure; ordinal/time: source order; R > 20: top 20 + "외 N개" in the caption (no 기타 bar: a sum of the rest would be a value not in the data for non-additive measures). 2-4 measures of one unit → grouped bar; measures that are parts adding to a total column → stacked |
| S7 | \|L\|=2 (long form), \|M\|=1, labels of column A repeat, R ≤ 500 | pivot | one of L is time → multi-line (series = the other, ≤ 8 by total, others dropped and named in the caption); neither is time → stacked bar (x = the L with more distinct values up to 20, series ≤ 8). Missing cells are null, never 0 |
| S8 | \|M\| ≥ 2, no usable L or L has > 60 distinct values, R ≥ 8 | scatter | the first two measures (skip id); `xv` = first, series = second; ≤ 500 points |
| S9 | \|M\| = 1, no usable L, R ≥ 10 | histogram | bins = min(12, ceil(sqrt(R))), equal width on a rounded range (`faithful.ticks`-style nice bounds); labels `"10–20"`; values = counts |
| S10 | columns ≥ 5 with \|M\| ≥ 2, R ≥ 3 | table with data bars | first 30 rows as they came; `bars` = measure columns (≤ 4, largest variance first). If ≥ 4 measure columns are a time series by name (`1월..12월`, `2023..2026`, `Q1..Q4`, `W01..`) → those go in `spark` and one sparkline is drawn per row |

Secondary: after the first match a source may give one more figure of another kind when it scores above T: S3/S6
with ≥ 5 columns also offers S10; S7 never adds one. S10 is never offered when the result table itself is already
shown and has < 5 columns.

### B.4 Markdown tables and lists in the text

- A table whose cells equal `result` (same columns case-folded, same first 20 rows as text) is skipped
  ("건너뜀: SQL 결과와 같은 표").
- Otherwise the table is typed as in B.2 and goes through S1–S9 with `source.from = "md_table"`. The table itself
  stays in the answer; S10 is not made for a Markdown table (it is already a table) unless forced with
  `want: "chart"` fails and the caller asked for nothing else.
- Text-only table (no measure): if it has ≥ 3 columns, the first column distinct, and 2–8 rows → **matrix** only
  when it is *not already a table* — i.e. never from an existing Markdown table ("건너뜀: 이미 표로 보임").
- 'label: number' lists: a list block (or consecutive lines) with ≥ min items matching
  `^(?:[-*•]|\d+[.)])?\s*(.{1,40}?)\s*[:：=–-]\s*(number)(unit)?\s*$` (also `label (number unit)`), all with the same
  unit, labels unique → bar (S6 rules; time labels → line; S5 rule → donut). `source.from = "list"`.
- Matrix from prose: ≥ 2 options (headings `###`/bold line starts) each followed by ≥ 2 `key: value` lines sharing
  ≥ 2 keys → table {columns: ["항목", option…], rows: one per shared key}, no bars.

### B.5 Prose detectors (code fences, tables and quoted blocks removed first; ≤ 60,000 chars)

Each detector returns nodes/edges whose labels are substrings of the text (after clipping). Order of trial and
winner when two fire on the same lines: sequence > state > timeline > er > procedure > arrow chain > cause > tree.

| Detector | Trigger (regexes are anchored per line unless said) | Figure | Generated as |
|---|---|---|---|
| procedure | ≥ min consecutive items of one marker family: `1.`/`1)`/`(1)`, `①..⑳`, `첫째/둘째/셋째…`, `N단계`/`Step N`/`STEP N`, `먼저 … 그다음/다음으로 … 마지막으로` (≥ 3 of these cue words starting sentences) | flow | ```diagram, one box per step, `s1 -> s2 -> …` |
| branch inside a step | step text has `(이)면|경우|일 때|아니면|그렇지 않으면|if|else` and ends with `?` or holds `A면 X, 아니면 Y` | decision box `@판단` with two labelled edges (예/아니오 only when the text says so; otherwise the clause words) | same |
| arrow chain | a line with ≥ min nodes joined by `→ ➜ ⇒ -> => ▶ >` (the `>` form only with spaces around and ≥ 3 nodes) | flow (LR when ≤ 5 nodes and every label ≤ 10 chars, else top-down) | ```diagram; several chains merge by equal labels |
| cause → effect | ≥ 2 sentences matching `(.+?)(?:으로|로) 인해 (.+)`, `(.+?) 때문에 (.+)`, `원인[:은] … 결과[:는] …`, `(.+?)(?:하면|되면) (.+?)(?:한다|된다|진다)` chained by a shared term | flow LR | ```diagram, edge label empty |
| tree | a list with ≥ 2 indent levels and ≥ min nodes, or a heading containing `구성|구조|조직|체계|분류|계층|hierarchy|structure` followed by a list | tree, category `diagram`; category `mindmap` when the question or the heading has `마인드맵|개념|아이디어|브레인스토밍` (drawn the same way) | ```diagram, parent `->` child, top-down; siblings past the box cap are folded into one box "외 N개" (a count, not a value) |
| sequence | ≥ min lines/sentences matching `A가|이|는|은 B에게|에|로|한테 (.+?)(요청|전송|전달|응답|반환|호출|보낸다|보내|송신|수신|조회|통지)`, or `A -> B: msg`, `A->>B: msg`, `A → B: msg`; ≤ 6 actors | sequence | ```mermaid `sequenceDiagram`, `participant pN as 이름`, `pA->>pB: 글`; verbs 응답/반환/회신 use `-->>` |
| state | ≥ min matches of `X(?:에서|→|->) Y(?:로|으로)? (?:전이|바뀐|변경|전환|이동|된다)` or lines `X -> Y` under a heading/sentence with `상태|state|status|라이프사이클` | state | ```mermaid `stateDiagram-v2`, `state "라벨" as sN`, `sA --> sB: 조건`; `[*] --> first` only when the text says 시작/초기 |
| timeline | ≥ min distinct dates in list items or sentence starts: `YYYY-MM(-DD)`, `YYYY.MM`, `YYYY년( M월( D일)?)?`, `M월( D일)?`, `Q[1-4]`/`N분기`, `N주차`, `D-?N`; each with trailing text | timeline | ```mermaid `timeline`, `시기 : 사건` in text order sorted by date when all parse to one scale, else text order; ≤ 12 periods |
| er | ≥ 2 of `a.b → c.d`, `a.b = c.d` (JOIN … ON …), `FK`, `1:N`/`N:M`/`1:1` between two identifiers | er | ```mermaid `erDiagram`, `A ||--o{ B : "b = d"` (1:1 `||--||`, N:M `}o--o{`, unknown → `||--o{`) |

Prefer ```diagram for flow/tree (its layout and box cap are askdb's own, and Korean ids are allowed), mermaid for
sequence/state/er/timeline (the only grammars `diagram_svg.scene_of` has for them).

Label rules (all detectors)
- Clip: take the first clause (cut at `, . ; : ( — 그리고 하고 하며 한 뒤 후에` when the head is ≥ 4 chars), strip
  Markdown marks (`md.plain`), citations `[n]`, keyword markers (`md.unmarked`), list markers; then cut to 20
  display units (Hangul = 1, ASCII = 0.5, as `diagram_svg._units`) with `…`. Chart labels: 24 units; the full text
  stays in the result/Markdown table.
- Sanitise for ```diagram: ids are generated (`s1..`, `n1..`), never from the text; in labels replace `|`→`/`,
  `->`/`~>`/`..>`→`→`, leading `[`→`(`, trailing `#word`/`@word` → `＃word`/`＠word` (full-width, so they are not read
  as colour/role), newlines → space; a label never starts with `제목:`/`title:`.
- Sanitise for mermaid: remove `"` `;` `{` `}` `%%`, replace `:`→`：` inside labels (colon splits timeline and
  message lines), `--`→`–`, `<`/`>`→`‹`/`›`, backticks dropped; participants and states are aliased ids.
- Emphasis: exactly one `#강조` — the decision box if any, else the last step; none in a tree.
- Box caps: 9 (자동/적게), 12 (많이/forced). A procedure longer than the cap keeps the first cap−1 steps and a last box
  "외 N단계" with the caption "앞 8단계만 그림"; a diagram never silently loses steps.
- Validation: `diagram_svg.scene_of(lang, text)` must succeed; one retry with every label re-clipped to 12 units;
  then the figure is dropped with the decision "건너뜀: 그리지 못함(<why>)".

Fallback for a model fence that still fails (after `visuals.repair_fences`): its lines are read by the arrow-chain
and sequence detectors (`A -> B`, `A --> B: 글`, `A->>B: 글`, node declarations `id[글]`/`id: 글` as labels); with ≥ 2
nodes a flow/sequence figure is made with `source.from = "fence"`, `what = "모델 그림 n"`, caption
"모델이 쓴 그림을 다시 그림". The page shows it in place of the failure note (다시 그리기 stays beside it).

### B.6 Model hints (`askdb/visual_hints.py`)

`visuals.note_for(level, mode)` gets one line at its top: `found = visual_hints.note(level, mode); if found: return
found` (returns None for `always`+`fast`, which keeps `VISUAL_FAST`; `off` stays None). The old `VISUAL_RULE*`
constants stay (tests pin their words) and remain the body for `always`; `visual_hints` adds a common tail.

- `auto` (data): `[시각화: 자동]` + rules + the six examples. `less`: `[시각화: 적게]` "가장 중요한 그림 하나만" + examples
  1 and 2 only. `always`: existing `VISUAL_RULE` + the tail. `plain` mode: the same with example 1 as a Markdown
  table (no report tool).
- Rules (≤ 6 lines): "수치 결과에는 반드시 차트를, 절차에는 반드시 흐름도를 함께 낸다." / "차트는 report.chart, 없으면
  머리글과 숫자 열이 있는 Markdown 표(앱이 차트로 그린다)." / "그림마다 앞에 한 줄 이유." / "선 문자로 그리지 않는다." /
  "값은 결과에 있는 것만 쓴다." / "한 문장 답·수치 하나에는 그림 없음."
- Exactly six compact examples (each ≤ 6 lines): (1) numbers → `"chart": {"type":"line","x":"월","y":["매출"]}` or
  a 2-column Markdown table; (2) procedure → numbered list AND ```diagram flow; (3) messages → ```mermaid
  sequenceDiagram; (4) states → ```mermaid stateDiagram-v2; (5) schedule → ```mermaid timeline; (6) hierarchy →
  ```diagram top-down (`a -> b`, `a -> c`).
- Size budget: ≤ 1,400 chars for 자동 (weak models lose long notes); pinned by a test.
- `web.py:1271`: `plain_hooks = [diagram.extra_hook, htmlapp.extra_hook, visuals.extra_hook]` (it is already
  plain-safe by `plainchat.mark(*plain_hooks, …)`).
- `chart.chart_hook`/`diagram.extra_hook` keyword gates stay: the new note already names both grammars in short.

## C. Scoring, dedupe, limits, idempotence

Score = `clamp(base + fit + ask − penalties, 0, 1)`:

| base | |
|---|---|
| line (time+measure) 0.85 · bar before/after 0.80 · sequence 0.80 · state 0.75 · er (S2) 0.85 / er prose 0.65 | |
| bar category 0.70 · donut 0.65 · stacked/multi-line pivot 0.70 · flow from numbered steps 0.75 · timeline 0.70 | |
| kpi 0.60 · scatter 0.55 · histogram 0.50 · tree 0.55 · arrow chain 0.65 · cause→effect 0.45 · table bars 0.45 · matrix 0.50 | |

- fit: +0.05 when rows/steps are in the comfortable range (chart 4–20 rows, flow 4–7 steps, timeline 4–8);
  −0.15 when clipped by a cap (top 20, box cap); −0.10 when > 30% of labels were cut; −0.20 when all values are
  equal or one row holds > 95% of the total (a chart says nothing).
- ask: +0.15 when the question names the kind (`chart.ASKED`, `diagram.ASKED`, 타임라인/일정/순서/절차/구조/관계/상태);
  +0.30 for the forced `want`.
- source weight: sql ×1.0, md_table ×0.95, list ×0.9, text ×0.85 (prose is the least certain reading).

Ranking: score desc, then source order (sql, md_table n, list n, text), then type name — fully deterministic.
At most one figure per (source, kind) and at most 2 diagrams from prose under 자동 (3 under 많이).

Dedupe / suppression (each leaves a decision line "건너뜀: …")
1. `entry.chart` present and drawable → no chart from `sql` ("모델이 차트를 그림"); a table-bars figure may remain.
2. A valid model fence of the same category (diagram fence drawn OK; its kind by `scene` type: flow/box → flow or
   diagram, sequence, state, er, timeline) → the planner's figure of that category is dropped.
3. A ```chart fence in the text or a Markdown table equal to the result → as 1 / B.4.
4. Two candidates with the same data signature (sorted labels + values) → keep the higher score.
5. A figure whose `id` equals one already kept.

Idempotence: `id = "vp-" + sha256(json.dumps([kind, type, payload], sort_keys, ensure_ascii=False))[:8]` where
payload is spec/tiles/table/[lang,text]. No clock, no randomness, no dict-order dependence (`sort_keys`); the same
(text, result, chart, question, level, settings, target, want) gives the same plan except `ms`.

Speed caps: text scanned ≤ 60,000 chars (the rest ignored, decision "글이 길어 앞 60,000자만 봄"), ≤ 500 rows,
≤ 40 columns, ≤ 20 Markdown tables, ≤ 20 list blocks, ≤ 400 candidate lines per prose detector, every regex linear
(no nested quantifiers over `.`; lines > 2,000 chars are skipped). A `time.monotonic()` budget of 250 ms is checked
between detectors: when passed, the rest are skipped with one decision "건너뜀: 시간 초과". Plan JSON ≤ 60 KB: figures
are dropped from the lowest score until it fits (`chats.MAX_LINE` must not be reached because of a plan).

Language: captions and `made`/`why` are Korean. When the answer text has no Hangul at all (`[가-힣]` absent) the
captions use English templates ("Sales by month"); `decisions` stay Korean (they are the app's own words).
Caption templates: line "`{xname}`별 `{measures}` 추이" · bar "`{xname}`별 `{measure}`" (+ " · 상위 20개, 외 N개") ·
donut "`{measure}` 구성" · histogram "`{measure}` 분포 (N건)" · kpi "핵심 수치" · flow "절차 N단계" · sequence
"주고받는 순서 (N개 메시지)" · timeline "일정 N개 시점" · tree "구성" · er "테이블 관계 N개" · state "상태 전이 N개".

## D. Dataviz rules the planner enforces

- **One axis.** Series on one chart share a unit and their max magnitudes are within 50x (`SPREAD = 50`, as
  `visuals.js`). Otherwise: keep the first measure in this chart and, when the level's N allows, a second chart for
  the next measure; never a dual axis.
- **≤ 8 categorical series** (`look chart.seriesMax`); pivots keep the 8 largest by total and name the rest in the
  caption ("외 3개 계열 제외"). Direct labels are chart.js's own rule (`directMax` 4); the planner prefers ≤ 4 series
  when choosing among measures so labels sit on the lines.
- **Sorted bars** for nominal categories (desc); source order for time/ordinal. Bars start at zero (chart.js does).
- **Donut only for parts of a whole**, ≤ 6 slices after folding, no negative values; otherwise a bar.
- **Line for time**, never for nominal categories; a time axis with gaps is drawn as given (no invented points).
- **Histogram** only for one measure with ≥ 10 rows; bins are equal-width and the counts sum to R (tested).
- **Colour**: only the existing `look.json` chart slots (colour-blind safe, with the texture fallback already in
  chart.js). Data bars and sparklines use `var(--chart-1)` through a class, one hue, no rainbow.
- **Narrow widths**: chart labels are clipped to 24 units (12 when > 12 categories); chart.js keeps its
  `aspectNarrow`; the full label is in the table under the figure and in the SVG `<title>`. Tables with bars scroll
  sideways inside their figure (`overflow-x: auto` on the wrapper), never the page.
- **Table bars**: bar length = value / column max (non-negative columns only; a column with negatives gets no bar);
  the number stays as text beside the bar, right-aligned, tabular-nums.
- **Sparkline**: one polyline per row over the `spark` columns, min–max scaled per row, last point marked; ≥ 4
  points required.

## E. No hallucinated data

- Chart/KPI/table values are cells of `result.rows` or of a Markdown table/list in the answer, converted only by
  `visuals.to_number` (a cell it refuses makes the column non-numeric; nothing is guessed). The only derived
  numbers are histogram counts and pivots (re-arranged cells) — no sums, means, percentages, 기타 totals except
  `chart.fold` for a donut, which is the existing behaviour and labelled 기타.
- Diagram labels are clipped substrings of the answer; edges exist only where the text has an ordering marker, an
  arrow or one of the listed verbs. Words the app adds are limited to: `예`/`아니오` (only when in the text),
  "외 N개/단계", and captions.
- `result.truncated` or rows cut by a cap → the caption says so ("앞 500행 기준").
- Every figure shows its source in the footer; 근거 lists every decision. A unit test asserts, for the whole
  corpus, that each number in a figure occurs in its source and each diagram label is a substring of the text.

## F. Settings and API

Settings (`backends.py`, beside `visuals` at 101 / 296 / 360 / 479; three more lines each)
- `visuals`: `"off" | "less" | "auto" | "always"`, default `"always"`. `visuals.LEVELS = ("off","less","auto",
  "always")`, `WORDS = {"off":"끄기","less":"적게","auto":"자동","always":"많이"}`; `chats.VISUAL_LEVELS` gets `"less"`.
  Old files and conversations keep working (`always` = 많이).
- `visual_types`: object with exactly the keys `chart, table, flow, diagram, mindmap, timeline, wave`, all bool,
  default all true. `visual_plan.check_types(value)`: missing keys → true, unknown key or non-bool → `ValueError`
  ("시각화 종류는 켬/끔만 정할 수 있습니다.").
- `visual_max`: int 1..8, default 4 (`bool` refused). `check_max` → `ValueError("그림 수는 1~8입니다.")`.
- `GET /api/status` already carries `visuals`; add `visual_types` and `visual_max` beside it (web.py:1443) so the
  page needs no second request.

Answer hook: `web_visualplan.routes(ctx)` does `plainchat.mark(hook); ctx.answer_hooks.append(hook)`.
`hook(project, hub, ask, found)`: level = `ask.entry.get("visuals")` (set by `visuals.extra_hook`) or
`visuals.level_of(None, settings)`; `off` → `{}`; else `{"visual_plan": plan(found.text, found.result, found.chart,
ask.question, level, settings)}`. Any exception → `{}` (run_hooks already guards; an answer is never lost).

Route (existing pattern: `ctx.base` = `/api/projects/{id}`, as `web_relpics`/`web_wiki_chat`):

```
POST /api/projects/{id}/chats/{cid}/entries/{eid}/visuals
body  {"target": {"from": "sql"|"md_table"|"text", "n": int} | null,
       "want": "chart"|"flow"|"diagram"|"timeline" | null}
200   {"visual_plan": {...}, "added": int}
```
- `target: null` → the whole answer, forced thresholds, N = 8; the stored plan is **replaced**.
- With `target` → only that source is planned with `want` (+0.30); the new figure (0 or 1) is **merged**: put
  first, existing figures kept, same `id` not duplicated, list cut to 8; `decisions` get the new line first.
  `added: 0` with a decision ("건너뜀: 숫자 열이 없음") is a normal 200 — the page shows that line.
- `want` → types: chart → any chart/kpi; flow → flow; diagram → tree/sequence/er/state (best score); timeline →
  timeline.
- Errors: 400 bad body (`from` not in the three, `n` not int 0..9999, `want` not in the four), 404 unknown
  entry/target ("답에서 이 항목을 찾을 수 없습니다."), 409 while the conversation is running (same check other entry
  writers use). Body ≤ 1 KB.
- Storing: `chats.py` is append-only today (`append`, `_append`; no entry update exists). **Add**
  `ChatStore.amend(cid, eid, fields: dict) -> dict`: under `self._writing()`, read the lines, replace the matching
  entry with `{**entry, **fields}`, rewrite the file with `_write` (atomic replace), keep line order, raise
  `ChatError(404)` when absent; it does not touch `count`/`updated_at`/`seen`. The route allows only the key
  `visual_plan`. Call through `ctx.blocking` inside `async with hub.edit` (one change at a time, as `web_relpics`).

## G. UI

New `static/visualplan.js` (ES module, no dependency) exports `figuresNode(entry, ctx)`, `footButton(entry)`,
`quickActions(entry, target)`, `basisLines(entry)`, `settingsRows(draft, onChange)`. DOM only through the existing
`h()` helper and `document.createElementNS` for SVG; charts by `chart.js` (same call `autoChartNode` makes);
diagrams by the same drawer `markdown.js` uses for a ```diagram/```mermaid block (call it with `lang`, `text`).

Placement (ask.js, at 1770): when `entry.visual_plan` exists, `visualplan.figuresNode(entry)` replaces
`autoChartNode(entry, result)`; without a plan (old entries) the old folded 차트로 보기 stays.

```
<section class="vp" aria-label="자동으로 만든 그림 3개">
  <figure class="vp-fig" id="vp-1a2b3c4d" data-kind="chart">
    <figcaption>월별 매출 추이</figcaption>
    …chart / tiles / table / diagram…
    <p class="vp-foot">출처: SQL 결과 · 자동 <button class="btn quiet small">숨기기</button></p>
  </figure>
</section>
```

Copy
- Footer: `출처: {source.label} · 자동` — forced: `· 직접 만듦`; fence fallback: `출처: 모델 그림 1 · 다시 그림`.
- Per figure actions (quiet small buttons, in the footer): `숨기기` (per-tab, not stored), `대시보드에 고정`
  (existing pin dialog, object `{kind:"figure", n}`), diagrams: `코드 보기` (a `<details>` with the source in `<pre>`).
- Answer foot: `시각화 만들기`; busy `만드는 중…` (`aria-busy`); after: a status line (`role="status"`) —
  `그림 3개를 만들었습니다.` / `그릴 만한 내용을 찾지 못했습니다. 근거에서 이유를 볼 수 있습니다.` / error
  `그림을 만들지 못했습니다. 다시 시도해 주세요.`
- Quick actions on the SQL result table head and each Markdown table (a small row, shown on hover/focus and always
  on touch): `그래프로 · 흐름도로 · 다이어그램으로 · 타임라인으로`. Tables get all four; only those that can apply are
  enabled (`그래프로` needs a number column — the others stay enabled, the server answers with a reason). Result
  line after a miss: `이 표로는 그래프를 만들 수 없습니다: 숫자 열이 없음`.
- More than 4 figures: the first 4 shown, the rest under `<details><summary>그림 N개 더 보기</summary>`.
- Empty states: plan with no figures under 자동 → nothing is drawn (no empty box); 근거 says why. 끄기 → only the
  `시각화 만들기` button.
- 근거 panel (basis.js, after the existing `시각화 안내: …` line; `basis.has` also true when `entry.visual_plan`):
  heading `왜 이 그림이 만들어졌나` then one line per decision:
  `SQL 결과 → 선 그래프 · 12행, 시간+값 → 선 그래프` / `답의 글 → 만들지 않음 · 건너뜀: 순서 2단계뿐`,
  and a last line `시각화 모드: 자동 · 그림 3개 · 4.2ms` (+ ` · 직접 만듦` when forced).
- Level words everywhere (`visuals.js WORDS`, the 시각화 chip menu ask.js:610–613, `VISUAL_SUB`, basis `VISUAL_WORDS`):
  자동 "내용에 맞는 그림을 앱이 고릅니다" · 많이 "가능한 그림을 넉넉히" · 적게 "가장 중요한 그림 하나" · 끄기 "그림을
  만들지 않습니다". Menu order: 자동, 많이, 적게, 끄기.

Settings › 대화 (settings.js 1002–1020, the existing `segment("visuals", …)`):
- Label `시각화 모드`, segments `자동 / 많이 / 적게 / 끄기`; help per value (replaces `VISUAL_HELP`):
  자동 "답의 수치·절차·일정에 맞는 그림을 앱이 만듭니다(AI 호출 없음)." · 많이 "기준을 낮춰 더 많은 그림을 만듭니다." ·
  적게 "가장 쓸모 있는 그림 하나만 만듭니다." · 끄기 "그림을 만들지 않습니다. 답 아래 '시각화 만들기'로 직접 만들 수
  있습니다."
- `fieldset` `만들 그림 종류` with checkboxes: `그래프` chart · `표(데이터 막대)` table · `흐름도` flow · `다이어그램`
  diagram · `마인드맵` mindmap · `타임라인` timeline · `파형` wave. mindmap help: "이 버전에서는 구조도로 그립니다";
  wave: disabled with "이 버전에서는 그리지 않습니다" (the key is still saved).
- `그림 수` number input 1–8 (`inputmode="numeric"`, default 4), help "답 하나에 자동으로 넣는 그림의 최대 개수.
  '많이'는 2개 더."
- Under 끄기 the fieldset and number are disabled (`disabled` attribute), not hidden. Saved with the same bar
  (`settingsBody`, `isDirty`, `draft` get `visual_types`, `visual_max`).

Keyboard / a11y
- Every action is a `<button>`; quick actions are reachable by Tab right after the table (`:focus-within` shows
  the row). After `시각화 만들기` focus stays on the button; the status line is announced; new figures are not
  focused (no scroll jump).
- Chart figures: chart.js's own accessible name + the caption as `<figcaption>`; diagram SVG keeps the `<title>`/
  `<desc>` that `diagram_svg` writes. KPI tiles are a `<dl>`. Data-bar SVGs are `aria-hidden="true"` (the number is
  the cell's text); a sparkline has `role="img"` and `aria-label="추이: 12 → 18 → 25"` (≤ 12 values).
- Reduced motion: no animation is added. Contrast: bars use the chart slot on the page paper (already ≥ 3:1).

Narrow widths (≤ 480 px): figures are full width; the quick-action row wraps; tables with bars hide bar SVGs for
columns past the second (numbers stay); footer wraps under the caption.

CSP / XSS
- No `innerHTML`, no `style=""`, no inline handlers. Text goes in with `textContent`/`h()` children only.
  Bar and sparkline geometry are SVG attributes (`width`, `points`), set with `setAttribute` from numbers the page
  re-checks with `Number.isFinite`; colours by class.
- The page treats `visual_plan` as untrusted (it is stored JSON): unknown `kind`/`type` → figure skipped; ids must
  match `/^vp-[0-9a-f]{8}$/` before use as an element id; arrays are length-capped (figures 8, rows 30, columns 40,
  tiles 6, series 8, points 500) again on the page.
- Diagram text goes through the existing drawer, which escapes labels (`diagram.esc`); server-side exports go
  through `diagram_svg.figure_html` and `chat_share.check` like any other fence. A label such as
  `<img src=x onerror=1>` or `"]; A-->B` must come out as text (tests in I).

## H. Exports, pins, and other branches

`visual_plan.export_markdown(entry, mask=None) -> str`: the figures as fences in plan order, each preceded by its
caption as a bold line: chart → ```chart {spec JSON}; kpi → one ```kpi {"label","value"} per tile; table → a
Markdown table (bars/sparklines are not exported; the numbers are); diagram → ```diagram / ```mermaid. Returns ""
without a plan. Figures from `sql` are left out when the result has a sensitive column (same rule and words as
`wiki_apps.answer_body`: "(민감한 열이 있는 결과라 차트는 넣지 않았습니다.)"); `mask` is applied to every label/cell
(`htmlapp.masked` for the wiki, the share's `redact` for chat_share). Fences are sized against backtick runs
(`wiki_apps._fence`).

Integration points (each a 1–3 line hook)
| Where | Edit |
|---|---|
| `chat_share._turn` (after the `if has_rows:` block, before the SQL part, ~line 225) | `extra = visual_plan.export_markdown(entry, mask=…)`; `if extra and limit > 0: parts.append(draw.blocks(md.blocks(extra)))` — share HTML and PDF both pass here |
| `wiki_apps.answer_body` (before the `if not any(...)` check, ~line 246) | `parts.append(visual_plan.export_markdown(entry, mask=htmlapp.masked))` |
| `chats._entry_parts` (after `parts.append(_table(entry["result"]))`, ~line 993) — serves `/chats/{cid}/markdown` and `export_markdown` | append `visual_plan.export_markdown(entry)` when non-empty |
| `slides.from_entry` (after the `entry.get("chart")` slide, ~line 440) | for each chart figure (≤ 3): `_fit(caption, [{"type":"chart","spec":spec}])`; each diagram figure: the block `_convert` makes for a diagram code block. Slides already cap visuals per slide |
| `dash_objects.KINDS`/`WORDS` (21–22) and `make` (188) | kind `"figure"` (word "그림"), needs int `n`; `make` delegates to `visual_plan.figure(entry, n)` → chart: the existing `_snap_chart` path with the figure's spec (a snapshot card: it cannot be re-run from SQL, say so with `NEEDS_KEEP` unless `keep`); diagram: the `diagram` card with the figure's text; table/kpi: the `mdtable` snapshot. 404 `missing()` when `n` is out of range |
| `web.py:1271` | add `visuals.extra_hook` to `plain_hooks` |
| `web.py:1443` | `visual_types`, `visual_max` in status |
| `web.py:2604–2606` module tuple | add `web_visualplan` |
| `visuals.py` | `LEVELS`, `WORDS`, `check_level` message ("off, less, auto, always"), one line in `note_for` |
| `chats.py` | `VISUAL_LEVELS` + `"less"`, new `amend` |
| `backends.py` | defaults, validation, merge for the two new keys |
| `ask.js` | 1770 (figures instead of autoChartNode), answer foot button, quick-action hook at the result table and Markdown tables, menu 610–613 (four levels) |
| `basis.js` | `has` (21) and the lines after 125 |
| `settings.js` | 329/350/392 draft keys, 1002–1020 section |
| `visuals.js` | `LEVELS`, `WORDS` (+ `less`) |
| `index.html` | `<link>` for `visualplan.css` |

`markdown.js`, `chart.js`, `chart.py`, `diagram.py`, `diagram_svg.py`, `agent.py`, `faithful.py` are **not edited**
(the planner calls `diagram_svg.scene_of`, `chart.fold`, `visuals.to_number` as they are).

Conflicts with branches in flight
- `diagram-qa`, `wave-svg`, `mindmap` (touch `diagram_svg.py`, `markdown.js`, `visuals.py` HEADS/aliases): no
  overlap in `diagram_svg.py`/`markdown.js`. In `visuals.py` our edits are the `LEVELS`/`WORDS` lines and one line
  in `note_for` — textual conflicts are trivial. When `mindmap`/`wave-svg` merge: the tree detector with category
  `mindmap` may emit ```mermaid mindmap, and `wave` gets a detector; until then both are behind
  `visual_plan.DRAWABLE = {...}` checked via `scene_of` at import-free call time (so the merge needs one constant).
- `ppt-port`/`ppt-polish` (slides.py): our hook is one block after the chart slide; re-apply by hand if
  `from_entry` moved.
- `research-delegate` (web.py hooks list): we do not edit `answer_hooks` in web.py (registered from
  `web_visualplan`), only `plain_hooks` (one item) and the module tuple (one name).
- `ask.js` is the hot file: keep all logic in `visualplan.js`; ask.js gets one import and four call sites.

## I. Test plan

Corpus — `tests/autoviz_corpus.py` (written by the lead): ~40 cases
`{"q", "result"|None, "answers": {"prose": str, "table": str, "broken": str}, "expect": {"auto": [categories…],
"less": […], "always": […]}, "never": [types…]}` covering: monthly trend, before/after, top-N categories, shares
(sum 100), long-format pivot (time and non-time), two measures, one numeric column distribution, 1-row KPIs,
1 cell, wide table, wide months (sparklines), joins table (ER), numbered procedure (each marker family), procedure
with a branch, arrow chain, cause/effect, nested bullets, 조직/구성, actor messages (Korean verbs and `A->>B`),
states, dates (each format), FK prose, option comparison, 'label: number' list, text-only table, table equal to
the result, English-only answer, plain chat answers (no result), an answer with a good model fence, one with a
broken fence, one with `entry.chart`, a 60k+ text, 500+ rows, sensitive column, mixed units (%, 원), magnitudes
1000x apart, negatives, nulls, duplicate labels, a one-sentence answer (expect nothing).

`tests/test_visual_plan.py`
- Corpus: for each case × answer form × level, the categories made ⊇ expected and ∩ never = ∅; under 자동 at least
  90% of cases with an expectation get ≥ 1 figure for *every* answer form (the owner's complaint as a number).
- Contract: schema of the plan and every figure (keys, enums, id regex, score range, rows ≤ 30, tiles 2–6).
- Detectors: one focused test per rule S1–S10 and per prose detector, at the threshold and one below it, for each
  level and forced (table B.1 as parametrised data).
- Limits: N per level, `visual_max` 1 and 8, `visual_types` off per category, 60k chars, 500 rows, plan ≤ 60 KB,
  time budget (monkeypatched clock → "시간 초과" decision).
- Dedupe: `entry.chart`, valid model fence per category, table equal to result, same data twice.
- Idempotence: `plan(...)` twice equal except `ms`; shuffled dict key order of `settings` gives the same ids;
  the route called twice stores one copy.
- No invented data: every figure number ∈ source cells; every diagram label ⊂ text; histogram counts sum to R.
- Dataviz: no chart with series > 8, none mixing units or > 50x magnitudes, nominal bars sorted, donut only for
  parts-of-whole, time never sorted by value.
- Diagrams: every `text` passes `diagram_svg.scene_of`; box caps; hostile labels (`a | b`, `x -> y`, `#빨강`,
  `@판단`, `"]; A-->B`, `<script>`, `%%`, newline, 300-char label, emoji, RTL mark) still draw and appear as text.
- Fallback: a broken fence in → a `fence` figure and a "모델 그림 n" decision.
- Hints (`tests/test_visual_hints.py`): exactly six examples, ≤ 1,400 chars for 자동, each example's fence passes
  `scene_of`/`chart.chart_spec`; `note_for` for all level × mode; `VISUAL_RULE*` unchanged (existing pins pass);
  `visuals.extra_hook in plain_hooks`.
- Settings: validation and merge of `visuals` (four values, old files), `visual_types`, `visual_max`.
- Store: `chats.amend` replaces one line, keeps the others byte-equal, 404, survives a cut last line.
- Route (`tests/test_web_visualplan.py`): whole answer, each target × want, 400/404/409, merge order, cap 8,
  plain-chat entry, only `visual_plan` is ever written.
- Exports: `export_markdown` round-trips through `md.blocks`; share HTML passes `chat_share.check` and contains the
  figures; wiki note body has the fences; `/markdown` has them; auto deck has the chart slides; dashboard
  `make({"kind":"figure","n":0})` for each kind, out of range 404; sensitive-column result exports no SQL figure.
- JS: `node --check` on `visualplan.js`, `ask.js`, `basis.js`, `settings.js`, `visuals.js`; a grep test that
  `visualplan.js` has no `innerHTML`, `insertAdjacentHTML`, `.style.`, `setAttribute("style"`; `TIME_NAME`/
  `TIME_VALUE` in Python and JS agree on a shared sample list.
- Real browser (playwright, one pass, light + dark, 1280 and 390 px wide): a prose answer with a 12-row result under
  자동 shows a line chart without a click; a numbered procedure shows a flow; 시각화 만들기 on a 끄기 conversation adds
  figures and the 근거 lines; each quick action; settings section saves and reloads; no CSP violation in the
  console; keyboard-only run through the buttons; hostile label rendered as text.

## Decisions taken (one line each)

- Planner on the server, not in the page: exports, pins and 근거 need the same figures, and one stored plan makes them agree.
- The planner re-runs `repair_fences` on its own copy rather than ordering hooks: no race with `visuals.answer_hook`, no new hook flag.
- Top-20 bars without a 기타 bar: a summed remainder is a number the data does not contain.
- Text-only Markdown tables never become a matrix: it would repeat what is already a table.
- Mermaid for sequence/state/er/timeline, ```diagram for flow/tree: the only grammars `scene_of` has for each, and generated ids avoid every label-parsing trap.
- Targeted requests merge, whole-answer requests replace: a quick action must not wipe figures the person already has.
- `amend` rewrites the JSONL atomically instead of appending a patch line: every reader of entries stays unchanged.
- 끄기 keeps the button: the person can still ask for a figure once without changing a setting.
