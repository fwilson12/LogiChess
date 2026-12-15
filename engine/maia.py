"""Predict human replies with a Maia net, for positions the database barely knows.

Maia nets are trained to play like humans of one rating band, and their
policy head is a probability for each legal move: exactly the reply
frequencies the repertoire builder wants when there are too few games to
count. They run in lc0, which python-chess drives over UCI.

Optional. Set LC0_PATH and MAIA_WEIGHTS_DIR in .env (or put lc0 on PATH).
The weights directory holds the files from the maia-chess releases, named
maia-1100.pb.gz to maia-1900.pb.gz. When either is missing the builder keeps
its old behaviour, and says so once.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
from pathlib import Path
from typing import Protocol

import chess
import chess.engine
from dotenv import load_dotenv

log = logging.getLogger(__name__)

MAIA_RATINGS = tuple(range(1100, 2000, 100))

# lc0 with VerboseMoveStats prints one line per root move, e.g.
#   info string d2d4  (293 ) N:       0 (+ 0) (P: 18.32%) (WL:  -.-----) ...
# and a final "node" summary line, which the pattern skips (it has no move).
_STAT_RE = re.compile(r"^([a-h][1-8][a-h][1-8][qrbn]?)\s+\(\s*\d+\s*\).*?\(P:\s*([\d.]+)%\)")
_BAND_RE = re.compile(r"_(\d{3,4})-(\d{3,4})")

_warned = False


class ReplyPredictor(Protocol):
    def predict(self, board: chess.Board) -> dict[str, float]:
        """Probability of each move (UCI) for the side to move. Empty if unknown."""
        ...


def band_rating(meta: dict[str, str], db_path: str | Path | None = None) -> int | None:
    """Middle of the dataset's rating band, from the meta table or, failing
    that, the filename (e.g. lichess_2026-11_rapid_1500-1900.sqlite)."""
    try:
        return (int(meta["min_elo"]) + int(meta["max_elo"])) // 2
    except (KeyError, ValueError):
        pass
    if db_path is not None and (m := _BAND_RE.search(Path(db_path).name)):
        return (int(m.group(1)) + int(m.group(2))) // 2
    return None


def closest_maia(rating: int, available: list[int] | tuple[int, ...] = MAIA_RATINGS) -> int:
    # Ties go to the lower net: at club level, predicting a slightly weaker
    # opponent errs toward preparing for more mistakes, which costs little.
    return min(available, key=lambda r: (abs(r - rating), r))


def parse_policy(lines: list[str], board: chess.Board) -> dict[str, float]:
    """Policy from lc0's verbose move stats, normalised to sum to 1."""
    raw: dict[str, float] = {}
    for line in lines:
        m = _STAT_RE.match(line.strip())
        if not m:
            continue
        try:
            # lc0 may write castling as king-takes-rook; parse_uci normalises it.
            move = board.parse_uci(m.group(1))
        except ValueError:
            continue
        raw[move.uci()] = float(m.group(2))
    total = sum(raw.values())
    return {u: p / total for u, p in raw.items()} if total > 0 else {}


def find_lc0() -> Path | None:
    load_dotenv()
    env = os.environ.get("LC0_PATH")
    if env:
        return Path(env) if Path(env).is_file() else None
    found = shutil.which("lc0")
    return Path(found) if found else None


def find_weights(rating: int) -> Path | None:
    load_dotenv()
    env = os.environ.get("MAIA_WEIGHTS_DIR")
    if not env or not Path(env).is_dir():
        return None
    have = {
        int(m.group(1)): p
        for p in Path(env).iterdir()
        if (m := re.fullmatch(r"maia-(\d{4})\.pb(?:\.gz)?", p.name))
    }
    return have[closest_maia(rating, sorted(have))] if have else None


class MaiaPredictor:
    """lc0 running a Maia net. Use as a context manager."""

    def __init__(self, lc0: str | Path, weights: str | Path) -> None:
        self.weights = Path(weights)
        self._engine = chess.engine.SimpleEngine.popen_uci(str(lc0))
        # One search node, as the Maia authors run it: the policy is the
        # prediction, and searching deeper turns it back into an engine.
        self._engine.configure({"WeightsFile": str(self.weights), "VerboseMoveStats": True})
        self._cache: dict[str, dict[str, float]] = {}

    @property
    def name(self) -> str:
        return self.weights.name.split(".")[0]

    def predict(self, board: chess.Board) -> dict[str, float]:
        if board.is_game_over():
            return {}
        epd = board.epd(en_passant="legal")
        if epd not in self._cache:
            lines: list[str] = []
            with self._engine.analysis(board, chess.engine.Limit(nodes=1)) as analysis:
                for info in analysis:
                    if "string" in info:
                        lines.append(info["string"])
            self._cache[epd] = parse_policy(lines, board)
        return self._cache[epd]

    def close(self) -> None:
        self._engine.quit()

    def __enter__(self) -> MaiaPredictor:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def open_predictor(rating: int | None) -> MaiaPredictor | None:
    """A Maia predictor for the rating, or None (logged once) when lc0 or the
    weights are not set up."""
    global _warned
    lc0 = find_lc0()
    weights = find_weights(rating or 1500)
    if lc0 is None or weights is None:
        if not _warned:
            _warned = True
            missing = "lc0 (LC0_PATH)" if lc0 is None else "Maia weights (MAIA_WEIGHTS_DIR)"
            log.warning(
                "Maia fallback off: %s not found. Thin positions use the old rules.", missing
            )
        return None
    log.info("Maia fallback: %s with %s", lc0.name, weights.name)
    return MaiaPredictor(lc0, weights)
