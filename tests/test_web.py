from __future__ import annotations

from pathlib import Path

import chess
import pytest
from fastapi.testclient import TestClient

from ingest import GameFilter, ingest
from web.server import create_app
from web.service import Service, dests, first_our_move

from .test_repertoire import SPEC, FakeEngine, pgn_games


@pytest.fixture
def client(tmp_path: Path):
    pgn = tmp_path / "g.pgn"
    pgn.write_text(pgn_games(SPEC), encoding="utf-8")
    db = tmp_path / "db.sqlite"
    ingest(pgn, db, GameFilter(1500, 1900))
    service = Service(db, tmp_path / "reps", tmp_path / "drill.sqlite", lambda: FakeEngine())
    with TestClient(create_app(service)) as c:
        c.service = service
        yield c
    service.db.close()


def test_dests_include_castling_both_ways() -> None:
    board = chess.Board("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1")
    d = dests(board)
    assert {"g1", "h1", "c1", "a1"} <= set(d["e1"])


def test_first_our_move() -> None:
    assert first_our_move(["e2e4", "d7d6", "d2d4"], chess.BLACK) == 1
    assert first_our_move(["e2e4"], chess.WHITE) == 0
    with pytest.raises(ValueError):
        first_our_move(["e2e4"], chess.BLACK)


def test_position_endpoint(client: TestClient) -> None:
    r = client.get("/api/position", params={"moves": "e2e4"}).json()
    assert r["turn"] == "black" and r["san"] == ["e4"]
    assert r["games"] == 105
    assert r["moves"][0]["san"] == "c5"
    assert client.get("/api/position", params={"moves": "e2e5"}).status_code == 400


def test_build_then_drill(client: TestClient) -> None:
    r = client.post(
        "/api/build", json={"name": "pirc", "color": "black", "moves": ["e2e4", "d7d6"]}
    )
    job = r.json()["job"]
    for _ in range(200):
        j = client.get(f"/api/jobs/{job}").json()
        if j["status"] != "running":
            break
        import time

        time.sleep(0.05)
    assert j["status"] == "done", j

    state = client.get("/api/state").json()
    assert [rep["name"] for rep in state["repertoires"]] == ["pirc"]
    assert state["repertoires"][0]["prefix"] == ["e4", "d6"]

    nxt = client.get("/api/drill/pirc/next").json()
    assert not nxt["done"]
    card = nxt["card"]
    assert card["orientation"] == "black"
    assert isinstance(card["key"], str)  # 64-bit keys must not pass through JS numbers
    assert card["line"][:2] == ["e4", "d6"]
    assert card["last_move"] is not None and card["prev_fen"]

    wrong = next(
        f + t for f, ts in card["dests"].items() for t in ts if f + t != card_answer(client, card)
    )
    res = client.post("/api/drill/pirc/answer", json={"key": card["key"], "uci": wrong}).json()
    assert res["correct"] is False
    assert res["expected"]["uci"] == card_answer(client, card)


def card_answer(client: TestClient, card: dict) -> str:
    with client.service.store() as store:
        return store.get("pirc", int(card["key"])).uci


def test_build_validation(client: TestClient) -> None:
    bad = client.post("/api/build", json={"name": "a b", "color": "black", "moves": ["e2e4"]})
    assert bad.status_code == 400
    bad = client.post("/api/build", json={"name": "x", "color": "black", "moves": []})
    assert bad.status_code == 400


def test_gaps_endpoint(client: TestClient) -> None:
    r = client.post(
        "/api/build", json={"name": "pirc", "color": "black", "moves": ["e2e4", "d7d6"]}
    )
    wait_for(client, r.json()["job"])
    gaps = client.get("/api/gaps/pirc").json()["gaps"]
    assert gaps, "a 9-move tree over a tiny DB leaves pruned replies"
    reaches = [g["reach"] for g in gaps]
    assert reaches == sorted(reaches, reverse=True)
    assert gaps[0]["moves"][:2] == ["e2e4", "d7d6"]
    assert client.get("/api/gaps/nope").status_code == 404
    assert client.get("/api/gaps/..%2Fx").status_code == 404


def wait_for(client: TestClient, job: str) -> dict:
    import time

    for _ in range(200):
        j = client.get(f"/api/jobs/{job}").json()
        if j["status"] != "running":
            return j
        time.sleep(0.05)
    raise AssertionError("build did not finish")


def test_answer_includes_move_stats(client: TestClient) -> None:
    r = client.post(
        "/api/build", json={"name": "pirc", "color": "black", "moves": ["e2e4", "d7d6"]}
    )
    wait_for(client, r.json()["job"])
    card = client.get("/api/drill/pirc/next").json()["card"]
    res = client.post(
        "/api/drill/pirc/answer", json={"key": card["key"], "uci": card_answer(client, card)}
    ).json()
    assert res["correct"]
    st = res["stats"]
    assert set(st) == {"reason", "games", "score", "eval_cp", "trap_cp"}
    assert st["reason"] in {"practical", "engine", "forced"}
