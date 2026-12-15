"""Opponents for play-outs.

Maia first: it plays like a human at a rating, which is the point of
playing a session position out (a club player's replies, mistakes
included). Its policy is sampled rather than maximised, so the same
position does not always go the same way, with very unlikely moves cut
off so it does not play moves no human at that level would.

Without lc0 and the Maia weights, a weakened Stockfish stands in: a
shallow search, then a random pick among moves close to its best. It is
less human, so the UI says which opponent is playing.
"""

from __future__ import annotations

import random
from typing import Protocol

import chess

from engine.maia import ReplyPredictor
from repertoire.build import Analyzer

MIN_POLICY = 0.03  # moves Maia gives less than this are dropped before sampling


class Opponent(Protocol):
    name: str

    def move(self, board: chess.Board) -> chess.Move: ...


class MaiaOpponent:
    def __init__(
        self, predictor: ReplyPredictor, name: str = "Maia", rng: random.Random | None = None
    ) -> None:
        self.predictor = predictor
        self.name = name
        self.rng = rng or random.Random()

    def move(self, board: chess.Board) -> chess.Move:
        policy = self.predictor.predict(board)
        legal = {m.uci(): m for m in board.legal_moves}
        options = [(u, p) for u, p in policy.items() if u in legal and p >= MIN_POLICY]
        if not options:
            options = [(u, p) for u, p in policy.items() if u in legal]
        if not options:  # no policy at all: any legal move beats crashing
            return self.rng.choice(list(legal.values()))
        moves, weights = zip(*options, strict=True)
        return legal[self.rng.choices(moves, weights=weights)[0]]


class EngineOpponent:
    def __init__(
        self,
        engine: Analyzer,
        depth: int = 6,
        margin_cp: int = 80,
        rng: random.Random | None = None,
    ) -> None:
        self.engine = engine
        self.depth = depth
        self.margin_cp = margin_cp
        self.name = f"Stockfish (depth {depth})"
        self.rng = rng or random.Random()

    def move(self, board: chess.Board) -> chess.Move:
        analysis = self.engine.analyse(board, depth=self.depth, multipv=4)
        good = analysis.within(self.margin_cp) or analysis.lines[:1]
        if not good:
            return self.rng.choice(list(board.legal_moves))
        return chess.Move.from_uci(self.rng.choice(good).move)
