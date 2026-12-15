"""Grounded explanations for single positions: the explorer and theme sessions.

Same contract as the repertoire notes (coach/prompts.py): the prompt holds
everything the model may use (FEN, moves, engine lines, database stats, the
user's own record, theme facts) and every move in the answer is checked
against it. The model explains; it never picks a move. In a session drill
the answer is the engine's move, given to the model as a fact.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field

import chess

from coach.prompts import _numbered, _pv_sans, _side
from coach.providers import SYSTEM_PROMPT, ExplainProvider, ProviderError
from coach.validate import AllowedMoves, bad_moves
from engine.types import Analysis
from games.positions import MyRecord
from themes.features import BY_ID as THEMES
from themes.features import describe
from tree.query import MoveStats

log = logging.getLogger(__name__)

PROMPT_VERSION = 1
ENGINE_LINES = 3


@dataclass
class PositionFacts:
    board: chess.Board
    line: list[str]  # SAN from the start position (may be empty)
    start_ply: int = 0  # ply of the first move in `line` (0 when it starts the game)
    analysis: Analysis | None = None
    db_moves: list[MoveStats] = field(default_factory=list)
    mine: MyRecord | None = None
    tags: list[str] = field(default_factory=list)
    goal: str = ""  # session summary, e.g. "King's Indian, as Black, pawn storm against you"
    context: str = ""  # the user's own notes for the session
    answer: str | None = None  # session drills: the engine move (UCI) the user must find
    accepted: list[str] = field(default_factory=list)


@dataclass
class Prompt:
    text: str
    allowed: AllowedMoves
    hash: str


def build(facts: PositionFacts) -> Prompt:
    board = facts.board
    us, them = _side(board.turn), _side(not board.turn)
    ply = board.ply()
    mentioned: list[str] = list(facts.line)
    boards = [board]
    parts: list[str] = []
    if facts.goal:
        parts.append(f"Training goal: {facts.goal}.")
    if facts.context.strip():
        # The user's own words: context for the explanation, never a source of moves.
        parts.append(f"The student's notes on their preferences: {facts.context.strip()[:400]}")
    moves = _numbered(facts.line, facts.start_ply) if facts.line else "(not given)"
    parts += [f"Moves so far: {moves}. {us} to move.", f"FEN: {board.fen()}"]

    if facts.answer:
        move = chess.Move.from_uci(facts.answer)
        san = board.san(move)
        mentioned.append(san)
        after = board.copy()
        after.push(move)
        boards.append(after)
        alts = []
        for uci in facts.accepted:
            m = chess.Move.from_uci(uci)
            if m != move and m in board.legal_moves:
                alts.append(board.san(m))
        mentioned += alts
        parts.append(
            f"The move the student must find: {_numbered([san], ply)}"
            + (f" (also accepted: {', '.join(alts)})" if alts else "")
            + "."
        )

    if facts.analysis and facts.analysis.lines:
        parts += ["", f"Engine lines (depth {facts.analysis.depth}, pawns from {us}'s side):"]
        for line in facts.analysis.lines[:ENGINE_LINES]:
            sans = _pv_sans(board, line.pv)
            mentioned += sans
            ev = f"mate in {line.mate}" if line.mate is not None else f"{line.cp / 100:+.2f}"
            parts.append(f"  {_numbered(sans, ply)}  ({ev})")

    if facts.db_moves:
        total = sum(m.games for m in facts.db_moves)
        parts += ["", f"Database, {total} club games here. {us}'s choices:"]
        for m in facts.db_moves[:5]:
            mentioned.append(m.san)
            parts.append(f"  {m.san}: {m.frequency:.0%} of games, {us} scores {m.score:.0%}")

    if facts.mine and facts.mine.games:
        mine = facts.mine
        parts += ["", f"The student's own games here: {mine.games}, scoring {mine.score:.0%}."]
        for m in mine.moves[:3]:
            mentioned.append(m.san)
            parts.append(f"  next move {m.san}: {m.games} games, student scored {m.score:.0%}")

    if facts.tags:
        parts += ["", "Position features (computed from the board):"]
        for tag in facts.tags:
            if tag in THEMES:
                parts.append(f"  {THEMES[tag].label}: {describe(board, tag)}")

    if facts.answer:
        task = (
            f"Write 2 to 4 sentences (under 90 words) explaining why the move the student must "
            f"find is right here: what {them} is threatening or planning, and what {us}'s move "
            "does about it. Focus on plans and pawn structure."
        )
    else:
        task = (
            f"Write 3 to 5 sentences (under 110 words) for a club player on the plans for both "
            f"sides here: what {us} wants, what {them} wants, and which pawn breaks matter. "
            "Mention the engine's top move and how the club games and the student's own games "
            "differ from it, if they do."
        )
    parts += [
        "",
        task + " Name only moves that appear above, in SAN with move numbers "
        "(for example 12.f4 or 12...g5). Do not invent variations.",
    ]
    for line in facts.analysis.lines[:ENGINE_LINES] if facts.analysis else []:
        b = board.copy()
        for uci in line.pv[:1]:
            b.push_uci(uci)
            boards.append(b)
    text = "\n".join(parts)
    allowed = AllowedMoves.build(boards, mentioned)
    digest = hashlib.sha256(f"{PROMPT_VERSION}\n{SYSTEM_PROMPT}\n{text}".encode()).hexdigest()
    return Prompt(text, allowed, digest)


def explain(provider: ExplainProvider, prompt: Prompt, tries: int = 2) -> str | None:
    """Ask the provider; return the text, or None when every try named a move
    the prompt does not list (or the provider failed)."""
    text = prompt.text
    for attempt in range(tries):
        try:
            out = provider.explain(text)
        except ProviderError as e:
            log.warning("explain failed: %s", e)
            return None
        bad = bad_moves(out, prompt.allowed)
        if not bad:
            return out
        log.info("dropping explanation (attempt %d), unlisted moves: %s", attempt + 1, bad)
        text = (
            prompt.text + f"\n\nYour last answer named moves not listed above ({', '.join(bad)}). "
            "Use only the listed moves."
        )
    return None
