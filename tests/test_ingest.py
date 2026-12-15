from __future__ import annotations

import sqlite3
from pathlib import Path

import chess
import pytest
import zstandard

from ingest import GameFilter, ingest
from ingest.db import position_epd, position_key
from ingest.filters import san_tokens

FIXTURE = Path(__file__).parent / "fixtures" / "sample.pgn"
BAND = GameFilter(1500, 1900)


@pytest.fixture
def zst_fixture(tmp_path: Path) -> Path:
    out = tmp_path / "sample.pgn.zst"
    out.write_bytes(zstandard.ZstdCompressor().compress(FIXTURE.read_bytes()))
    return out


def board_after(*sans: str) -> chess.Board:
    b = chess.Board()
    for s in sans:
        b.push_san(s)
    return b


def dump(db: Path) -> tuple[list, list]:
    conn = sqlite3.connect(db)
    try:
        pos = conn.execute("SELECT key, epd FROM positions ORDER BY key").fetchall()
        mv = conn.execute("SELECT * FROM moves ORDER BY parent_key, uci").fetchall()
        return pos, mv
    finally:
        conn.close()


def test_san_tokens_strips_noise() -> None:
    text = "1. e4 { [%clk 0:10:00] } 1... d6 2. d4 Nf6 3. Nc3?! $6 g6 (3... e5 4. dxe5) 4. f4 1-0"
    assert san_tokens(text) == ["e4", "d6", "d4", "Nf6", "Nc3", "g6", "f4"]


def test_filter() -> None:
    base = {"Event": "Rated Rapid game", "WhiteElo": "1600", "BlackElo": "1700", "Result": "1-0"}
    assert BAND.accepts(base)
    assert not BAND.accepts({**base, "Event": "Rated Blitz game"})
    assert not BAND.accepts({**base, "WhiteElo": "2200"})
    assert not BAND.accepts({**base, "BlackElo": "?"})
    assert not BAND.accepts({**base, "Variant": "Chess960"})
    assert not BAND.accepts({**base, "Result": "*"})
    assert BAND.accepts({**base, "Variant": "Standard"})


def test_ingest_fixture(tmp_path: Path, zst_fixture: Path) -> None:
    db = tmp_path / "out.sqlite"
    stats = ingest(zst_fixture, db, BAND)
    assert stats.finished
    assert stats.games_seen == 9
    # Accepted: 01, 02, 06, 08. Rejected: blitz, 2200, Chess960, "*", "?" Elo.
    assert stats.games_accepted == 4

    conn = sqlite3.connect(db)
    meta = dict(conn.execute("SELECT name, value FROM meta"))
    assert meta["games"] == "4"
    assert meta["finished"] == "1"
    assert (meta["min_elo"], meta["max_elo"]) == ("1500", "1900")

    # The Ruy Lopez game is 36 plies; only the first 30 are stored.
    start = position_key(chess.Board())
    e4 = conn.execute(
        "SELECT white, draws, black FROM moves WHERE parent_key = ? AND uci = 'e2e4'", (start,)
    ).fetchone()
    assert e4 == (2, 1, 0)  # games 01 (1-0), 06 (draw), 08 (1-0)
    after_15 = board_after(
        *"e4 e5 Nf3 Nc6 Bb5 a6 Ba4 Nf6 O-O Be7 Re1 b5 Bb3 d6 c3 O-O h3 Nb8 d4 Nbd7 "
        "Nbd2 Bb7 Bc2 Re8 Nf1 Bf8 Ng3 g6 a4 c5".split()
    )
    key = position_key(after_15)
    assert conn.execute("SELECT epd FROM positions WHERE key = ?", (key,)).fetchone() == (
        position_epd(after_15),
    )
    assert conn.execute("SELECT COUNT(*) FROM moves WHERE parent_key = ?", (key,)).fetchone() == (
        0,
    )
    conn.close()


def test_rerun_is_noop(tmp_path: Path, zst_fixture: Path) -> None:
    db = tmp_path / "out.sqlite"
    ingest(zst_fixture, db, BAND)
    before = dump(db)
    stats = ingest(zst_fixture, db, BAND)
    assert stats.finished and stats.games_accepted == 0
    assert dump(db) == before


@pytest.mark.parametrize("stop_after", [1, 2, 3])
def test_resume_matches_single_run(tmp_path: Path, zst_fixture: Path, stop_after: int) -> None:
    full = tmp_path / "full.sqlite"
    ingest(zst_fixture, full, BAND)

    resumed = tmp_path / "resumed.sqlite"
    first = ingest(zst_fixture, resumed, BAND, batch_size=1, max_games=stop_after)
    assert not first.finished
    second = ingest(zst_fixture, resumed, BAND, batch_size=1)
    assert second.finished
    assert first.games_accepted + second.games_accepted == 4
    assert dump(resumed) == dump(full)


def test_plain_pgn_and_zst_agree(tmp_path: Path, zst_fixture: Path) -> None:
    a, b = tmp_path / "a.sqlite", tmp_path / "b.sqlite"
    ingest(FIXTURE, a, BAND)
    ingest(zst_fixture, b, BAND)
    assert dump(a) == dump(b)


def test_refuses_different_source(tmp_path: Path, zst_fixture: Path) -> None:
    db = tmp_path / "out.sqlite"
    ingest(zst_fixture, db, BAND, max_games=1)
    with pytest.raises(ValueError):
        ingest(FIXTURE, db, BAND)


def test_partial_drops_cut_off_game(tmp_path: Path) -> None:
    # Cut the file in the middle of game 08 (the Ruy Lopez), as a byte-range
    # download would. Without partial, the half game would be counted 1-0.
    text = FIXTURE.read_text()
    cut = tmp_path / "cut.pgn"
    cut.write_text(text[: text.index("9. h3 Nb8")])
    stats = ingest(cut, tmp_path / "out.sqlite", BAND, partial=True)
    assert stats.finished
    assert (stats.games_seen, stats.games_accepted) == (7, 3)
