"""The notes table: precomputed explanations, read by the drill UI.

Keyed by position (the drill card's key), so a note follows the position
through transpositions and repertoire rebuilds. The prompt hash decides
whether a note is stale: same prompt, same note, no LLM call.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_DB = Path("data") / "coach.sqlite"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
  key          INTEGER PRIMARY KEY,   -- position before our move (Zobrist, signed)
  rep          TEXT    NOT NULL,      -- repertoire it was generated for
  move         TEXT    NOT NULL,      -- our move it explains (UCI)
  text         TEXT    NOT NULL,
  provider     TEXT    NOT NULL,
  model        TEXT    NOT NULL,
  created_at   TEXT    NOT NULL,
  prompt_hash  TEXT    NOT NULL
);
-- Notes on positions outside a repertoire's drill cards: explorer positions
-- and theme session positions. One per position and kind ("explore",
-- "session"), same cache rule as notes: the prompt hash decides staleness.
CREATE TABLE IF NOT EXISTS explanations (
  key          INTEGER NOT NULL,
  kind         TEXT    NOT NULL,
  text         TEXT    NOT NULL,
  provider     TEXT    NOT NULL,
  model        TEXT    NOT NULL,
  created_at   TEXT    NOT NULL,
  prompt_hash  TEXT    NOT NULL,
  PRIMARY KEY (key, kind)
);
"""


@dataclass(frozen=True, slots=True)
class Note:
    key: int
    rep: str
    move: str
    text: str
    provider: str
    model: str
    created_at: datetime
    prompt_hash: str


class NoteStore:
    def __init__(self, path: str | Path = DEFAULT_DB, readonly: bool = False) -> None:
        path = Path(path)
        if readonly:
            # The web server reads from worker threads; read-only access is safe to share.
            self.conn = sqlite3.connect(
                f"file:{path.as_posix()}?mode=ro", uri=True, check_same_thread=False
            )
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            self.conn = sqlite3.connect(path)
            self.conn.executescript(_SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> NoteStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def prompt_hash(self, key: int) -> str | None:
        row = self.conn.execute("SELECT prompt_hash FROM notes WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def put(
        self, key: int, rep: str, move: str, text: str, provider: str, model: str, prompt_hash: str
    ) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO notes VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    key,
                    rep,
                    move,
                    text,
                    provider,
                    model,
                    datetime.now(UTC).isoformat(),
                    prompt_hash,
                ),
            )

    def get(self, key: int, move: str | None = None) -> Note | None:
        """The note for a position. With `move`, only if it explains that move,
        so a note never describes a move the repertoire no longer plays."""
        row = self.conn.execute("SELECT * FROM notes WHERE key = ?", (key,)).fetchone()
        if row is None or (move is not None and row[2] != move):
            return None
        *head, created_at, prompt_hash = row
        return Note(*head, created_at=datetime.fromisoformat(created_at), prompt_hash=prompt_hash)

    def count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]

    # -- explanations ----------------------------------------------------

    def put_explanation(
        self, key: int, kind: str, text: str, provider: str, model: str, prompt_hash: str
    ) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO explanations VALUES (?, ?, ?, ?, ?, ?, ?)",
                (key, kind, text, provider, model, datetime.now(UTC).isoformat(), prompt_hash),
            )

    def explanation(self, key: int, kind: str) -> tuple[str, str] | None:
        """(text, prompt_hash) for a position, or None. Read-only stores
        opened on an older file without the table answer None."""
        try:
            row = self.conn.execute(
                "SELECT text, prompt_hash FROM explanations WHERE key = ? AND kind = ?",
                (key, kind),
            ).fetchone()
        except sqlite3.OperationalError:
            return None
        return (row[0], row[1]) if row else None
