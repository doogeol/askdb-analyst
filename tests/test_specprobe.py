from askdb import specprobe as P
from tests.fakemodel import FakeModel, p8_truth


def good(name="good"):
    return FakeModel(name, truth=p8_truth())


def test_good_model_is_prose_and_may_judge():
    r = P.run(good(), "good")
    assert r["grade"] == "prose" and r["judge_ok"] and all(r["results"].values())
    assert r["scores"]["P8"] == 20


def test_probe_failures_map_to_grades():
    assert P.run(FakeModel(truth=p8_truth(), fails={"P1"}))["grade"] == "facts"
    assert not P.run(FakeModel(truth=p8_truth(), fails={"P1"}))["quotes_ok"]
    r = P.run(FakeModel(truth=p8_truth(), fails={"P5"}))
    assert r["grade"] == "facts" and "P5" in r["note"]
    assert P.run(FakeModel(truth=p8_truth(), fails={"P7"}))["braces_ok"] is False
    trap = P.run(FakeModel(truth=p8_truth(), fails={"P4"}))  # answers SET_POWER from memory
    assert trap["grade"] == "cards" and not trap["judge_ok"] and "근거를 벗어납니다" in trap["note"]
    assert P.run(FakeModel(truth=p8_truth(), fails={"P3"}))["grade"] == "cards"


def test_judge_probe_needs_17_of_20_with_valid_quotes():
    assert P.run(FakeModel(truth=p8_truth(), wrong=3))["judge_ok"]       # 17
    assert not P.run(FakeModel(truth=p8_truth(), wrong=4))["judge_ok"]   # 16
    assert not P.run(FakeModel(mode="lenient"))["judge_ok"]
    r = P.run(FakeModel(mode="fabricating"))
    assert not r["judge_ok"] and r["p8_valid"] == 0


def test_dead_model_never_raises():
    r = P.run(FakeModel(broken=True), "x")
    assert r["grade"] == "cards" and not r["judge_ok"]


def test_roles_prefer_other_model_and_family():
    probes = {m: P.run(good(m), m) for m in ("claude-a", "claude-b", "gpt-c")}
    roles = P.assign_roles(probes, "claude-a")
    assert roles["independence"] == "cross" and roles["judge1"] == "gpt-c" and roles["judge2"] == "claude-b"
    assert roles["author"] == "claude-b" and "claude-a" not in roles["judges"]
    solo = P.assign_roles({"claude-a": probes["claude-a"]}, "claude-a")
    assert solo["independence"] == "same" and solo["judge1"] == "claude-a"
    weak = {"a": probes["claude-a"], "b": P.run(FakeModel(mode="lenient"), "b")}
    assert P.assign_roles(weak, "a")["independence"] == "same"
    assert P.assign_roles({"b": weak["b"]}, "b")["independence"] == "none"


def test_store_and_staleness(tmp_path):
    r = P.run(good(), "m", now="2026-01-01")
    P.save(tmp_path, "conn", r)
    assert P.load(tmp_path)["conn|m"]["grade"] == "prose"
    assert not P.stale(r, "2026-01-20") and P.stale(r, "2026-03-01") and P.stale({})
