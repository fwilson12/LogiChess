from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from games.store import GameStore
from ingest import GameFilter, ingest
from web.server import create_app
from web.service import Service

from .test_games import game
from .test_intent import FakeProvider
from .test_repertoire import SPEC, FakeEngine, pgn_games


@pytest.fixture
def client(tmp_path: Path):
    pgn = tmp_path / "g.pgn"
    pgn.write_text(pgn_games(SPEC), encoding="utf-8")
    db = tmp_path / "db.sqlite"
    ingest(pgn, db, GameFilter(1500, 1900))
    games = tmp_path / "games.sqlite"
    with GameStore(games) as store:
        store.add([game("1. e4 d6 2. d4 Nf6", "g1")])
    provider = FakeProvider(["White wants e5; Black answers with ...c5 ideas." for _ in range(5)])
    service = Service(
        db,
        tmp_path / "reps",
        tmp_path / "drill.sqlite",
        lambda: FakeEngine(),
        notes_path=tmp_path / "coach.sqlite",
        games_path=games,
        provider_factory=lambda: provider,
    )
    with TestClient(create_app(service)) as c:
        c.service = service
        c.provider = provider
        yield c
    service.db.close()


def wait(client: TestClient, job: str) -> dict:
    for _ in range(300):
        j = client.get(f"/api/jobs/{job}").json()
        if j["status"] != "running":
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_vocab(client: TestClient) -> None:
    v = client.get("/api/vocab").json()
    assert any(o["id"] == "kid" for o in v["openings"])
    assert all(t["id"] != "tactic" for t in v["themes"])


def test_opening_session_lifecycle(client: TestClient) -> None:
    r = client.post(
        "/api/sessions",
        json={
            "title": "My Pirc",
            "spec": {"kind": "opening", "color": "black", "moves": ["e2e4", "d7d6"]},
        },
    )
    assert r.status_code == 200, r.text
    sid = r.json()["session"]["id"]
    assert sid == "my-pirc"
    assert wait(client, r.json()["job"])["status"] == "done"

    s = client.get(f"/api/sessions/{sid}").json()
    assert s["status"] == "ready" and s["progress"]["total"] > 0
    assert [e["kind"] for e in s["events"]][:2] == ["built", "created"]
    listed = client.get("/api/sessions").json()["sessions"]
    assert [x["id"] for x in listed] == [sid]

    # The deck drills like any repertoire.
    nxt = client.get(f"/api/drill/{s['deck']}/next").json()
    assert not nxt["done"]

    # Preferred lines and context.
    s = client.post(
        f"/api/sessions/{sid}/preferred", json={"moves": ["e2e4", "d7d6", "d2d4", "g8f6"]}
    ).json()
    assert s["spec"]["preferred"] == [["e4", "d6", "d4", "Nf6"]]
    s = client.post(
        f"/api/sessions/{sid}/preferred",
        json={"moves": ["e2e4", "d7d6", "d2d4", "g8f6", "b1c3", "g7g6"]},
    ).json()
    assert s["spec"]["preferred"] == [["e4", "d6", "d4", "Nf6", "Nc3", "g6"]]
    s = client.patch(f"/api/sessions/{sid}", json={"context": "I like ...c6 setups"}).json()
    assert s["context"] == "I like ...c6 setups"
    s = client.delete(f"/api/sessions/{sid}/preferred/0").json()
    assert s["spec"]["preferred"] == []

    r = client.post(f"/api/sessions/{sid}/rebuild")
    assert wait(client, r.json()["job"])["status"] == "done"
    assert client.get("/api/sessions/nope").status_code == 404


def test_session_validation(client: TestClient) -> None:
    r = client.post("/api/sessions", json={"spec": {"kind": "opening", "color": "black"}})
    assert r.status_code == 400
    r = client.post("/api/sessions", json={"spec": {"kind": "theme", "themes": []}})
    assert r.status_code == 400


def test_old_build_route_makes_a_session(client: TestClient) -> None:
    r = client.post(
        "/api/build", json={"name": "pirc", "color": "black", "moves": ["e2e4", "d7d6"]}
    )
    assert wait(client, r.json()["job"])["status"] == "done"
    s = client.get("/api/sessions/pirc").json()
    assert s["deck"] == "pirc" and s["spec"]["opening"] is None


def test_explore_engine_and_explain(client: TestClient) -> None:
    e = client.get("/api/explore", params={"moves": "e2e4"}).json()
    assert e["moves"][0]["san"] == "c5" and e["opening"] is None
    assert e["mine"]["games"] == 1 and e["mine"]["moves"][0]["san"] == "d6"
    assert e["explanation"] is None and isinstance(e["key"], str)

    lines = client.get("/api/engine", params={"moves": "e2e4"}).json()
    assert lines["lines"] and lines["lines"][0]["pv"].startswith("1...")

    first = client.post("/api/explain", json={"moves": ["e2e4"]}).json()
    assert first["text"] and not first["cached"]
    again = client.post("/api/explain", json={"moves": ["e2e4"]}).json()
    assert again["cached"] and len(client.provider.prompts) == 1
    e = client.get("/api/explore", params={"moves": "e2e4"}).json()
    assert e["explanation"] == first["text"]


def test_parse_endpoint_without_model(client: TestClient) -> None:
    r = client.post("/api/parse", json={"text": "Pirc as black", "use_model": False}).json()
    assert r["spec"]["opening"] == "pirc" and r["source"] == "keywords"
    assert "Pirc Defence" in r["summary"]
