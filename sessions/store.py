"""Sessions: a goal, its context, and the positions it drills.

Drill state is not kept here: each session owns a deck in data/drill.sqlite
(the `deck` column), so FSRS scheduling, the daily new-card cap and leak
priorities work the same for sessions as for plain repertoires. An opening
session's deck is synced from its repertoire file; a theme session's deck
from session_positions.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sessions.spec import SessionSpec

DEFAULT_DB = Path("data") / "sessions.sqlite"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  id          TEXT PRIMARY KEY,      -- slug, letters digits - _
  title       TEXT NOT NULL,
  kind        TEXT NOT NULL,         -- opening or theme
  deck        TEXT NOT NULL,         -- drill deck name (and repertoire name for openings)
  prompt      TEXT,                  -- the request as typed, if any
  spec        TEXT NOT NULL,         -- SessionSpec JSON
  context     TEXT NOT NULL DEFAULT '',  -- the user's own notes and preferences
  status      TEXT NOT NULL DEFAULT 'ready',  -- building, ready, error
  message     TEXT NOT NULL DEFAULT '',
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL,
  archived    INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS session_positions (
  session   TEXT NOT NULL,
  key       INTEGER NOT NULL,        -- Zobrist key (signed), also the drill card key
  fen       TEXT NOT NULL,
  source    TEXT NOT NULL,           -- mine (the user's games), dump, db
  game_url  TEXT,
  line      TEXT NOT NULL,           -- JSON SAN list from the start of the source game
  tags      TEXT NOT NULL,           -- JSON list of theme ids
  eval_cp   INTEGER,                 -- engine eval, side to move's view
  best      TEXT NOT NULL,           -- engine best move (UCI)
  accepted  TEXT NOT NULL,           -- JSON UCI list: moves within the margin of best
  lines     TEXT NOT NULL DEFAULT '[]',  -- JSON engine lines [{pv, cp, mate}]
  info      TEXT NOT NULL DEFAULT '{}',  -- JSON: players, ratings, played_at
  PRIMARY KEY (session, key)
);
CREATE TABLE IF NOT EXISTS events (
  session  TEXT NOT NULL,
  at       TEXT NOT NULL,
  kind     TEXT NOT NULL,            -- created, built, context, preferred, refill, ...
  data     TEXT NOT NULL             -- JSON
);
CREATE INDEX IF NOT EXISTS events_session ON events (session, at);
CREATE TABLE IF NOT EXISTS line_progress (
  session    TEXT NOT NULL,
  line       TEXT NOT NULL,          -- course line id (hash of its UCI moves)
  watched_at TEXT,                   -- first walked through with the coach
  learned_at TEXT,                   -- first played through from memory
  plays      INTEGER NOT NULL DEFAULT 0,
  clean      INTEGER NOT NULL DEFAULT 0,  -- plays with no wrong move
  last_at    TEXT,
  PRIMARY KEY (session, line)
);
"""

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(text: str, limit: int = 32) -> str:
    text = text.lower().replace("'", "").replace("\u2019", "")
    slug = _SLUG_RE.sub("-", text).strip("-")[:limit].strip("-")
    return slug or "session"


def valid_id(text: str) -> bool:
    return bool(text) and text.replace("-", "").replace("_", "").isalnum() and len(text) <= 64


@dataclass
class Session:
    id: str
    title: str
    kind: str
    deck: str
    prompt: str | None
    spec: SessionSpec
    context: str
    status: str
    message: str
    created_at: datetime
    updated_at: datetime
    archived: bool


@dataclass
class SessionPosition:
    session: str
    key: int
    fen: str
    source: str
    game_url: str | None
    line: list[str]
    tags: list[str]
    eval_cp: int | None
    best: str
    accepted: list[str]
    lines: list[dict]
    info: dict


def _now() -> str:
    return datetime.now(UTC).isoformat()


class SessionStore:
    def __init__(self, path: str | Path = DEFAULT_DB) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.executescript(_SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> SessionStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- sessions --------------------------------------------------------

    def unique_id(self, base: str, taken: set[str] = frozenset()) -> str:  # type: ignore[assignment]
        """A free id from a title. `taken` adds names used elsewhere (e.g. decks
        of repertoires that are not sessions yet)."""
        base = slugify(base)
        used = {r[0] for r in self.conn.execute("SELECT id FROM sessions")}
        used |= {r[0] for r in self.conn.execute("SELECT deck FROM sessions")}
        used |= set(taken)
        if base not in used:
            return base
        n = 2
        while f"{base}-{n}" in used:
            n += 1
        return f"{base}-{n}"

    def create(
        self,
        title: str,
        spec: SessionSpec,
        prompt: str | None = None,
        id: str | None = None,
        deck: str | None = None,
        status: str = "ready",
        taken: set[str] = frozenset(),  # type: ignore[assignment]
    ) -> Session:
        sid = id or self.unique_id(title, taken)
        if not valid_id(sid):
            raise ValueError(f"bad session id {sid!r}")
        now = _now()
        with self.conn:
            self.conn.execute(
                "INSERT INTO sessions (id, title, kind, deck, prompt, spec, status, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (sid, title, spec.kind, deck or sid, prompt, spec.to_json(), status, now, now),
            )
        self.log(sid, "created", {"prompt": prompt, "spec": json.loads(spec.to_json())})
        got = self.get(sid)
        assert got is not None
        return got

    def get(self, sid: str) -> Session | None:
        row = self.conn.execute(
            "SELECT id, title, kind, deck, prompt, spec, context, status, message, "
            "created_at, updated_at, archived FROM sessions WHERE id = ?",
            (sid,),
        ).fetchone()
        return self._session(row) if row else None

    def by_deck(self, deck: str) -> Session | None:
        row = self.conn.execute("SELECT id FROM sessions WHERE deck = ?", (deck,)).fetchone()
        return self.get(row[0]) if row else None

    def list(self, include_archived: bool = False) -> list[Session]:
        sql = (
            "SELECT id, title, kind, deck, prompt, spec, context, status, message, "
            "created_at, updated_at, archived FROM sessions"
        )
        if not include_archived:
            sql += " WHERE archived = 0"
        sql += " ORDER BY updated_at DESC"
        return [self._session(r) for r in self.conn.execute(sql)]

    @staticmethod
    def _session(row: tuple) -> Session:
        (sid, title, kind, deck, prompt, spec, context, status, message, c, u, archived) = row
        return Session(
            id=sid,
            title=title,
            kind=kind,
            deck=deck,
            prompt=prompt,
            spec=SessionSpec.from_json(spec),
            context=context,
            status=status,
            message=message,
            created_at=datetime.fromisoformat(c),
            updated_at=datetime.fromisoformat(u),
            archived=bool(archived),
        )

    def update(self, sid: str, **fields: object) -> None:
        allowed = {"title", "context", "status", "message", "archived", "spec"}
        sets, args = [], []
        for name, value in fields.items():
            if name not in allowed:
                raise ValueError(name)
            if name == "spec" and isinstance(value, SessionSpec):
                value = value.to_json()
            if name == "archived":
                value = int(bool(value))
            sets.append(f"{name} = ?")
            args.append(value)
        sets.append("updated_at = ?")
        args += [_now(), sid]
        with self.conn:
            self.conn.execute(f"UPDATE sessions SET {', '.join(sets)} WHERE id = ?", args)

    def touch(self, sid: str) -> None:
        self.update(sid)

    def delete(self, sid: str) -> None:
        with self.conn:
            for table, col in (
                ("sessions", "id"),
                ("session_positions", "session"),
                ("events", "session"),
            ):
                self.conn.execute(f"DELETE FROM {table} WHERE {col} = ?", (sid,))

    # -- positions -------------------------------------------------------

    def add_positions(self, positions: list[SessionPosition]) -> int:
        """Insert positions, keeping any already in the session. Returns how many were new."""
        before = self.conn.total_changes
        with self.conn:
            self.conn.executemany(
                "INSERT OR IGNORE INTO session_positions VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        p.session,
                        p.key,
                        p.fen,
                        p.source,
                        p.game_url,
                        json.dumps(p.line),
                        json.dumps(p.tags),
                        p.eval_cp,
                        p.best,
                        json.dumps(p.accepted),
                        json.dumps(p.lines),
                        json.dumps(p.info),
                    )
                    for p in positions
                ],
            )
        return self.conn.total_changes - before

    def positions(self, sid: str) -> list[SessionPosition]:
        rows = self.conn.execute(
            "SELECT * FROM session_positions WHERE session = ? ORDER BY rowid", (sid,)
        ).fetchall()
        return [self._position(r) for r in rows]

    def position(self, sid: str, key: int) -> SessionPosition | None:
        row = self.conn.execute(
            "SELECT * FROM session_positions WHERE session = ? AND key = ?", (sid, key)
        ).fetchone()
        return self._position(row) if row else None

    @staticmethod
    def _position(row: tuple) -> SessionPosition:
        (session, key, fen, source, url, line, tags, eval_cp, best, accepted, lines, info) = row
        return SessionPosition(
            session=session,
            key=key,
            fen=fen,
            source=source,
            game_url=url,
            line=json.loads(line),
            tags=json.loads(tags),
            eval_cp=eval_cp,
            best=best,
            accepted=json.loads(accepted),
            lines=json.loads(lines),
            info=json.loads(info),
        )

    # -- events ----------------------------------------------------------

    # -- course lines (opening sessions) ------------------------------------

    def line_progress(self, sid: str) -> dict[str, dict]:
        out = {}
        for line, watched, learned, plays, clean, last in self.conn.execute(
            "SELECT line, watched_at, learned_at, plays, clean, last_at FROM line_progress "
            "WHERE session = ?",
            (sid,),
        ):
            out[line] = {
                "watched": watched,
                "learned": learned,
                "plays": plays,
                "clean": clean,
                "last": last,
            }
        return out

    def line_watched(self, sid: str, line: str) -> None:
        now = _now()
        with self.conn:
            self.conn.execute(
                "INSERT INTO line_progress (session, line, watched_at, last_at) "
                "VALUES (?, ?, ?, ?) ON CONFLICT (session, line) DO UPDATE SET "
                "watched_at = COALESCE(watched_at, excluded.watched_at), "
                "last_at = excluded.last_at",
                (sid, line, now, now),
            )

    def line_played(self, sid: str, line: str, mistakes: int) -> None:
        """A play-through from memory. The first clean one marks the line learned."""
        now = _now()
        clean = 1 if mistakes == 0 else 0
        with self.conn:
            self.conn.execute(
                "INSERT INTO line_progress (session, line, watched_at, learned_at, plays, clean, "
                "last_at) VALUES (?, ?, ?, ?, 1, ?, ?) "
                "ON CONFLICT (session, line) DO UPDATE SET plays = plays + 1, "
                "clean = clean + excluded.clean, last_at = excluded.last_at, "
                "learned_at = COALESCE(learned_at, excluded.learned_at)",
                (sid, line, now, now if clean else None, clean, now),
            )

    def log(self, sid: str, kind: str, data: dict | None = None) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO events VALUES (?, ?, ?, ?)",
                (sid, _now(), kind, json.dumps(data or {})),
            )

    def events(self, sid: str, limit: int = 50) -> list[tuple[datetime, str, dict]]:
        rows = self.conn.execute(
            "SELECT at, kind, data FROM events WHERE session = ? ORDER BY at DESC, rowid DESC "
            "LIMIT ?",
            (sid, limit),
        ).fetchall()
        return [(datetime.fromisoformat(a), k, json.loads(d)) for a, k, d in rows]
