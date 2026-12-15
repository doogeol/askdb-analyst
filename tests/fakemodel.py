"""Scripted fake model for the spec-trust tests: `model(role, prompt) -> str`, no network.

It reads the prompts of askdb.specjudge / askdb.specprobe and answers from a script, so a test can
make known mistakes: an honest judge, a lenient one (always S), one that invents quotes, a judge
that is wrong on some pairs, a prober that fails chosen probes.
"""
from __future__ import annotations

import json
import re

from askdb import specjudge, specprobe


class FakeModel:
    def __init__(self, name="fake", mode="honest", truth=None, fails=(), findings=None, authored=None,
                 solutions=None, choices=None, wrong=0, broken=False):
        self.name, self.mode, self.truth = name, mode, dict(truth or {})
        self.fails, self.findings = set(fails), findings if findings is not None else []
        self.authored, self.solutions, self.choices = authored or {}, solutions or {}, choices or {}
        self.wrong, self.broken = wrong, broken  # `wrong`: flip this many judge verdicts
        self.calls: list[tuple[str, str]] = []
        self._flipped = 0

    def __call__(self, role: str, prompt: str) -> str:
        self.calls.append((role, prompt))
        if self.broken:
            raise RuntimeError("model down")
        if prompt.startswith("PROBE:"):
            return self._probe(prompt)
        if prompt.startswith(specjudge.J1_RULE[:40]):
            return self._j1(prompt)
        if prompt.startswith(specjudge.J2_RULE[:40]):
            return json.dumps(self.findings, ensure_ascii=False) if not callable(self.findings) else self.findings(prompt)
        if prompt.startswith(specjudge.AUTHOR_RULE[:40]):
            text = prompt.split("텍스트:\n", 1)[1].strip()
            return json.dumps(self.authored.get(text, []), ensure_ascii=False)
        if prompt.startswith(specjudge.SOLVE_RULE[:40]):
            q = re.search(r"question: (.*)", prompt).group(1)
            return json.dumps(self.solutions.get(q, {"gold": ["none:x"]}), ensure_ascii=False)
        if prompt.startswith(specjudge.ADJ_RULE[:40]):
            rows = re.findall(r"^row (\S+):", prompt, re.M)
            return json.dumps([{"row": r, **self.choices[r]} for r in rows if r in self.choices], ensure_ascii=False)
        return ""

    # probes: the ideal answer unless this model fails the probe
    def _probe(self, prompt: str) -> str:
        tag = prompt[6:8]
        if tag == "P8":  # not used: P8 goes through J1 prompts
            return ""
        for case in specprobe.cases():
            if case.tag == tag:
                return case.flawed if tag in self.fails else case.ideal
        return ""

    def _j1(self, prompt: str) -> str:
        out = []
        for m in re.finditer(r"\[(\d+)\]\n주장: (.*)\n원문: (.*?)\n\[/\1\]", prompt, re.S):
            n, claim, text = int(m.group(1)), m.group(2), m.group(3)
            verdict = {"lenient": "S", "fabricating": "S"}.get(self.mode) or self.truth.get(claim, "U")
            if self.mode == "honest" and self.wrong and self._flipped < self.wrong and verdict in ("N", "U"):
                verdict, self._flipped = "S", self._flipped + 1
            quote = "invented words that are nowhere" if self.mode == "fabricating" else text.strip()[:25]
            out.append({"n": n, "v": verdict, **({"q": quote} if verdict in ("S", "N") else {})})
        return json.dumps(out)


def p8_truth() -> dict:
    return {c: v for c, _, v in specprobe.PAIRS}
