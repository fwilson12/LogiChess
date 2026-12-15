from __future__ import annotations

from pathlib import Path

import chess
import chess.pgn
import pytest

from engine import Analysis, Line
from ingest import GameFilter, ingest
from repertoire import Builder, Settings, count, load, save, to_pgn
from repertoire.gaps import find_gaps
from tree import PositionDB


def pgn_games(spec: list[tuple[str, str, int]]) -> str:
    """Build PGN text from (moves, result, copies) tuples."""
    out: list[str] = []
    for moves, result, copies in spec:
        for _ in range(copies):
            out.append(
                f'[Event "Rated Rapid game"]\n[Result "{result}"]\n'
                f'[WhiteElo "1700"]\n[BlackElo "1700"]\n\n{moves} {result}\n'
            )
    return "\n".join(out)


def make_db(tmp_path: Path, spec: list[tuple[str, str, int]]) -> PositionDB:
    pgn = tmp_path / "games.pgn"
    pgn.write_text(pgn_games(spec), encoding="utf-8")
    db = tmp_path / "db.sqlite"
    ingest(pgn, db, GameFilter(1500, 1900))
    return PositionDB(db)


def board_after(sans: str) -> chess.Board:
    b = chess.Board()
    for s in sans.split():
        b.push_san(s)
    return b


class FakeEngine:
    """Returns scripted lines for chosen positions, and every legal move at 0.00 elsewhere."""

    def __init__(self, script: dict[str, list[tuple[str, int]]] | None = None) -> None:
        self.script = {}
        for moves, lines in (script or {}).items():
            b = board_after(moves)
            self.script[b.epd()] = [(b.parse_san(s).uci(), cp) for s, cp in lines]
        self.calls = 0

    def analyse(self, board: chess.Board, depth: int = 18, multipv: int = 5) -> Analysis:
        self.calls += 1
        epd = board.epd()
        raw = self.script.get(epd) or [(m.uci(), 0) for m in board.legal_moves]
        lines = sorted((Line(pv=[u], cp=cp) for u, cp in raw), key=lambda x: -x.cp)
        return Analysis(epd=epd, depth=depth, engine="fake", lines=lines[:multipv])


# Black repertoire after 1.e4. Black scores: c5 45%, e5 50%, d6 68%, a5 100%.
SPEC = [
    ("e4 c5", "1-0", 22),
    ("e4 c5", "0-1", 18),
    ("e4 e5", "1-0", 15),
    ("e4 e5", "0-1", 15),
    ("e4 d6 d4 Nf6 Nc3 g6", "0-1", 12),
    ("e4 d6 d4 Nf6 Nc3 g6", "1-0", 8),
    ("e4 d6 Nf3 Nf6", "0-1", 4),
    ("e4 d6 a3 Nf6", "0-1", 1),  # 1 of 25 replies: 4%, pruned
    ("e4 a5", "0-1", 10),
]
AFTER_E4 = {"e4": [("c5", -20), ("e5", -25), ("d6", -45), ("a5", -150)]}


@pytest.fixture
def db(tmp_path: Path):
    pdb = make_db(tmp_path, SPEC)
    yield pdb
    pdb.close()


def test_practical_choice_within_margin(db: PositionDB) -> None:
    rep = Builder(db, FakeEngine(AFTER_E4), Settings(max_our_moves=1)).build(
        "pirc", chess.BLACK, ["e4"]
    )
    [ours] = rep.children
    # d6 is 25cp worse than c5 (inside the 30cp margin) and scores best.
    # a5 scores 100% but is outside the margin, so it is never considered.
    assert (ours.san, ours.reason) == ("d6", "practical")
    assert ours.score == pytest.approx(17 / 25)
    assert ours.eval_cp == -45


def test_opponent_pruning(db: PositionDB) -> None:
    rep = Builder(db, FakeEngine(AFTER_E4), Settings(max_our_moves=1, min_reply_games=1)).build(
        "pirc", chess.BLACK, ["e4"]
    )
    replies = rep.children[0].children
    assert [r.san for r in replies] == ["d4", "Nf3"]  # a3 at 4% is pruned
    assert replies[0].frequency == pytest.approx(0.8)
    assert all(not r.children for r in replies)  # depth cap: one move of ours


def test_small_sample_falls_back_to_engine(db: PositionDB) -> None:
    # After 1.e4 d6 2.d4 only 20 games exist (< 50): the DB's Nf6 loses to
    # the engine's preference even though Nf6 was the only move played.
    script = {**AFTER_E4, "e4 d6 d4": [("g6", 10), ("Nf6", 0)]}
    rep = Builder(db, FakeEngine(script), Settings(max_our_moves=2)).build(
        "pirc", chess.BLACK, ["e4"]
    )
    d4 = rep.children[0].children[0]
    [ours] = d4.children
    assert (ours.san, ours.reason) == ("g6", "engine")


def test_wide_margin_and_low_threshold(db: PositionDB) -> None:
    # With a huge margin a5 becomes a candidate; it has exactly 10 games.
    rep = Builder(db, FakeEngine(AFTER_E4), Settings(max_our_moves=1, margin_cp=500)).build(
        "x", chess.BLACK, ["e4"]
    )
    assert rep.children[0].san == "a5"
    rep = Builder(
        db, FakeEngine(AFTER_E4), Settings(max_our_moves=1, margin_cp=500, min_move_games=11)
    ).build("x", chess.BLACK, ["e4"])
    assert rep.children[0].san == "d6"


def test_transposition_expanded_once(tmp_path: Path) -> None:
    spec = [("Nf3 d5 d4 Nf6 c4", "1-0", 30), ("Nf3 Nf6 d4 d5 c4", "1-0", 30)]
    with make_db(tmp_path, spec) as db:
        script = {"": [("Nf3", 20)], "Nf3 d5": [("d4", 20)], "Nf3 Nf6": [("d4", 20)]}
        rep = Builder(db, FakeEngine(script), Settings(max_our_moves=5)).build("x", chess.WHITE, [])
    nf3 = rep.children[0]
    assert sorted(r.san for r in nf3.children) == ["Nf6", "d5"]
    tails = [reply.children[0].children[0] for reply in nf3.children]  # ...d4 then black
    flags = sorted(t.transposition for t in tails)
    assert flags == [False, True]
    expanded = next(t for t in tails if not t.transposition)
    assert expanded.children  # our next move exists only under the first path
    assert not next(t for t in tails if t.transposition).children


def test_export_roundtrip(tmp_path: Path, db: PositionDB) -> None:
    rep = Builder(db, FakeEngine(AFTER_E4), Settings(max_our_moves=3)).build(
        "pirc", chess.BLACK, ["e4"]
    )
    pgn_path, json_path = save(rep, tmp_path / "out")
    game = chess.pgn.read_game(pgn_path.open(encoding="utf-8"))
    mainline = [m.uci() for m in game.mainline_moves()]
    assert mainline[:2] == ["e2e4", "d7d6"]
    assert game.headers["Black"] == "Repertoire"
    assert "Chosen by practical" in to_pgn(rep)

    loaded = load(json_path)
    assert loaded == rep
    assert count(loaded) == count(rep)


def test_min_reply_games(db: PositionDB) -> None:
    # Nf3 is 16% of replies but only 4 games: dropped at min_reply_games=5.
    rep = Builder(db, FakeEngine(AFTER_E4), Settings(max_our_moves=1, min_reply_games=5)).build(
        "pirc", chess.BLACK, ["e4"]
    )
    assert [r.san for r in rep.children[0].children] == ["d4"]


def test_forced_line_overrides_choice(db: PositionDB) -> None:
    rep = Builder(db, FakeEngine(AFTER_E4), Settings(max_our_moves=2)).build(
        "pirc", chess.BLACK, ["e4"], force=[["e4", "e5"]]
    )
    [ours] = rep.children
    assert (ours.san, ours.reason, ours.eval_cp) == ("e5", "forced", -25)

    rep = Builder(db, FakeEngine(AFTER_E4), Settings(max_our_moves=2)).build(
        "pirc", chess.BLACK, ["e4"], force=[["e4", "d6", "d4", "g6"]]
    )
    d6 = rep.children[0]
    assert d6.san == "d6" and d6.reason == "forced"
    after_d4 = next(r for r in d6.children if r.san == "d4")
    assert (after_d4.children[0].san, after_d4.children[0].reason) == ("g6", "forced")

    with pytest.raises(ValueError):
        Builder(db, FakeEngine(AFTER_E4)).build(
            "x", chess.BLACK, ["e4"], [["e4", "e5"], ["e4", "d6"]]
        )


# Coverage target. After 1.e4 d6: 2.d4 80%, 2.Nf3 20%. After 2.d4 Nf6:
# 3.Nc3 60%, 3.f3 40%, so 3.f3 is reached in 0.8 * 0.4 = 32% of games.
COVERAGE_SPEC = [
    ("e4 d6 d4 Nf6 Nc3 g6", "0-1", 12),
    ("e4 d6 d4 Nf6 f3 g6", "1-0", 8),
    ("e4 d6 Nf3 Nf6", "0-1", 5),
]
COVERAGE_SCRIPT = {
    "e4": [("d6", 0)],
    "e4 d6 d4": [("Nf6", 0)],
    "e4 d6 Nf3": [("Nf6", 0)],
    "e4 d6 d4 Nf6 Nc3": [("g6", 0)],
    "e4 d6 d4 Nf6 f3": [("g6", 0)],
}


def build_coverage(db: PositionDB, coverage: int | None):
    settings = Settings(max_our_moves=3, min_reply_games=1, coverage=coverage)
    return Builder(db, FakeEngine(COVERAGE_SCRIPT), settings).build("x", chess.BLACK, ["e4"])


def replies_after_nf6(rep) -> list[str]:
    d4 = next(r for r in rep.children[0].children if r.san == "d4")
    return [r.san for r in d4.children[0].children]


def test_coverage_multiplies_along_the_path(tmp_path: Path) -> None:
    with make_db(tmp_path, COVERAGE_SPEC) as db:
        flat = build_coverage(db, None)
        assert [r.san for r in flat.children[0].children] == ["d4", "Nf3"]
        assert replies_after_nf6(flat) == ["Nc3", "f3"]

        # 1 in 4: Nf3 (20%) is out; f3 is reached in 32% of games, so it stays.
        rep = build_coverage(db, 4)
        assert [r.san for r in rep.children[0].children] == ["d4"]
        assert replies_after_nf6(rep) == ["Nc3", "f3"]

        # 1 in 3: f3 is 40% locally, far above the flat 5% rule, but only 32%
        # of games get there, which is under 1/3.
        rep = build_coverage(db, 3)
        assert replies_after_nf6(rep) == ["Nc3"]


def test_coverage_keeps_min_reply_games_floor(tmp_path: Path) -> None:
    with make_db(tmp_path, COVERAGE_SPEC) as db:
        settings = Settings(max_our_moves=3, min_reply_games=6, coverage=1000)
        rep = Builder(db, FakeEngine(COVERAGE_SCRIPT), settings).build("x", chess.BLACK, ["e4"])
    # Nf3 (5 games) fails the floor even though 1 in 1000 would keep it.
    assert [r.san for r in rep.children[0].children] == ["d4"]


def test_biggest_gaps(tmp_path: Path) -> None:
    with make_db(tmp_path, COVERAGE_SPEC) as db:
        rep = build_coverage(db, 3)
        gaps = find_gaps(rep, db)
        # min_games hides thin pruned replies: f3 has 8 games, Nf3 has 5.
        assert [g.sans[-1] for g in find_gaps(rep, db, min_games=6)] == ["f3"]
    assert [(g.sans[-1], g.kind) for g in gaps] == [("f3", "pruned"), ("Nf3", "pruned")]
    assert gaps[0].reach == pytest.approx(0.32)
    assert gaps[0].one_in == 3
    assert gaps[0].games == 8
    assert gaps[0].moves[-1] == "f2f3"
    assert chess.Board(gaps[0].fen).turn == chess.BLACK


def test_gaps_report_depth_cutoffs(tmp_path: Path) -> None:
    with make_db(tmp_path, COVERAGE_SPEC) as db:
        settings = Settings(max_our_moves=1, min_reply_games=1)
        rep = Builder(db, FakeEngine(COVERAGE_SCRIPT), settings).build("x", chess.BLACK, ["e4"])
        gaps = find_gaps(rep, db)
    found = [(g.sans[-1], g.kind, g.games) for g in gaps]
    assert found == [("d4", "depth", 20), ("Nf3", "depth", 5)]
    assert gaps[0].reach == pytest.approx(0.8)


# White repertoire, two first moves that both score 50% over 30 games each.
# After 1.d4, 10 of 30 Black players answer 1...f5, which drops 85cp.
TRAP_SPEC = [
    ("e4 e5", "1-0", 10),
    ("e4 e5", "0-1", 10),
    ("e4 c5", "1-0", 5),
    ("e4 c5", "0-1", 5),
    ("d4 d5", "1-0", 10),
    ("d4 d5", "0-1", 10),
    ("d4 f5", "1-0", 5),
    ("d4 f5", "0-1", 5),
]
TRAP_SCRIPT = {
    "": [("e4", 20), ("d4", 15)],
    "e4": [("e5", -20)],
    "d4": [("d5", -15)],
    "d4 f5": [("e4", 100)],
}


def test_trap_value_breaks_ties(tmp_path: Path) -> None:
    with make_db(tmp_path, TRAP_SPEC) as db:
        rep = Builder(db, FakeEngine(TRAP_SCRIPT), Settings(max_our_moves=1)).build(
            "x", chess.WHITE, []
        )
        [ours] = rep.children
        assert (ours.san, ours.reason) == ("d4", "practical")
        assert ours.trap_cp == pytest.approx(85 / 3, abs=0.1)
        assert "trap 28cp" in to_pgn(rep)

        # With trap value off, the tie goes to the engine's order.
        rep = Builder(db, FakeEngine(TRAP_SCRIPT), Settings(max_our_moves=1, trap_depth=0)).build(
            "x", chess.WHITE, []
        )
        assert (rep.children[0].san, rep.children[0].trap_cp) == ("e4", None)

        # Uniform: the two replies count the same, one of them losing 85cp.
        rep = Builder(
            db, FakeEngine(TRAP_SCRIPT), Settings(max_our_moves=1, trap_weighting="uniform")
        ).build("x", chess.WHITE, [])
        assert rep.children[0].trap_cp == pytest.approx(42.5)


def test_trap_value_does_not_override_score(tmp_path: Path) -> None:
    # 1.e4 now scores 60% for White: a clear edge beats any trap value.
    spec = [*TRAP_SPEC, ("e4 e5", "1-0", 8)]
    with make_db(tmp_path, spec) as db:
        rep = Builder(db, FakeEngine(TRAP_SCRIPT), Settings(max_our_moves=1)).build(
            "x", chess.WHITE, []
        )
    assert rep.children[0].san == "e4"
    assert rep.children[0].trap_cp == 0


def test_style_keeps_the_setup_within_its_margin(db: PositionDB) -> None:
    # After 1.e4 the engine prefers c5 (-20) and the database likes d6; a
    # setup listing e5 picks e5 (-25, within the 60 cp style margin) over both.
    rep = Builder(db, FakeEngine(AFTER_E4), Settings(max_our_moves=1)).build(
        "x", chess.BLACK, ["e4"], style={"e5"}
    )
    assert (rep.children[0].san, rep.children[0].reason) == ("e5", "style")
    # a5 (-150) is part of no sane setup, and too far behind the engine anyway.
    rep = Builder(db, FakeEngine(AFTER_E4), Settings(max_our_moves=1)).build(
        "x", chess.BLACK, ["e4"], style={"a5"}
    )
    assert rep.children[0].reason == "practical"
