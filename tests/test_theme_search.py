from __future__ import annotations

import time
from datetime import UTC, datetime
from pathlib import Path

import chess
import pytest
from fastapi.testclient import TestClient

from engine import Analysis, Line
from games.store import GameStore, StoredGame
from ingest import GameFilter, ingest
from themes.index import ThemeIndex, index_dump, index_mine, walk
from themes.search import search, vet
from web.server import create_app
from web.service import Service

from .test_intent import FakeProvider
from .test_repertoire import SPEC, pgn_games
from .test_themes import MAR_DEL_PLATA

# The same KID storm, reached by two different games, plus a quiet game.
KID_A = MAR_DEL_PLATA + " h3 h5"
KID_B = MAR_DEL_PLATA.replace("Bd2 Nf6", "Be3 Nf6") + " Rc1 h5"
QUIET = "e4 e5 Nf3 Nc6 Bb5 a6 Ba4 Nf6 O-O Be7 Re1 b5 Bb3 d6 c3 O-O h3 Nb8 d4 Nbd7"


def pgn_of(sans: str, white: str = "W", black: str = "B", result: str = "0-1") -> str:
    board = chess.Board()
    out = []
    for i, san in enumerate(sans.split()):
        if i % 2 == 0:
            out.append(f"{i // 2 + 1}.")
        out.append(san)
        board.push_san(san)
    return (
        f'[Event "Rated Rapid game"]\n[Site "https://lichess.org/{white}{black}"]\n'
        f'[White "{white}"]\n[Black "{black}"]\n[Result "{result}"]\n'
        f'[WhiteElo "1800"]\n[BlackElo "1750"]\n\n{" ".join(out)} {result}\n'
    )


def my_game(sans: str, gid: str, color: str = "black") -> StoredGame:
    return StoredGame(
        site="lichess",
        id=gid,
        username="me",
        color=color,
        opponent="opp",
        result="0-1",
        time_class="rapid",
        rated=True,
        played_at=datetime(2026, 12, 1, tzinfo=UTC),
        url=f"https://lichess.org/{gid}",
        pgn=pgn_of(sans, "opp", "me") if color == "black" else pgn_of(sans, "me", "opp"),
    )


def test_walk_records_openings_and_tags() -> None:
    board = chess.Board()
    moves = []
    for san in KID_A.split():
        move = board.parse_san(san)
        moves.append(move)
        board.push(move)
    passed, kept = walk(moves)
    assert "kid" in passed
    assert kept and all(mask for *_, mask in kept)
    # Kept positions thin out: far fewer than one per ply.
    assert len(kept) < len(moves) - 12


def test_index_and_search_prefers_my_games(tmp_path: Path) -> None:
    dump = tmp_path / "dump.pgn"
    dump.write_text(pgn_of(KID_B, "x", "y") + "\n" + pgn_of(QUIET, "q", "r"), encoding="utf-8")
    with ThemeIndex(tmp_path / "t.sqlite") as index, GameStore(tmp_path / "g.sqlite") as games:
        games.add([my_game(KID_A, "mine1")])
        assert index_mine(index, games) == 1
        assert index_mine(index, games) == 0  # incremental
        assert index_dump(index, dump) == 2
        assert index_dump(index, dump) == 0  # resumed at the end
        assert index.counts() == {"dump": 2, "mine": 1}

        found = search(index, ["pawn_storm_against"], "white", opening="kid")
        assert [c.source for c in found] == ["dump"]  # my game was as Black: not mine to answer
        assert found[0].shared == 0  # I never played the White side of this

        found = search(index, ["pawn_storm_for"], "black", opening="kid")
        assert found[0].source == "mine" and found[0].info["black"] == "me"
        assert found[1].source == "dump" and found[1].shared >= 20  # my line until 11.Be3
        assert len({c.game_id for c in found}) == len(found)  # one position per game
        assert search(index, ["pawn_storm_for"], "black", opening="ruy-lopez") == []


class ScriptedEngine:
    def __init__(self, cp: int = 50, gap: int = 10) -> None:
        self.cp, self.gap = cp, gap

    def analyse(self, board: chess.Board, depth: int = 16, multipv: int = 3) -> Analysis:
        moves = [m.uci() for m in board.legal_moves][:3]
        lines = [
            Line([moves[0]], self.cp),
            Line([moves[1]], self.cp - self.gap),
            Line([moves[2]], self.cp - 200),
        ]
        return Analysis(board.epd(), depth, "scripted", lines)


def test_vet_filters_and_tags(tmp_path: Path) -> None:
    with ThemeIndex(tmp_path / "t.sqlite") as index, GameStore(tmp_path / "g.sqlite") as games:
        games.add([my_game(KID_A, "m1")])
        index_mine(index, games)
        cands = search(index, ["pawn_storm_for"], "black")
    v = vet(ScriptedEngine(), cands, 5)
    assert v and len(v[0].accepted) == 2 and "tactic" not in v[0].tags
    v = vet(ScriptedEngine(gap=200), cands, 5)
    assert "tactic" in v[0].tags
    assert vet(ScriptedEngine(cp=900), cands, 5) == []


@pytest.fixture
def client(tmp_path: Path):
    pgn = tmp_path / "g.pgn"
    pgn.write_text(pgn_games(SPEC), encoding="utf-8")
    db = tmp_path / "db.sqlite"
    ingest(pgn, db, GameFilter(1500, 1900))
    games = tmp_path / "games.sqlite"
    with GameStore(games) as store:
        store.add([my_game(KID_A, "m1"), my_game(KID_B, "m2")])
    provider = FakeProvider(["Black's pawns roll forward; the knight belongs on f6."] * 10)
    service = Service(
        db,
        tmp_path / "reps",
        tmp_path / "drill.sqlite",
        lambda: ScriptedEngine(),
        notes_path=tmp_path / "coach.sqlite",
        games_path=games,
        provider_factory=lambda: provider,
    )
    with TestClient(create_app(service)) as c:
        c.service = service
        yield c
    service.db.close()


def wait(client: TestClient, job: str) -> dict:
    for _ in range(300):
        j = client.get(f"/api/jobs/{job}").json()
        if j["status"] != "running":
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_theme_session_end_to_end(client: TestClient, monkeypatch) -> None:
    import web.session_service as ss

    monkeypatch.setattr(ss, "NOTE_PAUSE", 0)
    spec = {
        "kind": "theme",
        "color": "black",
        "opening": "kid",
        "themes": ["pawn_storm_for"],
        "phase": "middlegame",
        "size": 5,
    }
    r = client.post("/api/sessions", json={"title": "KID storms", "spec": spec})
    assert r.status_code == 200, r.text
    sid = r.json()["session"]["id"]
    j = wait(client, r.json()["job"])
    assert j["status"] == "done", j
    assert j["result"]["from_your_games"] == 2

    pos = client.get(f"/api/sessions/{sid}/positions").json()["positions"]
    assert len(pos) == 2 and all(p["source"] == "mine" for p in pos)
    assert pos[0]["tags"][0]["id"] == "pawn_storm_for"

    s = client.get(f"/api/sessions/{sid}").json()
    nxt = client.get(f"/api/drill/{s['deck']}/next").json()
    card = nxt["card"]
    assert card["position"]["source"] == "mine" and card["orientation"] == "black"
    with client.service.store() as drill:
        real = drill.get(s["deck"], int(card["key"]))
    alt = real.accepted[0]
    res = client.post(f"/api/drill/{s['deck']}/answer", json={"key": card["key"], "uci": alt})
    assert res.json()["correct"]

    # Coach notes for the positions, then shown after an answer.
    j = wait(client, client.post(f"/api/sessions/{sid}/notes").json()["job"])
    assert j["status"] == "done" and j["result"]["written"] == 2
    res = client.post(f"/api/drill/{s['deck']}/answer", json={"key": card["key"], "uci": real.uci})
    assert res.json()["note"].startswith("Black's pawns")

    # A refill finds nothing new: both games are used.
    j = wait(client, client.post(f"/api/sessions/{sid}/rebuild").json()["job"])
    assert j["status"] == "error" and "no positions" in j["message"]
    prog = client.get(f"/api/sessions/{sid}").json()["progress"]
    assert prog["tags"][0]["tag"] in ("pawn_storm_for", "closed_center")
