from __future__ import annotations

import subprocess
from pathlib import Path

import chess
import pytest

from coach.precompute import run
from coach.prompts import branch_points, build_prompt
from coach.providers import ClaudeCliProvider, ProviderError, get_provider
from coach.store import NoteStore
from coach.validate import AllowedMoves, bad_moves, mentioned_moves

from .test_drill import pirc
from .test_repertoire import FakeEngine


def test_mentioned_moves_skips_bare_squares() -> None:
    text = (
        "After 3.Nc3 Black plays ...g6 and later O-O. The e5 square matters; "
        "exd5 opens the c-file, and 6...c5 hits d4. Avoid Bxf7+? Engine: e2e4."
    )
    assert sorted(mentioned_moves(text)) == sorted(
        ["Nc3", "O-O", "exd5", "Bxf7", "g6", "c5", "e2e4"]
    )


def test_bad_moves_against_positions() -> None:
    board = chess.Board()
    allowed = AllowedMoves.build([board], sans=["Nf6"])
    assert bad_moves("1.e4 or 1.Nf3, and later ...Nf6", allowed) == []
    assert bad_moves("1.e4 then 2.Bc4 and Qh5", allowed) == ["Bc4", "Qh5"]
    assert bad_moves("e2e4 is fine, e2e5 is not", allowed) == ["e2e5"]


def test_branch_points_order_and_reasons() -> None:
    points = branch_points(pirc())
    summary = [(p.node.san, p.reasons) for p in points]
    assert summary == [
        ("Nf6", ["several replies"]),  # 2.d4 Nf6, two kept replies
        ("g6", ["pawn structure"]),
        ("e5", ["pawn structure"]),
    ]  # 2.Nf3 Nf6 is neither, so it gets no note


def test_prompt_is_grounded() -> None:
    rep = pirc()
    bp = branch_points(rep)[0]
    prompt = build_prompt(bp, rep, FakeEngine().analyse(bp.board), db=None)
    assert "FEN: " + bp.board.fen() in prompt.text
    assert "Repertoire move: 2...Nf6." in prompt.text
    assert "3.Nc3 (80% of games), answered by 3...g6" in prompt.text
    assert "Engine lines" in prompt.text
    # Moves after the replies are allowed (they are the next plans), others not.
    assert bad_moves("3.Bd3 e5 and 3.Nc3 g6", prompt.allowed) == []
    assert bad_moves("3.Nc3 g6 4.Nb5", prompt.allowed) == ["Nb5"]


class FakeProvider:
    name = "fake"
    model = "fake-1"

    def __init__(self, answers: list[str]) -> None:
        self.answers = answers
        self.prompts: list[str] = []

    def explain(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.answers.pop(0)


def test_run_validates_retries_and_caches(tmp_path: Path) -> None:
    rep = pirc()
    good = "Black waits with ...g6 and plays for ...e5."
    provider = FakeProvider(
        [
            "2...Nf6 then 3...Qh4 wins.",  # invented move: retried
            good,
            good,
            "Play 4.Nb5 and 5.Kh1.",  # invented twice: rejected
            "Still 4.Nb5.",
        ]
    )
    sleeps: list[float] = []
    with NoteStore(tmp_path / "coach.sqlite") as store:
        s = run(
            rep,
            FakeEngine(),
            None,
            store,
            provider,
            delay=2,
            sleep=sleeps.append,
            log=lambda _: None,
        )
        assert (s.written, s.rejected, s.cached) == (2, 1, 0)
        assert "not in the lists above: Qh4" in provider.prompts[1]
        assert sleeps == [2, 2]  # between calls, not before the first
        first = branch_points(rep)[0]
        note = store.get(first.key, first.node.uci)
        assert note is not None and note.text == good and note.model == "fake-1"
        assert store.get(first.key, "a7a6") is None  # a note never explains another move

        # Second run: unchanged prompts are skipped, only the rejected one is retried.
        provider2 = FakeProvider([good])
        s2 = run(rep, FakeEngine(), None, store, provider2, sleep=sleeps.append, log=lambda _: None)
        assert (s2.written, s2.cached) == (1, 2)


def test_claude_cli_parses_json_and_refuses_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["input"], seen["cwd"] = cmd, kw["input"], kw["cwd"]
        out = '{"type":"result","subtype":"success","is_error":false,"result":" note ",'
        out += '"modelUsage":{"claude-x":{}}}'
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(subprocess, "run", fake_run)
    p = ClaudeCliProvider()
    assert p.explain("the prompt") == "note"
    assert p.model == "claude-x"
    assert seen["input"] == "the prompt"  # over stdin, not argv
    assert seen["cmd"][:2] == ["claude", "-p"] and "--tools" in seen["cmd"]
    assert Path(seen["cwd"]) != Path.cwd()  # the repo's CLAUDE.md stays out of it

    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    with pytest.raises(ProviderError):
        ClaudeCliProvider()


def test_provider_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("COACH_PROVIDER", raising=False)
    assert get_provider().name == "claude_cli"
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)
    with pytest.raises(ProviderError):
        get_provider("ollama")
    monkeypatch.setenv("OLLAMA_MODEL", "llama3")
    assert get_provider("ollama").model == "llama3"
