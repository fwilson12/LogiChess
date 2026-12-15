from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import chess
import fsrs
import pytest

from drill import DrillStore
from repertoire import Builder, save
from sessions import openings
from sessions.manager import adopt_repertoires, build_args, build_opening, progress
from sessions.spec import SessionSpec
from sessions.store import SessionPosition, SessionStore, slugify

from .test_repertoire import SPEC, FakeEngine, make_db


def test_catalog_lines_are_legal_and_ids_unique() -> None:
    ids = [o.id for o in openings.CATALOG]
    assert len(ids) == len(set(ids))
    for o in openings.CATALOG:
        assert o.uci(), o.id
        assert o.color in ("white", "black")


def test_find_prefers_longest_alias() -> None:
    assert [o.id for o in openings.find("Kings Indian Attack as white")] == ["kia"]
    assert [o.id for o in openings.find("the King's Indian Defense")] == ["kid"]
    assert [o.id for o in openings.find("pirc vs e4, austrian attack")] == ["pirc", "austrian"]
    found = [o.id for o in openings.find("kingside pawn attacks in an indian game as black")]
    assert found == ["kid"]
    assert openings.find("nothing here") == []


def test_identify_by_prefix_and_transposition() -> None:
    b = chess.Board()
    for san in "d4 Nf6 c4 g6 Nc3 Bg7 e4 d6 Nf3 O-O".split():
        b.push_san(san)
    assert openings.identify(b).id == "kid"
    # Pirc reached by a different order still identifies by position.
    b = chess.Board()
    for san in "d4 d6 e4 Nf6 Nc3 g6".split():
        b.push_san(san)
    assert openings.identify(b).id == "pirc"


def test_spec_drops_invalid_fields() -> None:
    spec = SessionSpec.from_dict(
        {
            "kind": "theme",
            "color": "purple",
            "opening": "kid",
            "themes": ["pawn_storm_against", "made_up"],
            "preferred": [["e4", "d6"], ["e4", "Ke7"], "junk"],
            "time_classes": ["rapid", "hyperbullet"],
            "size": 9999,
        }
    )
    assert spec.kind == "theme" and spec.color == "black"
    assert spec.moves == openings.BY_ID["kid"].uci()
    assert spec.themes == ["pawn_storm_against"]
    assert spec.preferred == [["e4", "d6"]]
    assert spec.time_classes == ["rapid"]
    assert spec.size == 200
    assert "King's Indian Defence" in spec.summary()
    assert SessionSpec.from_json(spec.to_json()) == spec


def test_spec_rejects_illegal_moves() -> None:
    assert SessionSpec.from_dict({"moves": ["e2e4", "e2e4"]}).moves == []


def test_store_roundtrip(tmp_path: Path) -> None:
    with SessionStore(tmp_path / "s.sqlite") as store:
        s = store.create("Pirc vs e4!", SessionSpec(opening="pirc"))
        assert s.id == "pirc-vs-e4" and s.deck == s.id
        assert store.create("Pirc vs e4!", SessionSpec()).id == "pirc-vs-e4-2"
        store.update(s.id, context="I like 4.f4 lines", status="building")
        got = store.get(s.id)
        assert got.context == "I like 4.f4 lines" and got.status == "building"
        assert [e[1] for e in store.events(s.id)] == ["created"]
        pos = SessionPosition(
            s.id,
            42,
            chess.STARTING_FEN,
            "mine",
            None,
            [],
            ["tactic"],
            10,
            "e2e4",
            ["e2e4", "d2d4"],
            [],
            {},
        )
        assert store.add_positions([pos, pos]) == 1
        assert store.position(s.id, 42).accepted == ["e2e4", "d2d4"]
        store.delete(s.id)
        assert store.get(s.id) is None and store.positions(s.id) == []
    assert slugify("  ") == "session"


def test_set_cards_accepts_alternatives(tmp_path: Path) -> None:
    with DrillStore(tmp_path / "d.sqlite") as drill:
        added, _ = drill.set_cards(
            "s-x", [(7, chess.STARTING_FEN, "e2e4", "e4", [], 1.0, ["e2e4", "d2d4"])]
        )
        assert added == 1
        card = drill.get("s-x", 7)
        assert card.accepted == ("d2d4",) and card.source == "session"
        ok, _ = drill.answer("s-x", 7, "d2d4")
        assert ok
        ok, _ = drill.answer("s-x", 7, "g1f3")
        assert not ok
        # Same answer again: kept, history intact.
        assert drill.set_cards("s-x", [(7, chess.STARTING_FEN, "e2e4", "e4", [], 1.0, [])]) == (
            0,
            0,
        )
        assert not drill.get("s-x", 7).is_new


def test_progress_counts_first_try_per_day(tmp_path: Path) -> None:
    now = datetime(2026, 12, 10, 12, tzinfo=UTC)
    with DrillStore(tmp_path / "d.sqlite") as drill:
        drill.set_cards(
            "deck",
            [(k, chess.STARTING_FEN, "e2e4", "e4", [], 1.0, []) for k in (1, 2)],
        )
        drill.review("deck", 1, fsrs.Rating.Again, now)
        drill.review("deck", 1, fsrs.Rating.Good, now + timedelta(minutes=5))
        drill.review("deck", 2, fsrs.Rating.Good, now)
        p = drill.progress("deck", now + timedelta(hours=1))
        assert p["reviews"] == 3 and p["accuracy"] == 0.5
        assert drill.misses("deck") == {1: (1, 2), 2: (0, 1)}


def test_build_args_force_preferred_lines() -> None:
    spec = SessionSpec(
        color="black",
        moves=[m for m in openings.BY_ID["pirc"].uci()],
        preferred=[
            ["e4", "d6", "d4", "Nf6", "Nc3", "g6", "f4", "Bg7"],
            ["e4", "e5"],  # disagrees with ...d6: dropped
            ["e4", "d6", "d4", "Nf6", "Bd3", "e5"],
        ],
    )
    color, prefix, force = build_args(spec)
    assert color == chess.BLACK and prefix == ["e4", "d6"]
    assert force[0] == ["e4", "d6", "d4", "Nf6", "Nc3", "g6"]
    assert ["e4", "e5"] not in force
    assert ["e4", "d6", "d4", "Nf6", "Bd3", "e5"] in force


def test_build_opening_and_adopt(tmp_path: Path) -> None:
    db = make_db(tmp_path, SPEC)
    reps = tmp_path / "reps"
    with SessionStore(tmp_path / "s.sqlite") as store, DrillStore(tmp_path / "d.sqlite") as drill:
        s = store.create("pirc", SessionSpec(color="black", moves=["e2e4", "d7d6"]))
        result = build_opening(s, db, FakeEngine(), reps, drill)
        assert result["moves"] > 0 and (reps / "pirc.json").exists()
        assert drill.stats("pirc")["total"] == result["moves"]
        p = progress(s, drill, store)
        assert p["total"] == result["moves"] and p["weakest"] == []

        # A repertoire built from the CLI becomes a session on adoption.
        other = Builder(db, FakeEngine()).build("cli-rep", chess.BLACK, ["e4", "c5"])
        save(other, reps)
        assert adopt_repertoires(store, reps) == ["cli-rep"]
        adopted = store.get("cli-rep")
        assert adopted.deck == "cli-rep" and adopted.spec.opening == "sicilian"
        assert adopt_repertoires(store, reps) == []
    db.close()


@pytest.mark.parametrize("text", ["", "   "])
def test_slugify_empty(text: str) -> None:
    assert slugify(text) == "session"
