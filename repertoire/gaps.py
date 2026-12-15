"""Biggest gaps: the most likely positions a repertoire leaves uncovered.

    python -m repertoire.gaps data/repertoires/pirc.json --db data/x.sqlite

A gap is either an opponent reply the tree pruned ("pruned") or a line that
ends with us to move ("depth" when the move cap cut it, "no move" when the
builder found nothing to play). Each is ranked by its reach: the chance that
a game following the repertoire arrives there, the same product of reply
frequencies the coverage target uses.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

from ingest.db import position_key
from repertoire.build import Repertoire, RepNode
from repertoire.export import load
from tree import PositionDB

GAP_MIN_GAMES = 3


@dataclass(frozen=True, slots=True)
class Gap:
    moves: list[str]  # UCI from the start position up to and including the gap
    sans: list[str]
    reach: float
    kind: str  # "pruned", "depth" or "no move"
    games: int  # DB games through the uncovered move or position
    fen: str  # position at the gap: after the pruned reply, or with us to move

    @property
    def one_in(self) -> int:
        """Reach as "1 in N games", the unit the coverage target uses."""
        return round(1 / self.reach) if self.reach > 0 else 0


def _covered_keys(rep: Repertoire) -> set[int]:
    board = rep.root_board()
    keys = {position_key(board)}

    def walk(nodes: list[RepNode]) -> None:
        for node in nodes:
            board.push_uci(node.uci)
            keys.add(position_key(board))
            walk(node.children)
            board.pop()

    walk(rep.children)
    return keys


def find_gaps(
    rep: Repertoire, db: PositionDB, limit: int | None = 20, min_games: int = 1
) -> list[Gap]:
    """min_games drops pruned replies seen in fewer games. Deep in the tree a
    position may have three games, and one odd move among them claims a third
    of the reach: worth hiding from a "what should I study next" list."""
    covered = _covered_keys(rep)
    board = rep.root_board()
    sans = list(rep.prefix)
    gaps: list[Gap] = []

    def add(kind: str, reach: float, games: int) -> None:
        uci = [m.uci() for m in board.move_stack]
        gaps.append(Gap(uci, list(sans), reach, kind, games, board.fen()))

    def walk(nodes: list[RepNode], reach: float, our_moves: int) -> None:
        if board.is_game_over():
            return
        if board.turn == rep.color:
            if not nodes:
                kind = "depth" if our_moves >= rep.settings.max_our_moves else "no move"
                add(kind, reach, db.position(board).games)
                return
        else:
            kept = {n.uci for n in nodes}
            for m in db.moves(board):
                if m.uci in kept or m.games < min_games:
                    continue
                board.push_uci(m.uci)
                # A pruned reply that transposes into a covered position is
                # not a hole: the user already knows what to do there.
                if position_key(board) not in covered:
                    sans.append(m.san)
                    add("pruned", reach * m.frequency, m.games)
                    sans.pop()
                board.pop()

        for node in nodes:
            child_reach = reach if node.ours else reach * (node.frequency or 0.0)
            board.push_uci(node.uci)
            sans.append(node.san)
            if not node.transposition:
                walk(node.children, child_reach, our_moves + node.ours)
            sans.pop()
            board.pop()

    walk(rep.children, 1.0, 0)
    gaps.sort(key=lambda g: g.reach, reverse=True)
    return gaps[:limit] if limit else gaps


def format_line(sans: list[str]) -> str:
    out: list[str] = []
    for ply, san in enumerate(sans):
        if ply % 2 == 0:
            out.append(f"{ply // 2 + 1}.")
        out.append(san)
    return " ".join(out)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m repertoire.gaps", description=__doc__)
    p.add_argument("repertoire", type=Path, help="repertoire JSON")
    p.add_argument("--db", type=Path, required=True, help="position DB the tree was built from")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument(
        "--min-games", type=int, default=GAP_MIN_GAMES, help="hide pruned replies seen less"
    )
    args = p.parse_args(argv)

    rep = load(args.repertoire)
    with PositionDB(args.db) as db:
        gaps = find_gaps(rep, db, args.limit, args.min_games)
    if not gaps:
        print("No gaps: every line the database knows is covered.")
        return
    for g in gaps:
        print(f"1 in {g.one_in:>6,}  {g.kind:<8} {g.games:>6} games  {format_line(g.sans)}")


if __name__ == "__main__":
    main()
