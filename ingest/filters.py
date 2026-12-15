"""Header filter and movetext tokenizer."""

from __future__ import annotations

import re
from dataclasses import dataclass

RESULTS = {"1-0": "white", "0-1": "black", "1/2-1/2": "draws"}

# Comments ({...}, ;...), variations (...), NAGs ($n), move numbers (12. / 12...),
# and the result token are all noise for our purposes.
_COMMENT_RE = re.compile(r"\{[^}]*\}|;[^\n]*")
_NAG_RE = re.compile(r"\$\d+")
_MOVE_NUM_RE = re.compile(r"^\d+\.+$|^\d+\.+(?=\S)")
_ANNOTATION_RE = re.compile(r"[?!]+$")


@dataclass(frozen=True, slots=True)
class GameFilter:
    min_elo: int
    max_elo: int
    event_substring: str = "Rated Rapid"

    def accepts(self, headers: dict[str, str]) -> bool:
        if self.event_substring not in headers.get("Event", ""):
            return False
        variant = headers.get("Variant", "Standard")
        if variant != "Standard":
            return False
        if headers.get("Result") not in RESULTS:
            return False
        for side in ("WhiteElo", "BlackElo"):
            try:
                elo = int(headers.get(side, ""))
            except ValueError:
                return False
            if not self.min_elo <= elo <= self.max_elo:
                return False
        # A custom starting position would put games from a different tree
        # under the standard start key.
        return "FEN" not in headers or headers.get("SetUp") == "0"


def _strip_variations(text: str) -> str:
    out: list[str] = []
    depth = 0
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def san_tokens(movetext: str) -> list[str]:
    """Return the mainline SAN moves of a movetext string, in order."""
    text = _COMMENT_RE.sub(" ", movetext)
    text = _strip_variations(text)
    text = _NAG_RE.sub(" ", text)
    tokens: list[str] = []
    for tok in text.split():
        if tok in RESULTS or tok == "*":
            break
        tok = _MOVE_NUM_RE.sub("", tok)
        if not tok:
            continue
        tok = _ANNOTATION_RE.sub("", tok)
        if tok:
            tokens.append(tok)
    return tokens
