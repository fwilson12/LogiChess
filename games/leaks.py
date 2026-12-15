"""Leak analysis: where the user's real games left the repertoire.

Each game is walked against the repertoire by position key, so a game that
reaches a repertoire position by another move order still counts. Walking
stops at the first of:

- a leak: the user played something other than the repertoire move,
- an opponent reply the repertoire does not cover (a coverage gap),
- the end of the prepared line, or the ingest depth.

Leaks are counted per position across games. A position the user got wrong
in 6 of the 8 games that reached it is a better drill target than one they
missed once, which is the point of counting.
"""

from __future__ import annotations

import io
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

import chess
import chess.pgn

from drill.store import iter_prompts
from games.store import StoredGame
from ingest.db import position_key
from repertoire.build import Repertoire, RepNode

MAX_PLY = 30  # Same depth as ingest: past it the repertoire has nothing to say.


@dataclass(frozen=True, slots=True)
class Expected:
    uci: str
    san: str
    fen: str
    line: tuple[str, ...]


@dataclass
class Leak:
    key: int
    fen: str
    line: tuple[str, ...]
    expected_san: str
    reached: int = 0
    wrong: int = 0
    played: Counter[str] = field(default_factory=Counter)  # SAN played instead
    urls: list[str] = field(default_factory=list)


@dataclass
class Gap:
    """An opponent reply the repertoire pruned, met in a real game."""

    fen: str
    line: tuple[str, ...]
    san: str
    count: int = 0
    urls: list[str] = field(default_factory=list)


@dataclass
class Report:
    games: int = 0  # games of the right color that were analysed
    entered: int = 0  # of those, games that reached a repertoire position
    leaks: dict[int, Leak] = field(default_factory=dict)  # every position reached
    gaps: dict[tuple[int, str], Gap] = field(default_factory=dict)
    ended: int = 0  # games that followed the repertoire to the end of a line

    def ranked_leaks(self) -> list[Leak]:
        """Positions with at least one miss, most misses first."""
        hits = [lk for lk in self.leaks.values() if lk.wrong]
        return sorted(hits, key=lambda lk: (-lk.wrong, -lk.wrong / lk.reached, len(lk.line)))

    def ranked_gaps(self) -> list[Gap]:
        return sorted(self.gaps.values(), key=lambda g: (-g.count, len(g.line)))


def _expected_moves(rep: Repertoire) -> dict[int, Expected]:
    out: dict[int, tuple[float, Expected]] = {}
    for p in iter_prompts(rep):
        if p.key not in out or p.weight > out[p.key][0]:
            out[p.key] = (p.weight, Expected(p.uci, p.san, p.fen, tuple(p.line)))
    return {k: v for k, (_, v) in out.items()}


def _kept_replies(rep: Repertoire) -> dict[int, set[str]]:
    """Positions where the opponent moves, and the replies the repertoire keeps."""
    out: dict[int, set[str]] = defaultdict(set)
    board = rep.root_board()

    def walk(nodes: list[RepNode]) -> None:
        if nodes and not nodes[0].ours:
            out[position_key(board)].update(n.uci for n in nodes)
        for node in nodes:
            board.push_uci(node.uci)
            walk(node.children)
            board.pop()

    walk(rep.children)
    return out


def analyse(rep: Repertoire, games: Iterable[StoredGame]) -> Report:
    ours = _expected_moves(rep)
    theirs = _kept_replies(rep)
    our_color = rep.color
    color_name = "white" if our_color == chess.WHITE else "black"
    report = Report()

    for game in games:
        if game.color != color_name:
            continue
        parsed = chess.pgn.read_game(io.StringIO(game.pgn))
        if parsed is None or parsed.headers.get("SetUp") == "1":
            continue
        report.games += 1
        board = parsed.board()
        line: list[str] = []
        entered = False
        for move in parsed.mainline_moves():
            if board.ply() >= MAX_PLY:
                break
            key = position_key(board)
            san = board.san(move)
            if board.turn == our_color:
                exp = ours.get(key)
                if exp is None:
                    if entered:
                        report.ended += 1
                        break
                else:
                    if not entered:
                        entered = True
                        report.entered += 1
                    leak = report.leaks.setdefault(key, Leak(key, exp.fen, exp.line, exp.san))
                    leak.reached += 1
                    if move.uci() != exp.uci:
                        leak.wrong += 1
                        leak.played[san] += 1
                        leak.urls.append(game.url)
                        break
            else:
                kept = theirs.get(key)
                if not kept:
                    if entered:
                        report.ended += 1
                        break
                    line.append(san)
                    board.push(move)
                    continue
                if not entered:
                    entered = True
                    report.entered += 1
                # A reply the tree does not list is still covered when it
                # transposes into a position the repertoire prepares for.
                board.push(move)
                transposes = position_key(board) in ours
                board.pop()
                if move.uci() not in kept and not transposes:
                    gap = report.gaps.setdefault(
                        (key, move.uci()), Gap(board.fen(), tuple(line), san)
                    )
                    gap.count += 1
                    gap.urls.append(game.url)
                    break
            line.append(san)
            board.push(move)
    return report


def format_report(report: Report, top: int = 10) -> str:
    def moves(sans: tuple[str, ...]) -> str:
        # Lines always start from the initial position, so white moves on even plies.
        return " ".join(f"{i // 2 + 1}.{s}" if i % 2 == 0 else s for i, s in enumerate(sans))

    lines = [
        f"{report.games} games analysed, {report.entered} reached the repertoire, "
        f"{report.ended} followed it to the end of a line.",
    ]
    leaks = report.ranked_leaks()
    if leaks:
        lines.append("")
        lines.append("Where you left the repertoire:")
        for lk in leaks[:top]:
            played = ", ".join(f"{s} x{n}" if n > 1 else s for s, n in lk.played.most_common())
            lines.append(
                f"  after {moves(lk.line) or 'the start'}: wrong in {lk.wrong} of {lk.reached} "
                f"games. Repertoire: {lk.expected_san}, you played {played}"
            )
    gaps = report.ranked_gaps()
    if gaps:
        lines.append("")
        lines.append("Opponent replies the repertoire does not cover:")
        for g in gaps[:top]:
            lines.append(f"  {moves((*g.line, g.san))}: {g.count} game{'s' * (g.count > 1)}")
    return "\n".join(lines)
