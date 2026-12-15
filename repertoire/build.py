"""Build a repertoire tree from the position DB and engine evals.

Rules (CLAUDE.md):
- Our moves: the best practical score among moves within ~0.3 pawns of the
  engine's best, with trap value (how much the band's replies give away)
  breaking near-ties. Below 50 games in the position, trust the engine.
- Opponent moves: keep every reply played in at least 5% of games (and in at
  least a few games, so thin samples do not explode the tree). With a
  coverage target of N, keep a reply instead when the chance of reaching it
  from the root is at least 1 in N. Where the database has too few games,
  a Maia net (if set up) predicts the replies instead.
- Stop after 8 to 10 of our moves. Lean beats deep at club level.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

import chess

from engine.maia import ReplyPredictor
from engine.trap import trap_value
from engine.types import Analysis, Line
from ingest.db import position_key
from tree import MoveStats, PositionDB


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
    # Trap value (engine/trap.py). Practical scores closer than score_tie are
    # a tie: DB scores carry several points of sampling noise even at a few
    # hundred games, so a 0.5-point edge is no real preference, and the move
    # whose common replies are mistakes is the better practical choice.
    score_tie: float = 0.01
    # "frequency": expected centipawns given away per game (default).
    # "uniform": every scored reply counts the same. See trap_value.
    trap_weighting: str = "frequency"
    trap_depth: int = 12  # shallower than `depth`: one search per reply adds up. 0 disables.
    # Setup moves (see Builder.build): how far behind the engine's best a
    # setup move may be and still be chosen. Wider than margin_cp because a
    # system opening gives up a little objectively to keep its plans.
    style_margin_cp: int = 60
    trap_cap_cp: int = 500
    trap_min_games: int = 3  # replies seen less often are noise, not habits
    trap_max_replies: int = 6
    # Maia-predicted replies (thin positions) have no game counts, so the
    # min_reply_games floor cannot stop them. A reach floor does instead:
    # the coverage target when set, else 1 in maia_coverage games.
    maia_coverage: int = 300


@dataclass
class RepNode:
    uci: str
    san: str
    ours: bool
    games: int  # games in the DB that played this move here
    score: float | None  # DB score for the side that played the move
    frequency: float | None  # share of games at the parent that chose this move
    eval_cp: int | None = None  # engine eval after our move, our point of view
    trap_cp: float | None = None  # ours: weighted cp the band's replies give away
    reason: str = ""  # ours: "practical", "engine" or "forced"; theirs: "book" or "maia"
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
    def __init__(
        self,
        db: PositionDB,
        engine: Analyzer,
        settings: Settings | None = None,
        predictor: ReplyPredictor | None = None,
    ):
        self.db = db
        self.engine = engine
        self.s = settings or Settings()
        self.predictor = predictor

    def build(
        self,
        name: str,
        color: chess.Color,
        prefix: list[str],
        force: list[list[str]] | None = None,
        style: set[str] | None = None,
    ) -> Repertoire:
        """force: SAN lines from the start position whose moves for our side
        override the automatic choice, e.g. ["e4", "d6", "d4", "Nf6"] to keep a
        Pirc a Pirc. Matched by position, so they also apply after transpositions.

        style: SAN moves of the opening's setup (e.g. Nf6, g6, Bg7, d6, O-O for
        a King's Indian). Off the forced lines, a setup move within
        style_margin_cp of the engine's best is preferred, so the repertoire
        keeps its character against other move orders (2.Nf3, 2.Bf4) instead
        of switching to whatever scores best there.
        """
        self._style = {san.rstrip("+#") for san in style or ()}
        self._forced: dict[int, str] = {}
        self._traps: dict[tuple[int, str], float | None] = {}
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
        elif style_pick := self._style_move(board, analysis):
            pick = style_pick
            reason = "style"
        elif position_games >= self.s.min_position_games:
            practical = [
                line
                for line in analysis.within(self.s.margin_cp)
                if line.move in stats and stats[line.move].games >= self.s.min_move_games
            ]
            if practical:
                top = max(stats[line.move].score for line in practical)
                tied = [ln for ln in practical if stats[ln.move].score >= top - self.s.score_tie]
                if len(tied) > 1:
                    traps = {ln.move: self._trap(board, ln.move) for ln in tied}
                    # max() keeps the first of equals, and lines are in engine
                    # order, so a full tie still goes to the engine's preference.
                    pick = max(tied, key=lambda ln: traps[ln.move] or 0.0)
                else:
                    pick = tied[0]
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
            trap_cp=self._trap(board, pick.move),
            reason=reason,
        )

    def _style_move(self, board: chess.Board, analysis) -> Line | None:
        if not getattr(self, "_style", None):
            return None
        for line in analysis.within(self.s.style_margin_cp):
            san = board.san(chess.Move.from_uci(line.move)).rstrip("+#")
            if san in self._style:
                return line  # lines come best first
        return None

    def _trap(self, board: chess.Board, uci: str) -> float | None:
        if not self.s.trap_depth:
            return None
        key = (position_key(board), uci)
        if key in self._traps:
            return self._traps[key]
        board.push_uci(uci)
        replies = [
            (m.uci, m.frequency)
            for m in self.db.moves(board)[: self.s.trap_max_replies]
            if m.games >= self.s.trap_min_games
        ]
        value = (
            trap_value(
                self.engine,
                board,
                replies,
                self.s.trap_depth,
                self.s.trap_cap_cp,
                self.s.trap_weighting,
            )
            if replies
            else None
        )
        board.pop()
        self._traps[key] = None if value is None else round(value, 1)
        return self._traps[key]

    def keep_reply(self, frequency: float, reach: float) -> bool:
        """The frequency rule alone; the caller applies the game-count floor."""
        if self.s.coverage:
            # Small tolerance: 1/N computed along a path can land a hair under.
            return reach * frequency * self.s.coverage >= 1 - 1e-9
        return frequency >= self.s.min_reply_freq

    def _replies(self, board: chess.Board, reach: float) -> list[RepNode]:
        stats = self.db.moves(board)
        if self.predictor is not None and (sum(m.games for m in stats) < self.s.min_position_games):
            predicted = self._predicted(board, reach, {m.uci: m for m in stats})
            if predicted is not None:
                return predicted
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
            for m in stats
            if self.keep_reply(m.frequency, reach) and m.games >= self.s.min_reply_games
        ]

    def _predicted(
        self, board: chess.Board, reach: float, stats: dict[str, MoveStats]
    ) -> list[RepNode] | None:
        """Replies from the Maia net, or None to fall back to the database."""
        assert self.predictor is not None
        probs = self.predictor.predict(board)
        if not probs:
            return None
        floor = 1 / (self.s.coverage or self.s.maia_coverage)
        nodes = []
        for uci, p in sorted(probs.items(), key=lambda kv: -kv[1]):
            if not (self.keep_reply(p, reach) and reach * p >= floor - 1e-12):
                continue
            st = stats.get(uci)
            nodes.append(
                RepNode(
                    uci=uci,
                    san=board.san(chess.Move.from_uci(uci)),
                    ours=False,
                    games=st.games if st else 0,
                    score=st.score if st else None,
                    frequency=p,
                    reason="maia",
                )
            )
        return nodes
