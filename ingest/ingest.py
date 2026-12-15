"""Ingest a Lichess PGN dump into the position database."""

from __future__ import annotations

import logging
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import chess

from ingest.db import connect, get_meta, position_epd, position_key, set_meta
from ingest.filters import RESULTS, GameFilter, san_tokens
from ingest.pgn_stream import iter_games, open_stream, skip_bytes

log = logging.getLogger(__name__)

MAX_PLY = 30
DEFAULT_BATCH = 10_000

_UPSERT_MOVE = """
INSERT INTO moves (parent_key, uci, child_key, white, draws, black)
VALUES (?, ?, ?, ?, ?, ?)
ON CONFLICT(parent_key, uci) DO UPDATE SET
  white = white + excluded.white,
  draws = draws + excluded.draws,
  black = black + excluded.black
"""


@dataclass
class IngestStats:
    games_seen: int = 0
    games_accepted: int = 0
    games_bad: int = 0
    offset: int = 0
    finished: bool = False


class _Batch:
    """In-memory aggregate of one transaction's worth of games.

    Popular opening positions repeat in nearly every game, so summing counts in
    Python first turns ~300k row upserts per batch into a few thousand.
    """

    def __init__(self) -> None:
        self.positions: dict[int, str] = {}
        self.moves: dict[tuple[int, str], int] = {}
        self.results: dict[tuple[int, str], Counter[str]] = {}
        self.games = 0

    def add_game(self, sans: list[str], result: str, max_ply: int) -> bool:
        board = chess.Board()
        key = position_key(board)
        new_positions = {key: position_epd(board)}
        edges: list[tuple[int, str, int]] = []
        for san in sans[:max_ply]:
            try:
                move = board.parse_san(san)
            except ValueError:
                return False
            uci = move.uci()
            board.push(move)
            child = position_key(board)
            new_positions.setdefault(child, position_epd(board))
            edges.append((key, uci, child))
            key = child

        # Only commit a game once all of its moves parsed, so a corrupt game
        # never leaves partial counts behind.
        self.positions.update(new_positions)
        column = RESULTS[result]
        for parent, uci, child in edges:
            self.moves[(parent, uci)] = child
            self.results.setdefault((parent, uci), Counter())[column] += 1
        self.games += 1
        return True

    def flush(self, conn: sqlite3.Connection) -> None:
        conn.executemany(
            "INSERT OR IGNORE INTO positions (key, epd) VALUES (?, ?)",
            self.positions.items(),
        )
        conn.executemany(
            _UPSERT_MOVE,
            (
                (parent, uci, self.moves[(parent, uci)], c["white"], c["draws"], c["black"])
                for (parent, uci), c in self.results.items()
            ),
        )


def ingest(
    source: str | Path,
    db_path: str | Path,
    game_filter: GameFilter,
    *,
    batch_size: int = DEFAULT_BATCH,
    max_ply: int = MAX_PLY,
    max_games: int | None = None,
    partial: bool = False,
) -> IngestStats:
    """Ingest games from source into db_path, resuming where a previous run stopped.

    partial marks a truncated input (such as a byte-range download): the
    final, probably incomplete game is skipped.

    max_games caps the number of accepted games in this call (for sampling a
    dump or testing resume). Progress is committed after each batch, together
    with the byte offset reached, so a killed run loses at most one batch.
    """
    source = Path(source)
    conn = connect(db_path)
    stats = IngestStats()
    try:
        prev_source = get_meta(conn, "source")
        if prev_source is not None and prev_source != source.name:
            raise ValueError(f"{db_path} was built from {prev_source}, not {source.name}")
        if get_meta(conn, "finished") == "1":
            log.info("%s already fully ingested", source.name)
            stats.finished = True
            return stats

        start = int(get_meta(conn, "offset") or 0)
        with conn:
            set_meta(conn, "source", source.name)
            set_meta(conn, "min_elo", game_filter.min_elo)
            set_meta(conn, "max_elo", game_filter.max_elo)
            set_meta(conn, "event", game_filter.event_substring)
            set_meta(conn, "max_ply", max_ply)

        stream = open_stream(source)
        try:
            if start:
                log.info("resuming %s at byte %d", source.name, start)
                skip_bytes(stream, start)
            stats.offset = start
            _run(conn, stream, start, game_filter, batch_size, max_ply, max_games, partial, stats)
        finally:
            stream.close()
        return stats
    finally:
        conn.close()


def _run(
    conn: sqlite3.Connection,
    stream,
    start: int,
    game_filter: GameFilter,
    batch_size: int,
    max_ply: int,
    max_games: int | None,
    partial: bool,
    stats: IngestStats,
) -> None:
    batch = _Batch()
    t0 = time.monotonic()

    def commit(offset: int, finished: bool = False) -> None:
        with conn:
            batch.flush(conn)
            set_meta(conn, "offset", offset)
            prev = int(get_meta(conn, "games") or 0)
            set_meta(conn, "games", prev + batch.games)
            if finished:
                set_meta(conn, "finished", 1)
                # Built once at the end: maintaining it during ingest would slow
                # every upsert. tree.PositionDB.position() needs it to count
                # games reaching a position by any move order.
                conn.execute("CREATE INDEX IF NOT EXISTS moves_child ON moves (child_key)")
        stats.offset = offset
        log.info(
            "offset %.1f MB, %d accepted / %d seen, %.0f s",
            offset / 1e6,
            stats.games_accepted,
            stats.games_seen,
            time.monotonic() - t0,
        )

    for game in iter_games(stream, start, drop_last=partial):
        stats.games_seen += 1
        if game_filter.accepts(game.headers):
            if batch.add_game(san_tokens(game.movetext), game.headers["Result"], max_ply):
                stats.games_accepted += 1
            else:
                stats.games_bad += 1
                log.warning("skipping game with unparseable moves: %s", game.headers.get("Site"))

        at_cap = max_games is not None and stats.games_accepted >= max_games
        if batch.games >= batch_size or at_cap:
            commit(game.end_offset)
            batch = _Batch()
            if at_cap:
                return

    # Reached end of input.
    commit(stats.offset if stats.games_seen == 0 else game.end_offset, finished=True)
    stats.finished = True
