"""Sessions and the explorer, for the web UI. Mixed into web.service.Service.

Kept apart from the drill and model-game code so each file stays readable.
Everything here works without an engine or a model: engine lines and
explanations are separate calls the UI makes when it wants them.
"""

from __future__ import annotations

import threading
import time
import uuid
from pathlib import Path

import chess

from coach import explain as coach_explain
from coach.store import NoteStore
from engine.types import Analysis, Line
from games.positions import record as my_record
from games.store import GameStore
from ingest.db import position_key
from repertoire import Settings
from sessions import intent, manager, openings
from sessions.spec import SessionSpec
from sessions.store import Session, SessionPosition, SessionStore
from themes.features import BY_ID as THEMES
from themes.features import THEMES as THEME_LIST
from themes.features import describe
from themes.features import tags as board_tags
from themes.index import ThemeIndex, index_mine
from themes.search import search, vet
from tree import PositionDB

EXPLORE_DEPTH = 18  # matches the repertoire build, so the eval cache answers
EXPLORE_LINES = 3
NOTE_PAUSE = 2.0  # seconds between coach calls when writing a session's notes


def _sans(board: chess.Board) -> list[str]:
    replay = chess.Board()
    out = []
    for move in board.move_stack:
        out.append(replay.san(move))
        replay.push(move)
    return out


def _san_to_uci(sans: list[str]) -> list[str]:
    board = chess.Board()
    out = []
    for san in sans:
        move = board.parse_san(san)
        out.append(move.uci())
        board.push(move)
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
                # From White's side, as lichess shows evals, whoever is to move.
                "cp": line.cp if board.turn == chess.WHITE else -line.cp,
                "mate": None
                if line.mate is None
                else (line.mate if board.turn == chess.WHITE else -line.mate),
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
                        "preferred_uci": [_san_to_uci(line) for line in s.spec.preferred],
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

    def _build_theme(self, s: Session, job) -> dict:
        """Search the theme index (the user's games first), vet candidates with
        the engine, and add the survivors to the session's deck. A rebuild
        adds up to `size` new positions, skipping ones already in."""
        spec = s.spec
        with ThemeIndex(self.themes_path) as index:  # type: ignore[attr-defined]
            if self.games_path is not None and self.games_path.exists():  # type: ignore[attr-defined]
                job.message = "indexing your games"
                with GameStore(self.games_path) as games:  # type: ignore[attr-defined]
                    index_mine(index, games)
            with self.sessions() as store:
                existing = {p.key for p in store.positions(s.id)}
            job.message = "searching games"
            candidates = search(
                index,
                spec.themes,
                spec.color,
                spec.opening,
                spec.phase,
                spec.time_classes,
                exclude=existing,
                limit=spec.size * 4,
            )
            indexed = index.counts()
        if not candidates:
            hint = (
                ""
                if indexed.get("dump")
                else " Index some database games first: python -m themes index --dump <file>."
            )
            raise ValueError(f"no positions match yet.{hint}")
        tactic_only = "tactic" in spec.themes

        def tick(checked: int, ok: int) -> None:
            job.message = f"checked {checked} of {len(candidates)} positions, kept {ok}"
            with self.sessions() as store:
                store.update(s.id, message=job.message)

        vetted = vet(
            self._engine,  # type: ignore[attr-defined]
            candidates,
            len(candidates) if tactic_only else spec.size,
            progress=tick,
        )
        if tactic_only:
            vetted = [v for v in vetted if "tactic" in v.tags][: spec.size]
        positions, cards = [], []
        for v in vetted:
            c = v.candidate
            board = chess.Board()
            line = []
            for uci in c.moves:
                move = chess.Move.from_uci(uci)
                line.append(board.san(move))
                board.push(move)
            pos_board = chess.Board(c.fen)
            positions.append(
                SessionPosition(
                    session=s.id,
                    key=c.key,
                    fen=c.fen,
                    source=c.source,
                    game_url=c.url,
                    line=line,
                    tags=v.tags,
                    eval_cp=v.eval_cp,
                    best=v.best,
                    accepted=v.accepted,
                    lines=[ln.to_dict() for ln in v.analysis.lines],
                    info={**c.info, "shared_plies": c.shared, "ply": c.ply},
                )
            )
            # New cards come out by weight: the user's own games first, then
            # games that follow the user's lines longest.
            weight = 2.0 if c.source == "mine" else 1.0 + min(c.shared, 30) / 100
            best_san = pos_board.san(chess.Move.from_uci(v.best))
            cards.append((c.key, c.fen, v.best, best_san, line, weight, v.accepted))
        with self.sessions() as store, self.store() as drill:  # type: ignore[attr-defined]
            added = store.add_positions(positions)
            drill.set_cards(s.deck, cards)
            total = len(store.positions(s.id))
        mine = sum(1 for p in positions if p.source == "mine")
        return {
            "positions": total,
            "added": added,
            "from_your_games": mine,
            "searched": len(candidates),
        }

    def session_positions(self, sid: str) -> dict:
        with self.sessions() as store:
            s = self._session_or_404(store, sid)
            positions = store.positions(sid)
        with self.store() as drill:  # type: ignore[attr-defined]
            misses = drill.misses(s.deck)
        out = []
        for p in positions:
            board = chess.Board(p.fen)
            out.append(
                {
                    "key": str(p.key),
                    "fen": p.fen,
                    "source": p.source,
                    "url": p.game_url,
                    "info": p.info,
                    "eval_cp": p.eval_cp,
                    "best_san": board.san(chess.Move.from_uci(p.best)),
                    "tags": [
                        {"id": t, "label": THEMES[t].label, "why": describe(board, t)}
                        for t in p.tags
                        if t in THEMES
                    ],
                    "missed": misses.get(p.key, (0, 0))[0],
                    "noted": self._cached_explanation(p.key, "session") is not None,
                }
            )
        return {"positions": out}

    def start_session_notes(self, sid: str):
        """Precompute coach notes for a theme session's positions, one call at
        a time with a pause between, since claude_cli shares the Pro limit."""
        if self.provider_factory is None or self.notes_path is None:  # type: ignore[attr-defined]
            raise ValueError("no coach configured")
        with self.sessions() as store:
            self._session_or_404(store, sid)
        job = self.Job(id=uuid.uuid4().hex[:12], name=sid)  # type: ignore[attr-defined]
        self.jobs[job.id] = job  # type: ignore[attr-defined]
        threading.Thread(target=self._session_notes, args=(job, sid), daemon=True).start()
        return job

    def _session_notes(self, job, sid: str, pause: float = NOTE_PAUSE) -> None:
        try:
            with self.sessions() as store:
                s = self._session_or_404(store, sid)
                positions = store.positions(sid)
            done = failed = 0
            for i, p in enumerate(positions):
                job.message = f"writing notes: {i} of {len(positions)}"
                board = chess.Board(p.fen)
                facts = coach_explain.PositionFacts(
                    board=board,
                    line=p.line[-8:],
                    start_ply=max(0, len(p.line) - 8),
                    analysis=Analysis(board.epd(), 0, "stored", [Line(**ln) for ln in p.lines]),
                    tags=p.tags,
                    goal=s.spec.summary(),
                    context=s.context,
                    answer=p.best,
                    accepted=p.accepted,
                )
                res = self._explain(p.key, "session", facts)
                if res.get("text"):
                    done += 1
                else:
                    failed += 1
                if not res.get("cached") and pause:
                    time.sleep(pause)
            job.result = {"written": done, "failed": failed}
            job.message = f"{done} notes ready" + (f", {failed} dropped" if failed else "")
            job.status = "done"
        except Exception as e:  # surfaced to the UI
            job.status = "error"
            job.message = str(e)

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
