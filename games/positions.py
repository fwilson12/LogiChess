"""Index of every position in the user's own games, for the explorer.

"How have I done from here, and what did I play?" needs the user's games by
position, not by move order, so a transposition counts. The index lives next
to the games in data/games.sqlite and is brought up to date incrementally:
only games not indexed yet are walked.
"""

from __future__ import annotations

import io
from collections import defaultdict
from dataclasses import dataclass, field

import chess
import chess.pgn

from games.store import GameStore
from ingest.db import position_key

MAX_PLY = 60  # past the opening and early middlegame, positions rarely repeat

_SCHEMA = """
CREATE TABLE IF NOT EXISTS user_positions (
  key      INTEGER NOT NULL,   -- Zobrist key (signed) before `next`
  site     TEXT    NOT NULL,
  id       TEXT    NOT NULL,
  ply      INTEGER NOT NULL,
  next     TEXT,               -- UCI move played from here, NULL at the game's end
  PRIMARY KEY (site, id, ply)
);
CREATE INDEX IF NOT EXISTS user_positions_key ON user_positions (key);
CREATE TABLE IF NOT EXISTS indexed_games (
  site TEXT NOT NULL, id TEXT NOT NULL, PRIMARY KEY (site, id)
);
"""


def ensure_index(store: GameStore) -> int:
    """Index games added since the last call. Returns how many were indexed."""
    conn = store.conn
    conn.executescript(_SCHEMA)
    todo = conn.execute(
        "SELECT g.site, g.id, g.pgn FROM games g LEFT JOIN indexed_games i "
        "ON i.site = g.site AND i.id = g.id WHERE i.id IS NULL"
    ).fetchall()
    with conn:
        for site, gid, pgn in todo:
            rows = []
            parsed = chess.pgn.read_game(io.StringIO(pgn))
            if parsed is not None and parsed.headers.get("SetUp") != "1":
                board = parsed.board()
                for move in parsed.mainline_moves():
                    if board.ply() >= MAX_PLY:
                        break
                    rows.append((position_key(board), site, gid, board.ply(), move.uci()))
                    board.push(move)
                else:
                    rows.append((position_key(board), site, gid, board.ply(), None))
            conn.executemany("INSERT OR IGNORE INTO user_positions VALUES (?, ?, ?, ?, ?)", rows)
            conn.execute("INSERT OR IGNORE INTO indexed_games VALUES (?, ?)", (site, gid))
    return len(todo)


@dataclass
class MyMove:
    uci: str
    san: str
    games: int = 0
    points: float = 0.0  # the user's points from these games (win 1, draw 0.5)

    @property
    def score(self) -> float:
        return self.points / self.games if self.games else 0.0


@dataclass
class MyRecord:
    """The user's games through a position, from the user's point of view."""

    games: int = 0
    points: float = 0.0
    as_white: int = 0
    as_black: int = 0
    moves: list[MyMove] = field(default_factory=list)  # what was played next, by anyone
    urls: list[str] = field(default_factory=list)  # latest first

    @property
    def score(self) -> float:
        return self.points / self.games if self.games else 0.0


def _points(result: str, color: str) -> float:
    if result == "1/2-1/2":
        return 0.5
    won = (result == "1-0") == (color == "white")
    return 1.0 if won and result in ("1-0", "0-1") else 0.0


def record(store: GameStore, board: chess.Board, time_classes: list[str] | None = None) -> MyRecord:
    """The user's record from this position, by any move order. A game that
    passes through the position twice counts once."""
    ensure_index(store)
    sql = (
        "SELECT p.site, p.id, MIN(p.ply), g.color, g.result, g.url, g.played_at "
        "FROM user_positions p JOIN games g ON g.site = p.site AND g.id = p.id "
        "WHERE p.key = ?"
    )
    args: list[object] = [position_key(board)]
    if time_classes:
        sql += f" AND g.time_class IN ({','.join('?' * len(time_classes))})"
        args += time_classes
    sql += " GROUP BY p.site, p.id ORDER BY g.played_at DESC"
    out = MyRecord()
    by_move: dict[str, MyMove] = {}
    games: dict[tuple[str, str], tuple[int, float]] = {}
    for site, gid, ply, color, result, url, _played in store.conn.execute(sql, args):
        pts = _points(result, color)
        out.games += 1
        out.points += pts
        if color == "white":
            out.as_white += 1
        else:
            out.as_black += 1
        out.urls.append(url)
        games[(site, gid)] = (ply, pts)
    nexts: dict[str, list[float]] = defaultdict(list)
    for (site, gid), (ply, pts) in games.items():
        row = store.conn.execute(
            "SELECT next FROM user_positions WHERE site = ? AND id = ? AND ply = ?",
            (site, gid, ply),
        ).fetchone()
        if row and row[0]:
            nexts[row[0]].append(pts)
    for uci, pts_list in nexts.items():
        move = chess.Move.from_uci(uci)
        if move not in board.legal_moves:
            continue
        by_move[uci] = MyMove(uci, board.san(move), len(pts_list), sum(pts_list))
    out.moves = sorted(by_move.values(), key=lambda m: -m.games)
    return out


def games_through(
    store: GameStore, key: int, color: str | None = None
) -> list[tuple[str, str, int]]:
    """(site, id, ply) of the user's games that reach a position."""
    ensure_index(store)
    sql = (
        "SELECT p.site, p.id, MIN(p.ply) FROM user_positions p JOIN games g "
        "ON g.site = p.site AND g.id = p.id WHERE p.key = ?"
    )
    args: list[object] = [key]
    if color:
        sql += " AND g.color = ?"
        args.append(color)
    sql += " GROUP BY p.site, p.id"
    return [tuple(r) for r in store.conn.execute(sql, args)]  # type: ignore[misc]
