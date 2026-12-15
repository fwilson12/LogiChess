from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import chess
import fsrs
import pytest

from drill import DrillStore, iter_prompts
from repertoire import Repertoire, RepNode, Settings

T0 = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
DAY0 = datetime(2026, 12, 15, 0, 0, tzinfo=UTC)


def ours(san: str, uci: str, *children: RepNode) -> RepNode:
    return RepNode(uci, san, True, 0, None, None, children=list(children))


def theirs(san: str, uci: str, freq: float, *children: RepNode) -> RepNode:
    return RepNode(uci, san, False, 0, None, freq, children=list(children))


def pirc(nf6_reply: str = "g8f6") -> Repertoire:
    # 1.e4 d6 2.d4 (70%) Nf6 3.Nc3 (80%) g6 | 3.Bd3 (20%) e5 ; 2.Nf3 (30%) Nf6
    tree = [
        theirs(
            "d4",
            "d2d4",
            0.7,
            ours(
                "Nf6",
                nf6_reply,
                theirs("Nc3", "b1c3", 0.8, ours("g6", "g7g6")),
                theirs("Bd3", "f1d3", 0.2, ours("e5", "e7e5")),
            ),
        ),
        theirs("Nf3", "g1f3", 0.3, ours("Nf6", "g8f6")),
    ]
    return Repertoire("pirc", chess.BLACK, ["e4", "d6"], Settings(), tree)


@pytest.fixture
def store(tmp_path: Path):
    s = DrillStore(tmp_path / "drill.sqlite", fsrs.Scheduler(enable_fuzzing=False))
    yield s
    s.close()


def test_prompts_and_weights() -> None:
    prompts = {(" ".join(p.line), p.san): p.weight for p in iter_prompts(pirc())}
    assert prompts == {
        ("e4 d6 d4", "Nf6"): pytest.approx(0.7),
        ("e4 d6 d4 Nf6 Nc3", "g6"): pytest.approx(0.56),
        ("e4 d6 d4 Nf6 Bd3", "e5"): pytest.approx(0.14),
        ("e4 d6 Nf3", "Nf6"): pytest.approx(0.3),
    }


def test_new_cards_capped_and_most_common_first(store: DrillStore) -> None:
    assert store.sync(pirc()) == (4, 0, 0)
    q = store.queue("pirc", now=T0, new_per_day=2, day_start=DAY0)
    assert [c.san for c in q] == ["Nf6", "g6"]  # weights 0.7, 0.56
    assert all(c.is_new for c in q)

    for c in q:
        store.answer("pirc", c.key, c.uci, now=T0)
    # Today's allowance is used up; the two cards are in learning, not due yet.
    assert store.queue("pirc", now=T0 + timedelta(seconds=1), new_per_day=2, day_start=DAY0) == []
    # Next day: two more new cards plus anything due.
    tomorrow = DAY0 + timedelta(days=1)
    q2 = store.queue("pirc", now=tomorrow + timedelta(hours=9), new_per_day=2, day_start=tomorrow)
    new_sans = [c.san for c in q2 if c.is_new]
    assert new_sans == ["Nf6", "e5"]  # the 2.Nf3 Nf6 card (0.3), then 0.14


def test_wrong_answer_comes_back_sooner(store: DrillStore) -> None:
    store.sync(pirc())
    nf6, g6 = store.queue("pirc", now=T0, new_per_day=2, day_start=DAY0)
    ok, right = store.answer("pirc", nf6.key, "g8f6", now=T0)
    bad, wrong = store.answer("pirc", g6.key, "e7e5", now=T0)
    assert ok and not bad
    assert wrong.due < right.due
    played = store.conn.execute("SELECT played FROM reviews WHERE key = ?", (g6.key,)).fetchone()[0]
    assert played == "e7e5"


def test_castling_as_king_takes_rook(store: DrillStore) -> None:
    rep = Repertoire(
        "c",
        chess.WHITE,
        ["e4", "e5", "Nf3", "Nc6", "Bc4", "Bc5"],
        Settings(),
        [ours("O-O", "e1g1")],
    )
    store.sync(rep)
    [card] = store.queue("c", now=T0, day_start=DAY0)
    correct, _ = store.answer("c", card.key, "e1h1", now=T0)
    assert correct


def test_sync_resets_changed_answer(store: DrillStore) -> None:
    store.sync(pirc())
    [nf6] = store.queue("pirc", now=T0, new_per_day=1, day_start=DAY0)
    store.review("pirc", nf6.key, fsrs.Rating.Good, now=T0)
    assert not store.get("pirc", nf6.key).is_new

    # The repertoire now answers 2.d4 with ...g6 instead: history no longer applies.
    changed = pirc(nf6_reply="g7g6")
    changed.children[0].children[0].san = "g6"
    changed.children[0].children[0].children = []  # old follow-ups no longer apply
    added, n_changed, removed = store.sync(changed)
    assert (added, n_changed, removed) == (0, 1, 2)
    card = store.get("pirc", nf6.key)
    assert card.is_new and card.san == "g6"

    # Dropping a line removes its cards.
    changed.children.pop()
    assert store.sync(changed) == (0, 0, 1)


def test_stats(store: DrillStore) -> None:
    store.sync(pirc())
    assert store.stats("pirc", now=T0) == {"total": 4, "new": 4, "due": 0}
    [c] = store.queue("pirc", now=T0, new_per_day=1, day_start=DAY0)
    store.answer("pirc", c.key, c.uci, now=T0)
    assert store.stats("pirc", now=T0 + timedelta(days=1))["due"] == 1
    assert store.due_within("pirc", 7, now=T0) == 1
