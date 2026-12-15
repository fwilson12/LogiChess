"""SessionSpec: the structured form of a training request.

Every field is checked against a closed vocabulary (catalog openings, theme
ids, time classes) or parsed as legal moves, so code can act on a spec
without trusting whoever wrote it, person or model.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field

import chess

from games.store import TIME_CLASSES
from sessions import openings
from themes.features import BY_ID as THEMES

KINDS = ("opening", "theme")
PHASES = ("opening", "middlegame", "endgame")
COLORS = ("white", "black")
MAX_SIZE = 200


@dataclass
class SessionSpec:
    kind: str = "opening"
    color: str = "black"
    opening: str | None = None  # catalog id
    moves: list[str] = field(default_factory=list)  # UCI from the start
    preferred: list[list[str]] = field(default_factory=list)  # SAN lines from the start
    themes: list[str] = field(default_factory=list)
    phase: str = "opening"
    time_classes: list[str] = field(default_factory=list)
    size: int = 30

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, text: str) -> SessionSpec:
        return cls.from_dict(json.loads(text))

    @classmethod
    def from_dict(cls, data: dict) -> SessionSpec:
        """Build a spec from untrusted data, dropping anything invalid."""
        spec = cls()
        if data.get("kind") in KINDS:
            spec.kind = data["kind"]
        if data.get("color") in COLORS:
            spec.color = data["color"]
        if data.get("phase") in PHASES:
            spec.phase = data["phase"]
        op = data.get("opening")
        if isinstance(op, str) and openings.get(op):
            spec.opening = op
        spec.moves = _legal_uci(data.get("moves") or [])
        if not spec.moves and spec.opening:
            spec.moves = openings.BY_ID[spec.opening].uci()
        spec.preferred = [line for line in map(_legal_san, data.get("preferred") or []) if line]
        spec.themes = _unique([t for t in data.get("themes") or [] if t in THEMES])
        tcs = data.get("time_classes") or []
        spec.time_classes = _unique([t for t in tcs if t in TIME_CLASSES])
        size = data.get("size")
        if isinstance(size, int) and not isinstance(size, bool):
            spec.size = max(1, min(MAX_SIZE, size))
        return spec

    def opening_name(self) -> str | None:
        o = openings.get(self.opening) if self.opening else None
        return o.name if o else None

    def start_sans(self) -> list[str]:
        board = chess.Board()
        out = []
        for uci in self.moves:
            move = chess.Move.from_uci(uci)
            out.append(board.san(move))
            board.push(move)
        return out

    def summary(self) -> str:
        """One line for the UI, e.g. "Theme session: King's Indian Defence, as
        Black, pawn storm against your king, middlegame"."""
        from themes.features import BY_ID

        parts = [f"{self.kind.capitalize()} session"]
        detail = []
        if self.opening_name():
            detail.append(self.opening_name())
        elif self.moves:
            detail.append(" ".join(self.start_sans()))
        detail.append(f"as {self.color.capitalize()}")
        detail += [BY_ID[t].label.lower() for t in self.themes]
        if self.kind == "theme" and self.phase not in " ".join(detail):
            detail.append(self.phase)
        if self.time_classes:
            detail.append("/".join(self.time_classes) + " games")
        return f"{parts[0]}: {', '.join(detail)}"


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _legal_uci(moves: list) -> list[str]:
    board = chess.Board()
    out = []
    for uci in moves:
        try:
            move = board.parse_uci(str(uci))
        except ValueError:
            return []
        out.append(move.uci())
        board.push(move)
    return out


def _legal_san(line) -> list[str]:
    if not isinstance(line, list):
        return []
    board = chess.Board()
    out = []
    for san in line:
        try:
            move = board.parse_san(str(san))
        except ValueError:
            return []
        out.append(board.san(move))
        board.push(move)
    return out
