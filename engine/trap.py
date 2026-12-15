"""Trap value: how much the opponents at the target band give away after a move.

For a candidate move of ours, each human reply from the database is scored
by its centipawn loss against the engine's best reply, and the losses are
averaged. A move whose natural-looking replies are mistakes wins more games
at club level than an equal move where every reply is fine.
"""

from __future__ import annotations

from typing import Protocol

import chess

from engine.types import MATE_CP, Analysis


class Analyzer(Protocol):
    def analyse(self, board: chess.Board, depth: int = ..., multipv: int = ...) -> Analysis: ...


def _side_to_move_cp(analyzer: Analyzer, board: chess.Board, depth: int) -> int | None:
    """Eval of board for the side to move, with finished games scored directly
    (the engine returns no lines for them)."""
    if board.is_checkmate():
        return -MATE_CP
    if board.is_game_over():
        return 0
    best = analyzer.analyse(board, depth=depth, multipv=1).best
    return best.cp if best else None


def reply_losses(
    analyzer: Analyzer, board: chess.Board, replies: list[str], depth: int, cap_cp: int
) -> dict[str, int]:
    """Centipawn loss of each reply (UCI) for the side to move on board,
    relative to the engine's best reply. Capped at cap_cp: past a piece or so
    the game is decided either way, and one blunder into mate in a rare reply
    should not outweigh everything else."""
    best = _side_to_move_cp(analyzer, board, depth)
    if best is None:
        return {}
    out: dict[str, int] = {}
    for uci in replies:
        board.push_uci(uci)
        after = _side_to_move_cp(analyzer, board, depth)
        board.pop()
        if after is None:
            continue
        # after is from our side's view once the reply is played: negate it.
        out[uci] = max(0, min(cap_cp, best - (-after)))
    return out


def trap_value(
    analyzer: Analyzer,
    board: chess.Board,
    replies: list[tuple[str, float]],
    depth: int,
    cap_cp: int,
    weighting: str = "frequency",
) -> float | None:
    """Average loss over (uci, frequency) replies; None when nothing to score.

    weighting="frequency" (the default) weights each reply by how often it is
    played, so the value is the expected centipawns the opponent gives away
    per game at the band: the number that turns into points. "uniform"
    weights every listed reply the same, which rewards positions with many
    plausible ways to go wrong even when the main reply is sound. Weights are
    normalised over the replies scored, so a long tail of unlisted replies
    does not pull the value toward zero.
    """
    if weighting not in ("frequency", "uniform"):
        raise ValueError(f"unknown trap weighting {weighting!r}")
    losses = reply_losses(analyzer, board, [u for u, _ in replies], depth, cap_cp)
    weights = {u: (f if weighting == "frequency" else 1.0) for u, f in replies if u in losses}
    total = sum(weights.values())
    if total <= 0:
        return None
    return sum(losses[u] * w for u, w in weights.items()) / total
