"""Pull your games and find where they leave your repertoire.

    python -m games fetch --lichess NAME --chesscom NAME [--months 12]
    python -m games leaks pirc --time-class rapid [--last 100] [--apply] [--no-engine]

Usernames default to LICHESS_USERNAME and CHESSCOM_USERNAME from .env, so
after the first setup both commands run without them. LICHESS_TOKEN, if
set, is sent with Lichess requests (it raises the rate limit; no scopes are
needed for public games).
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from drill.store import DEFAULT_DB as DRILL_DB
from drill.store import DrillStore
from games.leaks import analyse, format_report
from games.sources import Fetcher, default_since, make_client, sync_chesscom, sync_lichess
from games.store import DEFAULT_DB, TIME_CLASSES, GameStore
from repertoire.export import load


def _usernames(args: argparse.Namespace) -> dict[str, str]:
    names = {
        "lichess": args.lichess or os.environ.get("LICHESS_USERNAME"),
        "chesscom": args.chesscom or os.environ.get("CHESSCOM_USERNAME"),
    }
    return {site: name for site, name in names.items() if name}


def cmd_fetch(args: argparse.Namespace) -> int:
    names = _usernames(args)
    if not names:
        print("Give --lichess and/or --chesscom, or set them in .env.", file=sys.stderr)
        return 2
    since = default_since(args.months)
    with GameStore(args.games_db) as store:
        if "lichess" in names:
            with make_client(os.environ.get("LICHESS_TOKEN")) as client:
                n = sync_lichess(store, Fetcher(client), names["lichess"], since)
            print(f"lichess/{names['lichess']}: {n} new games")
        if "chesscom" in names:
            # Chess.com's limits are undocumented; a short first wait is
            # enough for its occasional 429s.
            with make_client() as client:
                n = sync_chesscom(store, Fetcher(client, first_wait=5), names["chesscom"], since)
            print(f"chesscom/{names['chesscom']}: {n} new games")
    return 0


def cmd_leaks(args: argparse.Namespace) -> int:
    names = _usernames(args)
    if not names:
        print("Give --lichess and/or --chesscom, or set them in .env.", file=sys.stderr)
        return 2
    rep = load(Path(args.rep_dir) / f"{args.rep}.json")
    with GameStore(args.games_db) as store:
        games = list(
            store.games(
                names,
                color="white" if rep.color else "black",
                time_classes=args.time_class or None,
                rated_only=not args.casual,
                last=args.last,
            )
        )
    if args.no_engine:
        report = analyse(rep, games)
    else:
        from engine import Engine  # lazy: Stockfish starts only when needed

        with Engine() as engine:
            report = analyse(rep, games, engine)
    print(format_report(report, top=args.top))
    if args.apply:
        counts = {k: (lk.wrong, lk.reached) for k, lk in report.leaks.items() if lk.wrong}
        with DrillStore(args.drill_db) as drill:
            drill.sync(rep)
            pulled = drill.flag_leaks(rep.name, counts)
            added = drill.add_games_cards(
                rep.name,
                [
                    (m.key, m.fen, m.best_uci, m.best_san, list(m.line), m.count)
                    for m in report.misplays.values()
                ],
            )
        print(
            f"\nFlagged {len(counts)} positions in the drill queue "
            f"({pulled} reviews moved up to today), and added {added} new cards "
            "for off-book mistakes."
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    p = argparse.ArgumentParser(prog="python -m games", description=__doc__.split("\n")[0])
    p.add_argument("--games-db", default=str(DEFAULT_DB))
    p.add_argument("--lichess", help="Lichess username")
    p.add_argument("--chesscom", help="Chess.com username")
    sub = p.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("fetch", help="download new games into the local cache")
    f.add_argument("--months", type=int, default=12, help="how far back to go (default 12)")
    f.set_defaults(func=cmd_fetch)

    lk = sub.add_parser("leaks", help="where your games leave a repertoire")
    lk.add_argument("rep", help="repertoire name, e.g. pirc")
    lk.add_argument("--rep-dir", default=str(Path("data") / "repertoires"))
    lk.add_argument(
        "--time-class", action="append", choices=TIME_CLASSES, help="repeatable; default all"
    )
    lk.add_argument("--last", type=int, help="only the most recent N games of that color")
    lk.add_argument("--casual", action="store_true", help="include unrated games")
    lk.add_argument(
        "--no-engine", action="store_true", help="skip the Stockfish check of off-book moves"
    )
    lk.add_argument("--top", type=int, default=10)
    lk.add_argument("--apply", action="store_true", help="feed the leaks into the drill queue")
    lk.add_argument("--drill-db", default=str(DRILL_DB))
    lk.set_defaults(func=cmd_leaks)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
