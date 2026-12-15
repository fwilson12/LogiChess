from __future__ import annotations

import logging
from pathlib import Path

import chess
import pytest

import engine.maia as maia
from engine.maia import band_rating, closest_maia, find_weights, open_predictor, parse_policy
from repertoire import Builder, Settings, to_pgn

from .test_repertoire import SPEC, FakeEngine, board_after, make_db

AFTER_E4 = {"e4": [("d6", 0)]}


def test_band_rating() -> None:
    assert band_rating({"min_elo": "1500", "max_elo": "1900"}) == 1700
    assert band_rating({}, "data/lichess_2026-11_rapid_1200-1400.sqlite") == 1300
    assert band_rating({}, "data/whatever.sqlite") is None


def test_closest_maia() -> None:
    assert closest_maia(1700) == 1700
    assert closest_maia(2300) == 1900
    assert closest_maia(900) == 1100
    assert closest_maia(1650) == 1600  # ties go to the weaker net
    assert closest_maia(1700, [1100, 1500, 1900]) == 1500


def test_parse_policy() -> None:
    board = chess.Board("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1")
    lines = [
        "e1h1  (100 ) N:       0 (+ 0) (P: 30.00%) (WL:  -.-----) (D: -.---) (Q: -0.01)",
        "a1a8  (8   ) N:       0 (+ 0) (P: 10.00%) (WL:  -.-----)",
        "node  ( 20) N:       1 (+ 0) (P: 100.0%) (WL:  0.00)",
        "some other info string",
    ]
    probs = parse_policy(lines, board)
    # King-takes-rook castling comes back in standard UCI, and the two
    # listed moves are renormalised to sum to 1.
    assert probs == pytest.approx({"e1g1": 0.75, "a1a8": 0.25})
    assert parse_policy([], board) == {}


def test_find_weights(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for r in (1100, 1500, 1900):
        (tmp_path / f"maia-{r}.pb.gz").write_bytes(b"")
    (tmp_path / "notes.txt").write_text("x")
    monkeypatch.setenv("MAIA_WEIGHTS_DIR", str(tmp_path))
    assert find_weights(1700).name == "maia-1500.pb.gz"
    assert find_weights(1800).name == "maia-1900.pb.gz"
    monkeypatch.setenv("MAIA_WEIGHTS_DIR", str(tmp_path / "missing"))
    assert find_weights(1700) is None


def test_missing_setup_logs_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("LC0_PATH", str(tmp_path / "lc0.exe"))
    monkeypatch.setattr(maia, "_warned", False)
    with caplog.at_level(logging.WARNING, logger="engine.maia"):
        assert open_predictor(1700) is None
        assert open_predictor(1700) is None
    assert sum("Maia fallback off" in r.message for r in caplog.records) == 1


class FakeMaia:
    """Scripted predictions by position; unknown positions predict nothing."""

    def __init__(self, script: dict[str, dict[str, float]]) -> None:
        self.script = {}
        for moves, probs in script.items():
            b = board_after(moves)
            self.script[b.epd()] = {b.parse_san(s).uci(): p for s, p in probs.items()}

    def predict(self, board: chess.Board) -> dict[str, float]:
        return self.script.get(board.epd(), {})


# After 1.e4 d6 the sample DB has 25 games, under min_position_games (50).
PREDICTIONS = {"e4 d6": {"d4": 0.7, "Nf3": 0.25, "a3": 0.05}}


def test_maia_predicts_replies_in_thin_positions(tmp_path: Path) -> None:
    with make_db(tmp_path, SPEC) as db:
        rep = Builder(
            db, FakeEngine(AFTER_E4), Settings(max_our_moves=1), FakeMaia(PREDICTIONS)
        ).build("x", chess.BLACK, ["e4"])
    replies = rep.children[0].children
    assert [(r.san, r.reason, r.frequency) for r in replies] == [
        ("d4", "maia", 0.7),
        ("Nf3", "maia", 0.25),
        ("a3", "maia", 0.05),
    ]
    # DB counts are kept for display, even under the old 5-game floor.
    assert [r.games for r in replies] == [20, 4, 1]
    assert "Maia predicts 70%" in to_pgn(rep)


def test_maia_reach_floor(tmp_path: Path) -> None:
    with make_db(tmp_path, SPEC) as db:
        rep = Builder(
            db,
            FakeEngine(AFTER_E4),
            Settings(max_our_moves=1, maia_coverage=10),
            FakeMaia(PREDICTIONS),
        ).build("x", chess.BLACK, ["e4"])
        assert [r.san for r in rep.children[0].children] == ["d4", "Nf3"]
        # The coverage target, when set, is the floor instead.
        rep = Builder(
            db,
            FakeEngine(AFTER_E4),
            Settings(max_our_moves=1, maia_coverage=10, coverage=3),
            FakeMaia(PREDICTIONS),
        ).build("x", chess.BLACK, ["e4"])
        assert [r.san for r in rep.children[0].children] == ["d4"]


def test_empty_prediction_falls_back_to_db(tmp_path: Path) -> None:
    with make_db(tmp_path, SPEC) as db:
        rep = Builder(db, FakeEngine(AFTER_E4), Settings(max_our_moves=1), FakeMaia({})).build(
            "x", chess.BLACK, ["e4"]
        )
    assert [(r.san, r.reason) for r in rep.children[0].children] == [("d4", "book")]


@pytest.mark.skipif(
    maia.find_lc0() is None or maia.find_weights(1700) is None, reason="lc0/Maia not set up"
)
def test_real_maia_predicts_e4_replies() -> None:
    predictor = open_predictor(1700)
    assert predictor is not None
    with predictor:
        probs = predictor.predict(board_after("e4"))
    assert sum(probs.values()) == pytest.approx(1)
    top = max(probs, key=probs.get)
    assert top in {"e7e5", "c7c5", "e7e6", "d7d5", "c7c6"}
