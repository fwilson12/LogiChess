"""Check every move an explanation mentions.

The model may only talk about moves it was given (the line played, engine
lines, database moves) or moves legal in the positions the note is about.
Anything else is a move it made up, so the note is rejected.

What counts as a mention:
- piece moves and castling in SAN (Nf3, Bxf7+, O-O), always;
- pawn moves in SAN only when written as moves: with a move number or an
  ellipsis (4.e5, ...c5) or as a capture (exd5). A bare "e5" is far more
  often a square ("the e5 square"), so it is left alone;
- UCI moves (e2e4, e7e8q).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

import chess

_PIECE = r"[KQRBN][a-h]?[1-8]?x?[a-h][1-8](?:=[QRBN])?"
_CASTLE = r"O-O(?:-O)?"
_PAWN_CAPTURE = r"[a-h]x[a-h][1-8](?:=[QRBN])?"
_PAWN_PUSH = r"[a-h][1-8](?:=[QRBN])?"

_SAN_RE = re.compile(
    rf"(?<![\w-])(?:\d+\.+\s*|\.\.\.\s*)?({_PIECE}|{_CASTLE}|{_PAWN_CAPTURE})[+#]?(?![\w-])"
)
_NUMBERED_PUSH_RE = re.compile(rf"(?<![\w-])(?:\d+\.+|\.\.\.)\s*({_PAWN_PUSH})[+#]?(?![\w-])")
_UCI_RE = re.compile(r"(?<![\w-])([a-h][1-8][a-h][1-8][qrbn]?)(?![\w-])")


def mentioned_moves(text: str) -> list[str]:
    """Move tokens in the text, normalized (no check marks, no numbers)."""
    found = [m.group(1) for m in _SAN_RE.finditer(text)]
    found += [m.group(1) for m in _NUMBERED_PUSH_RE.finditer(text)]
    found += [m.group(1) for m in _UCI_RE.finditer(text)]
    return found


@dataclass
class AllowedMoves:
    """Moves a note may name, as SAN (without +/#) and UCI."""

    san: set[str]
    uci: set[str]

    @classmethod
    def build(cls, boards: Iterable[chess.Board], sans: Iterable[str] = ()) -> AllowedMoves:
        san: set[str] = {s.rstrip("+#") for s in sans}
        uci: set[str] = set()
        for board in boards:
            for move in board.legal_moves:
                san.add(board.san(move).rstrip("+#"))
                uci.add(move.uci())
        return cls(san, uci)

    def allows(self, token: str) -> bool:
        return token in self.san or token in self.uci


def bad_moves(text: str, allowed: AllowedMoves) -> list[str]:
    return [t for t in mentioned_moves(text) if not allowed.allows(t)]
