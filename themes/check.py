"""Score the theme detectors against hand-labelled positions.

tests/fixtures/theme_labels.json lists positions (by moves or FEN) with the
tags they must have ("yes") and must not have ("no"). Labels are partial on
purpose: a position is only labelled for the tags a person is sure about.
The test suite requires every label to hold, so a detector change that fixes
one case and breaks another shows up at once. Add a case whenever a session
turns up a wrong tag.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import chess

from themes.features import tags as board_tags

LABELS = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "theme_labels.json"


@dataclass
class Case:
    name: str
    board: chess.Board
    yes: list[str]
    no: list[str]


@dataclass
class Result:
    cases: int
    failures: list[tuple[str, str, str]]  # (case, tag, "missed" or "false")
    per_tag: dict[str, dict[str, int]]  # tag -> tp, fn, tn, fp

    @property
    def ok(self) -> bool:
        return not self.failures


def load(path: Path = LABELS) -> list[Case]:
    cases = []
    for e in json.loads(path.read_text(encoding="utf-8")):
        if "moves" in e:
            board = chess.Board()
            for san in e["moves"].split():
                board.push_san(san)
        else:
            board = chess.Board(e["fen"])
        cases.append(Case(e["name"], board, e.get("yes", []), e.get("no", [])))
    return cases


def check(cases: list[Case], tagger: Callable[[chess.Board], set[str]] = board_tags) -> Result:
    failures = []
    per: dict[str, Counter[str]] = {}
    for c in cases:
        got = tagger(c.board)
        for t in c.yes:
            hit = t in got
            per.setdefault(t, Counter())["tp" if hit else "fn"] += 1
            if not hit:
                failures.append((c.name, t, "missed"))
        for t in c.no:
            hit = t in got
            per.setdefault(t, Counter())["fp" if hit else "tn"] += 1
            if hit:
                failures.append((c.name, t, "false"))
    return Result(len(cases), failures, {t: dict(c) for t, c in sorted(per.items())})


def report(result: Result) -> str:
    lines = [f"{result.cases} labelled positions, {len(result.failures)} wrong labels"]
    for tag, c in result.per_tag.items():
        lines.append(
            f"  {tag:20} yes {c.get('tp', 0)}/{c.get('tp', 0) + c.get('fn', 0)}  "
            f"no {c.get('tn', 0)}/{c.get('tn', 0) + c.get('fp', 0)}"
        )
    for name, tag, kind in result.failures:
        lines.append(f"  {kind:6} {tag:20} {name}")
    return "\n".join(lines)
