from __future__ import annotations

from pathlib import Path

import chess
import pytest

from ingest import GameFilter, ingest
from ingest.db import position_key
from tree import PositionDB

FIXTURE = Path(__file__).parent / "fixtures" / "sample.pgn"


def board_after(*sans: str) -> chess.Board:
    b = chess.Board()
    for s in sans:
        b.push_san(s)
    return b


@pytest.fixture
def db(tmp_path: Path):
    path = tmp_path / "db.sqlite"
    ingest(FIXTURE, path, GameFilter(1500, 1900))
    with PositionDB(path) as pdb:
        yield pdb


def test_transpositions_merge(db: PositionDB) -> None:
    # Game 01: 1.e4 c6 2.d4 d5 3.Nc3 (1-0). Game 02: 1.d4 c6 2.e4 d5 3.e5 (0-1).
    via_e4 = board_after("e4", "c6", "d4", "d5")
    via_d4 = board_after("d4", "c6", "e4", "d5")
    assert position_key(via_e4) == position_key(via_d4)

    moves_e4 = db.moves(via_e4)
    assert moves_e4 == db.moves(via_d4)
    by_san = {m.san: m for m in moves_e4}
    assert set(by_san) == {"Nc3", "e5"}
    assert (by_san["Nc3"].white, by_san["Nc3"].black) == (1, 0)
    assert (by_san["e5"].white, by_san["e5"].black) == (0, 1)
    assert by_san["Nc3"].frequency == pytest.approx(0.5)

    stats = db.position(via_d4)
    assert (stats.games, stats.white, stats.black) == (2, 1, 1)


def test_start_position(db: PositionDB) -> None:
    start = chess.Board()
    moves = db.moves(start)
    assert [m.san for m in moves] == ["e4", "d4"]
    e4 = moves[0]
    assert e4.games == 3
    assert e4.frequency == pytest.approx(0.75)
    # White scored 1-0, draw, 1-0 after 1.e4.
    assert e4.score == pytest.approx(2.5 / 3)
    assert db.position(start).games == 4


def test_score_is_from_movers_side(db: PositionDB) -> None:
    after_e4 = board_after("e4")
    by_san = {m.san: m for m in db.moves(after_e4)}
    # Black played ...d6 once (draw) and ...e5 once (lost), ...c6 once (lost).
    assert by_san["d6"].score == pytest.approx(0.5)
    assert by_san["e5"].score == pytest.approx(0.0)


def test_min_games_and_unknown_position(db: PositionDB) -> None:
    assert db.moves(chess.Board(), min_games=2) == [db.moves(chess.Board())[0]]
    unknown = board_after("a4")
    assert db.moves(unknown) == []
    assert db.position(unknown).games == 0
    assert db.epd(position_key(unknown)) is None
