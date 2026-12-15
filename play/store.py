"""Play-outs: games played from a position against an opponent, and their reviews."""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import chess

DEFAULT_DB = Path("data") / "play.sqlite"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS playouts (
  id          TEXT PRIMARY KEY,
  session     TEXT,                  -- session it was started from, if any
  start_fen   TEXT NOT NULL,
  start_line  TEXT NOT NULL,         -- JSON SAN moves before the start position, for context
  user_color  TEXT NOT NULL,         -- white or black
  opponent    TEXT NOT NULL,         -- e.g. maia-1700, or Stockfish (depth 6)
  moves       TEXT NOT NULL,         -- JSON UCI list from start_fen
  status      TEXT NOT NULL,         -- playing, over, reviewed
  result      TEXT NOT NULL DEFAULT '*',
  review      TEXT,                  -- JSON list of MoveReview dicts
  summary     TEXT,                  -- JSON
  coach       TEXT,                  -- the coach's review, move-checked
  drilled     INTEGER NOT NULL DEFAULT 0,  -- positions added to the session's deck
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);
"""


@dataclass
class Playout:
    id: str
    session: str | None
    start_fen: str
    start_line: list[str]
    user_color: str
    opponent: str
    moves: list[str]
    status: str
    result: str
    review: list[dict] | None = None
    summary: dict | None = None
    coach: str | None = None
    drilled: int = 0
    created_at: str = ""
    updated_at: str = ""

    def board(self) -> chess.Board:
        b = chess.Board(self.start_fen)
        for uci in self.moves:
            b.push_uci(uci)
        return b

    @property
    def user(self) -> chess.Color:
        return chess.WHITE if self.user_color == "white" else chess.BLACK


def _now() -> str:
    return datetime.now(UTC).isoformat()


class PlayStore:
    def __init__(self, path: str | Path = DEFAULT_DB) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.executescript(_SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> PlayStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def create(
        self,
        start_fen: str,
        start_line: list[str],
        user_color: str,
        opponent: str,
        session: str | None = None,
    ) -> Playout:
        pid = uuid.uuid4().hex[:12]
        now = _now()
        with self.conn:
            self.conn.execute(
                "INSERT INTO playouts (id, session, start_fen, start_line, user_color, opponent, "
                "moves, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, '[]', "
                "'playing', ?, ?)",
                (pid, session, start_fen, json.dumps(start_line), user_color, opponent, now, now),
            )
        got = self.get(pid)
        assert got is not None
        return got

    def get(self, pid: str) -> Playout | None:
        row = self.conn.execute(
            "SELECT id, session, start_fen, start_line, user_color, opponent, moves, status, "
            "result, review, summary, coach, drilled, created_at, updated_at "
            "FROM playouts WHERE id = ?",
            (pid,),
        ).fetchone()
        if row is None:
            return None
        (pid, session, fen, line, color, opp, moves, status, result, review, summ, coach,
         drilled, c, u) = row  # fmt: skip
        return Playout(
            id=pid,
            session=session,
            start_fen=fen,
            start_line=json.loads(line),
            user_color=color,
            opponent=opp,
            moves=json.loads(moves),
            status=status,
            result=result,
            review=json.loads(review) if review else None,
            summary=json.loads(summ) if summ else None,
            coach=coach,
            drilled=drilled,
            created_at=c,
            updated_at=u,
        )

    def update(self, pid: str, **fields: object) -> None:
        allowed = {"moves", "status", "result", "review", "summary", "coach", "drilled"}
        sets, args = [], []
        for name, value in fields.items():
            if name not in allowed:
                raise ValueError(name)
            if name in ("moves", "review", "summary"):
                value = json.dumps(value)
            sets.append(f"{name} = ?")
            args.append(value)
        sets.append("updated_at = ?")
        args += [_now(), pid]
        with self.conn:
            self.conn.execute(f"UPDATE playouts SET {', '.join(sets)} WHERE id = ?", args)

    def for_session(self, session: str, limit: int = 20) -> list[Playout]:
        ids = [
            r[0]
            for r in self.conn.execute(
                "SELECT id FROM playouts WHERE session = ? ORDER BY created_at DESC LIMIT ?",
                (session, limit),
            )
        ]
        return [p for p in (self.get(i) for i in ids) if p]
