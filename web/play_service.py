"""Play-outs for the web UI. Mixed into web.service.Service.

Start from any position (a drill card, a theme position, the explorer),
play on against Maia at the user's level, then review: Stockfish marks the
user's moves, the coach writes a short grounded review, and the costly
positions go into the session's drills so the lesson comes back.
"""

from __future__ import annotations

import threading
import uuid

import chess

from coach import explain as coach_explain
from play.opponent import EngineOpponent, Opponent
from play.review import DRILL_CP, review, summary
from play.store import Playout, PlayStore
from sessions.store import SessionPosition
from themes.features import tags as board_tags

MAX_PLIES = 120  # a play-out is a lesson, not a full game; stop and review after this


class LockedEngine:
    """Share one engine process between interactive calls and a review job:
    each analyse() takes the lock, so the explorer is not blocked for the
    whole review, only between positions."""

    def __init__(self, get_engine, lock: threading.Lock) -> None:
        self._get = get_engine
        self._lock = lock

    def analyse(self, board: chess.Board, depth: int = 14, multipv: int = 1):
        with self._lock:
            return self._get().analyse(board, depth=depth, multipv=multipv)


def _dests(board: chess.Board) -> dict[str, list[str]]:
    from web.service import dests

    return dests(board)


class PlayMixin:
    """Needs from the host: play_path, opponent_factory, _opponent,
    _opponent_lock, analysis_engine(), _guess_lock, sessions(), store(),
    provider_factory, jobs, Job."""

    def plays(self) -> PlayStore:
        return PlayStore(self.play_path)  # type: ignore[attr-defined]

    def opponent(self) -> Opponent:
        """Maia at the user's level when set up, else a weakened Stockfish."""
        with self._opponent_lock:  # type: ignore[attr-defined]
            if self._opponent is None:  # type: ignore[attr-defined]
                factory = self.opponent_factory  # type: ignore[attr-defined]
                opp = factory() if factory is not None else None
                if opp is None:
                    opp = EngineOpponent(
                        LockedEngine(self.analysis_engine, self._guess_lock)  # type: ignore[attr-defined]
                    )
                self._opponent = opp
            return self._opponent  # type: ignore[attr-defined]

    def _reply(self, p: Playout) -> Playout:
        """Let the opponent move while it is its turn and the game goes on."""
        board = p.board()
        moved = False
        while not self._over(board, p) and board.turn != p.user:
            opp = self.opponent()
            # One lc0 process answers one position at a time.
            with self._opponent_lock:  # type: ignore[attr-defined]
                move = opp.move(board)
            board.push(move)
            p.moves.append(move.uci())
            moved = True
        if moved or self._over(board, p):
            status = "over" if self._over(board, p) else "playing"
            result = board.result(claim_draw=True) if board.is_game_over(claim_draw=True) else "*"
            with self.plays() as store:
                store.update(p.id, moves=p.moves, status=status, result=result)
            p.status, p.result = status, result
        return p

    @staticmethod
    def _over(board: chess.Board, p: Playout) -> bool:
        return board.is_game_over(claim_draw=True) or len(p.moves) >= MAX_PLIES

    def play_payload(self, p: Playout) -> dict:
        board = chess.Board(p.start_fen)
        sans = []
        for uci in p.moves:
            move = chess.Move.from_uci(uci)
            sans.append(board.san(move))
            board.push(move)
        last = p.moves[-1] if p.moves else None
        user_turn = p.status == "playing" and board.turn == p.user
        return {
            "id": p.id,
            "session": p.session,
            "start_fen": p.start_fen,
            "start_ply": chess.Board(p.start_fen).ply(),
            "start_line": p.start_line,
            "fen": board.fen(),
            "orientation": p.user_color,
            "turn": "white" if board.turn == chess.WHITE else "black",
            "dests": _dests(board) if user_turn else {},
            "sans": sans,
            "moves": p.moves,
            "last_move": [last[:2], last[2:4]] if last else None,
            "check": board.is_check(),
            "opponent": p.opponent,
            "status": p.status,
            "result": p.result,
            "review": p.review,
            "summary": p.summary,
            "coach": p.coach,
            "drilled": p.drilled,
        }

    def play_start(
        self,
        fen: str | None = None,
        moves: list[str] | None = None,
        color: str | None = None,
        session: str | None = None,
        line: list[str] | None = None,
    ) -> dict:
        """Start from a FEN (with the SAN line that led there, if known) or
        from UCI moves from the start position. The user plays `color`, by
        default the side to move."""
        line = list(line or [])[-40:] if fen is not None else []
        if moves is not None and fen is None:
            line = []
            board = chess.Board()
            for uci in moves:
                move = board.parse_uci(uci)
                line.append(board.san(move))
                board.push(move)
        else:
            try:
                board = chess.Board(fen or chess.STARTING_FEN)
            except ValueError as e:
                raise ValueError(f"bad FEN: {e}") from e
            if not board.is_valid():
                raise ValueError("that position is not legal")
        if board.is_game_over():
            raise ValueError("the game is already over in this position")
        if color not in ("white", "black"):
            color = "white" if board.turn == chess.WHITE else "black"
        if session is not None:
            with self.sessions() as s:  # type: ignore[attr-defined]
                if s.get(session) is None:
                    raise KeyError(session)
        opp = self.opponent()
        with self.plays() as store:
            p = store.create(board.fen(), line, color, opp.name, session)
        return self.play_payload(self._reply(p))

    def play_get(self, pid: str) -> dict:
        with self.plays() as store:
            p = store.get(pid)
        if p is None:
            raise KeyError(pid)
        return self.play_payload(p)

    def play_move(self, pid: str, uci: str) -> dict:
        with self.plays() as store:
            p = store.get(pid)
        if p is None:
            raise KeyError(pid)
        board = p.board()
        if p.status != "playing" or board.turn != p.user:
            raise ValueError("not your move")
        try:
            move = board.parse_uci(uci)
        except ValueError as e:
            raise ValueError(f"illegal move {uci}") from e
        p.moves.append(move.uci())
        with self.plays() as store:
            store.update(pid, moves=p.moves)
        return self.play_payload(self._reply(p))

    def play_finish(self, pid: str):
        """Stop (if still playing) and start the review job."""
        with self.plays() as store:
            p = store.get(pid)
            if p is None:
                raise KeyError(pid)
            if not p.moves:
                raise ValueError("play at least one move first")
            if p.status == "playing":
                store.update(pid, status="over")
        job = self.Job(id=uuid.uuid4().hex[:12], name=pid)  # type: ignore[attr-defined]
        self.jobs[job.id] = job  # type: ignore[attr-defined]
        threading.Thread(target=self._play_review, args=(job, pid), daemon=True).start()
        return job

    def _play_review(self, job, pid: str) -> None:
        try:
            with self.plays() as store:
                p = store.get(pid)
            assert p is not None
            engine = LockedEngine(self.analysis_engine, self._guess_lock)  # type: ignore[attr-defined]

            def tick(done: int, total: int) -> None:
                job.message = f"Engine check: {done} of {total} positions"

            moves = review(engine, p.start_fen, p.moves, p.user, progress=tick)
            entries = [m.to_dict() for m in moves]
            summ = summary(moves)
            with self.plays() as store:
                store.update(pid, review=entries, summary=summ, status="reviewed")
            drilled = self._drill_mistakes(p, entries) if p.session else 0
            coach = None
            if self.provider_factory is not None:  # type: ignore[attr-defined]
                job.message = "The coach is writing a review"
                goal = context = ""
                if p.session:
                    with self.sessions() as s:  # type: ignore[attr-defined]
                        sess = s.get(p.session)
                    if sess is not None:
                        goal, context = sess.spec.summary(), sess.context
                prompt = coach_explain.build_review(
                    p.start_fen, entries, p.user, p.result, goal, context
                )
                try:
                    coach = coach_explain.explain(self.provider_factory(), prompt)  # type: ignore[attr-defined]
                except Exception:  # a coach failure must not lose the engine review
                    coach = None
            with self.plays() as store:
                store.update(pid, coach=coach, drilled=drilled)
            job.result = {**summ, "drilled": drilled, "coach": coach is not None}
            job.message = "Review ready"
            job.status = "done"
        except Exception as e:  # surfaced to the UI
            job.status = "error"
            job.message = str(e)

    def _drill_mistakes(self, p: Playout, entries: list[dict]) -> int:
        """Positions where the user lost a pawn or more become cards in the
        session's deck, at the front of the queue, like a leak from a real game."""
        with self.sessions() as store:  # type: ignore[attr-defined]
            sess = store.get(p.session or "")
            if sess is None:
                return 0
            positions, cards = [], []
            game_sans = [e["san"] for e in entries]
            # Cards replay their line from the initial position, so keep the
            # line only when it really leads to the start (not for a bare FEN).
            prefix = p.start_line if _leads_to(p.start_line, p.start_fen) else None
            for e in entries:
                if not e["ours"] or e["loss"] < DRILL_CP or not e.get("best_uci"):
                    continue
                board = chess.Board(e["fen"])
                key = _key(board)
                line = prefix + game_sans[: e["ply"]] if prefix is not None else []
                positions.append(
                    SessionPosition(
                        session=sess.id,
                        key=key,
                        fen=e["fen"],
                        source="playout",
                        game_url=None,
                        line=line,
                        tags=sorted(board_tags(board)),
                        eval_cp=e["eval_before"],
                        best=e["best_uci"],
                        accepted=e.get("accepted") or [e["best_uci"]],
                        lines=[],
                        info={"playout": p.id, "opponent": p.opponent, "played": e["san"]},
                    )
                )
                cards.append(
                    (
                        key,
                        e["fen"],
                        e["best_uci"],
                        e["best_san"],
                        line,
                        3.0,
                        e.get("accepted") or [],
                    )
                )
            store.add_positions(positions)
        # Weight 3 puts them ahead of the deck's other new cards.
        with self.store() as drill:  # type: ignore[attr-defined]
            drill.set_cards(sess.deck, cards)
        return len(cards)

    def session_playouts(self, sid: str) -> dict:
        with self.plays() as store:
            items = store.for_session(sid)
        return {
            "playouts": [
                {
                    "id": p.id,
                    "opponent": p.opponent,
                    "status": p.status,
                    "result": p.result,
                    "moves": len(p.moves),
                    "summary": p.summary,
                    "drilled": p.drilled,
                    "created_at": p.created_at,
                }
                for p in items
            ]
        }


def _leads_to(line: list[str], fen: str) -> bool:
    board = chess.Board()
    try:
        for san in line:
            board.push_san(san)
    except ValueError:
        return False
    return board.board_fen() == chess.Board(fen).board_fen()


def _key(board: chess.Board) -> int:
    from ingest.db import position_key

    return position_key(board)
