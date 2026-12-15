"""CLI: python -m repertoire --db data/x.sqlite --color black --start "e4 d6" --name pirc"""

from __future__ import annotations

import argparse
from pathlib import Path

import chess

from engine import Engine
from engine.maia import band_rating, open_predictor
from repertoire.build import Builder, Settings
from repertoire.export import count, save
from tree import PositionDB


def main(argv: list[str] | None = None) -> None:
    d = Settings()
    p = argparse.ArgumentParser(prog="python -m repertoire", description=__doc__)
    p.add_argument("--db", type=Path, required=True, help="position DB from ingest")
    p.add_argument("--color", choices=["white", "black"], required=True)
    p.add_argument("--start", default="", help='SAN moves defining the opening, e.g. "e4 d6"')
    p.add_argument("--name", required=True)
    p.add_argument(
        "--force",
        action="append",
        default=[],
        help='SAN line whose moves for our side are fixed, e.g. "e4 d6 d4 Nf6" (repeatable)',
    )
    p.add_argument("--out-dir", type=Path, default=Path("data/repertoires"))
    p.add_argument("--max-moves", type=int, default=d.max_our_moves, help="our moves deep")
    p.add_argument("--margin", type=int, default=d.margin_cp, help="centipawns from best")
    p.add_argument("--min-freq", type=float, default=d.min_reply_freq)
    p.add_argument("--min-reply-games", type=int, default=d.min_reply_games)
    p.add_argument(
        "--coverage",
        type=int,
        default=d.coverage,
        metavar="N",
        help="keep opponent replies reached in at least 1 of N games (replaces --min-freq)",
    )
    p.add_argument("--depth", type=int, default=d.depth, help="engine depth")
    p.add_argument(
        "--no-maia", action="store_true", help="skip Maia for thin positions even if set up"
    )
    args = p.parse_args(argv)

    settings = Settings(
        max_our_moves=args.max_moves,
        margin_cp=args.margin,
        min_reply_freq=args.min_freq,
        min_reply_games=args.min_reply_games,
        coverage=args.coverage,
        depth=args.depth,
    )
    color = chess.WHITE if args.color == "white" else chess.BLACK
    with PositionDB(args.db) as db, Engine() as engine:
        maia = None if args.no_maia else open_predictor(band_rating(db.meta(), args.db))
        try:
            rep = Builder(db, engine, settings, maia).build(
                args.name, color, args.start.split(), [f.split() for f in args.force]
            )
        finally:
            if maia is not None:
                maia.close()
    pgn_path, json_path = save(rep, args.out_dir)
    ours, theirs = count(rep)
    print(f"{rep.name}: {ours} of our moves, {theirs} opponent replies")
    print(f"wrote {pgn_path} and {json_path}")


if __name__ == "__main__":
    main()
