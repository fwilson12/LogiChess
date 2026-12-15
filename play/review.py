"""Review a finished play-out: where the user lost ground, and by how much.

Every position in the game is analysed once (eval from the side to move).
The cost of a user move is the eval before it minus the eval after it, both
from the user's side. Positions where the user dropped a pawn or more come
back with the engine's lines, so they can become drill cards: the answer is
the engine's best move, and any move within the usual 0.3 pawns counts.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, field

import chess

from engine.types import Analysis
from repertoire.build import Analyzer

REVIEW_DEPTH = 14
CAP_CP = 1000  # mates and wins count as 10 pawns, so one blunder does not swamp the rest
INACCURACY, MISTAKE, BLUNDER = 50, 100, 300
DRILL_CP = MISTAKE  # mistakes and blunders become drill cards
MARGIN_CP = 30


@dataclass
class MoveReview:
    ply: int  # index into the game's moves
    fen: str  # position before the move
    uci: str
    san: str
    ours: bool
    eval_before: int  # user's point of view, capped
    eval_after: int
    loss: int  # for the user's moves; 0 for the opponent's
    mark: str  # "", "?!", "?" or "??"
    best_uci: str | None = None
    best_san: str | None = None
    best_pv: list[str] = field(default_factory=list)  # SAN, a few plies
    accepted: list[str] = field(default_factory=list)  # UCI within MARGIN_CP of best

    def to_dict(self) -> dict:
        return asdict(self)


def _cap(cp: int) -> int:
    return max(-CAP_CP, min(CAP_CP, cp))


def _side_eval(analysis: Analysis, board: chess.Board) -> int:
    """Eval for the side to move; a finished game scores its result."""
    if analysis.lines:
        return _cap(analysis.lines[0].cp)
    if board.is_checkmate():
        return -CAP_CP
    return 0


def mark(loss: int) -> str:
    if loss >= BLUNDER:
        return "??"
    if loss >= MISTAKE:
        return "?"
    if loss >= INACCURACY:
        return "?!"
    return ""


def _sans(board: chess.Board, pv: list[str], plies: int = 6) -> list[str]:
    b = board.copy()
    out = []
    for uci in pv[:plies]:
        move = chess.Move.from_uci(uci)
        if move not in b.legal_moves:
            break
        out.append(b.san(move))
        b.push(move)
    return out


def review(
    engine: Analyzer,
    start_fen: str,
    moves: list[str],
    user: chess.Color,
    depth: int = REVIEW_DEPTH,
    progress: Callable[[int, int], None] | None = None,
) -> list[MoveReview]:
    board = chess.Board(start_fen)
    boards = [board.copy()]
    for uci in moves:
        board.push_uci(uci)
        boards.append(board.copy())
    evals = []  # from the side to move in each position
    for i, b in enumerate(boards):
        evals.append(_side_eval(engine.analyse(b, depth=depth, multipv=1), b))
        if progress:
            progress(i + 1, len(boards))
    out = []
    for i, uci in enumerate(moves):
        b = boards[i]
        ours = b.turn == user
        sign = 1 if ours else -1
        before = sign * evals[i]  # user's view
        after = -sign * evals[i + 1]
        move = chess.Move.from_uci(uci)
        loss = max(0, before - after) if ours else 0
        entry = MoveReview(
            ply=i,
            fen=b.fen(),
            uci=uci,
            san=b.san(move),
            ours=ours,
            eval_before=before,
            eval_after=after,
            loss=loss,
            mark=mark(loss) if ours else "",
        )
        if ours and loss >= INACCURACY:
            full = engine.analyse(b, depth=depth, multipv=3)
            if full.lines:
                best = full.lines[0]
                entry.best_uci = best.move
                entry.best_san = b.san(chess.Move.from_uci(best.move))
                entry.best_pv = _sans(b, best.pv)
                entry.accepted = [line.move for line in full.within(MARGIN_CP)]
        out.append(entry)
    return out


def summary(moves: list[MoveReview]) -> dict:
    ours = [m for m in moves if m.ours]
    return {
        "moves": len(ours),
        "inaccuracies": sum(1 for m in ours if m.mark == "?!"),
        "mistakes": sum(1 for m in ours if m.mark == "?"),
        "blunders": sum(1 for m in ours if m.mark == "??"),
        "average_loss": round(sum(min(m.loss, 500) for m in ours) / len(ours)) if ours else 0,
        "final_eval": moves[-1].eval_after if moves else 0,
    }
