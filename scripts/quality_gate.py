"""Score complete offline AskDB regression reports. Fail on missing or duplicate evidence."""
from __future__ import annotations

import argparse
import itertools
import json
import math
import re
import statistics
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path

# First matching expression wins. New suites must be classified explicitly.
AREAS = {
    "보안·권한·비밀 정보": "settings_privacy|sec.*|imgsec|redact_lines|isolate|locked|ext_security|mindmap_xss|wave_xss|concurrency_safety",
    "복구·저장·이관": "backup|saved|test_saved|account|location|move|repoint|ports|project_names|project_paths_spaces|bundle|uploads|display_path",
    "사용성과 화면 이동": "workspace_browser|navigation_budget|scrollbottom_static|keyscroll|tabs|quick|tree_select_js|treefold|treekinds|dockmodel|split_workspace|static_dock.*|static_plainchat|fit_browser|static_fit|appfit|app_wider|widelayout",
    "디자인·가독성": "layout.*|look|chart_look|report_layout.*|slide_preview|slides_design|slides_viewer|static_numfmt|chart.*|visuals|visual_hints|visual_plan|visual_settings_store|visualplan_static|web_visualplan|static_koguard",
    "설정과 연결": "settings_quality|connections|all_models|multi_connections|backends|static_connections|static_models|direct|static_direct|static_catalog|static_semantic|claude.*|cc.*|apps|static|desktop_conf",
    "운영체제·설치 호환성": "desktop.*|osdep|make_zip|frozen|pick|web_pick|qr|tailnet|windows_pipe|js_syntax|static_pick|static_parse|tilde|syntax|mcp_registration",
    "답변 품질·근거": "basis|cite|context|corrections|answer.*|followups|evals|spec.*|koguard.*|web_koguard|web_spectrust|keywords.*",
    "대화·세션": "chat.*|keepsession.*|plain_chat|fast_answers|scope.*|scoped|static_plain.*|longctx.*|static_longctx|ctxwindow|retry|waits.*|busy.*",
    "딥리서치·에이전트": "research.*|agent.*|aijobs|subwork.*|autopilot|static_agent.*|static_autopilot|static_research|web_auto|runq|jobs|ext.*",
    "위키·노트": "merged_cells_wiki.*|wiki.*|note.*|static_wiki.*|static_note.*|longnote.*|mdx|static_mdx|gitwiki",
    "달력·예약": "calend.*|holidays|sched.*|web_sched",
    "포스트잇": "board.*|sticky.*|merged_cells_sticky.*",
    "문서 양식·내보내기": "merged_cells.*|writing.*|document_language|export|reports|tablex|xlsx|slides.*|pptx_check|visual_export|faithful|htmlpdf",
    "자료 동기화": "sync.*|worksync|incremental|parallel_sources|autosync|organizer|autoorg.*|web_autoorg|static_autoorg|static_orgtree|sources_modes|categories|srcclass|diff.*|static_diffview|files|data_cli|web_data",
    "메일·Outlook": "mail.*|pst.*|outlook.*",
    "웹 자료·브라우저": "webs.*|webrender.*|live.*|browser_check_api|html_pictures",
    "DB·SQL·의미 검색": "db|askdb|mcp_batch|vectors.*|embed.*|no_limit|b0|c0|quick_query",
    "그림·첨부·미디어": "img.*|images.*|static_img.*|htmlpdf_ingest|dbimages|relpics.*|related.*|media|attach",
    "대시보드·도식": "dash.*|static_dash.*|diagram.*|svg.*|sequence_diagram|mindmap.*|static_mindmap|wave.*|appshot|webapp|show",
    "프로젝트·저장소": "gh_.*|git.*|repo.*|web_repo|web_github|parse.*|static_repo",
    "공유·협업": "peer.*|hub.*|share.*|static_hub|web_hub|web_peer.*|web|web_peerinbox",
    "통계·진단·문서": "statlog|stats|docs|release_notes|quality_gate",
}

CHAT = dict(feedback=150, first=1500, final=2000, first_overhead=150, final_overhead=150)
SYNC = dict(initial=8000, unchanged=1000, selected=2000, uploads=400)
VIEWS = ("ask", "wiki", "calendar", "stickies", "sources", "dash", "agent", "stats", "settings")
# Known platform-specific checks still count against the score.
OPTIONAL = {
    "test_the_window_does_what_the_browser_does": "opens real windows",
    "test_labels_sit_on_no_rail_and_no_marker_line[wrapped]": "one row only",
    "test_live_check_windows_edge_without_devtools_file_reads_an_app": "Windows Edge recovery",
    "test_refuses_this_repository_as_dest": "not a git checkout",
}


def classify(file, case):
    key = Path(file).stem.removeprefix("test_")
    if key == "workspace_quality":
        if case.endswith("[sticky]"):
            key = "sticky"
        else:
            key = case.split("_")[1]
    for label, pattern in AREAS.items():
        if re.fullmatch(pattern, key):
            return label
    raise ValueError(f"Unclassified test {file} / {case}")


def read_cases(folder, inventory):
    expected = Counter(line.split("::", 1)[0].replace("\\", "/") for line in inventory.read_text(encoding="utf8").splitlines()
                       if line.startswith("tests") and "::" in line and ".py::" in line)
    groups = defaultdict(list)
    seen, found = set(), Counter()
    for path in sorted(folder.glob("*.xml")):
        for case in ET.parse(path).iter("testcase"):
            file = case.attrib["file"].replace("\\", "/")
            name = case.attrib["name"]
            ident = (file, case.get("classname"), name)
            if ident in seen:
                raise ValueError(f"Duplicate {ident}")
            found[file] += 1
            seen.add(ident)
            skip = case.find("skipped")
            status = "failed" if case.find("failure") is not None or case.find("error") is not None else (
                "skipped" if skip is not None else "passed")
            reason = "" if skip is None else skip.get("message", "")[:140]
            groups[classify(file, name)].append((file, name, status, reason))
    if not expected or expected != found:
        raise ValueError(f"Inventory mismatch. Missing {expected-found}, extra {found-expected}")
    return groups


def score(name, cases):
    if not cases:
        raise ValueError(f"Missing area {name}")
    counts, modules, issues = Counter(), defaultdict(list), []
    block = False
    for file, case, state, reason in cases:
        counts[state] += 1
        modules[file].append(int(state == "passed"))
        if state != "passed":
            block |= state == "failed" or case not in OPTIONAL or not reason.startswith(OPTIONAL[case])
            issues.append(f"{file} · {case}" + (f" · {reason}" if reason else ""))
    raw = 100 * statistics.mean(statistics.mean(rows) for rows in modules.values())
    return dict(name=name, score=round(min(raw, 89 if block else 100), 3), raw=round(raw, 3),
                modules=len(modules), passed=counts["passed"], failed=counts["failed"],
                skipped=counts["skipped"], issues=issues)


def measurement(label, checks):
    return score(label, [(key, label, "passed" if yes else "failed", "") for key, yes in checks.items()])


def speed(chat, sync):
    rows = chat["raw_ms"]
    if len(rows) < 10 or len(rows) != chat["samples"] or chat["fixture_ms"] != {"first": 240, "final": 500}:
        raise ValueError("Need at least 10 matched chat samples with 240/500 ms fixture")
    checks = {}
    for key, limit in CHAT.items():
        values = sorted(row[key] for row in rows)
        p95 = values[math.ceil(len(values) * .95) - 1]
        if values[0] < 0 or p95 != chat["results_ms"][key]["p95"]:
            raise ValueError(f"Invalid p95 for {key}")
        checks[f"{key} · p95 {p95}ms / 목표 {limit}ms"] = p95 <= limit
    checks["답변 시간 표시와 복원"] = all(row["timing"] for row in rows) and chat["timing_after_reload"] == len(rows)
    samples = sync["samples"]
    if len(samples) < 5:
        raise ValueError("Need at least 5 sync samples")
    times = {}
    for key, limit in SYNC.items():
        value = statistics.median(row[key]["ms"] for row in samples)
        if value < 0 or not math.isclose(value, sync["median_ms"][key], abs_tol=.01):
            raise ValueError(f"Invalid median for {key}")
        times[f"{key} · 중앙값 {value}ms / 목표 {limit}ms"] = value <= limit
    times["메일 508통과 문서 500개 보존"] = all(
        row[key]["mail_rows"] == 508 and row[key]["documents"] == 500
        for row in samples for key in ("initial", "unchanged", "selected", "replacement"))
    times["업로드 1,000건 중 500건 제외"] = all(
        (row["uploads"]["listed"], row["uploads"]["excluded"], row["uploads"]["documents"]) == (1000, 500, 500)
        for row in samples)
    return [measurement("대화 응답 시간", checks), measurement("자료 처리 속도", times)]


def screens(ui):
    expected = set(itertools.product(VIEWS, ("light", "dark"), (390, 1366)))
    rows = ui["screens"]
    if len(rows) != len(expected) or {(r["view"], r["theme"], r["width"]) for r in rows} != expected:
        raise ValueError("Incomplete screen matrix")
    return measurement("화면 접근성·반응형 자동 검사", {
        f'{r["view"]} · {r["theme"]} · {r["width"]}px':
            not r["errors"] and not r["violations"] and r["overflow"] <= 1 and r["passes"] > 0 for r in rows})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--inventory", required=True, type=Path)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    groups = read_cases(args.folder, args.inventory)
    data = {key: json.loads((args.folder / f"{key}.json").read_text(encoding="utf8")) for key in ("chat", "sync", "ui")}
    areas = [score(name, groups[name]) for name in AREAS]
    totals = {key: sum(area[key] for area in areas) for key in ("passed", "failed", "skipped")}
    areas.extend(speed(data["chat"], data["sync"]))
    areas.append(screens(data["ui"]))
    args.output.write_text(json.dumps(dict(commit=args.commit, areas=areas, tests=totals, **data),
                                     ensure_ascii=False, indent=2, allow_nan=False), encoding="utf8")
    for a in areas:
        print(a["name"], a["score"], a["passed"], a["failed"], a["skipped"])
    print(totals)
    return int(any(a["score"] <= 90 for a in areas))


if __name__ == "__main__":
    raise SystemExit(main())
