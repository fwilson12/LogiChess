"""Model games: real games that pass through the end of a drilled line,
continued move by move as "guess the move" for our side.

The position DB keeps counts, not game ids (its schema is pinned), so games
come from two other places, both cached in data/models.sqlite:

1. The local dump, indexed offline for one repertoire:
       python -m drill.models index pirc --dump data/raw/lichess_db_...pgn.zst
   This keeps the highest-rated games through each position after our moves.
2. The Lichess opening explorer (rated rapid/classical games at 2000+, then
   the masters database), at drill time, when the index has nothing. The
   explorer has been unreliable in 2026, so it is a fallback, every answer
   is cached, and a failure only means no model game this time.

Higher-rated games come first: the point is to see how the plans are meant
to go, and at 1500-1900 the continuation is often a different game by move 15.
"""

from __future__ import annotations

import argparse
import heapq
import io
import json
import logging
import os
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import chess
import chess.pgn

from engine.types import Analysis
from ingest.db import position_key
from ingest.filters import RESULTS, san_tokens
from ingest.pgn_stream import iter_games, open_stream

log = logging.getLogger(__name__)

DEFAULT_DB = Path("data") / "models.sqlite"
EXPLORER = "https://explorer.lichess.ovh"
LICHESS = "https://lichess.org"
# Our moves to guess per model game: long enough to see the plan unfold,
# short enough to finish in a couple of minutes.
GUESS_MOVES = 12
# A game must go on this many plies past the position to be worth showing.
MIN_CONTINUATION = 10

_SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
  source    TEXT    NOT NULL,   -- dump, lichess or masters
  game_id   TEXT    NOT NULL,
  white     TEXT    NOT NULL,
  black     TEXT    NOT NULL,
  white_elo INTEGER,
  black_elo INTEGER,
  result    TEXT    NOT NULL,
  url       TEXT,
  moves     TEXT    NOT NULL,   -- JSON list of UCI moves from the start position
  PRIMARY KEY (source, game_id)
);
CREATE TABLE IF NOT EXISTS hits (
  key     INTEGER NOT NULL,     -- position key (Zobrist, signed) the game passes through
  source  TEXT    NOT NULL,
  game_id TEXT    NOT NULL,
  ply     INTEGER NOT NULL,     -- plies played when the position is reached
  PRIMARY KEY (key, source, game_id)
);
CREATE TABLE IF NOT EXISTS lookups (
  key       INTEGER NOT NULL,   -- explorer queries already made, found or not
  source    TEXT    NOT NULL,
  looked_at REAL    NOT NULL,
  PRIMARY KEY (key, source)
);
"""


@dataclass(frozen=True, slots=True)
class ModelGame:
    source: str
    game_id: str
    white: str
    black: str
    white_elo: int | None
    black_elo: int | None
    result: str
    url: str | None
    moves: list[str]

    @property
    def avg_elo(self) -> int:
        elos = [e for e in (self.white_elo, self.black_elo) if e]
        return sum(elos) // len(elos) if elos else 0


def find_ply(moves: list[str], key: int) -> int | None:
    """Plies played when the game first reaches the position, by any move order."""
    board = chess.Board()
    if position_key(board) == key:
        return 0
    for i, uci in enumerate(moves):
        board.push_uci(uci)
        if position_key(board) == key:
            return i + 1
    return None


class ModelStore:
    def __init__(self, path: str | Path = DEFAULT_DB) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.executescript(_SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> ModelStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def add(self, game: ModelGame, hits: dict[int, int]) -> None:
        """Store a game and the positions (key -> ply) it is a model for."""
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO games VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    game.source,
                    game.game_id,
                    game.white,
                    game.black,
                    game.white_elo,
                    game.black_elo,
                    game.result,
                    game.url,
                    json.dumps(game.moves),
                ),
            )
            self.conn.executemany(
                "INSERT OR REPLACE INTO hits VALUES (?, ?, ?, ?)",
                [(key, game.source, game.game_id, ply) for key, ply in hits.items()],
            )

    def find(self, key: int) -> list[tuple[ModelGame, int]]:
        """Games through the position with their ply, strongest players first."""
        rows = self.conn.execute(
            "SELECT g.source, g.game_id, g.white, g.black, g.white_elo, g.black_elo, "
            "g.result, g.url, g.moves, h.ply FROM hits h "
            "JOIN games g ON g.source = h.source AND g.game_id = h.game_id WHERE h.key = ?",
            (key,),
        ).fetchall()
        out = [(ModelGame(*r[:8], moves=json.loads(r[8])), r[9]) for r in rows]
        out = [(g, ply) for g, ply in out if len(g.moves) - ply >= MIN_CONTINUATION]
        out.sort(key=lambda gp: (-gp[0].avg_elo, gp[0].source, gp[0].game_id))
        return out

    def looked_up(self, key: int, source: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM lookups WHERE key = ? AND source = ?", (key, source)
        ).fetchone()
        return row is not None

    def mark_looked_up(self, key: int, source: str) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO lookups VALUES (?, ?, ?)", (key, source, time.time())
            )


# -- local dump ----------------------------------------------------------------


def _model_headers_ok(headers: dict[str, str]) -> bool:
    # Slower games only: bullet and blitz continuations show what was quick
    # to play, not what the position asks for.
    event = headers.get("Event", "")
    if "Rated" not in event or not ("Rapid" in event or "Classical" in event):
        return False
    if headers.get("Variant", "Standard") != "Standard" or "FEN" in headers:
        return False
    if headers.get("Result") not in RESULTS:
        return False
    return headers.get("WhiteElo", "?").isdigit() and headers.get("BlackElo", "?").isdigit()


def index_dump(
    store: ModelStore,
    dump: str | Path,
    targets: set[int],
    per_key: int = 5,
    max_ply: int = 30,
    max_games: int | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> int:
    """Scan a PGN dump for games through any target position and keep the
    per_key highest-rated ones for each. Returns how many games were stored."""
    best: dict[int, list[tuple[int, int, ModelGame, int]]] = {}
    seen = 0
    with open_stream(dump) as stream:
        for n, raw in enumerate(iter_games(stream, drop_last=True)):
            if max_games is not None and seen >= max_games:
                break
            if progress and n % 50_000 == 0:
                progress(n, seen)
            if not _model_headers_ok(raw.headers):
                continue
            seen += 1
            sans = san_tokens(raw.movetext)
            board = chess.Board()
            hits: dict[int, int] = {}
            try:
                for ply, san in enumerate(sans[:max_ply], start=1):
                    board.push_san(san)
                    key = position_key(board)
                    if key in targets and len(sans) - ply >= MIN_CONTINUATION:
                        hits.setdefault(key, ply)
            except ValueError:
                continue
            if not hits:
                continue
            h = raw.headers
            elo = (int(h["WhiteElo"]) + int(h["BlackElo"])) // 2
            game_id = h.get("Site", "").rstrip("/").split("/")[-1] or f"offset{raw.start_offset}"
            try:
                moves = _sans_to_uci(sans)
            except ValueError:
                continue
            game = ModelGame(
                source="dump",
                game_id=game_id,
                white=h.get("White", "?"),
                black=h.get("Black", "?"),
                white_elo=int(h["WhiteElo"]),
                black_elo=int(h["BlackElo"]),
                result=h["Result"],
                url=h.get("Site") or None,
                moves=moves,
            )
            for key, ply in hits.items():
                heap = best.setdefault(key, [])
                # The offset breaks elo ties so the heap never compares games.
                item = (elo, -raw.start_offset, game, ply)
                if len(heap) < per_key:
                    heapq.heappush(heap, item)
                elif item[:2] > heap[0][:2]:
                    heapq.heapreplace(heap, item)

    by_game: dict[str, tuple[ModelGame, dict[int, int]]] = {}
    for key, heap in best.items():
        for _, _, game, ply in heap:
            by_game.setdefault(game.game_id, (game, {}))[1][key] = ply
    for game, hits in by_game.values():
        store.add(game, hits)
    return len(by_game)


def _sans_to_uci(sans: list[str]) -> list[str]:
    board = chess.Board()
    out = []
    for san in sans:
        move = board.parse_san(san)
        out.append(move.uci())
        board.push(move)
    return out


# -- Lichess explorer ----------------------------------------------------------


class Getter(Protocol):
    def get(self, url: str, **kwargs: object): ...


def _pgn_game(pgn: str, source: str, game_id: str, url: str | None) -> ModelGame | None:
    game = chess.pgn.read_game(io.StringIO(pgn))
    if game is None or game.errors:
        return None
    h = game.headers

    def elo(side: str) -> int | None:
        v = h.get(f"{side}Elo", "")
        return int(v) if v.isdigit() else None

    return ModelGame(
        source=source,
        game_id=game_id,
        white=h.get("White", "?"),
        black=h.get("Black", "?"),
        white_elo=elo("White"),
        black_elo=elo("Black"),
        result=h.get("Result", "*"),
        url=url,
        moves=[m.uci() for m in game.mainline_moves()],
    )


def explorer_games(
    fetcher: Getter, board: chess.Board, source: str, limit: int = 4
) -> list[ModelGame]:
    """Top games through board from the explorer's lichess or masters database."""
    params = {"fen": board.fen(), "moves": "0", "topGames": str(limit)}
    if source == "lichess":
        params |= {"variant": "standard", "speeds": "rapid,classical", "ratings": "2000,2200,2500"}
        params["recentGames"] = "0"
    res = fetcher.get(f"{EXPLORER}/{source}", params=params)
    if res.status_code != 200:
        raise RuntimeError(f"explorer answered {res.status_code}")
    out: list[ModelGame] = []
    for g in res.json().get("topGames", [])[:limit]:
        gid = g.get("id")
        if not gid:
            continue
        if source == "masters":
            pgn_url, url = f"{EXPLORER}/masters/pgn/{gid}", None
        else:
            pgn_url, url = f"{LICHESS}/game/export/{gid}", f"{LICHESS}/{gid}"
        pres = fetcher.get(
            pgn_url,
            params={"clocks": "false", "evals": "false"},
            headers={"Accept": "application/x-chess-pgn"},
        )
        if pres.status_code != 200:
            continue
        if game := _pgn_game(pres.text, source, gid, url):
            out.append(game)
    return out


def find_model_games(
    store: ModelStore, board: chess.Board, fetcher: Getter | None = None
) -> list[tuple[ModelGame, int]]:
    """Games through board: the local index first, then the explorer (once
    per position and source, cached whatever it returns)."""
    key = position_key(board)
    found = store.find(key)
    if found or fetcher is None:
        return found
    for source in ("lichess", "masters"):
        if store.looked_up(key, source):
            continue
        try:
            games = explorer_games(fetcher, board, source)
        except Exception as e:  # network or explorer trouble: no model game, not an error
            log.warning("explorer %s lookup failed: %s", source, e)
            continue
        for game in games:
            ply = find_ply(game.moves, key)
            if ply is not None:
                store.add(game, {key: ply})
        store.mark_looked_up(key, source)
        found = store.find(key)
        if found:
            return found
    return found


def make_fetcher() -> Getter:
    from dotenv import load_dotenv

    from games.sources import Fetcher, make_client

    load_dotenv()
    # Two tries: a drill should not hang for minutes on a rate limit. The
    # lookup is cached either way, and the explorer is optional.
    return Fetcher(make_client(os.environ.get("LICHESS_TOKEN")), max_tries=2)


# -- guess the move --------------------------------------------------------------


class Analyzer(Protocol):
    def analyse(self, board: chess.Board, depth: int = ..., multipv: int = ...) -> Analysis: ...


@dataclass(frozen=True, slots=True)
class Step:
    fen: str  # position before the move
    uci: str
    san: str
    ours: bool


def guess_steps(game: ModelGame, ply: int, color: chess.Color, our_moves: int = GUESS_MOVES):
    """The game from ply onward, up to our_moves moves of ours."""
    board = chess.Board()
    for uci in game.moves[:ply]:
        board.push_uci(uci)
    steps: list[Step] = []
    ours = 0
    for uci in game.moves[ply:]:
        move = chess.Move.from_uci(uci)
        mine = board.turn == color
        steps.append(Step(board.fen(), uci, board.san(move), mine))
        board.push(move)
        ours += mine
        if ours == our_moves:
            break
    return steps


def score_guess(
    analyzer: Analyzer, fen: str, guess: str, game_move: str, margin_cp: int, depth: int = 14
) -> tuple[str, int | None]:
    """("game", 0) when the guess is the game move, ("engine", loss) when the
    engine rates it within margin_cp of its best move, else ("miss", loss).
    Loss is in centipawns from the side to move's point of view."""
    board = chess.Board(fen)
    try:
        move = board.parse_uci(guess)  # also normalises king-takes-rook castling
    except ValueError:
        return "miss", None
    if move.uci() == game_move:
        return "game", 0
    analysis = analyzer.analyse(board, depth=depth, multipv=5)
    if not analysis.lines:
        return "miss", None
    best = analysis.lines[0].cp
    line = next((ln for ln in analysis.lines if ln.move == move.uci()), None)
    if line is not None:
        cp = line.cp
    else:
        board.push(move)
        if board.is_checkmate():
            cp = best  # a mating move the multipv missed cannot be worse
        elif board.is_game_over():
            cp = 0
        else:
            reply = analyzer.analyse(board, depth=depth, multipv=1).best
            cp = -reply.cp if reply else best
    loss = max(0, best - cp)
    return ("engine" if loss <= margin_cp else "miss"), loss


# -- CLI -------------------------------------------------------------------------


def _targets(rep_path: Path) -> set[int]:
    """Positions right after each of our moves: where a drilled line can end."""
    from repertoire.export import load

    rep = load(rep_path)
    board = rep.root_board()
    keys: set[int] = set()

    def walk(nodes) -> None:
        for node in nodes:
            board.push_uci(node.uci)
            if node.ours:
                keys.add(position_key(board))
            walk(node.children)
            board.pop()

    walk(rep.children)
    return keys


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m drill.models", description=__doc__)
    p.add_argument("--db", type=Path, default=DEFAULT_DB)
    sub = p.add_subparsers(dest="cmd", required=True)
    ix = sub.add_parser("index", help="find model games for a repertoire in a PGN dump")
    ix.add_argument("rep", help="repertoire name (data/repertoires/<rep>.json) or JSON path")
    ix.add_argument("--dump", type=Path, required=True)
    ix.add_argument("--per-position", type=int, default=5)
    ix.add_argument("--max-games", type=int, help="stop after this many rapid/classical games")
    args = p.parse_args(argv)

    rep_path = Path(args.rep)
    if not rep_path.suffix:
        rep_path = Path("data") / "repertoires" / f"{args.rep}.json"
    targets = _targets(rep_path)
    print(f"{len(targets)} positions to find games for")

    def progress(n: int, seen: int) -> None:
        print(f"  {n:,} games read, {seen:,} rapid/classical", flush=True)

    with ModelStore(args.db) as store:
        stored = index_dump(
            store,
            args.dump,
            targets,
            args.per_position,
            max_games=args.max_games,
            progress=progress,
        )
        covered = sum(1 for k in targets if store.find(k))
    print(f"stored {stored} games; {covered} of {len(targets)} positions have a model game")


if __name__ == "__main__":
    main()
