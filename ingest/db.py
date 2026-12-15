"""Position database schema and helpers.

The schema is pinned in CLAUDE.md. Every later module reads this format, so
change it only together with a migration plan.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import chess
import chess.polyglot

SCHEMA = """
CREATE TABLE IF NOT EXISTS positions (
  key  INTEGER PRIMARY KEY,
  epd  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS moves (
  parent_key INTEGER NOT NULL,
  uci        TEXT    NOT NULL,
  child_key  INTEGER NOT NULL,
  white      INTEGER NOT NULL DEFAULT 0,
  draws      INTEGER NOT NULL DEFAULT 0,
  black      INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (parent_key, uci)
);

CREATE TABLE IF NOT EXISTS meta (
  name  TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""

_U64 = 1 << 64
_I64_MAX = (1 << 63) - 1


def position_key(board: chess.Board) -> int:
    """Zobrist hash of the board as a signed 64-bit int.

    SQLite INTEGER is signed 64-bit, while polyglot hashes are unsigned, so
    the top half of the range wraps to negatives. The mapping is a bijection,
    so keys stay unique.
    """
    h = chess.polyglot.zobrist_hash(board)
    return h - _U64 if h > _I64_MAX else h


def position_epd(board: chess.Board) -> str:
    # en_passant="legal" matches the polyglot hash, which only counts the ep
    # square when a capture is actually possible. Without this, two boards
    # with the same key could store different EPDs.
    return board.epd(en_passant="legal")


def connect(path: str | Path) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    # WAL keeps readers (tree queries, the UI) usable while an ingest runs.
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    return conn


def connect_readonly(path: str | Path) -> sqlite3.Connection:
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    # Read-only, so sharing it across a web server's worker threads is safe
    # (Python's sqlite3 module is built in serialized mode).
    return sqlite3.connect(uri, uri=True, check_same_thread=False)


def get_meta(conn: sqlite3.Connection, name: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE name = ?", (name,)).fetchone()
    return row[0] if row else None


def set_meta(conn: sqlite3.Connection, name: str, value: object) -> None:
    conn.execute(
        "INSERT INTO meta (name, value) VALUES (?, ?) "
        "ON CONFLICT(name) DO UPDATE SET value = excluded.value",
        (name, str(value)),
    )
