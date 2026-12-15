"""CLI: load a repertoire into the drill store, or drill it in the terminal.

    python -m drill sync data/repertoires/pirc.json
    python -m drill run pirc
    python -m drill stats pirc

The terminal drill is a stopgap until the web UI exists.
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

import chess

from drill.store import DEFAULT_DB, DEFAULT_NEW_PER_DAY, DrillStore
from repertoire.export import load


def _run(store: DrillStore, rep: str, new_per_day: int) -> None:
    queue = store.queue(rep, new_per_day=new_per_day)
    if not queue:
        print("Nothing due. Come back later.")
        return
    print(
        f"{len(queue)} cards ({sum(c.is_new for c in queue)} new). Enter moves in SAN, q to quit."
    )
    for card in queue:
        board = chess.Board(card.fen)
        print()
        print(board.unicode(invert_color=True, borders=False, orientation=board.turn))
        print(" ".join(card.line) or "(start)", "  NEW" if card.is_new else "")
        t0 = time.monotonic()
        while True:
            text = input("Your move: ").strip()
            if text == "q":
                return
            try:
                move = board.parse_san(text)
                break
            except ValueError:
                print("Not a legal move here.")
        ms = int((time.monotonic() - t0) * 1000)
        correct, _ = store.answer(rep, card.key, move.uci(), duration_ms=ms)
        print("Correct." if correct else f"No: the repertoire plays {card.san}.")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m drill", description=__doc__)
    p.add_argument("--db", type=Path, default=DEFAULT_DB)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sync", help="add or update cards from a repertoire JSON")
    s.add_argument("repertoire", type=Path)
    r = sub.add_parser("run", help="drill due and new cards in the terminal")
    r.add_argument("rep")
    r.add_argument("--new-per-day", type=int, default=DEFAULT_NEW_PER_DAY)
    st = sub.add_parser("stats")
    st.add_argument("rep")
    args = p.parse_args(argv)

    with DrillStore(args.db) as store:
        if args.cmd == "sync":
            rep = load(args.repertoire)
            added, changed, removed = store.sync(rep)
            print(f"{rep.name}: {added} added, {changed} changed, {removed} removed")
        elif args.cmd == "run":
            _run(store, args.rep, args.new_per_day)
        else:
            s = store.stats(args.rep)
            s["due_7d"] = store.due_within(args.rep, 7)
            print(", ".join(f"{k} {v}" for k, v in s.items()))


if __name__ == "__main__":
    main()
