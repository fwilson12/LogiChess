"""CLI: python -m ingest <dump.pgn.zst> --min-elo 1500 --max-elo 1900

Rerunning the same command resumes from the last committed batch.
"""

from __future__ import annotations

import argparse
import logging
import re
from pathlib import Path

from ingest.filters import GameFilter
from ingest.ingest import DEFAULT_BATCH, MAX_PLY, ingest


def default_output(source: Path, event: str, min_elo: int, max_elo: int) -> Path:
    # lichess_db_standard_rated_2026-11.pgn.zst -> data/lichess_2026-11_rapid_1500-1900.sqlite
    m = re.search(r"(\d{4}-\d{2})", source.name)
    month = m.group(1) if m else source.name.split(".")[0]
    tc = event.lower().replace("rated", "").strip().replace(" ", "-") or "all"
    return Path("data") / f"lichess_{month}_{tc}_{min_elo}-{max_elo}.sqlite"


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m ingest", description=__doc__)
    p.add_argument("source", type=Path, help=".pgn or .pgn.zst file")
    p.add_argument("--min-elo", type=int, required=True)
    p.add_argument("--max-elo", type=int, required=True)
    p.add_argument("--event", default="Rated Rapid", help="substring of the Event header")
    p.add_argument("--out", type=Path, help="output .sqlite (default: derived from filters)")
    p.add_argument("--batch-size", type=int, default=DEFAULT_BATCH)
    p.add_argument("--max-ply", type=int, default=MAX_PLY)
    p.add_argument("--max-games", type=int, help="stop after this many accepted games")
    p.add_argument(
        "--partial",
        action="store_true",
        help="input is truncated (implied when the filename contains '.part')",
    )
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    out = args.out or default_output(args.source, args.event, args.min_elo, args.max_elo)
    stats = ingest(
        args.source,
        out,
        GameFilter(args.min_elo, args.max_elo, args.event),
        batch_size=args.batch_size,
        max_ply=args.max_ply,
        max_games=args.max_games,
        partial=args.partial or ".part" in args.source.name,
    )
    state = "finished" if stats.finished else "paused (rerun to resume)"
    print(
        f"{out}: {stats.games_accepted} games added, {stats.games_seen} seen, "
        f"{stats.games_bad} unparseable, {state}"
    )


if __name__ == "__main__":
    main()
