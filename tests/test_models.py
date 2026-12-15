from __future__ import annotations

import json
from pathlib import Path

import chess
import httpx
import pytest

from drill.models import (
    ModelGame,
    ModelStore,
    find_model_games,
    find_ply,
    guess_steps,
    index_dump,
    score_guess,
)
from engine import Analysis, Line
from games.sources import Fetcher
from ingest.db import position_key

AUSTRIAN = "e4 d6 d4 Nf6 Nc3 g6 f4 Bg7 Nf3 O-O Bd3 Na6 O-O c5 d5 Rb8 Kh1 Bd7 a4 Nb4"


def board_after(sans: str) -> chess.Board:
    b = chess.Board()
    for s in sans.split():
        b.push_san(s)
    return b


def uci_line(sans: str) -> list[str]:
    return [m.uci() for m in board_after(sans).move_stack]


def game(gid: str, elo: int, sans: str = AUSTRIAN, source: str = "dump") -> ModelGame:
    return ModelGame(source, gid, "W", "B", elo, elo, "1-0", None, uci_line(sans))


def pgn(gid: str, elo: int, event: str = "Rated Rapid game", sans: str = AUSTRIAN) -> str:
    return (
        f'[Event "{event}"]\n[Site "https://lichess.org/{gid}"]\n[White "w{gid}"]\n'
        f'[Black "b{gid}"]\n[Result "1-0"]\n[WhiteElo "{elo}"]\n[BlackElo "{elo}"]\n\n'
        f"{sans} 1-0\n"
    )


PIRC = position_key(board_after("e4 d6 d4 Nf6 Nc3 g6"))


def test_find_ply_matches_transpositions() -> None:
    moves = uci_line("d4 Nf6 e4 d6 Nc3 g6 f4")
    assert find_ply(moves, PIRC) == 6
    assert find_ply(moves, position_key(board_after("e4 e5"))) is None


def test_store_orders_by_rating_and_needs_a_continuation(tmp_path: Path) -> None:
    with ModelStore(tmp_path / "m.sqlite") as store:
        store.add(game("low", 1600), {PIRC: 6})
        store.add(game("high", 2400), {PIRC: 6})
        store.add(game("short", 2800, "e4 d6 d4 Nf6 Nc3 g6 f4 Bg7"), {PIRC: 6})
        assert [g.game_id for g, _ in store.find(PIRC)] == ["high", "low"]
        assert store.find(123) == []


def test_index_dump_keeps_strongest_rapid_games(tmp_path: Path) -> None:
    dump = tmp_path / "d.pgn"
    dump.write_text(
        "\n".join(
            [
                pgn("a", 1500),
                pgn("b", 2100),
                pgn("c", 1900),
                pgn("blitz", 2900, event="Rated Blitz game"),
                pgn("other", 2500, sans="d4 d5 c4 e6 Nc3 Nf6 Bg5 Be7 e3 O-O Nf3 h6"),
                pgn("last", 1000),  # the final game is dropped as maybe truncated
            ]
        ),
        encoding="utf-8",
    )
    with ModelStore(tmp_path / "m.sqlite") as store:
        stored = index_dump(store, dump, {PIRC}, per_key=2)
        assert stored == 2
        found = store.find(PIRC)
    assert [(g.game_id, ply) for g, ply in found] == [("b", 6), ("c", 6)]
    assert found[0][0].url == "https://lichess.org/b"
    assert found[0][0].moves == uci_line(AUSTRIAN)


def explorer_transport(calls: list[str], status: int = 200) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if status != 200:
            return httpx.Response(status)
        if request.url.path == "/lichess":
            assert request.url.params["speeds"] == "rapid,classical"
            return httpx.Response(200, json={"topGames": [{"id": "abc123"}]})
        if request.url.path == "/game/export/abc123":
            return httpx.Response(200, text=pgn("abc123", 2300))
        raise AssertionError(request.url)

    return httpx.MockTransport(handle)


def test_explorer_fallback_is_cached(tmp_path: Path) -> None:
    calls: list[str] = []
    fetcher = Fetcher(httpx.Client(transport=explorer_transport(calls)), sleep=lambda s: None)
    board = board_after("e4 d6 d4 Nf6 Nc3 g6")
    with ModelStore(tmp_path / "m.sqlite") as store:
        found = find_model_games(store, board, fetcher)
        assert [(g.source, g.game_id, ply) for g, ply in found] == [("lichess", "abc123", 6)]
        assert calls == ["/lichess", "/game/export/abc123"]
        find_model_games(store, board, fetcher)
        assert len(calls) == 2  # served from the cache

        # A position the explorer knows nothing about is asked once per source.
        calls.clear()
        empty = board_after("a3")
        assert find_model_games(store, empty, None) == []
        assert calls == []


def test_explorer_failure_is_not_an_error(tmp_path: Path) -> None:
    calls: list[str] = []
    fetcher = Fetcher(
        httpx.Client(transport=explorer_transport(calls, status=503)),
        max_tries=1,
        sleep=lambda s: None,
    )
    with ModelStore(tmp_path / "m.sqlite") as store:
        assert find_model_games(store, board_after("e4 d6 d4 Nf6 Nc3 g6"), fetcher) == []
        # Not marked as looked up, so a later drill tries again.
        assert not store.looked_up(PIRC, "lichess")


def test_guess_steps_stop_after_our_moves() -> None:
    steps = guess_steps(game("x", 2000), 6, chess.BLACK, our_moves=3)
    assert [s.san for s in steps] == ["f4", "Bg7", "Nf3", "O-O", "Bd3", "Na6"]
    assert [s.ours for s in steps] == [False, True] * 3
    assert chess.Board(steps[0].fen).turn == chess.WHITE


class Scripted:
    def __init__(self, lines: dict[str, list[tuple[str, int]]], replies: dict[str, int]) -> None:
        self.lines = lines  # fen -> [(uci, cp)]
        self.replies = replies  # fen after a move -> cp for the side to move

    def analyse(self, board: chess.Board, depth: int = 14, multipv: int = 5) -> Analysis:
        fen = board.fen()
        if fen in self.lines:
            raw = self.lines[fen]
        else:
            raw = [(next(iter(board.legal_moves)).uci(), self.replies.get(fen, 0))]
        return Analysis(fen, depth, "fake", [Line(pv=[u], cp=cp) for u, cp in raw][:multipv])


def test_score_guess() -> None:
    board = board_after("e4 d6 d4 Nf6 Nc3 g6 f4")
    fen = board.fen()
    after_c6 = board.copy()
    after_c6.push_san("c6")
    fake = Scripted(
        {fen: [("f8g7", 50), ("c7c5", 35)]},
        {after_c6.fen(): 50},  # White, to move, is 50 up after ...c6: Black lost 100
    )
    assert score_guess(fake, fen, "f8g7", "f8g7", 30) == ("game", 0)
    assert score_guess(fake, fen, "c7c5", "f8g7", 30) == ("engine", 15)
    assert score_guess(fake, fen, "c7c6", "f8g7", 30) == ("miss", 0 + 100)
    assert score_guess(fake, fen, "a1a8", "f8g7", 30) == ("miss", None)


@pytest.fixture
def model_client(tmp_path: Path):
    from fastapi.testclient import TestClient

    from ingest import GameFilter, ingest
    from web.server import create_app
    from web.service import Service

    from .test_repertoire import SPEC, FakeEngine, pgn_games

    src = tmp_path / "g.pgn"
    src.write_text(pgn_games(SPEC), encoding="utf-8")
    db = tmp_path / "db.sqlite"
    ingest(src, db, GameFilter(1500, 1900))
    models = tmp_path / "models.sqlite"
    service = Service(
        db, tmp_path / "reps", tmp_path / "drill.sqlite", lambda: FakeEngine(), models_path=models
    )
    with TestClient(create_app(service)) as c:
        c.service = service
        c.models = models
        yield c
    service.db.close()


def built_cards(c, moves: tuple[str, ...] = ("e2e4", "d7d6")) -> list:
    from .test_web import wait_for

    r = c.post("/api/build", json={"name": "pirc", "color": "black", "moves": list(moves)})
    wait_for(c, r.json()["job"])
    with c.service.store() as store:
        return [store.get("pirc", k) for (k,) in store.conn.execute("SELECT key FROM cards")]


def game_through(card, extra: int = 12) -> tuple[ModelGame, int, int]:
    """A game that plays the card's line and move, then `extra` more plies."""
    board = chess.Board()
    for san in card.line:
        board.push_san(san)
    board.push_uci(card.uci)
    ply, key = board.ply(), position_key(board)
    for _ in range(extra):
        board.push(sorted(board.legal_moves, key=lambda m: m.uci())[0])
    moves = [m.uci() for m in board.move_stack]
    return ModelGame("dump", "x", "W", "B", 2200, 2200, "1-0", None, moves), key, ply


def test_model_game_endpoints(model_client) -> None:
    c = model_client
    card = next(cd for cd in built_cards(c) if cd.line[:2] == ["e4", "d6"])
    start = {"key": str(card.key)}
    assert c.post("/api/model/pirc/start", json=start).json() == {"found": False}
    g, key, ply = game_through(card)
    with ModelStore(c.models) as store:
        store.add(g, {key: ply})
    res = c.post("/api/model/pirc/start", json=start).json()
    assert res["found"] and res["orientation"] == "black"
    assert res["line"] == [*card.line, card.san]
    steps = res["steps"]
    assert not steps[0]["ours"] and steps[0]["dests"] is None
    assert steps[1]["ours"] and steps[1]["dests"]
    assert steps[0]["after"] == steps[1]["fen"]
    assert c.post("/api/model/pirc/start", json={"key": "1"}).status_code == 404

    s1 = steps[1]
    guess = c.post(
        "/api/model/guess", json={"fen": s1["fen"], "guess": s1["uci"], "game": s1["uci"]}
    ).json()
    assert guess == {"verdict": "game", "loss_cp": 0}
    other = next(f + t for f, ts in s1["dests"].items() for t in ts if f + t != s1["uci"])
    # FakeEngine rates every move 0.00, so any legal move is within the margin.
    guess = c.post(
        "/api/model/guess", json={"fen": s1["fen"], "guess": other, "game": s1["uci"]}
    ).json()
    assert guess["verdict"] == "engine"


def test_line_end_flag(model_client) -> None:
    c = model_client
    # Forcing 2...Nf6 gives a card with a reply after it (3.Nc3) and one
    # after 3.Nc3, where the sample DB runs out and the line ends.
    cards = built_cards(c, ("e2e4", "d7d6", "d2d4", "g8f6"))
    ends = [cd for cd in cards if cd.san != "Nf6"]
    middles = [cd for cd in cards if cd.san == "Nf6"]
    assert ends and middles
    for cd, expected in ((ends[0], True), (middles[0], False)):
        res = c.post("/api/drill/pirc/answer", json={"key": str(cd.key), "uci": cd.uci}).json()
        assert res["correct"] and res["line_end"] is expected


def test_models_json_roundtrip(tmp_path: Path) -> None:
    with ModelStore(tmp_path / "m.sqlite") as store:
        store.add(game("x", 2000), {PIRC: 6})
        row = store.conn.execute("SELECT moves FROM games").fetchone()
    assert json.loads(row[0])[:2] == ["e2e4", "d7d6"]
