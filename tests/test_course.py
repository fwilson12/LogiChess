from __future__ import annotations

import json

import chess
from fastapi.testclient import TestClient

from coach.explain import parse_line_notes
from repertoire import Builder, Settings
from sessions.course import fact, lines

from .test_repertoire import AFTER_E4, SPEC, FakeEngine, make_db
from .test_session_web import client, wait  # noqa: F401  (fixture)


def test_lines_cut_the_tree_likeliest_first(tmp_path) -> None:
    with make_db(tmp_path, SPEC) as db:
        rep = Builder(db, FakeEngine(AFTER_E4), Settings(max_our_moves=2, min_reply_games=1)).build(
            "pirc", chess.BLACK, ["e4"]
        )
    found = lines(rep)
    assert found[0].name == "Main line"
    assert found[0].sans()[:3] == ["e4", "d6", "d4"]
    assert found[0].reach >= found[-1].reach
    assert found[0].moves[0].reason == "start" and not found[0].moves[0].ours
    # A sideline is named by the move where it leaves the main line.
    assert found[1].name == "2.Nf3" and found[1].branch == 2
    assert len({line.id for line in found}) == len(found)
    ours = found[0].ours
    assert ours and all(m.ours for m in ours)
    assert "games" in fact(found[0].moves[1], chess.BLACK)


def test_parse_line_notes_pads_and_trims() -> None:
    raw = 'Sure: {"intro": "Fianchetto.", "notes": ["a", "b", "c"]}'
    assert parse_line_notes(raw, 2) == {"intro": "Fianchetto.", "notes": ["a", "b"]}
    assert parse_line_notes(raw, 4)["notes"] == ["a", "b", "c", ""]
    assert parse_line_notes("no json", 2) is None


def test_course_flow(client: TestClient) -> None:  # noqa: F811
    r = client.post(
        "/api/sessions",
        json={
            "title": "Pirc",
            "spec": {"kind": "opening", "color": "black", "moves": ["e2e4", "d7d6"]},
        },
    )
    sid = r.json()["session"]["id"]
    assert wait(client, r.json()["job"])["status"] == "done"

    course = client.get(f"/api/sessions/{sid}/course").json()
    assert course["lines"][0]["name"] == "Main line"
    first = course["next"]
    assert first == course["lines"][0]["id"] and course["lines"][0]["status"] == "new"

    line = client.get(f"/api/sessions/{sid}/course/{first}").json()
    assert line["orientation"] == "black" and line["coach"] == "none"
    ours = [m for m in line["moves"] if m["ours"] and m["reason"] != "start"]
    assert ours and all(m["dests"] and m["fact"] for m in ours)

    # The coach writes one note per move; the answer is checked like any other.
    n = len(line["moves"])
    client.provider.answers[:] = [
        json.dumps({"intro": "Black fianchettoes and hits the centre later.", "notes": ["x"] * n})
    ]
    job = client.post(f"/api/sessions/{sid}/course/{first}/notes").json()["job"]
    assert wait(client, job)["status"] == "done"
    line = client.get(f"/api/sessions/{sid}/course/{first}").json()
    assert line["coach"] == "ready" and line["intro"].startswith("Black")
    assert all(m["note"] == "x" for m in line["moves"])

    client.post(f"/api/sessions/{sid}/course/{first}/watched")
    # Each move answers its drill card, then the play-through is recorded.
    for m in ours:
        res = client.post(f"/api/drill/{sid}/answer", json={"key": m["key"], "uci": m["uci"]})
        assert res.json()["correct"]
    course = client.post(f"/api/sessions/{sid}/course/{first}/played", json={"mistakes": 0}).json()
    done = next(x for x in course["lines"] if x["id"] == first)
    assert done["status"] == "learned" and done["clean"] == 1
    assert course["next"] != first


def test_course_rejects_theme_sessions(client: TestClient) -> None:  # noqa: F811
    r = client.post(
        "/api/sessions", json={"title": "T", "spec": {"kind": "theme", "themes": ["iqp_us"]}}
    )
    sid = r.json()["session"]["id"]
    assert client.get(f"/api/sessions/{sid}/course").status_code == 400
