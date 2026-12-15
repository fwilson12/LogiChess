"""Run the drill UI: python -m web [--db data/x.sqlite] [--port 8000]"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import uvicorn
from dotenv import load_dotenv

from coach.store import DEFAULT_DB as NOTES_DB
from drill.models import DEFAULT_DB as MODELS_DB
from drill.models import make_fetcher
from drill.store import DEFAULT_DB as DRILL_DB
from games.store import DEFAULT_DB as GAMES_DB
from web.server import CHESSGROUND, create_app
from web.service import Service


def newest_db() -> Path | None:
    dbs = sorted(Path("data").glob("lichess_*.sqlite"), key=lambda p: p.stat().st_mtime)
    return dbs[-1] if dbs else None


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m web", description=__doc__)
    p.add_argument("--db", type=Path, help="position DB (default: newest in data/)")
    p.add_argument("--port", type=int, default=8000)
    args = p.parse_args(argv)

    if not CHESSGROUND.exists():
        sys.exit("Front-end assets missing. Run: npm install --prefix web")

    def engine_factory():
        from engine import Engine  # imported lazily: browsing works without Stockfish

        return Engine()

    def predictor_factory(db_path: Path | None):
        from engine.maia import band_rating, open_predictor
        from tree import PositionDB

        if db_path is None:
            return None
        with PositionDB(db_path) as db:
            return open_predictor(band_rating(db.meta(), db_path))

    def provider_factory():
        # The coach backend from .env (claude_cli by default). Only used when
        # the user asks: Explain in the explorer, or reading a typed request.
        from coach.providers import get_provider

        return get_provider()

    load_dotenv()
    service = Service(
        db_path=args.db or newest_db(),
        rep_dir=Path("data") / "repertoires",
        drill_path=DRILL_DB,
        engine_factory=engine_factory,
        notes_path=NOTES_DB,
        predictor_factory=predictor_factory,
        models_path=MODELS_DB,
        fetcher_factory=make_fetcher,
        games_path=GAMES_DB,
        provider_factory=provider_factory,
    )
    print(f"LogiChess on http://localhost:{args.port}  (db: {service.db_path})")
    uvicorn.run(create_app(service), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
