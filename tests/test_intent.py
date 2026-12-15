from __future__ import annotations

import chess

from coach.explain import PositionFacts, build, explain
from coach.providers import ProviderError
from engine import Analysis, Line
from sessions.intent import keyword_parse, parse


class FakeProvider:
    name = "fake"
    model = "fake-1"

    def __init__(self, answers: list[str] | None = None, fail: bool = False) -> None:
        self.answers = list(answers or [])
        self.fail = fail
        self.prompts: list[str] = []

    def explain(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if self.fail:
            raise ProviderError("offline")
        return self.answers.pop(0) if self.answers else "{}"


def test_keywords_read_the_kid_example() -> None:
    p = keyword_parse(
        "help me practice responding to kingside pawn attacks in an indian game as black"
    )
    assert p.spec.kind == "theme" and p.spec.color == "black"
    assert p.spec.opening == "kid" and p.spec.themes == ["pawn_storm_against"]
    assert p.spec.phase == "middlegame"


def test_keywords_opening_and_facing() -> None:
    p = keyword_parse("Pirc vs e4, 1600-1900 rapid")
    assert (p.spec.kind, p.spec.color, p.spec.opening) == ("opening", "black", "pirc")
    assert p.spec.time_classes == ["rapid"]
    # Facing an opening means playing the other side.
    assert keyword_parse("how do I beat the Sicilian").spec.color == "white"
    assert keyword_parse("attacking with a pawn storm as white").spec.themes == ["pawn_storm_for"]
    assert keyword_parse("something vague").notes


def test_model_fills_and_overrides_with_valid_fields_only() -> None:
    answer = (
        'Sure: {"kind": "theme", "color": "black", "opening": "kid", '
        '"themes": ["pawn_storm_against", "bogus"], "phase": "middlegame", "time_classes": []}'
    )
    provider = FakeProvider([answer])
    p = parse("kingside attacks in my KID", provider)
    assert p.source == "model"
    assert p.spec.opening == "kid" and p.spec.themes == ["pawn_storm_against"]
    assert p.spec.moves[:2] == ["d2d4", "g8f6"]
    assert "kid (King's Indian Defence)" in provider.prompts[0]


def test_model_failure_falls_back_to_keywords() -> None:
    p = parse("Pirc as black", FakeProvider(fail=True))
    assert p.source == "keywords" and p.spec.opening == "pirc"
    p = parse("Pirc as black", FakeProvider(["no json here"]))
    assert p.source == "keywords"


def _facts(answer: str | None = None) -> PositionFacts:
    board = chess.Board()
    for san in "e4 d6 d4 Nf6 Nc3 g6".split():
        board.push_san(san)
    analysis = Analysis(
        board.epd(), 18, "fake", [Line(["f2f4", "f8g7"], 40), Line(["g1f3", "f8g7"], 30)]
    )
    return PositionFacts(
        board=board,
        line="e4 d6 d4 Nf6 Nc3 g6".split(),
        analysis=analysis,
        tags=[],
        goal="Pirc, as White",
        answer=answer,
    )


def test_position_prompt_is_grounded_and_validated() -> None:
    prompt = build(_facts())
    assert "4.f4 Bg7" in prompt.text and "Pirc, as White" in prompt.text
    ok = explain(FakeProvider(["White grabs space with 4.f4 and plans e5."]), prompt)
    assert ok and "4.f4" in ok
    # An invented move twice in a row: dropped.
    bad = FakeProvider(["White plays 4.Bxf7+ winning.", "Still 4.Bxf7+."])
    assert explain(bad, prompt) is None and len(bad.prompts) == 2
    # The retry tells the model what went wrong.
    assert "Bxf7" in bad.prompts[1]


def test_answer_prompt_names_the_move() -> None:
    prompt = build(_facts(answer="f2f4"))
    assert "must find: 4.f4" in prompt.text
