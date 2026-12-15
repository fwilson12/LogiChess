"""Theme index and search from the command line.

python -m themes index --mine
python -m themes index --dump data/raw/<dump>.pgn.zst --limit 50000
python -m themes search pawn_storm_against --color black --opening kid
python -m themes stats
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

from games.store import DEFAULT_DB as GAMES_DB
from games.store import GameStore
from themes.features import BY_ID, THEMES, from_mask
from themes.index import DEFAULT_DB, ThemeIndex, index_dump, index_mine
from themes.search import search


def cmd_index(args: argparse.Namespace) -> int:
    with ThemeIndex(args.db) as index:
        if args.mine:
            with GameStore(args.games_db) as store:
                n = index_mine(index, store)
            print(f"your games: {n} indexed")
        if args.dump:

            def progress(added: int, offset: int) -> None:
                print(f"  {added:,} games, {offset / 1e6:,.0f} MB in", flush=True)

            n = index_dump(index, args.dump, args.limit, args.min_elo, progress)
            print(f"{args.dump.name}: {n:,} games indexed")
        print(index.counts())
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    bad = [t for t in args.themes if t not in BY_ID]
    if bad:
        print(f"unknown themes: {bad}. Known: {[t.id for t in THEMES]}", file=sys.stderr)
        return 2
    with ThemeIndex(args.db) as index:
        found = search(index, args.themes, args.color, args.opening, args.phase, limit=args.limit)
    for c in found:
        i = c.info
        print(
            f"{c.source:5} shared={c.shared:2} {i.get('white')} - {i.get('black')} ply {c.ply}  "
            f"{','.join(c.tags)}\n      {c.fen}  {c.url or ''}"
        )
    print(f"{len(found)} positions")
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    with ThemeIndex(args.db) as index:
        print(index.counts())
        tally: Counter[str] = Counter()
        for (mask,) in index.conn.execute("SELECT tags FROM positions"):
            tally.update(from_mask(mask))
    for tag, n in tally.most_common():
        print(f"  {tag:22} {n:,}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="python -m themes",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--db", type=Path, default=DEFAULT_DB)
    sub = p.add_subparsers(dest="cmd", required=True)

    i = sub.add_parser("index", help="index your games and/or a dump")
    i.add_argument("--mine", action="store_true", help="index your games from games.sqlite")
    i.add_argument("--games-db", type=Path, default=GAMES_DB)
    i.add_argument("--dump", type=Path, help=".pgn or .pgn.zst file")
    i.add_argument("--limit", type=int, default=20_000, help="games to add this run")
    i.add_argument("--min-elo", type=int, default=1400)
    i.set_defaults(func=cmd_index)

    s = sub.add_parser("search", help="list matching positions")
    s.add_argument("themes", nargs="+")
    s.add_argument("--color", choices=["white", "black"], default="black")
    s.add_argument("--opening")
    s.add_argument("--phase", choices=["opening", "middlegame", "endgame"], default="middlegame")
    s.add_argument("--limit", type=int, default=20)
    s.set_defaults(func=cmd_search)

    st = sub.add_parser("stats", help="positions per tag")
    st.set_defaults(func=cmd_stats)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
