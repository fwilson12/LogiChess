"""Drill cards and review state, scheduled with FSRS.

One card per position where the repertoire has a move for our side: the
prompt is the position, the answer is our move. Cards live in their own
SQLite file so review history survives rebuilding the repertoire or the
position DB.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import chess
import fsrs

from ingest.db import position_key
from repertoire.build import Repertoire, RepNode

DEFAULT_DB = Path("data") / "drill.sqlite"
DEFAULT_NEW_PER_DAY = 12
# A card counts as learned once FSRS expects it to stick for this many days.
LEARNED_DAYS = 21

_SCHEMA = """
CREATE TABLE IF NOT EXISTS cards (
  rep         TEXT    NOT NULL,
  key         INTEGER NOT NULL,   -- position before our move (Zobrist, signed)
  fen         TEXT    NOT NULL,   -- full FEN, so the UI can set up the board
  uci         TEXT    NOT NULL,   -- expected move
  san         TEXT    NOT NULL,
  line        TEXT    NOT NULL,   -- SAN moves from the start, for context
  weight      REAL    NOT NULL,   -- share of opponents who steer into this position
  ply         INTEGER NOT NULL,
  introduced  TEXT,               -- UTC ISO time of the first review, NULL while new
  fsrs        TEXT,               -- fsrs.Card JSON, NULL while new
  due         TEXT,               -- copy of the FSRS due time, for indexing
  leak_wrong   INTEGER NOT NULL DEFAULT 0,  -- real games where the user went wrong here
  leak_reached INTEGER NOT NULL DEFAULT 0,  -- real games that reached this position
  source      TEXT    NOT NULL DEFAULT 'rep',  -- 'rep', or 'games': an engine move for
                                             -- a position the user misplayed off book,
                                             -- or 'session': a theme session position
  accepted    TEXT,               -- JSON list of other UCI moves that also count as correct
  PRIMARY KEY (rep, key)
);
CREATE INDEX IF NOT EXISTS cards_due ON cards (rep, due);

CREATE TABLE IF NOT EXISTS reviews (
  rep         TEXT    NOT NULL,
  key         INTEGER NOT NULL,
  rating      INTEGER NOT NULL,   -- fsrs.Rating
  played      TEXT,               -- what the user actually played (UCI), if wrong
  reviewed_at TEXT    NOT NULL,
  duration_ms INTEGER
);
"""


@dataclass(frozen=True, slots=True)
class DrillCard:
    rep: str
    key: int
    fen: str
    uci: str
    san: str
    line: list[str]
    weight: float
    ply: int
    is_new: bool
    due: datetime | None
    leak_wrong: int = 0
    leak_reached: int = 0
    source: str = "rep"
    accepted: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _Prompt:
    key: int
    fen: str
    uci: str
    san: str
    line: list[str]
    weight: float
    ply: int


def iter_prompts(rep: Repertoire) -> Iterator[_Prompt]:
    """Every (position, our move) in the repertoire, with how often opponents
    steer into it: the product of the opponent reply frequencies on the path."""
    board = rep.root_board()
    line = list(rep.prefix)

    def walk(nodes: list[RepNode], weight: float) -> Iterator[_Prompt]:
        for node in nodes:
            w = weight if node.ours else weight * (node.frequency or 0.0)
            if node.ours:
                yield _Prompt(
                    key=position_key(board),
                    fen=board.fen(),
                    uci=node.uci,
                    san=node.san,
                    line=list(line),
                    weight=w,
                    ply=board.ply(),
                )
            board.push_uci(node.uci)
            line.append(node.san)
            yield from walk(node.children, w)
            line.pop()
            board.pop()

    yield from walk(rep.children, 1.0)


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat()


def _parse(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


class DrillStore:
    def __init__(
        self,
        path: str | Path = DEFAULT_DB,
        scheduler: fsrs.Scheduler | None = None,
    ) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.executescript(_SCHEMA)
        self._migrate()
        self.scheduler = scheduler or fsrs.Scheduler()

    def _migrate(self) -> None:
        cols = {row[1] for row in self.conn.execute("PRAGMA table_info(cards)")}
        with self.conn:
            for col in ("leak_wrong", "leak_reached"):
                if col not in cols:
                    self.conn.execute(
                        f"ALTER TABLE cards ADD COLUMN {col} INTEGER NOT NULL DEFAULT 0"
                    )
            if "source" not in cols:
                self.conn.execute("ALTER TABLE cards ADD COLUMN source TEXT NOT NULL DEFAULT 'rep'")
            if "accepted" not in cols:
                self.conn.execute("ALTER TABLE cards ADD COLUMN accepted TEXT")

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> DrillStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- syncing ---------------------------------------------------------

    def sync(self, rep: Repertoire) -> tuple[int, int, int]:
        """Bring cards in line with the repertoire. Returns (added, changed, removed).

        A card whose expected move changed is reset to new: its history was
        for a different answer. Cards no longer in the repertoire are removed,
        but their review history is kept.
        """
        prompts: dict[int, _Prompt] = {}
        for p in iter_prompts(rep):
            # A transposition can reach the same position by two paths: keep
            # the more common one, since it is the one the user will see.
            if p.key not in prompts or p.weight > prompts[p.key].weight:
                prompts[p.key] = p

        existing = {
            key: (uci, source)
            for key, uci, source in self.conn.execute(
                "SELECT key, uci, source FROM cards WHERE rep = ?", (rep.name,)
            )
        }
        added = changed = 0
        with self.conn:
            for key, p in prompts.items():
                row = (p.fen, p.uci, p.san, json.dumps(p.line), p.weight, p.ply, rep.name, key)
                if key not in existing:
                    self.conn.execute(
                        "INSERT INTO cards (fen, uci, san, line, weight, ply, rep, key) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        row,
                    )
                    added += 1
                elif existing[key][0] != p.uci or existing[key][1] != "rep":
                    # A games card the repertoire now covers becomes a normal card.
                    self.conn.execute(
                        "UPDATE cards SET fen=?, uci=?, san=?, line=?, weight=?, ply=?, "
                        "introduced=NULL, fsrs=NULL, due=NULL, source='rep' "
                        "WHERE rep=? AND key=?",
                        row,
                    )
                    changed += 1
                else:
                    self.conn.execute(
                        "UPDATE cards SET fen=?, uci=?, san=?, line=?, weight=?, ply=? "
                        "WHERE rep=? AND key=?",
                        row,
                    )
            # Games cards are not part of the tree, so a sync leaves them alone.
            gone = [k for k, (_, src) in existing.items() if src == "rep" and k not in prompts]
            self.conn.executemany(
                "DELETE FROM cards WHERE rep = ? AND key = ?", [(rep.name, k) for k in gone]
            )
        return added, changed, len(gone)

    def add_games_cards(
        self, rep: str, items: list[tuple[int, str, str, str, list[str], int]]
    ) -> int:
        """Cards for positions the user misplayed right after the book, with
        the engine's move as the answer. `items` holds (key, fen, uci, san,
        line, misses). Positions the repertoire already covers are skipped
        (their leak counts come from flag_leaks). Returns how many were new."""
        added = 0
        with self.conn:
            for key, fen, uci, san, line, misses in items:
                row = self.conn.execute(
                    "SELECT source FROM cards WHERE rep = ? AND key = ?", (rep, key)
                ).fetchone()
                if row is None:
                    self.conn.execute(
                        "INSERT INTO cards (rep, key, fen, uci, san, line, weight, ply, "
                        "leak_wrong, leak_reached, source) "
                        "VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, 'games')",
                        (rep, key, fen, uci, san, json.dumps(line), len(line), misses, misses),
                    )
                    added += 1
                elif row[0] == "games":
                    self.conn.execute(
                        "UPDATE cards SET leak_wrong = ?, leak_reached = ? "
                        "WHERE rep = ? AND key = ?",
                        (misses, misses, rep, key),
                    )
        return added

    # -- queue -----------------------------------------------------------

    def introduced_on(self, rep: str, day_start: datetime) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM cards WHERE rep = ? AND introduced >= ?",
            (rep, _iso(day_start)),
        ).fetchone()[0]

    def queue(
        self,
        rep: str,
        now: datetime | None = None,
        new_per_day: int = DEFAULT_NEW_PER_DAY,
        day_start: datetime | None = None,
    ) -> list[DrillCard]:
        """Due reviews, then today's allowance of new cards.

        New cards are capped per day so reviews do not pile up later: every
        card introduced today comes back several times over the next weeks.
        The most common lines come first, since those are the positions the
        user will actually meet.

        Positions the user got wrong in real games jump the line: due ones
        first (most misses first), and new ones regardless of the daily cap,
        since a leak that keeps costing games is not something to ration.
        """
        now = now or datetime.now(UTC)
        if day_start is None:
            local = now.astimezone()
            day_start = local.replace(hour=0, minute=0, second=0, microsecond=0)
        due_rows = self.conn.execute(
            "SELECT * FROM cards WHERE rep = ? AND due IS NOT NULL AND due <= ? "
            "ORDER BY leak_wrong DESC, due",
            (rep, _iso(now)),
        ).fetchall()
        allowance = max(0, new_per_day - self.introduced_on(rep, day_start))
        leak_rows = self.conn.execute(
            "SELECT * FROM cards WHERE rep = ? AND introduced IS NULL AND leak_wrong > 0 "
            "ORDER BY leak_wrong DESC, weight DESC",
            (rep,),
        ).fetchall()
        new_rows = self.conn.execute(
            "SELECT * FROM cards WHERE rep = ? AND introduced IS NULL AND leak_wrong = 0 "
            "ORDER BY weight DESC, ply ASC LIMIT ?",
            (rep, allowance),
        ).fetchall()
        return [self._card(r) for r in due_rows + leak_rows + new_rows]

    def flag_leaks(
        self, rep: str, counts: dict[int, tuple[int, int]], now: datetime | None = None
    ) -> int:
        """Record leak counts from real games: `counts` maps a position key to
        (wrong, reached). Replaces earlier counts for this repertoire. A card
        already in review whose miss count went up is made due now, since a
        miss over the board is stronger evidence than the schedule's guess.
        Returns how many cards were pulled forward."""
        now = now or datetime.now(UTC)
        before = {
            key: wrong
            for key, wrong in self.conn.execute(
                "SELECT key, leak_wrong FROM cards WHERE rep = ?", (rep,)
            )
        }
        pulled = 0
        with self.conn:
            self.conn.execute(
                "UPDATE cards SET leak_wrong = 0, leak_reached = 0 WHERE rep = ?", (rep,)
            )
            for key, (wrong, reached) in counts.items():
                if key not in before:
                    continue
                self.conn.execute(
                    "UPDATE cards SET leak_wrong = ?, leak_reached = ? WHERE rep = ? AND key = ?",
                    (wrong, reached, rep, key),
                )
                if wrong > before[key]:
                    cur = self.conn.execute(
                        "UPDATE cards SET due = ? WHERE rep = ? AND key = ? "
                        "AND introduced IS NOT NULL AND due > ?",
                        (_iso(now), rep, key, _iso(now)),
                    )
                    pulled += cur.rowcount
        return pulled

    def get(self, rep: str, key: int) -> DrillCard | None:
        row = self.conn.execute(
            "SELECT * FROM cards WHERE rep = ? AND key = ?", (rep, key)
        ).fetchone()
        return self._card(row) if row else None

    def _card(self, row: tuple) -> DrillCard:
        (
            rep,
            key,
            fen,
            uci,
            san,
            line,
            weight,
            ply,
            introduced,
            _fsrs,
            due,
            wrong,
            reached,
            source,
            accepted,
        ) = row
        return DrillCard(
            rep=rep,
            key=key,
            fen=fen,
            uci=uci,
            san=san,
            line=json.loads(line),
            weight=weight,
            ply=ply,
            is_new=introduced is None,
            due=_parse(due),
            leak_wrong=wrong,
            leak_reached=reached,
            source=source,
            accepted=tuple(json.loads(accepted)) if accepted else (),
        )

    # -- reviewing -------------------------------------------------------

    def answer(
        self,
        rep: str,
        key: int,
        played_uci: str,
        now: datetime | None = None,
        duration_ms: int | None = None,
        hesitated: bool = False,
    ) -> tuple[bool, DrillCard]:
        """Grade a move the user played. Wrong is Again; right is Good, or
        Hard if the caller says the user hesitated (e.g. took long or used a hint)."""
        card = self.get(rep, key)
        if card is None:
            raise KeyError((rep, key))
        correct = self._same_move(card, played_uci)
        if not correct:
            rating = fsrs.Rating.Again
        else:
            rating = fsrs.Rating.Hard if hesitated else fsrs.Rating.Good
        updated = self.review(
            rep, key, rating, now, duration_ms, played=None if correct else played_uci
        )
        return correct, updated

    @staticmethod
    def _same_move(card: DrillCard, played_uci: str) -> bool:
        """The card's move, or one of its accepted alternatives. Castling
        arrives as king-takes-rook (e1h1) from some board UIs, so compare
        after parsing."""
        if played_uci == card.uci or played_uci in card.accepted:
            return True
        board = chess.Board(card.fen)
        try:
            move = board.parse_uci(played_uci)
        except ValueError:
            return False
        return move.uci() == card.uci or move.uci() in card.accepted

    def review(
        self,
        rep: str,
        key: int,
        rating: fsrs.Rating,
        now: datetime | None = None,
        duration_ms: int | None = None,
        played: str | None = None,
    ) -> DrillCard:
        now = now or datetime.now(UTC)
        row = self.conn.execute(
            "SELECT introduced, fsrs FROM cards WHERE rep = ? AND key = ?", (rep, key)
        ).fetchone()
        if row is None:
            raise KeyError((rep, key))
        introduced, state = row
        card = fsrs.Card.from_json(state) if state else fsrs.Card(due=now)
        card, _log = self.scheduler.review_card(card, rating, now, duration_ms)
        with self.conn:
            self.conn.execute(
                "UPDATE cards SET introduced = ?, fsrs = ?, due = ? WHERE rep = ? AND key = ?",
                (introduced or _iso(now), card.to_json(), _iso(card.due), rep, key),
            )
            self.conn.execute(
                "INSERT INTO reviews (rep, key, rating, played, reviewed_at, duration_ms) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (rep, key, int(rating), played, _iso(now), duration_ms),
            )
        result = self.get(rep, key)
        assert result is not None
        return result

    def stats(self, rep: str, now: datetime | None = None) -> dict[str, int]:
        now = now or datetime.now(UTC)
        total, new, due = self.conn.execute(
            "SELECT COUNT(*), SUM(introduced IS NULL), SUM(due IS NOT NULL AND due <= ?) "
            "FROM cards WHERE rep = ?",
            (_iso(now), rep),
        ).fetchone()
        return {"total": total, "new": new or 0, "due": due or 0}

    def due_within(self, rep: str, days: int, now: datetime | None = None) -> int:
        """Reviews coming due in the next `days` days (for a workload forecast)."""
        now = now or datetime.now(UTC)
        return self.conn.execute(
            "SELECT COUNT(*) FROM cards WHERE rep = ? AND due IS NOT NULL AND due <= ?",
            (rep, _iso(now + timedelta(days=days))),
        ).fetchone()[0]

    # -- session decks ---------------------------------------------------

    def set_cards(
        self, deck: str, items: list[tuple[int, str, str, str, list[str], float, list[str]]]
    ) -> tuple[int, int]:
        """Cards for a theme session's deck: (key, fen, uci, san, line, weight,
        accepted). A card whose answer changed is reset to new; existing cards
        missing from `items` stay (a refill adds, it does not replace).
        Returns (added, changed)."""
        added = changed = 0
        with self.conn:
            for key, fen, uci, san, line, weight, accepted in items:
                row = self.conn.execute(
                    "SELECT uci FROM cards WHERE rep = ? AND key = ?", (deck, key)
                ).fetchone()
                acc = json.dumps([u for u in accepted if u != uci])
                if row is None:
                    self.conn.execute(
                        "INSERT INTO cards (rep, key, fen, uci, san, line, weight, ply, "
                        "source, accepted) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'session', ?)",
                        (deck, key, fen, uci, san, json.dumps(line), weight, len(line), acc),
                    )
                    added += 1
                elif row[0] != uci:
                    self.conn.execute(
                        "UPDATE cards SET fen=?, uci=?, san=?, line=?, weight=?, accepted=?, "
                        "introduced=NULL, fsrs=NULL, due=NULL WHERE rep=? AND key=?",
                        (fen, uci, san, json.dumps(line), weight, acc, deck, key),
                    )
                    changed += 1
                else:
                    self.conn.execute(
                        "UPDATE cards SET accepted=?, weight=? WHERE rep=? AND key=?",
                        (acc, weight, deck, key),
                    )
        return added, changed

    def drop_deck(self, deck: str) -> None:
        """Remove a deck's cards. Review history is kept, as with sync."""
        with self.conn:
            self.conn.execute("DELETE FROM cards WHERE rep = ?", (deck,))

    def cards(self, deck: str) -> list[DrillCard]:
        rows = self.conn.execute(
            "SELECT * FROM cards WHERE rep = ? ORDER BY weight DESC, ply", (deck,)
        ).fetchall()
        return [self._card(r) for r in rows]

    def progress(self, deck: str, now: datetime | None = None, days: int = 7) -> dict:
        """How a deck is going: card counts, how many are learned (in review
        with a stability of at least LEARNED_DAYS), and accuracy over the last
        `days` days, first try per card per day only, so drilling a miss
        until it sticks does not inflate the number."""
        now = now or datetime.now(UTC)
        counts = self.stats(deck, now)
        learned = 0
        for (state,) in self.conn.execute(
            "SELECT fsrs FROM cards WHERE rep = ? AND fsrs IS NOT NULL", (deck,)
        ):
            data = json.loads(state)
            if data.get("state") == fsrs.State.Review and (data.get("stability") or 0) >= (
                LEARNED_DAYS
            ):
                learned += 1
        since = _iso(now - timedelta(days=days))
        first: dict[tuple[int, str], int] = {}
        reviews = 0
        for key, rating, at in self.conn.execute(
            "SELECT key, rating, reviewed_at FROM reviews WHERE rep = ? AND reviewed_at >= ? "
            "ORDER BY reviewed_at",
            (deck, since),
        ):
            reviews += 1
            first.setdefault((key, at[:10]), rating)
        right = sum(1 for r in first.values() if r != fsrs.Rating.Again)
        return {
            **counts,
            "learned": learned,
            "reviews": reviews,
            "accuracy": right / len(first) if first else None,
            "days": days,
        }

    def misses(self, deck: str) -> dict[int, tuple[int, int]]:
        """Per card key: (times wrong, times reviewed), over all history."""
        out: dict[int, tuple[int, int]] = {}
        for key, wrong, total in self.conn.execute(
            "SELECT key, SUM(rating = ?), COUNT(*) FROM reviews WHERE rep = ? GROUP BY key",
            (int(fsrs.Rating.Again), deck),
        ):
            out[key] = (wrong or 0, total)
        return out
