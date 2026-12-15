"""Opening sessions as a course: learn whole lines with the coach, then play
them from memory. Mixed into web.service.Service.

The course is the repertoire cut into lines (sessions/course.py). A line is
first walked through move by move with a note on every move, then played
from move 1 with the opponent's replies made for the user. Each of the
user's moves goes through the drill deck's answer, so FSRS still decides
when a line is due again; the course only decides the order they are met.
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import UTC, datetime

import chess

from coach import explain as coach_explain
from coach.store import NoteStore
from sessions import openings
from sessions.course import CourseLine, fact, lines


class CourseMixin:
    """Needs from the host: sessions(), store(), load_rep(), note(),
    _session_or_404(), provider_factory, notes_path, jobs, Job."""

    def _course_lines(self, deck: str) -> list[CourseLine]:
        # Cut once per repertoire file version: a rebuild rewrites the file.
        cache = self.__dict__.setdefault("_course_cache", {})
        try:
            path = next(p for p in self.rep_dir.glob("*.json") if p.stem == deck)  # type: ignore[attr-defined]
        except StopIteration:
            raise ValueError("this session has no repertoire yet; build it first") from None
        stamp = path.stat().st_mtime_ns
        hit = cache.get(deck)
        if hit and hit[0] == stamp:
            return hit[1]
        with self.sessions() as store:  # type: ignore[attr-defined]
            sess = store.by_deck(deck)
        main = sess.spec.start_sans() if sess else None
        found = lines(self.load_rep(deck), main)  # type: ignore[attr-defined]
        cache[deck] = (stamp, found)
        return found

    def _course_session(self, sid: str):
        with self.sessions() as store:  # type: ignore[attr-defined]
            s = self._session_or_404(store, sid)  # type: ignore[attr-defined]
            progress = store.line_progress(sid)
        if s.kind != "opening":
            raise ValueError("only opening sessions have a course")
        return s, progress

    def _due_keys(self, deck: str) -> tuple[set[int], set[int]]:
        """Keys of the deck's cards that are due now, and of cards ever seen."""
        now = datetime.now(UTC)
        due, seen = set(), set()
        with self.store() as drill:  # type: ignore[attr-defined]
            for card in drill.cards(deck):
                if card.is_new:
                    continue
                seen.add(card.key)
                if card.due is not None and card.due <= now:
                    due.add(card.key)
        return due, seen

    def course(self, sid: str) -> dict:
        s, progress = self._course_session(sid)
        all_lines = self._course_lines(s.deck)
        due, _ = self._due_keys(s.deck)
        out = []
        for line in all_lines:
            p = progress.get(line.id, {})
            line_due = sum(1 for m in line.ours if m.key in due)
            status = (
                "due"
                if p.get("learned") and line_due
                else "learned"
                if p.get("learned")
                else "started"
                if p.get("watched") or p.get("plays")
                else "new"
            )
            out.append({**line.summary(), "status": status, "due": line_due, **p})
        # What to do next: a due line first (spaced repetition), then the next
        # line not learned yet, in course order.
        nxt = next((x for x in out if x["status"] == "due"), None) or next(
            (x for x in out if x["status"] in ("started", "new")), None
        )
        return {
            "lines": out,
            "next": nxt["id"] if nxt else None,
            "learned": sum(1 for x in out if x["status"] in ("learned", "due")),
            "due": sum(1 for x in out if x["status"] == "due"),
        }

    def _find_line(self, deck: str, lid: str) -> CourseLine:
        for line in self._course_lines(deck):
            if line.id == lid:
                return line
        raise KeyError(lid)

    def _line_prompt(self, s, line: CourseLine):
        facts = [fact(m, _color(s)) for m in line.moves]
        branch: dict[int, str] = {}
        for i, m in enumerate(line.moves):
            if m.ours:
                note = self.note(m.key, m.uci)  # type: ignore[attr-defined]
                if note:
                    branch[i] = note[:300]
        found = openings.get(s.spec.opening) if s.spec.opening else None
        return coach_explain.build_line(
            _color(s),
            line.moves,
            facts,
            opening=found.name if found else "",
            goal=s.spec.summary(),
            context=s.context,
            branch_notes=branch,
        )

    def _line_notes(self, s, line: CourseLine) -> tuple[dict | None, object]:
        prompt = self._line_prompt(s, line)
        if self.notes_path is None or not self.notes_path.exists():  # type: ignore[attr-defined]
            return None, prompt
        key = line.moves[-1].key
        with NoteStore(self.notes_path) as notes:  # type: ignore[attr-defined]
            cached = notes.explanation(key, f"line:{line.id}")
        if cached and cached[1] == prompt.hash:
            return json.loads(cached[0]), prompt
        return None, prompt

    def course_line(self, sid: str, lid: str) -> dict:
        from web.service import dests

        s, progress = self._course_session(sid)
        line = self._find_line(s.deck, lid)
        notes, _ = self._line_notes(s, line)
        moves = []
        for i, m in enumerate(line.moves):
            d = m.to_dict()
            d["fact"] = fact(m, _color(s))
            d["note"] = (notes or {}).get("notes", [""] * len(line.moves))[i] or None
            board = chess.Board(m.fen)
            if m.ours:
                d["dests"] = dests(board)
            board.push_uci(m.uci)
            d["after"] = board.fen()
            d["check"] = board.is_check()
            moves.append(d)
        writing = any(
            j.name == f"line:{sid}:{lid}" and j.status == "running"
            for j in list(self.jobs.values())  # type: ignore[attr-defined]
        )
        return {
            **line.summary(),
            "moves": moves,
            "intro": (notes or {}).get("intro") or None,
            "coach": "ready" if notes else "writing" if writing else "none",
            "coach_available": self.provider_factory is not None,  # type: ignore[attr-defined]
            "orientation": "white" if _color(s) == chess.WHITE else "black",
            "progress": progress.get(lid, {}),
            "deck": s.deck,
        }

    def start_line_notes(self, sid: str, lid: str):
        """Ask the coach about a whole line in one call (cached by prompt hash)."""
        if self.provider_factory is None or self.notes_path is None:  # type: ignore[attr-defined]
            raise ValueError("no coach configured")
        s, _ = self._course_session(sid)
        line = self._find_line(s.deck, lid)
        name = f"line:{sid}:{lid}"
        for j in list(self.jobs.values()):  # type: ignore[attr-defined]
            if j.name == name and j.status == "running":
                return j
        job = self.Job(id=uuid.uuid4().hex[:12], name=name)  # type: ignore[attr-defined]
        self.jobs[job.id] = job  # type: ignore[attr-defined]
        threading.Thread(target=self._write_line_notes, args=(job, s, line), daemon=True).start()
        return job

    def _write_line_notes(self, job, s, line: CourseLine) -> None:
        lock = self.__dict__.setdefault("_coach_lock", threading.Lock())
        try:
            # One coach call at a time: claude_cli draws on a shared usage limit.
            with lock:
                notes, prompt = self._line_notes(s, line)
                if notes is None:
                    job.message = "The coach is reading the line"
                    provider = self.provider_factory()  # type: ignore[attr-defined]
                    notes = None
                    for _ in range(2):
                        raw = coach_explain.explain(provider, prompt)
                        notes = (
                            coach_explain.parse_line_notes(raw, len(line.moves)) if raw else None
                        )
                        if notes:
                            break
                    if notes is None:
                        raise ValueError("the coach's answer did not check out; try again")
                    with NoteStore(self.notes_path) as store:  # type: ignore[attr-defined]
                        store.put_explanation(
                            line.moves[-1].key,
                            f"line:{line.id}",
                            json.dumps(notes),
                            provider.name,
                            provider.model,
                            prompt.hash,
                        )
            job.message = "Coach notes ready"
            job.status = "done"
        except Exception as e:  # surfaced to the UI
            job.status = "error"
            job.message = str(e)

    def line_watched(self, sid: str, lid: str) -> dict:
        s, _ = self._course_session(sid)
        self._find_line(s.deck, lid)
        with self.sessions() as store:  # type: ignore[attr-defined]
            store.line_watched(sid, lid)
        return self.course(sid)

    def line_played(self, sid: str, lid: str, mistakes: int) -> dict:
        s, _ = self._course_session(sid)
        line = self._find_line(s.deck, lid)
        with self.sessions() as store:  # type: ignore[attr-defined]
            store.line_played(sid, lid, max(0, mistakes))
            store.log(sid, "line", {"line": line.name, "mistakes": mistakes})
        return self.course(sid)


def _color(s) -> chess.Color:
    return chess.WHITE if s.spec.color == "white" else chess.BLACK
