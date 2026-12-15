from __future__ import annotations

from pathlib import Path

import chess
import pytest

from engine import Analysis, Engine, EvalCache, Line, StockfishNotFound, find_stockfish


def make(depth: int, n: int, epd: str = "x") -> Analysis:
    lines = [Line(pv=[f"m{i}"], cp=50 - 10 * i) for i in range(n)]
    return Analysis(epd=epd, depth=depth, engine="test", lines=lines)


def test_within_margin() -> None:
    a = make(10, 5)  # cps 50, 40, 30, 20, 10
    assert [line.cp for line in a.within(30)] == [50, 40, 30, 20]


def test_cache_depth_and_width(tmp_path: Path) -> None:
    cache = EvalCache(tmp_path / "c.sqlite")
    cache.put(make(20, 3), multipv=3)
    assert cache.get("x", depth=18, multipv=2).lines == make(20, 2).lines
    assert cache.get("x", depth=22, multipv=3) is None  # not deep enough
    assert cache.get("x", depth=20, multipv=5) is None  # not wide enough
    # A shallower result never overwrites a deeper one.
    cache.put(make(10, 3), multipv=3)
    assert cache.get("x", depth=20, multipv=3) is not None
    cache.close()


def test_cache_short_list_is_complete(tmp_path: Path) -> None:
    # Only 2 legal moves existed when 5 lines were requested: still a full answer.
    cache = EvalCache(tmp_path / "c.sqlite")
    cache.put(make(20, 2), multipv=5)
    assert cache.get("x", depth=20, multipv=5) is not None
    cache.close()


def _stockfish() -> Path | None:
    try:
        return find_stockfish()
    except StockfishNotFound:
        return None


needs_stockfish = pytest.mark.skipif(_stockfish() is None, reason="Stockfish not installed")


@needs_stockfish
def test_mate_in_one(tmp_path: Path) -> None:
    # Scholar's mate setup: Qxf7# is the only mate.
    board = chess.Board("r1bqkbnr/pppp1ppp/2n5/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR w KQkq - 4 4")
    with Engine(cache=tmp_path / "c.sqlite", threads=1) as eng:
        a = eng.analyse(board, depth=10, multipv=3)
    assert a.best.move == "h5f7"
    assert a.best.mate == 1
    assert len(a.lines) == 3
    assert all(chess.Move.from_uci(line.move) in board.legal_moves for line in a.lines)


@needs_stockfish
def test_cache_hit_skips_engine(tmp_path: Path) -> None:
    cache_path = tmp_path / "c.sqlite"
    board = chess.Board()
    with Engine(cache=cache_path, threads=1) as eng:
        first = eng.analyse(board, depth=8, multipv=2)
    # Engine is closed; a hit must come from the cache alone.
    cache = EvalCache(cache_path)
    assert cache.get(board.epd(), depth=8, multipv=2) == first
    cache.close()


@needs_stockfish
def test_game_over_position(tmp_path: Path) -> None:
    board = chess.Board("7k/5Q2/6K1/8/8/8/8/8 b - - 0 1")  # stalemate
    with Engine(cache=tmp_path / "c.sqlite", threads=1) as eng:
        assert eng.analyse(board, depth=5).lines == []


class ScriptedEvals:
    """Fake analyzer: a fixed eval (side to move) per position, 0 elsewhere."""

    def __init__(self, evals: dict[str, int]) -> None:
        self.evals = {}
        for sans, cp in evals.items():
            b = chess.Board()
            for san in sans.split():
                b.push_san(san)
            self.evals[b.epd()] = cp

    def analyse(self, board: chess.Board, depth: int = 12, multipv: int = 1) -> Analysis:
        move = next(iter(board.legal_moves)).uci()
        cp = self.evals.get(board.epd(), 0)
        return Analysis(board.epd(), depth, "fake", [Line(pv=[move], cp=cp)])


def test_trap_value_weightings() -> None:
    from engine.trap import reply_losses, trap_value

    # After 1.e4 Black's best is -30 for Black. e5 keeps it, c5 drops 10cp,
    # f6 drops 170cp.
    fake = ScriptedEvals({"e4": -30, "e4 e5": 30, "e4 c5": 40, "e4 f6": 200})
    board = chess.Board()
    board.push_san("e4")
    replies = [("e7e5", 0.6), ("c7c5", 0.3), ("f7f6", 0.1)]
    assert reply_losses(fake, board, [u for u, _ in replies], 12, 500) == {
        "e7e5": 0,
        "c7c5": 10,
        "f7f6": 170,
    }
    assert trap_value(fake, board, replies, 12, 500) == pytest.approx(20)
    assert trap_value(fake, board, replies, 12, 500, "uniform") == pytest.approx(60)
    # The cap limits what one blunder can contribute.
    assert trap_value(fake, board, replies, 12, 100) == pytest.approx(13)
    # Frequencies are normalised over the replies scored.
    assert trap_value(fake, board, [("f7f6", 0.05)], 12, 500) == pytest.approx(170)
    assert trap_value(fake, board, [], 12, 500) is None
    with pytest.raises(ValueError):
        trap_value(fake, board, replies, 12, 500, "bogus")
    assert board.move_stack == [chess.Move.from_uci("e2e4")], "board is restored"


def test_trap_value_scores_mate_reply() -> None:
    from engine.trap import reply_losses

    # Fool's mate: after 1.f3 e5 2.g4, Qh4# is Black's best, so it loses
    # nothing, while a quiet reply throws the mate away (capped).
    board = chess.Board()
    for san in "f3 e5 g4".split():
        board.push_san(san)
    fake = ScriptedEvals({"f3 e5 g4": 99_000})
    losses = reply_losses(fake, board, ["d8h4", "a7a6"], 12, 500)
    assert losses == {"d8h4": 0, "a7a6": 500}


def test_cache_works_across_threads(tmp_path) -> None:
    # The web server creates the engine in one worker thread and uses it from others.
    import threading

    from engine.cache import EvalCache
    from engine.types import Analysis, Line

    cache = EvalCache(tmp_path / "c.sqlite")
    errors: list[Exception] = []

    def work() -> None:
        try:
            cache.put(Analysis(epd="x", depth=5, engine="t", lines=[Line(pv=["e2e4"], cp=10)]), 1)
            assert cache.get("x", 5, 1) is not None
        except Exception as e:  # collected for the main thread
            errors.append(e)

    t = threading.Thread(target=work)
    t.start()
    t.join()
    assert not errors
