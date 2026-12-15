"""An opening session as a course: whole lines from move 1, not loose positions.

A repertoire is a tree. To learn it the way a person learns from a book or a
coach, it is cut into lines, root to leaf, and taught one at a time: the main
line first (the one games reach most often), then each sideline, named by the
move where it leaves the lines already learned. Every move in a line keeps
the facts that explain it (how often it is played, how it scores, the
engine's eval, why the builder chose it), so each one can be explained.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field

import chess

from ingest.db import position_key
from repertoire import Repertoire, RepNode


@dataclass
class CourseMove:
    ply: int  # from the initial position
    uci: str
    san: str
    ours: bool
    fen: str  # position before the move
    key: int  # position key before the move (our moves: the drill card's key)
    games: int | None = None
    frequency: float | None = None
    score: float | None = None
    eval_cp: int | None = None
    reason: str = ""  # see RepNode.reason; "start" for the moves that define the opening
    transposition: bool = False

    def to_dict(self) -> dict:
        d = asdict(self)
        d["key"] = str(self.key)  # 64-bit keys do not survive JSON numbers in a browser
        return d


@dataclass
class CourseLine:
    id: str
    index: int
    name: str  # "Main line", or the move where it leaves earlier lines, e.g. "4.Be3"
    moves: list[CourseMove]
    reach: float  # chance a game follows this line to its end, from the opening's start
    start: int  # number of moves that define the opening (taught, not tested)
    branch: int = 0  # ply where it leaves the earlier lines; moves before it are review
    transposes: bool = False  # ends where another line continues

    @property
    def ours(self) -> list[CourseMove]:
        return [m for m in self.moves if m.ours and m.reason != "start"]

    def sans(self) -> list[str]:
        return [m.san for m in self.moves]

    def summary(self) -> dict:
        return {
            "id": self.id,
            "index": self.index,
            "name": self.name,
            "sans": self.sans(),
            "reach": self.reach,
            "start": self.start,
            "branch": self.branch,
            "length": len(self.moves),
            "our_moves": len(self.ours),
            "transposes": self.transposes,
        }

    def to_dict(self) -> dict:
        return {**self.summary(), "moves": [m.to_dict() for m in self.moves]}


def _numbered(san: str, ply: int) -> str:
    n = ply // 2 + 1
    return f"{n}.{san}" if ply % 2 == 0 else f"{n}...{san}"


def lines(rep: Repertoire, main: list[str] | None = None) -> list[CourseLine]:
    """Every root-to-leaf line of the repertoire, likeliest first. Lines that
    follow `main` (SAN from the start, e.g. the opening's book line) come
    first, so a King's Indian course opens with the King's Indian even when
    2.Nf3 is more common in the database."""
    board = chess.Board()
    prefix: list[CourseMove] = []
    for san in rep.prefix:
        move = board.parse_san(san)
        prefix.append(
            CourseMove(
                ply=board.ply(),
                uci=move.uci(),
                san=san,
                ours=board.turn == rep.color,
                fen=board.fen(),
                key=position_key(board),
                reason="start",
            )
        )
        board.push(move)

    # Where each position is continued in the tree, for lines that reach it
    # by another move order: the builder stops those early (a transposition),
    # but a student learning the line needs to see how it goes on.
    continued: dict[int, list[RepNode]] = {}

    def index(nodes: list[RepNode]) -> None:
        for node in nodes:
            board.push_uci(node.uci)
            if node.children and not node.transposition:
                continued.setdefault(position_key(board), node.children)
            index(node.children)
            board.pop()

    index(rep.children)

    found: list[tuple[list[CourseMove], float, bool]] = []
    path: list[CourseMove] = []

    def step(node: RepNode, transposition: bool) -> None:
        path.append(
            CourseMove(
                ply=board.ply(),
                uci=node.uci,
                san=node.san,
                ours=node.ours,
                fen=board.fen(),
                key=position_key(board),
                games=node.games,
                frequency=node.frequency,
                score=node.score,
                eval_cp=node.eval_cp,
                reason=node.reason,
                transposition=transposition,
            )
        )
        board.push_uci(node.uci)

    def follow(children: list[RepNode] | None) -> int:
        """Continue along the likeliest moves from a transposition; returns
        how many moves were added."""
        added = 0
        while children and added < 40:
            ours = [c for c in children if c.ours]
            node = ours[0] if ours else max(children, key=lambda c: c.frequency or 0.0)
            step(node, False)
            added += 1
            children = node.children or (
                continued.get(position_key(board)) if node.transposition else None
            )
        return added

    def walk(nodes: list[RepNode], reach: float) -> None:
        for node in nodes:
            step(node, node.transposition)
            r = reach if node.ours else reach * (node.frequency or 0.0)
            if node.children:
                walk(node.children, r)
            else:
                added = follow(continued.get(position_key(board))) if node.transposition else 0
                found.append((list(path), r, node.transposition))
                for _ in range(added):
                    board.pop()
                    path.pop()
            board.pop()
            path.pop()

    walk(rep.children, 1.0)
    if not found and prefix:
        found.append(([], 1.0, False))

    # Course order, as a book would teach it. The main line follows the
    # likeliest reply at every turn (not the likeliest whole line, which would
    # favour short lines that end early). Each next line is the one that
    # leaves the lines already taught at the likeliest point. Lines that
    # follow `main` (the opening's book moves) come before the rest.
    def cumulative(i: int) -> list[float]:
        r, out = 1.0, []
        for m in found[i][0]:
            if not m.ours:
                r *= m.frequency or 0.0
            out.append(r)
        return out

    cums = [cumulative(i) for i in range(len(found))]

    def follows(i: int) -> bool:
        sans = [m.san for m in prefix + found[i][0]]
        n = min(len(sans), len(main or []))
        return bool(main) and len(sans) > len(prefix) and sans[:n] == list(main or [])[:n]

    def diverge(i: int, taught: list[int]) -> float:
        """Reach at the first move where line i leaves every taught line."""
        best = 0
        for j in taught:
            same = 0
            for a, b in zip(found[i][0], found[j][0], strict=False):
                if a.uci != b.uci:
                    break
                same += 1
            best = max(best, same)
        c = cums[i]
        return c[min(best, len(c) - 1)] if c else 0.0

    remaining = list(range(len(found)))
    order: list[int] = []
    while remaining:
        pool = [i for i in remaining if follows(i)] or remaining
        if not order:
            pick = max(pool, key=lambda i: (cums[i], len(cums[i])))
        else:
            pick = max(pool, key=lambda i: (diverge(i, order), cums[i]))
        order.append(pick)
        remaining.remove(pick)
    out: list[CourseLine] = []
    for index, i in enumerate(order):
        body, reach, transposes = found[i]
        moves = prefix + body
        ucis = " ".join(m.uci for m in moves)
        lid = hashlib.sha1(ucis.encode()).hexdigest()[:12]
        branch = 0
        for prev in out:
            same = 0
            for a, b in zip(prev.moves, moves, strict=False):
                if a.uci != b.uci:
                    break
                same += 1
            branch = max(branch, same)
        if not out:
            name = "Main line"
        elif branch < len(moves):
            name = _numbered(moves[branch].san, moves[branch].ply)
        else:
            name = f"Line {index + 1}"
        out.append(
            CourseLine(
                id=lid,
                index=index,
                name=name,
                moves=moves,
                reach=reach,
                start=len(prefix),
                branch=branch,
                transposes=transposes,
            )
        )
    return out


def fact(m: CourseMove, color: chess.Color) -> str:
    """One plain line of facts about a move, shown when the coach has not
    written about it yet, and given to the coach as grounding."""
    if m.reason == "start":
        return "One of the moves that define the opening."
    parts: list[str] = []
    if m.ours:
        why = {
            "practical": "chosen because it scores best at your level among moves the engine rates "
            "close to its best",
            "engine": "the engine's choice (too few games here to trust the statistics)",
            "forced": "kept because you chose this line",
            "style": "part of the opening's setup, and the engine rates it close to its best",
        }.get(m.reason, "")
        if why:
            parts.append(why[0].upper() + why[1:])
    else:
        if m.frequency is not None:
            parts.append(f"Played in {m.frequency:.0%} of games here")
        if m.reason == "maia":
            parts.append("predicted by Maia (few games in the database)")
    if m.games:
        side = "you score" if m.ours else "it scores"
        if m.score is not None:
            parts.append(f"{m.games:,} games, {side} {m.score:.0%}")
        else:
            parts.append(f"{m.games:,} games")
    if m.ours and m.eval_cp is not None:
        parts.append(f"engine eval {m.eval_cp / 100:+.2f} for you")
    if m.transposition:
        parts.append("the position is covered in another line")
    return ("; ".join(parts) + ".") if parts else ""


@dataclass
class LineNotes:
    intro: str = ""
    moves: dict[int, str] = field(default_factory=dict)  # ply -> note
