"""Persistent eval cache.

Kept in its own SQLite file rather than the position DB: evals do not depend
on the rating band, so one cache serves every dataset, and the pinned position
DB format stays untouched.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from engine.types import Analysis, Line

DEFAULT_CACHE = Path("data") / "evals.sqlite"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS evals (
  epd        TEXT    PRIMARY KEY,
  depth      INTEGER NOT NULL,
  multipv    INTEGER NOT NULL,
  engine     TEXT    NOT NULL,
  lines      TEXT    NOT NULL,   -- JSON list of Line dicts, best first
  created_at REAL    NOT NULL
);
"""


class EvalCache:
    def __init__(self, path: str | Path = DEFAULT_CACHE) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        # The web server keeps one engine for its lifetime but calls it from
        # whichever worker thread serves the request (or runs the build), so
        # the connection must cross threads. The lock keeps it to one at a time.
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.executescript(_SCHEMA)
        self._lock = threading.Lock()

    def close(self) -> None:
        self.conn.close()

    def get(self, epd: str, depth: int, multipv: int) -> Analysis | None:
        """Return a cached analysis at least as deep and wide as requested."""
        with self._lock:
            row = self.conn.execute(
                "SELECT depth, multipv, engine, lines FROM evals WHERE epd = ?", (epd,)
            ).fetchone()
        if row is None:
            return None
        cdepth, cmultipv, engine, lines_json = row
        lines = [Line(**d) for d in json.loads(lines_json)]
        # A position with fewer legal moves than requested lines is still a
        # complete answer, so a short line list also satisfies a wider request.
        complete = cmultipv >= multipv or len(lines) < cmultipv
        if cdepth < depth or not complete:
            return None
        return Analysis(epd=epd, depth=cdepth, engine=engine, lines=lines[:multipv])

    def put(self, analysis: Analysis, multipv: int) -> None:
        """Store analysis, unless a deeper and at least as wide entry already exists."""
        with self._lock:
            self._put(analysis, multipv)

    def _put(self, analysis: Analysis, multipv: int) -> None:
        existing = self.conn.execute(
            "SELECT depth, multipv FROM evals WHERE epd = ?", (analysis.epd,)
        ).fetchone()
        if existing and existing[0] >= analysis.depth and existing[1] >= multipv:
            return
        with self.conn:
            self.conn.execute(
                "INSERT INTO evals (epd, depth, multipv, engine, lines, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(epd) DO UPDATE SET depth = excluded.depth, "
                "multipv = excluded.multipv, engine = excluded.engine, "
                "lines = excluded.lines, created_at = excluded.created_at",
                (
                    analysis.epd,
                    analysis.depth,
                    multipv,
                    analysis.engine,
                    json.dumps([line.to_dict() for line in analysis.lines]),
                    time.time(),
                ),
            )
