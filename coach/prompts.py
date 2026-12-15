"""Pick branch points in a repertoire and build grounded prompts for them.

A note is attached to one of our moves (the position before it, which is
also the drill card's key). A move earns a note when:

- the opponent has two or more kept replies after it, so the user needs a
  plan that covers several setups, or
- it changes the pawn structure (a pawn move or a pawn capture), which is
  where plans in the Pirc and similar openings actually turn.

The prompt carries everything the model may use: FEN, the line, engine lines
with evals, and database stats. The model explains; it does not calculate.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

import chess

from coach.providers import SYSTEM_PROMPT
from coach.validate import AllowedMoves
from engine.types import Analysis
from ingest.db import position_key
from repertoire.build import Analyzer, Repertoire, RepNode
from tree.query import PositionDB

# Bump when the prompt wording changes, so cached notes are regenerated.
PROMPT_VERSION = 1
PV_PLIES = 6
ENGINE_DEPTH = 18  # matches the repertoire build, so the eval cache answers
ENGINE_LINES = 3


@dataclass
class BranchPoint:
    key: int
    board: chess.Board  # before our move
    line: list[str]  # SAN from the start
    node: RepNode  # our move, with the kept replies as children
    weight: float
    reasons: list[str]


def _changes_pawns(board: chess.Board, move: chess.Move) -> bool:
    if board.piece_type_at(move.from_square) == chess.PAWN:
        return True
    return board.piece_type_at(move.to_square) == chess.PAWN


def branch_points(rep: Repertoire) -> list[BranchPoint]:
    """Branch points, most often reached first. Transpositions are kept once."""
    found: dict[int, BranchPoint] = {}
    board = rep.root_board()
    line = list(rep.prefix)

    def walk(nodes: list[RepNode], weight: float) -> None:
        for node in nodes:
            w = weight if node.ours else weight * (node.frequency or 0.0)
            if node.ours:
                reasons = []
                if len(node.children) >= 2:
                    reasons.append("several replies")
                if _changes_pawns(board, chess.Move.from_uci(node.uci)):
                    reasons.append("pawn structure")
                key = position_key(board)
                if reasons and (key not in found or w > found[key].weight):
                    found[key] = BranchPoint(key, board.copy(), list(line), node, w, reasons)
            board.push_uci(node.uci)
            line.append(node.san)
            walk(node.children, w)
            line.pop()
            board.pop()

    walk(rep.children, 1.0)
    return sorted(found.values(), key=lambda b: (-b.weight, len(b.line)))


def _numbered(sans: list[str], start_ply: int) -> str:
    """SAN with move numbers, starting at a given ply (0 = White's first move)."""
    out = []
    for i, san in enumerate(sans):
        ply = start_ply + i
        if ply % 2 == 0:
            out.append(f"{ply // 2 + 1}.{san}")
        elif i == 0:
            out.append(f"{ply // 2 + 1}...{san}")
        else:
            out.append(san)
    return " ".join(out)


def _pv_sans(board: chess.Board, pv: list[str]) -> list[str]:
    b = board.copy()
    sans = []
    for uci in pv[:PV_PLIES]:
        move = chess.Move.from_uci(uci)
        if move not in b.legal_moves:
            break
        sans.append(b.san(move))
        b.push(move)
    return sans


def _side(color: chess.Color) -> str:
    return "White" if color == chess.WHITE else "Black"


@dataclass
class Prompt:
    text: str
    allowed: AllowedMoves
    hash: str


def build_prompt(
    bp: BranchPoint, rep: Repertoire, analysis: Analysis, db: PositionDB | None
) -> Prompt:
    board = bp.board
    us = _side(board.turn)
    them = _side(not board.turn)
    ply = board.ply()
    our_move = chess.Move.from_uci(bp.node.uci)
    mentioned: list[str] = list(bp.line)

    parts = [
        f"Opening repertoire: {rep.name}, played as {_side(rep.color)}.",
        f"Moves so far: {_numbered(bp.line, 0) or '(start position)'}. {us} to move.",
        f"FEN: {board.fen()}",
        f"Repertoire move: {_numbered([bp.node.san], ply)}.",
        "",
        f"Engine lines (Stockfish depth {analysis.depth}, evals in pawns from {us}'s side):",
    ]
    for line in analysis.lines[:ENGINE_LINES]:
        sans = _pv_sans(board, line.pv)
        mentioned += sans
        ev = f"mate in {line.mate}" if line.mate is not None else f"{line.cp / 100:+.2f}"
        parts.append(f"  {_numbered(sans, ply)}  ({ev})")

    after = board.copy()
    after.push(our_move)
    if db is not None:
        stats = db.moves(board)
        total = sum(m.games for m in stats)
        if total:
            parts.append("")
            parts.append(f"Database, {total} games in this position. {us}'s choices:")
            for m in stats[:5]:
                mentioned.append(m.san)
                parts.append(f"  {m.san}: {m.frequency:.0%} of games, {us} scores {m.score:.0%}")

    replies = bp.node.children
    reply_boards = []
    if replies:
        parts.append("")
        parts.append(
            f"After {_numbered([bp.node.san], ply)}, {them}'s replies the repertoire covers:"
        )
        for r in replies:
            nxt = f", answered by {_numbered([r.children[0].san], ply + 2)}" if r.children else ""
            mentioned.append(r.san)
            if r.children:
                mentioned.append(r.children[0].san)
            freq = f"{r.frequency:.0%} of games" if r.frequency is not None else "covered"
            parts.append(f"  {_numbered([r.san], ply + 1)} ({freq}){nxt}")
            b = after.copy()
            b.push_uci(r.uci)
            reply_boards.append(b)

    focus = []
    if "several replies" in bp.reasons:
        focus.append(f"how {us}'s plan differs against {them}'s main replies")
    if "pawn structure" in bp.reasons:
        focus.append("what the move does to the pawn structure and which pawn breaks follow")
    parts += [
        "",
        f"Write a note of 2 to 4 sentences (under 90 words) for a club player explaining the "
        f"idea behind {_numbered([bp.node.san], ply)}: {' and '.join(focus)}. Plans and pawn "
        "structure, not calculation. Name only moves that appear above, in SAN with move "
        "numbers (for example 6.dxc5 or 6...Qa5). Do not invent variations.",
    ]
    text = "\n".join(parts)
    allowed = AllowedMoves.build([board, after, *reply_boards], mentioned)
    digest = hashlib.sha256(f"{PROMPT_VERSION}\n{SYSTEM_PROMPT}\n{text}".encode()).hexdigest()
    return Prompt(text, allowed, digest)


def analyse(engine: Analyzer, board: chess.Board) -> Analysis:
    return engine.analyse(board, depth=ENGINE_DEPTH, multipv=ENGINE_LINES)
