from __future__ import annotations

import random
import time
from pathlib import Path

import chess
import pytest
from fastapi.testclient import TestClient

from coach.explain import bad_moves, build_review
from engine import Analysis, Line
from play.opponent import EngineOpponent, MaiaOpponent
from play.review import review, summary
from play.store import PlayStore
from web.server import create_app
from web.service import Service

from .test_intent import FakeProvider

VALUES = {chess.PAWN: 100, chess.KNIGHT: 300, chess.BISHOP: 300, chess.ROOK: 500, chess.QUEEN: 900}


def material(board: chess.Board, color: chess.Color) -> int:
    return sum(
        VALUES.get(p.piece_type, 0) * (1 if p.color == color else -1)
        for p in board.piece_map().values()
    )


class MaterialEngine:
    """Two-ply material search: each move scored by the material left after
    the opponent's best answer. Enough to see a hung queen."""

    def analyse(self, board: chess.Board, depth: int = 14, multipv: int = 1) -> Analysis:
        us = board.turn
        lines = []
        for move in board.legal_moves:
            board.push(move)
            if board.is_checkmate():
                cp = 10000
            else:
                worst = material(board, us)
                for reply in board.legal_moves:
                    board.push(reply)
                    worst = min(worst, material(board, us))
                    board.pop()
                cp = worst
            board.pop()
            lines.append(Line(pv=[move.uci()], cp=cp))
        lines.sort(key=lambda x: -x.cp)
        return Analysis(epd=board.epd(), depth=depth, engine="material", lines=lines[:multipv])


class ScriptedPolicy:
    def __init__(self, policy: dict[str, float]) -> None:
        self.policy = policy

    def predict(self, board: chess.Board) -> dict[str, float]:
        return {u: p for u, p in self.policy.items() if chess.Move.from_uci(u) in board.legal_moves}


# White to move with queen and rook against rook: Qd7+?? hangs the queen to Rxd7.
START = "3rk3/8/8/8/8/8/3Q4/R3K3 w - - 0 30"


def test_review_marks_a_hung_queen() -> None:
    moves = ["d2d7", "d8d7", "a1a8", "d7d8"]
    out = review(MaterialEngine(), START, moves, chess.WHITE, depth=2)
    first = out[0]
    assert first.ours and first.san == "Qd7+" and first.mark == "??"
    assert first.loss >= 800
    assert first.best_uci is not None and first.best_uci != "d2d7"
    assert out[1].ours is False and out[1].loss == 0
    s = summary(out)
    assert s["blunders"] == 1 and s["moves"] == 2


def test_review_prompt_lists_only_game_and_engine_moves() -> None:
    moves = ["d2d7", "d8d7", "a1a8", "d7d8"]
    entries = [m.to_dict() for m in review(MaterialEngine(), START, moves, chess.WHITE)]
    prompt = build_review(START, entries, chess.WHITE, "*", goal="convert extra material")
    assert "30.Qd7+" in prompt.text and "Training goal" in prompt.text
    assert not bad_moves("30.Qd7+ lost; 30.Ra8+ was better.", prompt.allowed)
    assert bad_moves("30.Nf3 was the move.", prompt.allowed)


def test_maia_opponent_drops_unlikely_moves() -> None:
    board = chess.Board()
    opp = MaiaOpponent(
        ScriptedPolicy({"e2e4": 0.6, "d2d4": 0.38, "g2g4": 0.02}), rng=random.Random(1)
    )
    seen = {opp.move(board).uci() for _ in range(200)}
    assert seen == {"e2e4", "d2d4"}


def test_maia_opponent_without_policy_still_moves() -> None:
    opp = MaiaOpponent(ScriptedPolicy({}), rng=random.Random(1))
    board = chess.Board()
    assert opp.move(board) in board.legal_moves


def test_engine_opponent_keeps_the_queen() -> None:
    board = chess.Board("3rk3/8/8/8/8/8/3q4/R3K3 b - - 0 30")
    opp = EngineOpponent(MaterialEngine(), rng=random.Random(3))
    for _ in range(20):
        move = opp.move(board)
        board.push(move)
        assert material(board, chess.BLACK) >= 0  # never Qd1+?? style giveaways
        board.pop()


def test_store_round_trip(tmp_path: Path) -> None:
    with PlayStore(tmp_path / "p.sqlite") as store:
        p = store.create(START, ["e4"], "white", "Maia 1700", "s1")
        store.update(p.id, moves=["d2d7"], status="over", result="*")
        got = store.get(p.id)
        assert got is not None and got.moves == ["d2d7"] and got.board().turn == chess.BLACK
        assert [x.id for x in store.for_session("s1")] == [p.id]
        with pytest.raises(ValueError):
            store.update(p.id, start_fen="x")


# -- web --------------------------------------------------------------------


@pytest.fixture
def client(tmp_path: Path):
    provider = FakeProvider(["30.Qd7+ gave the queen away; keep it and trade rooks first."])
    service = Service(
        None,
        tmp_path / "reps",
        tmp_path / "drill.sqlite",
        lambda: MaterialEngine(),
        provider_factory=lambda: provider,
        # The opponent always takes the queen when it can, else plays the first move.
        opponent_factory=lambda: MaiaOpponent(
            ScriptedPolicy({"d8d7": 1.0, "e8f7": 0.5, "d7d8": 1.0}), name="Maia test"
        ),
    )
    with TestClient(create_app(service)) as c:
        c.service = service
        yield c


def wait(client: TestClient, job: str) -> dict:
    for _ in range(300):
        j = client.get(f"/api/jobs/{job}").json()
        if j["status"] != "running":
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_play_out_review_and_drill(client: TestClient) -> None:
    r = client.post(
        "/api/sessions",
        json={
            "title": "Endgames",
            "spec": {"kind": "theme", "color": "white", "themes": ["tactic"]},
        },
    )
    assert r.status_code == 200, r.text
    sid = r.json()["session"]["id"]
    deck = r.json()["session"]["deck"]

    g = client.post("/api/play", json={"fen": START, "session": sid}).json()
    assert g["orientation"] == "white" and g["opponent"] == "Maia test"
    assert "d2d7" in [f"d2{d}" for d in g["dests"]["d2"]]
    bad = client.post(f"/api/play/{g['id']}/move", json={"uci": "d2h7"})
    assert bad.status_code == 400

    g = client.post(f"/api/play/{g['id']}/move", json={"uci": "d2d7"}).json()
    assert g["sans"] == ["Qd7+", "Rxd7"] and g["turn"] == "white"
    g = client.post(f"/api/play/{g['id']}/move", json={"uci": "a1a8"}).json()
    assert g["sans"][-2:] == ["Ra8+", "Rd8"]

    job = client.post(f"/api/play/{g['id']}/finish").json()["job"]
    done = wait(client, job)
    assert done["status"] == "done", done
    assert done["result"]["blunders"] == 1 and done["result"]["drilled"] >= 1

    g = client.get(f"/api/play/{g['id']}").json()
    assert g["status"] == "reviewed" and g["review"][0]["mark"] == "??"
    assert g["coach"] and "Qd7+" in g["coach"]

    with client.service.store() as drill:
        cards = drill.cards(deck)
    assert any(c.fen == START for c in cards)
    positions = client.get(f"/api/sessions/{sid}/positions").json()["positions"]
    assert any(p["source"] == "playout" for p in positions)
    listed = client.get(f"/api/sessions/{sid}/playouts").json()["playouts"]
    assert listed[0]["summary"]["blunders"] == 1


def test_play_from_moves_and_errors(client: TestClient) -> None:
    g = client.post("/api/play", json={"moves": ["e2e4"]}).json()
    # Black to move after 1.e4, so the user plays Black and nothing moves yet.
    assert g["orientation"] == "black" and g["start_line"] == ["e4"] and g["sans"] == []
    assert client.post("/api/play", json={"fen": "not a fen"}).status_code == 400
    assert client.post("/api/play", json={"fen": START, "session": "nope"}).status_code == 404
    assert client.post(f"/api/play/{g['id']}/finish").status_code == 400  # no moves yet
    assert client.get("/api/play/missing").status_code == 404
