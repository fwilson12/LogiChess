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
