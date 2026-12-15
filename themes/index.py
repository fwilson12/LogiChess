"""The theme index: tagged positions from real games, in data/themes.sqlite.

Two sources:

- mine: the user's own games (data/games.sqlite). Small, so every game is
  indexed, and brought up to date before each search.
- dump: a slice of a Lichess monthly dump, indexed offline:
      python -m themes index --dump data/raw/<dump>.pgn.zst --limit 50000
  Resumable: the byte offset reached is saved after every batch.

Positions are walked from ply MIN_PLY to MAX_PLY. To keep the file small, a
game stores a position only when one of its tags has not been stored in the
last KEEP_EVERY plies: a new theme is caught where it first appears, and a
lasting one (a closed centre) is sampled now and then, which is plenty to
find one good position per game. Both colours get positions, since tags are
seen from the side to move.

Each game also records which catalog openings it passed through (by
position, so transpositions count) and its moves, so a search can prefer
games that follow the user's own lines.
"""

from __future__ import annotations

import io
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

import chess
import chess.pgn

from games.store import GameStore
from ingest.db import position_key
from ingest.filters import RESULTS, san_tokens
from ingest.pgn_stream import iter_games, open_stream, skip_bytes
from sessions import openings
from themes.features import DETECTOR_VERSION, ENGINE_TAGS, to_mask
from themes.features import tags as board_tags

DEFAULT_DB = Path("data") / "themes.sqlite"
MIN_PLY = 12
MAX_PLY = 80
KEEP_EVERY = 12
OPENING_PLIES = 30  # catalog openings are recognized within this many plies
BATCH = 2000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
  id          INTEGER PRIMARY KEY,
  source      TEXT NOT NULL,          -- mine or dump
  game_id     TEXT NOT NULL,          -- site id
  url         TEXT,
  white       TEXT, black TEXT,
  white_elo   INTEGER, black_elo INTEGER,
  result      TEXT,
  time_class  TEXT,
  played_at   TEXT,
  user_color  TEXT,                   -- mine: the user's side
  openings    TEXT NOT NULL,          -- ' id id ' catalog openings passed through
  moves       TEXT NOT NULL,          -- UCI, space separated, up to MAX_PLY
  UNIQUE (source, game_id)
);
CREATE TABLE IF NOT EXISTS positions (
  game   INTEGER NOT NULL,            -- games.id
  ply    INTEGER NOT NULL,
  key    INTEGER NOT NULL,
  fen    TEXT NOT NULL,
  turn   TEXT NOT NULL,               -- 'w' or 'b': the side to move, whose view tags take
  tags   INTEGER NOT NULL,            -- bitmask over themes.features.THEMES
  PRIMARY KEY (game, ply)
);
CREATE INDEX IF NOT EXISTS positions_turn ON positions (turn, tags);
CREATE TABLE IF NOT EXISTS meta (
  name  TEXT PRIMARY KEY,
  value TEXT NOT NULL                 -- detector_version: tags were computed with it
);
CREATE TABLE IF NOT EXISTS progress (
  source TEXT PRIMARY KEY,            -- dump file name
  offset INTEGER NOT NULL,
  games  INTEGER NOT NULL
);
"""

# Final position key of every catalog opening, for "passed through" checks.
_OPENING_KEYS: dict[int, list[str]] = {}
for _o in openings.CATALOG:
    _OPENING_KEYS.setdefault(position_key(_o.board()), []).append(_o.id)


@dataclass
class IndexedGame:
    source: str
    game_id: str
    url: str | None
    white: str
    black: str
    white_elo: int | None
    black_elo: int | None
    result: str
    time_class: str | None
    played_at: str | None
    user_color: str | None
    moves: list[chess.Move]


def walk(moves: list[chess.Move]) -> tuple[list[str], list[tuple[int, int, str, str, int]]]:
    """(openings passed, positions to keep as (ply, key, fen, turn, mask))."""
    board = chess.Board()
    passed: list[str] = []
    kept: list[tuple[int, int, str, str, int]] = []
    last_stored: dict[int, int] = {}  # tag bit -> ply it was last stored at
    for move in moves[:MAX_PLY]:
        board.push(move)
        ply = board.ply()
        if ply <= OPENING_PLIES:
            for oid in _OPENING_KEYS.get(position_key(board), ()):
                if oid not in passed:
                    passed.append(oid)
        if ply < MIN_PLY:
            continue
        mask = to_mask(board_tags(board) - ENGINE_TAGS)
        bits = [1 << i for i in range(mask.bit_length()) if mask >> i & 1]
        if any(ply - last_stored.get(b, -KEEP_EVERY) >= KEEP_EVERY for b in bits):
            kept.append((ply, position_key(board), board.fen(), "w" if board.turn else "b", mask))
            for b in bits:
                last_stored[b] = ply
    return passed, kept


class ThemeIndex:
    def __init__(self, path: str | Path = DEFAULT_DB) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.executescript(_SCHEMA)
        # A new, empty index is current by definition.
        if self.version() is None and not self.conn.execute("SELECT 1 FROM games").fetchone():
            self.set_version(DETECTOR_VERSION)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> ThemeIndex:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def has(self, source: str, game_id: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM games WHERE source = ? AND game_id = ?", (source, game_id)
        ).fetchone()
        return row is not None

    def add(self, games: Iterable[IndexedGame]) -> int:
        """Index games (skipping ones already in). Returns positions stored."""
        stored = 0
        with self.conn:
            for g in games:
                passed, kept = walk(g.moves)
                cur = self.conn.execute(
                    "INSERT OR IGNORE INTO games (source, game_id, url, white, black, white_elo, "
                    "black_elo, result, time_class, played_at, user_color, openings, moves) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        g.source,
                        g.game_id,
                        g.url,
                        g.white,
                        g.black,
                        g.white_elo,
                        g.black_elo,
                        g.result,
                        g.time_class,
                        g.played_at,
                        g.user_color,
                        f" {' '.join(passed)} ",
                        " ".join(m.uci() for m in g.moves[:MAX_PLY]),
                    ),
                )
                if not cur.rowcount:
                    continue
                gid = cur.lastrowid
                self.conn.executemany(
                    "INSERT OR IGNORE INTO positions VALUES (?, ?, ?, ?, ?, ?)",
                    [(gid, ply, key, fen, turn, mask) for ply, key, fen, turn, mask in kept],
                )
                stored += len(kept)
        return stored

    def offset(self, source: str) -> tuple[int, int]:
        row = self.conn.execute(
            "SELECT offset, games FROM progress WHERE source = ?", (source,)
        ).fetchone()
        return (row[0], row[1]) if row else (0, 0)

    def set_offset(self, source: str, offset: int, games: int) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO progress VALUES (?, ?, ?) ON CONFLICT DO UPDATE "
                "SET offset = excluded.offset, games = excluded.games",
                (source, offset, games),
            )

    def version(self) -> int | None:
        """Detector version the stored tags come from. None: before versions
        were recorded (version 1)."""
        row = self.conn.execute("SELECT value FROM meta WHERE name = 'detector_version'").fetchone()
        return int(row[0]) if row else None

    def set_version(self, version: int) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO meta VALUES ('detector_version', ?) ON CONFLICT DO UPDATE "
                "SET value = excluded.value",
                (str(version),),
            )

    def outdated(self) -> bool:
        return (self.version() or 1) < DETECTOR_VERSION

    def retag(self, progress: Callable[[int, int], None] | None = None) -> int:
        """Recompute every game's positions with the current detectors, from
        the moves stored with each game. Returns how many games were redone."""
        total = self.conn.execute("SELECT COUNT(*) FROM games").fetchone()[0]
        rows = self.conn.execute("SELECT id, moves FROM games ORDER BY id").fetchall()
        done = 0
        for start in range(0, len(rows), BATCH):
            with self.conn:
                for gid, moves in rows[start : start + BATCH]:
                    passed, kept = walk([chess.Move.from_uci(u) for u in moves.split()])
                    self.conn.execute("DELETE FROM positions WHERE game = ?", (gid,))
                    self.conn.execute(
                        "UPDATE games SET openings = ? WHERE id = ?", (f" {' '.join(passed)} ", gid)
                    )
                    self.conn.executemany(
                        "INSERT OR IGNORE INTO positions VALUES (?, ?, ?, ?, ?, ?)",
                        [(gid, ply, key, fen, turn, mask) for ply, key, fen, turn, mask in kept],
                    )
                    done += 1
            if progress:
                progress(done, total)
        self.set_version(DETECTOR_VERSION)
        return done

    def counts(self) -> dict[str, int]:
        return dict(self.conn.execute("SELECT source, COUNT(*) FROM games GROUP BY source"))


# -- the user's games ------------------------------------------------------------


def _elo(headers: chess.pgn.Headers, side: str) -> int | None:
    v = headers.get(side, "")
    return int(v) if v.isdigit() else None


def index_mine(index: ThemeIndex, store: GameStore) -> int:
    """Index the user's games not indexed yet. Returns how many were added."""
    todo = []
    for row in store.conn.execute(
        "SELECT site, id, color, result, time_class, played_at, url, pgn FROM games"
    ):
        site, gid, color, result, tc, played, url, pgn = row
        if index.has("mine", f"{site}:{gid}"):
            continue
        parsed = chess.pgn.read_game(io.StringIO(pgn))
        if parsed is None or parsed.headers.get("SetUp") == "1":
            continue
        h = parsed.headers
        todo.append(
            IndexedGame(
                source="mine",
                game_id=f"{site}:{gid}",
                url=url,
                white=h.get("White", "?"),
                black=h.get("Black", "?"),
                white_elo=_elo(h, "WhiteElo"),
                black_elo=_elo(h, "BlackElo"),
                result=result,
                time_class=tc,
                played_at=played,
                user_color=color,
                moves=list(parsed.mainline_moves()),
            )
        )
    index.add(todo)
    return len(todo)


# -- the dump --------------------------------------------------------------------


def _dump_ok(headers: dict[str, str], min_elo: int) -> bool:
    event = headers.get("Event", "")
    if "Rated" not in event or not any(t in event for t in ("Rapid", "Classical", "Blitz")):
        return False
    if headers.get("Variant", "Standard") != "Standard" or "FEN" in headers:
        return False
    if headers.get("Result") not in RESULTS:
        return False
    try:
        return min(int(headers["WhiteElo"]), int(headers["BlackElo"])) >= min_elo
    except (KeyError, ValueError):
        return False


def _time_class(event: str) -> str:
    for tc in ("Classical", "Rapid", "Blitz"):
        if tc in event:
            return tc.lower()
    return "unknown"


def index_dump(
    index: ThemeIndex,
    dump: str | Path,
    limit: int | None = None,
    min_elo: int = 1400,
    progress: Callable[[int, int], None] | None = None,
) -> int:
    """Index up to `limit` more games from a dump, resuming where the last
    run stopped. Returns how many games were added this run."""
    dump = Path(dump)
    source = dump.name
    offset, done = index.offset(source)
    added = 0
    batch: list[IndexedGame] = []
    last_end = offset
    with open_stream(dump) as stream:
        if offset:
            skip_bytes(stream, offset)
        # A .zst slice may be cut mid-game; a plain PGN is assumed whole.
        cut = dump.suffix == ".zst"
        for raw in iter_games(stream, start_offset=offset, drop_last=cut):
            last_end = raw.end_offset
            if not _dump_ok(raw.headers, min_elo):
                continue
            board = chess.Board()
            moves: list[chess.Move] = []
            try:
                for san in san_tokens(raw.movetext)[:MAX_PLY]:
                    move = board.parse_san(san)
                    moves.append(move)
                    board.push(move)
            except ValueError:
                continue
            if len(moves) < MIN_PLY + 4:
                continue
            h = raw.headers
            site = h.get("Site", "")
            batch.append(
                IndexedGame(
                    source="dump",
                    game_id=site.rstrip("/").split("/")[-1] or f"offset{raw.start_offset}",
                    url=site or None,
                    white=h.get("White", "?"),
                    black=h.get("Black", "?"),
                    white_elo=int(h["WhiteElo"]),
                    black_elo=int(h["BlackElo"]),
                    result=h["Result"],
                    time_class=_time_class(h.get("Event", "")),
                    played_at=f"{h.get('UTCDate', '')} {h.get('UTCTime', '')}".strip(),
                    user_color=None,
                    moves=moves,
                )
            )
            if len(batch) >= BATCH:
                index.add(batch)
                added += len(batch)
                done += len(batch)
                batch = []
                index.set_offset(source, last_end, done)
                if progress:
                    progress(added, last_end)
            if limit is not None and added + len(batch) >= limit:
                break
    if batch:
        index.add(batch)
        added += len(batch)
        done += len(batch)
    index.set_offset(source, last_end, done)
    return added
