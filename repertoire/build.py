"""Build a repertoire tree from the position DB and engine evals.

Rules (CLAUDE.md):
- Our moves: the best practical score among moves within ~0.3 pawns of the
  engine's best. Below 50 games in the position, trust the engine instead.
- Opponent moves: keep every reply played in at least 5% of games (and in at
  least a few games, so thin samples do not explode the tree). With a
  coverage target of N, keep a reply instead when the chance of reaching it
  from the root is at least 1 in N.
- Stop after 8 to 10 of our moves. Lean beats deep at club level.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

import chess

from engine.types import Analysis, Line
from ingest.db import position_key
from tree import PositionDB


class Analyzer(Protocol):
    def analyse(self, board: chess.Board, depth: int = ..., multipv: int = ...) -> Analysis: ...


@dataclass(frozen=True)
class Settings:
    max_our_moves: int = 9
    margin_cp: int = 30
    min_position_games: int = 50
    # A candidate needs this many games of its own before its score counts.
    # Without it, a move tried twice and won twice would beat a sound main line.
    min_move_games: int = 10
    min_reply_freq: float = 0.05
    # Deep in the tree a position may have only a handful of games, where any
    # single game is 20%+ of the sample and passes the 5% rule. Requiring a few
    # games per reply keeps the tree to lines people actually play: on a
    # 92k-game sample it cut a Pirc tree from ~2,300 of our moves to ~120.
    min_reply_games: int = 5
    # Coverage target: keep an opponent reply when the line reaches it in at
    # least 1 of `coverage` games (reply frequencies multiplied along the path,
    # our moves counting as certain). None keeps the flat min_reply_freq rule.
    # The flat rule spends as much effort on a 6% reply ten moves deep, met
    # once in a few thousand games, as on a 6% reply at move 2. A reach floor
    # spends it where games actually go.
    coverage: int | None = None
    depth: int = 18
    multipv: int = 5


@dataclass
class RepNode:
    uci: str
    san: str
    ours: bool
    games: int  # games in the DB that played this move here
    score: float | None  # DB score for the side that played the move
    frequency: float | None  # share of games at the parent that chose this move
    eval_cp: int | None = None  # engine eval after our move, our point of view
    reason: str = ""  # ours: "practical", "engine" or "forced"; theirs: "book"
    transposition: bool = False  # position already covered elsewhere in the tree
    children: list[RepNode] = field(default_factory=list)


@dataclass
class Repertoire:
    name: str
    color: chess.Color
    prefix: list[str]  # SAN moves from the start position that define the opening
    settings: Settings
    children: list[RepNode]

    def root_board(self) -> chess.Board:
        board = chess.Board()
        for san in self.prefix:
            board.push_san(san)
        return board


class Builder:
    def __init__(self, db: PositionDB, engine: Analyzer, settings: Settings | None = None):
        self.db = db
        self.engine = engine
        self.s = settings or Settings()

    def build(
        self,
        name: str,
        color: chess.Color,
        prefix: list[str],
        force: list[list[str]] | None = None,
    ) -> Repertoire:
        """force: SAN lines from the start position whose moves for our side
        override the automatic choice, e.g. ["e4", "d6", "d4", "Nf6"] to keep a
        Pirc a Pirc. Matched by position, so they also apply after transpositions.
        """
        self._forced: dict[int, str] = {}
        for line in force or []:
            b = chess.Board()
            for san in line:
                move = b.parse_san(san)
                if b.turn == color:
                    key = position_key(b)
                    if self._forced.setdefault(key, move.uci()) != move.uci():
                        raise ValueError(f"forced lines disagree at {b.epd()}")
                b.push(move)

        board = chess.Board()
        for san in prefix:
            board.push_san(san)
        # Positions already expanded. Positions are keyed by Zobrist hash, so a
        # second move order into the same position becomes a short pointer
        # instead of a duplicate subtree the user would drill twice.
        self._seen: set[int] = {position_key(board)}
        self._color = color
        children = self._expand(board, our_moves=0, reach=1.0)
        return Repertoire(name, color, list(prefix), self.s, children)

    def _expand(self, board: chess.Board, our_moves: int, reach: float) -> list[RepNode]:
        """reach: probability that a game following the repertoire gets here."""
        if board.is_game_over():
            return []
        if board.turn == self._color:
            if our_moves >= self.s.max_our_moves:
                return []
            node = self._choose(board)
            nodes = [node] if node else []
            next_ours = our_moves + 1
        else:
            nodes = self._replies(board, reach)
            next_ours = our_moves

        for node in nodes:
            board.push_uci(node.uci)
            key = position_key(board)
            if key in self._seen:
                node.transposition = True
            else:
                self._seen.add(key)
                child_reach = reach if node.ours else reach * (node.frequency or 0.0)
                node.children = self._expand(board, next_ours, child_reach)
            board.pop()
        return nodes

    def _choose(self, board: chess.Board) -> RepNode | None:
        analysis = self.engine.analyse(board, depth=self.s.depth, multipv=self.s.multipv)
        if not analysis.lines:
            return None
        stats = {m.uci: m for m in self.db.moves(board)}
        position_games = sum(m.games for m in stats.values())

        pick = analysis.lines[0]
        reason = "engine"
        forced = self._forced.get(position_key(board))
        match = None
        if forced is not None:
            # Keep the engine's eval when the forced move is among its lines.
            match = next((line for line in analysis.lines if line.move == forced), None)
            pick = match or Line(pv=[forced], cp=0)
            reason = "forced"
        elif position_games >= self.s.min_position_games:
            practical = [
                line
                for line in analysis.within(self.s.margin_cp)
                if line.move in stats and stats[line.move].games >= self.s.min_move_games
            ]
            if practical:
                # max() keeps the first of equal scores, and lines are in engine
                # order, so ties go to the engine's preference.
                pick = max(practical, key=lambda line: stats[line.move].score)
                reason = "practical"

        move = chess.Move.from_uci(pick.move)
        st = stats.get(pick.move)
        return RepNode(
            uci=pick.move,
            san=board.san(move),
            ours=True,
            games=st.games if st else 0,
            score=st.score if st else None,
            frequency=st.frequency if st else None,
            eval_cp=None if reason == "forced" and match is None else pick.cp,
            reason=reason,
        )

    def keep_reply(self, frequency: float, reach: float) -> bool:
        """The frequency rule alone; the caller applies the game-count floor."""
        if self.s.coverage:
            # Small tolerance: 1/N computed along a path can land a hair under.
            return reach * frequency * self.s.coverage >= 1 - 1e-9
        return frequency >= self.s.min_reply_freq

    def _replies(self, board: chess.Board, reach: float) -> list[RepNode]:
        return [
            RepNode(
                uci=m.uci,
                san=m.san,
                ours=False,
                games=m.games,
                score=m.score,
                frequency=m.frequency,
                reason="book",
            )
            for m in self.db.moves(board)
            if self.keep_reply(m.frequency, reach) and m.games >= self.s.min_reply_games
        ]
