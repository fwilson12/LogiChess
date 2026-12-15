"""Stockfish wrapper with a persistent eval cache."""

from __future__ import annotations

import os
from pathlib import Path

import chess
import chess.engine

from engine.cache import DEFAULT_CACHE, EvalCache
from engine.locate import find_stockfish
from engine.types import MATE_CP, Analysis, Line

DEFAULT_DEPTH = 22
DEFAULT_MULTIPV = 5


def _to_line(info: chess.engine.InfoDict) -> Line | None:
    pv = info.get("pv")
    score = info.get("score")
    if not pv or score is None:
        return None
    rel = score.relative
    return Line(
        pv=[m.uci() for m in pv],
        cp=rel.score(mate_score=MATE_CP),
        mate=rel.mate(),
    )


class Engine:
    """Analyse positions with Stockfish, reading and writing the eval cache.

    Use as a context manager so the engine process is always shut down.
    """

    def __init__(
        self,
        path: str | Path | None = None,
        cache: EvalCache | str | Path | None = DEFAULT_CACHE,
        threads: int | None = None,
        hash_mb: int = 256,
    ) -> None:
        self.path = Path(path) if path else find_stockfish()
        if cache is None or isinstance(cache, EvalCache):
            self.cache = cache
        else:
            self.cache = EvalCache(cache)
        # python-chess gives an engine 10 s to answer "uci". A cold start on
        # Windows (antivirus scan, network weights loading) can take longer,
        # which surfaced in the UI as a failed Explain, so allow more.
        self._engine = chess.engine.SimpleEngine.popen_uci(str(self.path), timeout=60)
        self.name = self._engine.id.get("name", self.path.stem)
        # Leave one core free so the machine stays usable during long precomputes.
        threads = threads or max(1, (os.cpu_count() or 2) - 1)
        self._engine.configure({"Threads": threads, "Hash": hash_mb})

    def close(self) -> None:
        self._engine.quit()
        if self.cache is not None:
            self.cache.close()

    def __enter__(self) -> Engine:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def analyse(
        self, board: chess.Board, depth: int = DEFAULT_DEPTH, multipv: int = DEFAULT_MULTIPV
    ) -> Analysis:
        epd = board.epd(en_passant="legal")
        if self.cache is not None and (hit := self.cache.get(epd, depth, multipv)):
            return hit

        if board.is_game_over():
            result = Analysis(epd=epd, depth=depth, engine=self.name, lines=[])
        else:
            infos = self._engine.analyse(board, chess.engine.Limit(depth=depth), multipv=multipv)
            lines = [line for info in infos if (line := _to_line(info))]
            lines.sort(key=lambda line: line.cp, reverse=True)
            result = Analysis(epd=epd, depth=depth, engine=self.name, lines=lines)

        if self.cache is not None:
            self.cache.put(result, multipv)
        return result
