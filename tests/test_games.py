from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import chess
import fsrs
import httpx
import pytest

from drill import DrillStore
from engine.types import Analysis, Line
from games.leaks import analyse, format_report
from games.sources import Fetcher, sync_chesscom, sync_lichess
from games.store import GameStore, StoredGame
from repertoire import Repertoire, RepNode, Settings

from .test_drill import DAY0, T0, ours, pirc, theirs

ME = "Fletch"


def pgn(moves: str, white: str = "opp", black: str = ME, result: str = "0-1") -> str:
    return f'[White "{white}"]\n[Black "{black}"]\n[Result "{result}"]\n\n{moves} {result}\n'


def game(moves: str, gid: str, color: str = "black", day: int = 1) -> StoredGame:
    white, black = ("opp", ME) if color == "black" else (ME, "opp")
    return StoredGame(
        site="lichess",
        id=gid,
        username=ME.lower(),
        color=color,
        opponent="opp",
        result="0-1",
        time_class="rapid",
        rated=True,
        played_at=datetime(2026, 12, day, tzinfo=UTC),
        url=f"https://lichess.org/{gid}",
        pgn=pgn(moves, white, black),
    )


@pytest.fixture
def store(tmp_path: Path):
    s = GameStore(tmp_path / "games.sqlite")
    yield s
    s.close()


# -- fetching ----------------------------------------------------------------


def lichess_line(gid: str, moves: str, ms: int, speed: str = "rapid") -> str:
    return json.dumps(
        {
            "id": gid,
            "rated": True,
            "variant": "standard",
            "speed": speed,
            "createdAt": ms - 1000,
            "lastMoveAt": ms,
            "players": {"white": {"user": {"name": "opp"}}, "black": {"user": {"name": ME}}},
            "pgn": pgn(moves),
        }
    )


def test_lichess_fetch_is_incremental_and_backs_off(store: GameStore) -> None:
    calls: list[dict] = []
    waits: list[float] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(dict(req.url.params))
        assert req.headers["User-Agent"].startswith("LogiChess/")
        assert req.headers["Accept"] == "application/x-ndjson"
        if len(calls) == 1:
            return httpx.Response(429)
        if "since" not in req.url.params:
            body = "\n".join(
                [lichess_line("b", "1. e4 d6", 2_000_000), lichess_line("a", "1. d4 d6", 1_000_000)]
            )
            return httpx.Response(200, text=body + "\n")
        return httpx.Response(200, text="")

    client = httpx.Client(
        transport=httpx.MockTransport(handler), headers={"User-Agent": "LogiChess/t"}
    )
    fetcher = Fetcher(client, first_wait=7, sleep=waits.append)
    assert sync_lichess(store, fetcher, ME) == 2
    assert waits == [7]
    assert sync_lichess(store, fetcher, ME) == 0
    assert calls[-1]["since"] == str(2_000_000 + 1)
    g = next(store.games({"lichess": ME}))
    assert (g.id, g.color, g.time_class, g.result) == ("b", "black", "rapid", "0-1")


def test_chesscom_skips_finished_months(store: GameStore) -> None:
    hits: list[str] = []
    base = "https://api.chess.com/pub/player/fletch/games"

    def month(gid: str, end: int, rules: str = "chess") -> dict:
        return {
            "url": f"https://www.chess.com/game/live/{gid}",
            "pgn": pgn("1. e4 d6", black="Fletch"),
            "end_time": end,
            "rated": True,
            "time_class": "daily" if gid == "3" else "rapid",
            "rules": rules,
            "white": {"username": "opp"},
            "black": {"username": "Fletch"},
        }

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        hits.append(url)
        if url.endswith("/archives"):
            return httpx.Response(200, json={"archives": [f"{base}/2026/11", f"{base}/2026/12"]})
        if url.endswith("2026/11"):
            return httpx.Response(
                200,
                json={"games": [month("1", 1_763_000_000), month("2", 1_763_000_100, "chess960")]},
            )
        return httpx.Response(200, json={"games": [month("3", 1_765_000_000)]})

    fetcher = Fetcher(httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda _: None)
    now = datetime(2026, 12, 15, tzinfo=UTC)
    assert sync_chesscom(store, fetcher, "Fletch", now=now) == 2  # the 960 game is dropped
    hits.clear()
    sync_chesscom(store, fetcher, "Fletch", now=now)
    assert not any(h.endswith("2026/11") for h in hits)  # November is over: not refetched
    assert any(h.endswith("2026/12") for h in hits)
    classes = {g.id: g.time_class for g in store.games({"chesscom": "fletch"})}
    assert classes == {"1": "rapid", "3": "correspondence"}


def test_store_filters(store: GameStore) -> None:
    store.add([game("1. e4 d6", "a", day=1), game("1. e4 e5", "b", color="white", day=2)])
    store.add([game("1. e4 d6", "a", day=1)])  # duplicate ignored
    assert [g.id for g in store.games({"lichess": ME})] == ["b", "a"]
    assert [g.id for g in store.games({"lichess": ME}, color="black")] == ["a"]
    assert [g.id for g in store.games({"lichess": ME}, last=1)] == ["b"]
    assert list(store.games({"lichess": ME}, time_classes=["blitz"])) == []


# -- leaks -------------------------------------------------------------------


def test_leaks_count_recurrence_and_gaps() -> None:
    games = [
        game("1. e4 d6 2. d4 Nf6 3. Nc3 g6 4. f4", "ok", day=1),  # follows to the end
        game("1. e4 d6 2. d4 Nf6 3. Nc3 e5", "w1", day=2),  # wrong at move 3
        game("1. e4 d6 2. d4 Nf6 3. Nc3 c6", "w2", day=3),  # wrong again
        game("1. e4 d6 2. d4 g6", "w3", day=4),  # wrong at move 2
        game("1. e4 d6 2. Bc4 Nf6", "gap", day=5),  # opponent off book
        game("1. d4 d5", "out", day=6),  # never reaches the repertoire
        game("1. e4 e5", "white", color="white", day=7),  # wrong color, skipped
        # Transposition: 1.d4 d6 2.e4 reaches the 1.e4 d6 2.d4 position.
        game("1. d4 d6 2. e4 Nf6 3. Nc3 g6", "tr", day=8),
    ]
    report = analyse(pirc(), games)
    assert (report.games, report.entered) == (7, 6)
    leaks = report.ranked_leaks()
    assert [(lk.expected_san, lk.wrong, lk.reached) for lk in leaks] == [
        ("g6", 2, 4),
        ("Nf6", 1, 5),
    ]
    assert dict(leaks[0].played) == {"e5": 1, "c6": 1}
    gaps = report.ranked_gaps()
    assert [(g.san, g.count) for g in gaps] == [("Bc4", 1)]
    text = format_report(report)
    assert "wrong in 2 of 4 games" in text
    assert "1.e4 d6 2.Bc4: 1 game" in text


def test_leaks_feed_the_drill_queue(tmp_path: Path) -> None:
    rep = pirc()
    drill = DrillStore(tmp_path / "drill.sqlite", fsrs.Scheduler(enable_fuzzing=False))
    drill.sync(rep)
    # Learn the two most common cards first, so they are scheduled for later.
    for c in drill.queue("pirc", now=T0, new_per_day=2, day_start=DAY0):
        drill.answer("pirc", c.key, c.uci, now=T0)
    games = [
        game("1. e4 d6 2. d4 Nf6 3. Nc3 e5", "w1"),
        game("1. e4 d6 2. Nf3 g6", "w2"),  # a card not introduced yet
    ]
    report = analyse(rep, games)
    counts = {k: (lk.wrong, lk.reached) for k, lk in report.leaks.items() if lk.wrong}
    later = T0 + timedelta(minutes=1)  # the learned cards are not due yet
    assert drill.flag_leaks("pirc", counts, now=later) == 1

    # Daily allowance is used up, yet both leak cards come up: the reviewed
    # one pulled forward to now, the new one past the cap.
    q = drill.queue("pirc", now=later, new_per_day=2, day_start=DAY0)
    assert [(c.line[-1], c.san, c.leak_wrong, c.leak_reached) for c in q] == [
        ("Nc3", "g6", 1, 1),
        ("Nf3", "Nf6", 1, 1),
    ]
    # Rerunning with the same counts does not pull anything forward again.
    assert drill.flag_leaks("pirc", counts, now=later) == 0
    drill.close()


def test_unlisted_reply_that_transposes_is_not_a_gap() -> None:
    # 1.e4 d6 2.d4 Nf6 3.Nf3 g6 ; 2.Nf3 Nf6 3.Nc3 g6. After 2.Nf3 Nf6 the
    # tree lists only 3.Nc3, but 3.d4 reaches the 2.d4 Nf6 3.Nf3 position.
    def g6() -> RepNode:
        return ours("g6", "g7g6")

    tree = [
        theirs(
            "d4", "d2d4", 0.6, ours("Nf6", "g8f6", theirs("Nf3", "g1f3", 1.0, ours("g6", "g7g6")))
        ),
        theirs(
            "Nf3", "g1f3", 0.4, ours("Nf6", "g8f6", theirs("Nc3", "b1c3", 1.0, ours("g6", "g7g6")))
        ),
    ]
    rep = Repertoire("t", chess.BLACK, ["e4", "d6"], Settings(), tree)
    report = analyse(rep, [game("1. e4 d6 2. Nf3 Nf6 3. d4 e5", "tp")])
    assert report.gaps == {}
    [leak] = report.ranked_leaks()
    assert (leak.expected_san, dict(leak.played)) == ("g6", {"e5": 1})


class ScriptEngine:
    """Scripted best line per position (by moves from the start); 0.00 elsewhere."""

    def __init__(self, script: dict[str, tuple[str, int]]) -> None:
        self.script = {}
        for moves, (san, cp) in script.items():
            b = chess.Board()
            for m in moves.split():
                b.push_san(m)
            self.script[b.epd()] = (b.parse_san(san).uci() if san else None, cp)

    def analyse(self, board: chess.Board, depth: int = 14, multipv: int = 1) -> Analysis:
        uci, cp = self.script.get(board.epd(), (None, 0))
        uci = uci or next(iter(board.legal_moves)).uci()
        return Analysis(epd=board.epd(), depth=depth, engine="s", lines=[Line(pv=[uci], cp=cp)])


def test_off_book_mistakes_are_found_and_drilled(tmp_path: Path) -> None:
    engine = ScriptEngine(
        {
            "e4 d6 Bc4": ("Nf6", 0),  # played Nf6: fine
            "e4 d6 Bc4 Nf6 Nc3": ("e6", -20),
            "e4 d6 Bc4 Nf6 Nc3 Qd7": ("", 150),  # White is +1.50 after Qd7
        }
    )
    games = [
        game("1. e4 d6 2. Bc4 Nf6 3. Nc3 Qd7", "m1"),
        game("1. e4 d6 2. Bc4 Nf6 3. Nc3 Qd7", "m2"),
    ]
    report = analyse(pirc(), games, engine)
    [mp] = report.ranked_misplays()
    assert (mp.best_san, mp.count, mp.worst_loss_cp, dict(mp.played)) == ("e6", 2, 130, {"Qd7": 2})
    assert "you played Qd7 x2, engine prefers e6" in format_report(report)
    # Without an engine nothing is checked.
    assert analyse(pirc(), games).misplays == {}

    drill = DrillStore(tmp_path / "drill.sqlite", fsrs.Scheduler(enable_fuzzing=False))
    drill.sync(pirc())
    items = [(m.key, m.fen, m.best_uci, m.best_san, list(m.line), m.count) for m in [mp]]
    assert drill.add_games_cards("pirc", items) == 1
    q = drill.queue("pirc", now=T0, new_per_day=0, day_start=DAY0)
    assert [(c.san, c.source, c.leak_wrong) for c in q] == [("e6", "games", 2)]
    # A repertoire sync keeps the games card.
    assert drill.sync(pirc()) == (0, 0, 0)
    assert drill.get("pirc", mp.key) is not None
    drill.close()
