"""Sessions and the explorer, for the web UI. Mixed into web.service.Service.

Kept apart from the drill and model-game code so each file stays readable.
Everything here works without an engine or a model: engine lines and
explanations are separate calls the UI makes when it wants them.
"""

from __future__ import annotations

import threading
import uuid
from pathlib import Path

import chess

from coach import explain as coach_explain
from coach.store import NoteStore
from games.positions import record as my_record
from games.store import GameStore
from ingest.db import position_key
from repertoire import Settings
from sessions import intent, manager, openings
from sessions.spec import SessionSpec
from sessions.store import Session, SessionStore
from themes.features import BY_ID as THEMES
from themes.features import THEMES as THEME_LIST
from themes.features import describe
from themes.features import tags as board_tags
from tree import PositionDB

EXPLORE_DEPTH = 18  # matches the repertoire build, so the eval cache answers
EXPLORE_LINES = 3


def _sans(board: chess.Board) -> list[str]:
    replay = chess.Board()
    out = []
    for move in board.move_stack:
        out.append(replay.san(move))
        replay.push(move)
    return out


def _numbered(sans: list[str], start_ply: int = 0) -> str:
    out = []
    for i, san in enumerate(sans):
        ply = start_ply + i
        if ply % 2 == 0:
            out.append(f"{ply // 2 + 1}.{san}")
        elif i == 0:
            out.append(f"{ply // 2 + 1}...{san}")
        else:
            out.append(san)
    return " ".join(out)


def lines_payload(board: chess.Board, analysis) -> list[dict]:
    out = []
    for line in analysis.lines[:EXPLORE_LINES]:
        b = board.copy()
        sans = []
        for uci in line.pv[:8]:
            move = chess.Move.from_uci(uci)
            if move not in b.legal_moves:
                break
            sans.append(b.san(move))
            b.push(move)
        out.append(
            {
                "uci": line.pv[0],
                "san": sans[0] if sans else "",
                "pv": _numbered(sans, board.ply()),
                "cp": line.cp,
                "mate": line.mate,
            }
        )
    return out


class SessionMixin:
    """Needs from the host: db, db_path, rep_dir, store(), jobs, Job,
    _engine_factory, _guess_engine/_guess_lock, notes_path, sessions_path,
    games_path, provider_factory, themes_path."""

    # -- plumbing --------------------------------------------------------

    def sessions(self) -> SessionStore:
        return SessionStore(self.sessions_path)  # type: ignore[attr-defined]

    def adopt(self) -> None:
        with self.sessions() as s:
            manager.adopt_repertoires(s, self.rep_dir)  # type: ignore[attr-defined]

    def analysis_engine(self):
        """The engine for interactive calls (guesses, explorer lines), apart
        from the build engine, which a build can hold for minutes."""
        if self._guess_engine is None:  # type: ignore[attr-defined]
            self._guess_engine = self._engine_factory()  # type: ignore[attr-defined]
        return self._guess_engine  # type: ignore[attr-defined]

    def _session_or_404(self, store: SessionStore, sid: str) -> Session:
        s = store.get(sid)
        if s is None:
            raise KeyError(sid)
        return s

    # -- vocabulary for the UI -------------------------------------------

    def vocabulary(self) -> dict:
        return {
            "openings": [
                {"id": o.id, "name": o.name, "eco": o.eco, "color": o.color, "moves": list(o.moves)}
                for o in sorted(openings.CATALOG, key=lambda o: o.name)
            ],
            "themes": [
                {"id": t.id, "label": t.label, "rule": t.rule}
                for t in THEME_LIST
                if t.id != "tactic"  # engine-only: shown, not searched for
            ],
        }

    # -- requests --------------------------------------------------------

    def parse_request(self, text: str, use_model: bool = True) -> dict:
        """A typed request as a spec for the user to confirm. The model (if
        configured) only classifies into catalog and theme ids."""
        provider = None
        if use_model and self.provider_factory is not None:  # type: ignore[attr-defined]
            try:
                provider = self.provider_factory()  # type: ignore[attr-defined]
            except Exception:  # misconfigured provider: keywords still work
                provider = None
        return intent.parse(text, provider).to_dict()

    # -- sessions --------------------------------------------------------

    def session_payload(self, s: Session, detail: bool = False) -> dict:
        with self.store() as drill:  # type: ignore[attr-defined]
            if detail:
                with self.sessions() as store:
                    prog = manager.progress(s, drill, store)
                    events = store.events(s.id, 20)
                    npos = len(store.positions(s.id))
            else:
                prog = drill.progress(s.deck)
        out = {
            "id": s.id,
            "title": s.title,
            "kind": s.kind,
            "deck": s.deck,
            "summary": s.spec.summary(),
            "status": s.status,
            "message": s.message,
            "archived": s.archived,
            "updated_at": s.updated_at.isoformat(),
            "progress": prog,
            "color": s.spec.color,
        }
        if detail:
            out.update(
                {
                    "prompt": s.prompt,
                    "context": s.context,
                    "spec": {
                        "kind": s.spec.kind,
                        "color": s.spec.color,
                        "opening": s.spec.opening,
                        "moves": s.spec.moves,
                        "start": s.spec.start_sans(),
                        "preferred": s.spec.preferred,
                        "themes": s.spec.themes,
                        "theme_labels": [THEMES[t].label for t in s.spec.themes],
                        "phase": s.spec.phase,
                        "size": s.spec.size,
                        "time_classes": s.spec.time_classes,
                    },
                    "positions": npos,
                    "events": [
                        {"at": at.isoformat(), "kind": kind, "data": data}
                        for at, kind, data in events
                    ],
                }
            )
        return out

    def list_sessions(self, archived: bool = False) -> dict:
        with self.sessions() as store:
            items = store.list(include_archived=archived)
        return {"sessions": [self.session_payload(s) for s in items]}

    def get_session(self, sid: str) -> dict:
        with self.sessions() as store:
            s = self._session_or_404(store, sid)
        return self.session_payload(s, detail=True)

    def create_session(self, title: str, spec_data: dict, prompt: str | None = None) -> dict:
        spec = SessionSpec.from_dict(spec_data)
        if spec.kind == "opening":
            color = chess.WHITE if spec.color == "white" else chess.BLACK
            manager.first_our_move(spec.moves, color)  # raises ValueError if no move of ours
            if self.db_path is None:  # type: ignore[attr-defined]
                raise ValueError("no position database found in data/")
        elif not spec.themes:
            raise ValueError("pick at least one theme")
        title = title.strip() or spec.opening_name() or spec.summary()
        taken = {p.stem for p in self.rep_dir.glob("*.json")}  # type: ignore[attr-defined]
        with self.sessions() as store:
            s = store.create(title[:80], spec, prompt=prompt, status="building", taken=taken)
        job = self.start_session_build(s.id)
        return {"session": self.session_payload(s), "job": job.id}

    def update_session(self, sid: str, fields: dict) -> dict:
        with self.sessions() as store:
            self._session_or_404(store, sid)
            clean = {k: v for k, v in fields.items() if k in ("title", "context", "archived")}
            if "title" in clean:
                clean["title"] = str(clean["title"]).strip()[:80] or sid
            if "context" in clean:
                clean["context"] = str(clean["context"])[:2000]
                store.log(sid, "context", {"length": len(clean["context"])})
            if clean:
                store.update(sid, **clean)
        return self.get_session(sid)

    def add_preferred(self, sid: str, moves: list[str]) -> dict:
        """Keep a line the user likes: it becomes a forced line on the next build."""
        with self.sessions() as store:
            s = self._session_or_404(store, sid)
            if s.kind != "opening":
                raise ValueError("preferred lines belong to opening sessions")
            board = chess.Board()
            for uci in moves:
                board.push(board.parse_uci(uci))
            line = _sans(board)
            if not line:
                raise ValueError("play some moves first")
            spec = s.spec
            # A line that extends a kept one replaces it; a prefix of one adds nothing.
            if any(p[: len(line)] == line for p in spec.preferred):
                return self.get_session(sid)
            spec.preferred = [p for p in spec.preferred if line[: len(p)] != p] + [line]
            store.update(sid, spec=spec)
            store.log(sid, "preferred", {"line": line})
        return self.get_session(sid)

    def remove_preferred(self, sid: str, index: int) -> dict:
        with self.sessions() as store:
            s = self._session_or_404(store, sid)
            spec = s.spec
            if 0 <= index < len(spec.preferred):
                removed = spec.preferred.pop(index)
                store.update(sid, spec=spec)
                store.log(sid, "preferred_removed", {"line": removed})
        return self.get_session(sid)

    def start_session_build(self, sid: str):
        job = self.Job(id=uuid.uuid4().hex[:12], name=sid)  # type: ignore[attr-defined]
        self.jobs[job.id] = job  # type: ignore[attr-defined]
        with self.sessions() as store:
            store.update(sid, status="building", message="queued")
        threading.Thread(target=self._session_build, args=(job, sid), daemon=True).start()
        return job

    def _session_build(self, job, sid: str) -> None:
        try:
            with self._build_lock:  # type: ignore[attr-defined]
                with self.sessions() as store:
                    s = self._session_or_404(store, sid)
                    store.update(sid, status="building", message="analysing positions")
                job.message = "analysing positions"
                if self._engine is None:  # type: ignore[attr-defined]
                    self._engine = self._engine_factory()  # type: ignore[attr-defined]
                if s.kind == "opening":
                    result = self._build_opening(s)
                    msg = f"{result['moves']} of your moves, {result['replies']} opponent replies"
                else:
                    result = self._build_theme(s, job)
                    msg = f"{result['positions']} positions"
                with self.sessions() as store:
                    store.update(sid, status="ready", message=msg)
                    store.log(sid, "built", result)
                job.result = result
                job.message = msg
                job.status = "done"
        except Exception as e:  # surfaced to the UI; the server keeps running
            job.status = "error"
            job.message = str(e)
            with self.sessions() as store:
                store.update(sid, status="error", message=str(e)[:300])

    def _build_opening(self, s: Session) -> dict:
        if self._predictor_factory is not None:  # type: ignore[attr-defined]
            self._predictor = self._predictor_factory(self.db_path)  # type: ignore[attr-defined]
            self._predictor_factory = None
        with PositionDB(self.db_path) as db, self.store() as drill:  # type: ignore[attr-defined]
            return manager.build_opening(
                s,
                db,
                self._engine,  # type: ignore[attr-defined]
                self.rep_dir,  # type: ignore[attr-defined]
                drill,
                predictor=self._predictor,  # type: ignore[attr-defined]
                settings=Settings(),
            )

    def _build_theme(self, s: Session, job) -> dict:  # replaced once theme search exists
        raise ValueError("theme sessions are not available yet")

    def session_card_info(self, deck: str, key: int) -> dict | None:
        """Where a theme session's position comes from and what it shows."""
        with self.sessions() as store:
            s = store.by_deck(deck)
            pos = store.position(s.id, key) if s else None
        if pos is None:
            return None
        board = chess.Board(pos.fen)
        return {
            "source": pos.source,
            "url": pos.game_url,
            "info": pos.info,
            "eval_cp": pos.eval_cp,
            "tags": [
                {"id": t, "label": THEMES[t].label, "why": describe(board, t)}
                for t in pos.tags
                if t in THEMES
            ],
        }

    # -- explorer --------------------------------------------------------

    def explore(self, moves: list[str], sid: str | None = None) -> dict:
        """Everything the explorer shows for a position that needs no engine
        or model: database moves, the user's record, theme tags, a cached
        explanation, and how the position sits in the session."""
        from web.service import board_from_uci, position_info

        info = position_info(self.db, moves)  # type: ignore[attr-defined]
        board = board_from_uci(moves)
        info["key"] = str(position_key(board))
        info["tags"] = [
            {"id": t, "label": THEMES[t].label, "why": describe(board, t)}
            for t in sorted(board_tags(board), key=lambda t: list(THEMES).index(t))
        ]
        info["mine"] = self._mine(board)
        info["explanation"] = self._cached_explanation(position_key(board), "explore")
        found = openings.identify(board) if moves else None
        info["opening"] = found.name if found else None
        if sid:
            with self.sessions() as store:
                s = store.get(sid)
            if s is not None and s.kind == "opening":
                line = info["san"]
                info["preferred"] = any(p[: len(line)] == line for p in s.spec.preferred)
                info["in_repertoire"] = self._rep_move(s.deck, board)
        return info

    def _rep_move(self, deck: str, board: chess.Board) -> str | None:
        node = self.our_nodes(deck).get(position_key(board))  # type: ignore[attr-defined]
        return node.san if node else None

    def _mine(self, board: chess.Board) -> dict | None:
        path: Path | None = self.games_path  # type: ignore[attr-defined]
        if path is None or not path.exists():
            return None
        with GameStore(path) as games:
            rec = my_record(games, board)
        if not rec.games:
            return {"games": 0}
        return {
            "games": rec.games,
            "score": rec.score,
            "as_white": rec.as_white,
            "as_black": rec.as_black,
            "moves": [
                {"uci": m.uci, "san": m.san, "games": m.games, "score": m.score}
                for m in rec.moves[:5]
            ],
            "urls": rec.urls[:5],
        }

    def engine_lines(self, moves: list[str]) -> dict:
        from web.service import board_from_uci

        board = board_from_uci(moves)
        if board.is_game_over():
            return {"lines": [], "depth": 0}
        with self._guess_lock:  # type: ignore[attr-defined]
            analysis = self.analysis_engine().analyse(
                board, depth=EXPLORE_DEPTH, multipv=EXPLORE_LINES
            )
        return {"lines": lines_payload(board, analysis), "depth": analysis.depth}

    def _cached_explanation(self, key: int, kind: str) -> str | None:
        path: Path | None = self.notes_path  # type: ignore[attr-defined]
        if not path or not path.exists():
            return None
        with NoteStore(path, readonly=True) as notes:
            found = notes.explanation(key, kind)
        return found[0] if found else None

    def explain_position(self, moves: list[str], sid: str | None = None) -> dict:
        """Ask the coach about an explorer position, grounded in engine lines,
        database stats, the user's games and the board's theme tags. Cached by
        prompt hash, so asking twice costs one call."""
        from web.service import board_from_uci

        if self.provider_factory is None or self.notes_path is None:  # type: ignore[attr-defined]
            raise ValueError("no coach configured")
        board = board_from_uci(moves)
        with self._guess_lock:  # type: ignore[attr-defined]
            analysis = self.analysis_engine().analyse(
                board, depth=EXPLORE_DEPTH, multipv=EXPLORE_LINES
            )
        goal = context = ""
        if sid:
            with self.sessions() as store:
                s = store.get(sid)
            if s is not None:
                goal, context = s.spec.summary(), s.context
        rec = None
        if self.games_path is not None and self.games_path.exists():  # type: ignore[attr-defined]
            with GameStore(self.games_path) as games:  # type: ignore[attr-defined]
                rec = my_record(games, board)
        facts = coach_explain.PositionFacts(
            board=board,
            line=_sans(board),
            analysis=analysis,
            db_moves=self.db.moves(board) if self.db else [],  # type: ignore[attr-defined]
            mine=rec,
            tags=sorted(board_tags(board)),
            goal=goal,
            context=context,
        )
        return self._explain(position_key(board), "explore", facts)

    def _explain(self, key: int, kind: str, facts) -> dict:
        prompt = coach_explain.build(facts)
        with NoteStore(self.notes_path) as notes:  # type: ignore[attr-defined]
            cached = notes.explanation(key, kind)
            if cached and cached[1] == prompt.hash:
                return {"text": cached[0], "cached": True}
        provider = self.provider_factory()  # type: ignore[attr-defined]
        text = coach_explain.explain(provider, prompt)
        if text is None:
            return {"text": None, "cached": False, "error": "the coach's answer did not check out"}
        with NoteStore(self.notes_path) as notes:  # type: ignore[attr-defined]
            notes.put_explanation(key, kind, text, provider.name, provider.model, prompt.hash)
        return {"text": text, "cached": False}
