"""What the web UI needs, as plain functions over the other modules.

Kept free of HTTP so it can be tested directly. All position keys go out as
strings: they are 64-bit integers and JavaScript numbers lose precision
past 2**53.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path

import chess

from coach.store import NoteStore
from drill import DrillCard, DrillStore
from drill.models import ModelStore, find_model_games, guess_steps, score_guess
from ingest.db import position_key
from repertoire import Repertoire, RepNode, Settings, count, load
from repertoire.build import Analyzer
from repertoire.gaps import GAP_MIN_GAMES, find_gaps, format_line
from sessions import openings
from sessions.spec import SessionSpec
from tree import PositionDB
from web.course_service import CourseMixin
from web.play_service import PlayMixin
from web.session_service import SessionMixin

# A correct answer that took this long counts as Hard rather than Good: the
# move is known but not yet automatic, which is what matters over the board.
SLOW_MS = 20_000


def dests(board: chess.Board) -> dict[str, list[str]]:
    """Legal moves in chessground's format: {from: [to, ...]}.

    Castling is listed both as king-two-squares and king-takes-rook, since
    users drag it either way.
    """
    out: dict[str, list[str]] = {}
    for move in board.legal_moves:
        frm, to = chess.square_name(move.from_square), chess.square_name(move.to_square)
        out.setdefault(frm, []).append(to)
        if board.is_castling(move):
            rook = chess.H1 if board.is_kingside_castling(move) else chess.A1
            if board.turn == chess.BLACK:
                rook = chess.square_mirror(rook)
            out[frm].append(chess.square_name(rook))
    return out


def board_from_uci(moves: list[str]) -> chess.Board:
    board = chess.Board()
    for uci in moves:
        board.push(board.parse_uci(uci))
    return board


def position_info(db: PositionDB | None, moves: list[str]) -> dict:
    board = board_from_uci(moves)
    replay = chess.Board()
    sans = []
    for move in board.move_stack:
        sans.append(replay.san(move))
        replay.push(move)
    stats = db.moves(board) if db else []
    return {
        "fen": board.fen(),
        "turn": "white" if board.turn == chess.WHITE else "black",
        "dests": dests(board),
        "san": sans,
        "games": sum(m.games for m in stats),
        "moves": [
            {
                "uci": m.uci,
                "san": m.san,
                "games": m.games,
                "frequency": m.frequency,
                "score": m.score,
            }
            for m in stats[:8]
        ],
    }


def card_payload(card: DrillCard, store: DrillStore, new_per_day: int) -> dict:
    board = chess.Board(card.fen)
    # Rebuild the line to find the opponent's last move, so the UI can show it
    # being played instead of the position just appearing.
    replay = chess.Board()
    for san in card.line:
        replay.push_san(san)
    prev_fen, last = None, None
    if replay.move_stack and replay.board_fen() == board.board_fen():
        last_move = replay.pop()
        prev_fen = replay.fen()
        last = [chess.square_name(last_move.from_square), chess.square_name(last_move.to_square)]
    return {
        "key": str(card.key),
        "fen": card.fen,
        "prev_fen": prev_fen,
        "last_move": last,
        "orientation": "white" if board.turn == chess.WHITE else "black",
        "dests": dests(board),
        "line": card.line,
        "is_new": card.is_new,
        "weight": card.weight,
        "new_per_day": new_per_day,
        "leak": {"wrong": card.leak_wrong, "reached": card.leak_reached}
        if card.leak_wrong
        else None,
    }


def first_our_move(moves: list[str], color: chess.Color) -> int:
    """Index of the first move our side plays in a UCI line."""
    board = chess.Board()
    for i, uci in enumerate(moves):
        if board.turn == color:
            return i
        board.push(board.parse_uci(uci))
    raise ValueError("the line has no move for the chosen side")


@dataclass
class Job:
    id: str
    name: str
    status: str = "running"  # running, done, error
    message: str = ""
    result: dict = field(default_factory=dict)


class Service(SessionMixin, PlayMixin, CourseMixin):
    Job = Job

    def __init__(
        self,
        db_path: Path | None,
        rep_dir: Path,
        drill_path: Path,
        engine_factory,
        notes_path: Path | None = None,
        predictor_factory=None,
        models_path: Path | None = None,
        fetcher_factory=None,
        sessions_path: Path | None = None,
        games_path: Path | None = None,
        provider_factory=None,
        themes_path: Path | None = None,
        play_path: Path | None = None,
        opponent_factory=None,
    ) -> None:
        self.play_path = play_path or drill_path.with_name("play.sqlite")
        # Returns a play-out opponent (Maia at the user's level) or None, in
        # which case a weakened Stockfish plays. Called once, lazily.
        self.opponent_factory = opponent_factory
        self._opponent = None
        self._opponent_lock = threading.Lock()
        self.themes_path = themes_path or drill_path.with_name("themes.sqlite")
        # Sessions sit next to the drill file unless told otherwise, so a test
        # with a temporary drill file gets temporary sessions too.
        self.sessions_path = sessions_path or drill_path.with_name("sessions.sqlite")
        self.games_path = games_path
        # Returns an ExplainProvider; None turns the explorer's Explain off.
        self.provider_factory = provider_factory
        # Model games: the local index in models_path, then the Lichess
        # explorer through fetcher_factory() if given. Both optional.
        self.models_path = models_path
        self._fetcher_factory = fetcher_factory
        self._fetcher = None
        # Guesses get their own engine process: a build can hold the other
        # one for minutes, and one process cannot search two positions at once.
        self._guess_engine: Analyzer | None = None
        self._guess_lock = threading.Lock()
        # Called once, lazily, with the position DB path; returns a Maia
        # predictor or None. Optional, like the engine: browsing needs neither.
        self._predictor_factory = predictor_factory
        self._predictor = None
        self.notes_path = notes_path
        self.db_path = db_path
        self.db = PositionDB(db_path) if db_path else None
        self.rep_dir = rep_dir
        self.drill_path = drill_path
        self._engine_factory = engine_factory
        self._engine: Analyzer | None = None
        # One Stockfish process, one build at a time: builds are CPU bound and
        # a second concurrent build would only slow both down.
        self._build_lock = threading.Lock()
        self.jobs: dict[str, Job] = {}
        self._node_cache: dict[str, tuple[tuple[Path, int], dict[int, RepNode]]] = {}
        self.sync_all()
        self.adopt()

    def sync_all(self) -> None:
        """Make sure every saved repertoire has cards, e.g. one built from the CLI."""
        self.rep_dir.mkdir(parents=True, exist_ok=True)
        with self.store() as store:
            for path in self.rep_dir.glob("*.json"):
                store.sync(load(path))

    def store(self) -> DrillStore:
        # SQLite connections cannot cross threads, and the server runs
        # handlers on a pool, so open one per request. It is cheap.
        return DrillStore(self.drill_path)

    def state(self) -> dict:
        reps = []
        with self.store() as store:
            for path in sorted(self.rep_dir.glob("*.json")):
                rep = load(path)
                ours, theirs = count(rep)
                reps.append(
                    {
                        "name": rep.name,
                        "color": "white" if rep.color == chess.WHITE else "black",
                        "prefix": rep.prefix,
                        "moves": ours,
                        "replies": theirs,
                        "stats": store.stats(rep.name),
                    }
                )
        meta = self.db.meta() if self.db else {}
        return {
            "db": self.db_path.name if self.db_path else None,
            "games": int(meta.get("games", 0)),
            "repertoires": reps,
        }

    def position(self, moves: list[str]) -> dict:
        return position_info(self.db, moves)

    def load_rep(self, name: str) -> Repertoire:
        # Look the name up among saved files rather than joining it into a
        # path, so a crafted name cannot read outside the repertoire folder.
        for path in self.rep_dir.glob("*.json"):
            if path.stem == name:
                return load(path)
        raise KeyError(name)

    def gaps(self, rep: str, limit: int = 10) -> dict:
        if self.db is None:
            return {"gaps": []}
        found = find_gaps(self.load_rep(rep), self.db, limit, GAP_MIN_GAMES)
        return {
            "gaps": [
                {
                    "moves": g.moves,
                    "line": format_line(g.sans),
                    "last": g.sans[-1] if g.sans else "",
                    "kind": g.kind,
                    "reach": g.reach,
                    "one_in": g.one_in,
                    "games": g.games,
                }
                for g in found
            ]
        }

    # -- building --------------------------------------------------------

    def start_build(self, name: str, color: str, moves: list[str]) -> Job:
        """Build an opening session named `name` from a line (the explorer's
        older entry point). An existing session of that name is rebuilt."""
        if self.db_path is None:
            raise ValueError("no position database found in data/")
        if not name or not name.replace("-", "").replace("_", "").isalnum():
            raise ValueError("use letters, digits, - and _ for the name")
        side = chess.WHITE if color == "white" else chess.BLACK
        board_from_uci(moves)  # validate before starting a thread
        first_our_move(moves, side)
        spec = SessionSpec.from_dict({"kind": "opening", "color": color, "moves": moves})
        found = openings.identify(board_from_uci(moves))
        spec.opening = found.id if found else None
        with self.sessions() as store:
            existing = store.get(name) or store.by_deck(name)
            if existing is None:
                store.create(name, spec, id=name, deck=name)
                sid = name
            else:
                spec.preferred = existing.spec.preferred
                store.update(existing.id, spec=spec)
                sid = existing.id
        return self.start_session_build(sid)

    # -- drilling --------------------------------------------------------

    def next_card(self, rep: str, new_per_day: int) -> dict:
        with self.store() as store:
            queue = store.queue(rep, new_per_day=new_per_day)
            if not queue:
                return {"done": True, "stats": store.stats(rep)}
            payload = card_payload(queue[0], store, new_per_day)
            if queue[0].source == "session":
                payload["position"] = self.session_card_info(rep, queue[0].key)
            return {
                "done": False,
                "card": payload,
                "remaining": len(queue),
                "stats": store.stats(rep),
            }

    def answer(self, rep: str, key: str, uci: str, ms: int | None) -> dict:
        with self.store() as store:
            correct, card = store.answer(
                rep, int(key), uci, duration_ms=ms, hesitated=ms is not None and ms > SLOW_MS
            )
            move = chess.Board(card.fen).parse_uci(card.uci)
            return {
                "correct": correct,
                "expected": {
                    "uci": card.uci,
                    "san": card.san,
                    "orig": chess.square_name(move.from_square),
                    "dest": chess.square_name(move.to_square),
                },
                "due": card.due.isoformat() if card.due else None,
                "note": self._cached_explanation(card.key, "session")
                if card.source == "session"
                else self.note(card.key, card.uci),
                "stats": self.move_stats(rep, card.key),
                "accepted": [
                    chess.Board(card.fen).san(chess.Move.from_uci(u)) for u in card.accepted
                ],
                "line_end": correct and self.line_ends(rep, card),
            }

    def line_ends(self, rep: str, card: DrillCard) -> bool:
        """True when the repertoire has no more moves of ours after this one
        (the opponent's replies may still be listed): the moment to offer a
        model game. A transposition continues elsewhere, so it is no end."""
        node = self.our_nodes(rep).get(card.key)
        if node is None or node.transposition:
            return False

        def continues(n: RepNode) -> bool:
            return any(c.ours or c.transposition or continues(c) for c in n.children)

        return not continues(node)

    # -- model games -----------------------------------------------------

    def model_start(self, rep: str, key: str, skip: int = 0) -> dict:
        if self.models_path is None:
            return {"found": False}
        with self.store() as store:
            card = store.get(rep, int(key))
        if card is None:
            raise KeyError(key)
        board = chess.Board(card.fen)
        color = board.turn
        board.push_uci(card.uci)
        if self._fetcher is None and self._fetcher_factory is not None:
            self._fetcher = self._fetcher_factory()
        with ModelStore(self.models_path) as models:
            games = find_model_games(models, board, self._fetcher)
        if not games:
            return {"found": False}
        game, ply = games[skip % len(games)]
        steps = []
        for st in guess_steps(game, ply, color):
            move = chess.Move.from_uci(st.uci)
            after = chess.Board(st.fen)
            after.push(move)
            steps.append(
                {
                    "fen": st.fen,
                    "after": after.fen(),
                    "check": after.is_check(),
                    "capture": chess.Board(st.fen).is_capture(move),
                    "uci": st.uci,
                    "san": st.san,
                    "ours": st.ours,
                    "orig": chess.square_name(move.from_square),
                    "dest": chess.square_name(move.to_square),
                    "dests": dests(chess.Board(st.fen)) if st.ours else None,
                }
            )
        sans = []
        replay = chess.Board()
        for uci in game.moves[:ply]:
            move = chess.Move.from_uci(uci)
            sans.append(replay.san(move))
            replay.push(move)
        return {
            "found": True,
            "count": len(games),
            "index": skip % len(games),
            "game": {
                "white": game.white,
                "black": game.black,
                "white_elo": game.white_elo,
                "black_elo": game.black_elo,
                "result": game.result,
                "url": game.url,
                "source": game.source,
            },
            "line": sans,
            "start_fen": replay.fen(),
            "orientation": "white" if color == chess.WHITE else "black",
            "steps": steps,
        }

    def model_guess(self, fen: str, guess: str, game_move: str) -> dict:
        with self._guess_lock:
            if self._guess_engine is None:
                self._guess_engine = self._engine_factory()
            verdict, loss = score_guess(
                self._guess_engine, fen, guess, game_move, Settings().margin_cp
            )
        return {"verdict": verdict, "loss_cp": loss}

    def our_nodes(self, rep: str) -> dict[int, RepNode]:
        """Our repertoire moves by the key of the position they are played
        from. Cached per file modification time, since answers come quickly."""
        try:
            path = next(p for p in self.rep_dir.glob("*.json") if p.stem == rep)
        except StopIteration:
            return {}
        stamp = (path, path.stat().st_mtime_ns)
        cached = self._node_cache.get(rep)
        if cached and cached[0] == stamp:
            return cached[1]
        r = load(path)
        board = r.root_board()
        nodes: dict[int, RepNode] = {}

        def walk(children: list[RepNode]) -> None:
            for node in children:
                if node.ours:
                    nodes.setdefault(position_key(board), node)
                board.push_uci(node.uci)
                walk(node.children)
                board.pop()

        walk(r.children)
        self._node_cache[rep] = (stamp, nodes)
        return nodes

    def move_stats(self, rep: str, key: int) -> dict | None:
        """Why the repertoire plays its move here: DB score, eval, trap value."""
        node = self.our_nodes(rep).get(key)
        if node is None:
            return None
        return {
            "reason": node.reason,
            "games": node.games,
            "score": node.score,
            "eval_cp": node.eval_cp,
            "trap_cp": node.trap_cp,
        }

    def note(self, key: int, uci: str) -> str | None:
        """The coach's note for this position, shown after the user answers.
        Read straight from the notes table: no LLM at drill time."""
        if not self.notes_path or not self.notes_path.exists():
            return None
        with NoteStore(self.notes_path, readonly=True) as notes:
            found = notes.get(key, uci)
        return found.text if found else None
