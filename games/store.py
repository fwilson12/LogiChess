"""Local cache of the user's own games, from any site.

Everything fetched is kept, so analysis never needs the network and a
refetch only asks for what is new. Games keep their full PGN; the columns
next to it are the filters the leak analysis needs.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

DEFAULT_DB = Path("data") / "games.sqlite"

# Shared names for time controls. Lichess and Chess.com mostly agree; Chess.com
# calls correspondence "daily".
TIME_CLASSES = ("ultrabullet", "bullet", "blitz", "rapid", "classical", "correspondence")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
  site        TEXT    NOT NULL,   -- 'lichess' or 'chesscom'
  id          TEXT    NOT NULL,   -- the site's own game id
  username    TEXT    NOT NULL,   -- whose games these are (lowercase)
  color       TEXT    NOT NULL,   -- 'white' or 'black': the user's side
  opponent    TEXT    NOT NULL,
  result      TEXT    NOT NULL,   -- PGN result, '1-0', '0-1', '1/2-1/2'
  time_class  TEXT    NOT NULL,
  rated       INTEGER NOT NULL,
  played_at   TEXT    NOT NULL,   -- UTC ISO time the game ended
  url         TEXT    NOT NULL,
  pgn         TEXT    NOT NULL,
  PRIMARY KEY (site, id)
);
CREATE INDEX IF NOT EXISTS games_user ON games (username, played_at);

-- Chess.com serves games in monthly archives. A month that is over never
-- changes, so it is fetched once; the current month is refetched each time.
CREATE TABLE IF NOT EXISTS archives (
  site      TEXT NOT NULL,
  username  TEXT NOT NULL,
  month     TEXT NOT NULL,          -- 'YYYY-MM'
  complete  INTEGER NOT NULL,
  PRIMARY KEY (site, username, month)
);
"""


@dataclass(frozen=True, slots=True)
class StoredGame:
    site: str
    id: str
    username: str
    color: str
    opponent: str
    result: str
    time_class: str
    rated: bool
    played_at: datetime
    url: str
    pgn: str


class GameStore:
    def __init__(self, path: str | Path = DEFAULT_DB) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.executescript(_SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> GameStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def add(self, games: Iterable[StoredGame]) -> int:
        """Insert games, ignoring ones already stored. Returns how many were new."""
        before = self.conn.total_changes
        with self.conn:
            self.conn.executemany(
                "INSERT OR IGNORE INTO games VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        g.site,
                        g.id,
                        g.username.lower(),
                        g.color,
                        g.opponent,
                        g.result,
                        g.time_class,
                        int(g.rated),
                        g.played_at.isoformat(),
                        g.url,
                        g.pgn,
                    )
                    for g in games
                ],
            )
        return self.conn.total_changes - before

    def latest(self, site: str, username: str) -> datetime | None:
        row = self.conn.execute(
            "SELECT MAX(played_at) FROM games WHERE site = ? AND username = ?",
            (site, username.lower()),
        ).fetchone()
        return datetime.fromisoformat(row[0]) if row[0] else None

    def archive_complete(self, site: str, username: str, month: str) -> bool:
        row = self.conn.execute(
            "SELECT complete FROM archives WHERE site = ? AND username = ? AND month = ?",
            (site, username.lower(), month),
        ).fetchone()
        return bool(row and row[0])

    def mark_archive(self, site: str, username: str, month: str, complete: bool) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO archives VALUES (?, ?, ?, ?) ON CONFLICT DO UPDATE "
                "SET complete = excluded.complete",
                (site, username.lower(), month, int(complete)),
            )

    def games(
        self,
        usernames: dict[str, str],
        color: str | None = None,
        time_classes: Iterable[str] | None = None,
        rated_only: bool = False,
        last: int | None = None,
    ) -> Iterator[StoredGame]:
        """The user's games, newest first. `usernames` maps site to account,
        since the same person usually has a different name on each site."""
        if not usernames:
            return
        where = ["(" + " OR ".join("(site = ? AND username = ?)" for _ in usernames) + ")"]
        args: list[object] = []
        for site, name in usernames.items():
            args += [site, name.lower()]
        if color:
            where.append("color = ?")
            args.append(color)
        if time_classes:
            tcs = list(time_classes)
            where.append(f"time_class IN ({','.join('?' * len(tcs))})")
            args += tcs
        if rated_only:
            where.append("rated = 1")
        sql = f"SELECT * FROM games WHERE {' AND '.join(where)} ORDER BY played_at DESC"
        if last:
            sql += " LIMIT ?"
            args.append(last)
        for row in self.conn.execute(sql, args):
            *head, rated, played_at, url, pgn = row
            yield StoredGame(
                *head,
                rated=bool(rated),
                played_at=datetime.fromisoformat(played_at),
                url=url,
                pgn=pgn,
            )
