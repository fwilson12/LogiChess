"""Read-side access to the position DB.

Transpositions merge for free: positions are keyed by Zobrist hash, so every
move order that reaches a position writes its continuations under the same
parent_key. Querying a board therefore returns the combined stats of all
move orders, whatever path the caller took to get there.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

import chess

from ingest.db import connect_readonly, position_key


@dataclass(frozen=True, slots=True)
class MoveStats:
    uci: str
    san: str
    child_key: int
    white: int
    draws: int
    black: int
    frequency: float  # share of games from the parent that chose this move
    score: float  # expected score for the side that plays the move (win=1, draw=0.5)

    @property
    def games(self) -> int:
        return self.white + self.draws + self.black


@dataclass(frozen=True, slots=True)
class PositionStats:
    key: int
    white: int
    draws: int
    black: int

    @property
    def games(self) -> int:
        return self.white + self.draws + self.black


def _score(white: int, draws: int, black: int, turn: chess.Color) -> float:
    total = white + draws + black
    if total == 0:
        return 0.0
    wins = white if turn == chess.WHITE else black
    return (wins + 0.5 * draws) / total


class PositionDB:
    def __init__(self, path: str | Path | sqlite3.Connection) -> None:
        self.conn = path if isinstance(path, sqlite3.Connection) else connect_readonly(path)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> PositionDB:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def meta(self) -> dict[str, str]:
        return dict(self.conn.execute("SELECT name, value FROM meta"))

    def epd(self, key: int) -> str | None:
        row = self.conn.execute("SELECT epd FROM positions WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def moves(self, board: chess.Board, min_games: int = 1) -> list[MoveStats]:
        """Continuations from board, most played first."""
        rows = self.conn.execute(
            "SELECT uci, child_key, white, draws, black FROM moves WHERE parent_key = ?",
            (position_key(board),),
        ).fetchall()
        total = sum(w + d + b for _, _, w, d, b in rows)
        out: list[MoveStats] = []
        for uci, child, w, d, b in rows:
            n = w + d + b
            if n < min_games:
                continue
            move = chess.Move.from_uci(uci)
            out.append(
                MoveStats(
                    uci=uci,
                    san=board.san(move),
                    child_key=child,
                    white=w,
                    draws=d,
                    black=b,
                    frequency=n / total if total else 0.0,
                    score=_score(w, d, b, board.turn),
                )
            )
        out.sort(key=lambda m: m.games, reverse=True)
        return out

    def position(self, board: chess.Board) -> PositionStats:
        """Games that reached board, by any move order.

        Counted from incoming edges, so the start position (which has none)
        falls back to the sum of its outgoing edges.
        """
        key = position_key(board)
        w, d, b = self.conn.execute(
            "SELECT COALESCE(SUM(white),0), COALESCE(SUM(draws),0), COALESCE(SUM(black),0) "
            "FROM moves WHERE child_key = ?",
            (key,),
        ).fetchone()
        if w + d + b == 0:
            w, d, b = self.conn.execute(
                "SELECT COALESCE(SUM(white),0), COALESCE(SUM(draws),0), COALESCE(SUM(black),0) "
                "FROM moves WHERE parent_key = ?",
                (key,),
            ).fetchone()
        return PositionStats(key, w, d, b)
