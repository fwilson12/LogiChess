"""Leak analysis: where the user's real games left the repertoire.

Each game is walked against the repertoire by position key, so a game that
reaches a repertoire position by another move order still counts. Walking
stops at the first of:

- a leak: the user played something other than the repertoire move,
- an opponent reply the repertoire does not cover (a coverage gap),
- the end of the prepared line, or the ingest depth.

When the game stopped because the opponent left the repertoire (or the line
ran out), an engine can then check the user's next few moves: a move that
drops a pawn or more against Stockfish's choice is a misplay, the other half
of "where did my opening go wrong".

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
from repertoire.build import Analyzer, Repertoire, RepNode

MAX_PLY = 30  # Same depth as ingest: past it the repertoire has nothing to say.
# Off-book checking settings. Depth 14 is plenty to see a dropped pawn and
# keeps a few hundred games to minutes.
CHECK_DEPTH = 14
CHECK_MOVES = 3  # how many of the user's moves after the book to examine
MISPLAY_CP = 100  # a pawn or more worse than the engine's move
DECIDED_CP = 400  # past this the game is decided; losing more is not an opening lesson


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
class Misplay:
    """A move after the book that lost a pawn or more against the engine's move."""

    key: int
    fen: str
    line: tuple[str, ...]
    best_uci: str
    best_san: str
    count: int = 0
    worst_loss_cp: int = 0
    played: Counter[str] = field(default_factory=Counter)
    urls: list[str] = field(default_factory=list)


@dataclass
class Report:
    games: int = 0  # games of the right color that were analysed
    entered: int = 0  # of those, games that reached a repertoire position
    leaks: dict[int, Leak] = field(default_factory=dict)  # every position reached
    gaps: dict[tuple[int, str], Gap] = field(default_factory=dict)
    ended: int = 0  # games that followed the repertoire to the end of a line
    checked: int = 0  # games whose off-book moves the engine looked at
    misplays: dict[int, Misplay] = field(default_factory=dict)
    color: chess.Color = chess.WHITE  # the user's side in these games

    def ranked_leaks(self) -> list[Leak]:
        """Positions with at least one miss, most misses first."""
        hits = [lk for lk in self.leaks.values() if lk.wrong]
        return sorted(hits, key=lambda lk: (-lk.wrong, -lk.wrong / lk.reached, len(lk.line)))

    def ranked_gaps(self) -> list[Gap]:
        return sorted(self.gaps.values(), key=lambda g: (-g.count, len(g.line)))

    def ranked_misplays(self) -> list[Misplay]:
        return sorted(
            self.misplays.values(), key=lambda m: (-m.count, -m.worst_loss_cp, len(m.line))
        )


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


def _check_off_book(
    report: Report,
    engine: Analyzer,
    board: chess.Board,
    line: list[str],
    moves: list[chess.Move],
    url: str,
) -> None:
    """Engine-check the user's next CHECK_MOVES moves; record the first misplay."""
    board = board.copy()
    line = list(line)
    ours_seen = 0
    for move in moves:
        if ours_seen >= CHECK_MOVES:
            return
        san = board.san(move)
        if board.turn == report.color:
            ours_seen += 1
            best = engine.analyse(board, depth=CHECK_DEPTH, multipv=1).best
            if best is not None and abs(best.cp) < DECIDED_CP and move.uci() != best.move:
                after = board.copy()
                after.push(move)
                reply = engine.analyse(after, depth=CHECK_DEPTH, multipv=1).best
                # Scores are from the side to move: flip the reply's to our side.
                played_cp = -reply.cp if reply is not None else 0
                loss = best.cp - played_cp
                if loss >= MISPLAY_CP:
                    key = position_key(board)
                    mp = report.misplays.get(key)
                    if mp is None:
                        best_move = chess.Move.from_uci(best.move)
                        mp = Misplay(key, board.fen(), tuple(line), best.move, board.san(best_move))
                        report.misplays[key] = mp
                    mp.count += 1
                    mp.worst_loss_cp = max(mp.worst_loss_cp, loss)
                    mp.played[san] += 1
                    mp.urls.append(url)
                    return
        line.append(san)
        board.push(move)


def analyse(rep: Repertoire, games: Iterable[StoredGame], engine: Analyzer | None = None) -> Report:
    """Walk games against the repertoire. With an engine, also check the
    user's first moves after the book ends (opponent off book or line over)."""
    ours = _expected_moves(rep)
    theirs = _kept_replies(rep)
    our_color = rep.color
    color_name = "white" if our_color == chess.WHITE else "black"
    report = Report(color=our_color)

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
        off_book = False
        moves = list(parsed.mainline_moves())
        i = 0
        for i, move in enumerate(moves):  # noqa: B007 (i is used after the loop)
            if board.ply() >= MAX_PLY:
                break
            key = position_key(board)
            san = board.san(move)
            if board.turn == our_color:
                exp = ours.get(key)
                if exp is None:
                    if entered:
                        report.ended += 1
                        off_book = True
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
                        off_book = True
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
                    off_book = True
                    break
            line.append(san)
            board.push(move)
        if off_book and engine is not None:
            report.checked += 1
            _check_off_book(report, engine, board, line, moves[i:], game.url)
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
    misplays = report.ranked_misplays()
    if misplays:
        lines.append("")
        lines.append(
            f"Mistakes in your first moves after the book ({report.checked} games checked):"
        )
        for mp in misplays[:top]:
            played = ", ".join(f"{s} x{n}" if n > 1 else s for s, n in mp.played.most_common())
            lines.append(
                f"  after {moves(mp.line)}: you played {played}, engine prefers {mp.best_san} "
                f"(up to {mp.worst_loss_cp / 100:.1f} pawns lost)"
            )
    gaps = report.ranked_gaps()
    if gaps:
        lines.append("")
        lines.append("Opponent replies the repertoire does not cover:")
        for g in gaps[:top]:
            lines.append(f"  {moves((*g.line, g.san))}: {g.count} game{'s' * (g.count > 1)}")
    return "\n".join(lines)
