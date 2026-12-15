"""Theme tags for a position, from the board alone.

This is the theme classifier. Every detector is one short, explainable rule
over the pawn structure and king placement, written from the point of view
of the side to move ("us"): a drill position is always "your move", so
"pawn storm against" means the opponent's pawns are coming at the king of
the player who must answer.

The rules are heuristics and will sometimes tag a position wrongly. They are
kept simple on purpose, shown to the user next to each position, and are the
place to improve first (see docs/sessions-design.md, phase 5).

THEMES is ordered and stored as a bitmask in data/themes.sqlite: append new
themes at the end, never reorder or remove.
"""

from __future__ import annotations

from dataclasses import dataclass

import chess


@dataclass(frozen=True, slots=True)
class Theme:
    id: str
    label: str  # shown in the UI
    rule: str  # one line on what the detector checks
    phrases: tuple[str, ...] = ()  # normalized words in requests that point at it


THEMES: tuple[Theme, ...] = (
    Theme(
        "pawn_storm_against",
        "Pawn storm against your king",
        "your king is castled and two enemy pawns on that wing have moved two squares, one "
        "of them into your half (or one has reached your 3rd rank)",
        (
            "pawn storm",
            "pawn attack",
            "pawn attacks",
            "kingside attack",
            "kingside attacks",
            "king side attack",
            "attack on my king",
            "attacks on my king",
            "storm",
        ),
    ),
    Theme(
        "pawn_storm_for",
        "Your pawn storm",
        "the enemy king is castled and two of your pawns on that wing have moved two "
        "squares, one of them into their half (or one has reached their 3rd rank)",
        ("pawn storm", "pawn attack", "attack their king", "attacking the king", "storm"),
    ),
    Theme(
        "opposite_castling",
        "Opposite-side castling",
        "the kings sit on opposite wings",
        ("opposite castling", "opposite side castling", "opposite sides", "castled opposite"),
    ),
    Theme(
        "closed_center",
        "Closed centre",
        "a pawn on the d or e file is blocked head on by an enemy pawn",
        (
            "closed center",
            "closed centre",
            "locked center",
            "locked centre",
            "pawn chain",
            "closed position",
            "closed positions",
        ),
    ),
    Theme(
        "open_center",
        "Open centre",
        "no pawns at all on the d and e files",
        ("open center", "open centre", "open position", "open positions"),
    ),
    Theme(
        "iqp_us",
        "Your isolated queen's pawn",
        "you have a d-pawn and no pawns on the c and e files",
        ("iqp", "isolated queen pawn", "isolated queens pawn", "isolani", "isolated pawn"),
    ),
    Theme(
        "iqp_them",
        "Against an isolated queen's pawn",
        "the opponent has a d-pawn and no pawns on the c and e files",
        ("iqp", "isolated queen pawn", "isolated queens pawn", "isolani", "isolated pawn"),
    ),
    Theme(
        "hanging_pawns",
        "Hanging pawns",
        "either side has c and d pawns side by side with no pawns on the b and e files",
        ("hanging pawns",),
    ),
    Theme(
        "queenside_majority",
        "Queenside majority",
        "you have more pawns on the a to c files than the opponent",
        ("queenside majority", "pawn majority", "majority"),
    ),
    Theme(
        "open_file_king",
        "Open file by your king",
        "your castled king has a file next to it (or its own) with none of your pawns",
        ("open file", "open h file", "open g file", "exposed king", "weak king"),
    ),
    Theme(
        "bishop_pair",
        "Bishop pair",
        "you have both bishops and the opponent does not",
        ("bishop pair", "two bishops"),
    ),
    Theme(
        "endgame",
        "Endgame",
        "queens are off, or each side has at most a rook and a minor piece's worth left",
        ("endgame", "endgames", "ending", "endings"),
    ),
    Theme(
        "rook_endgame",
        "Rook endgame",
        "only kings, rooks and pawns are left",
        ("rook endgame", "rook endgames", "rook ending", "rook endings"),
    ),
    Theme(
        "tactic",
        "Tactic",
        "engine check: the best move is 1.5 pawns better than the second best",
        ("tactic", "tactics", "tactical", "combination", "combinations", "puzzle", "puzzles"),
    ),
)

BY_ID: dict[str, Theme] = {t.id: t for t in THEMES}
BIT: dict[str, int] = {t.id: 1 << i for i, t in enumerate(THEMES)}
# Tags only an engine can set; the board pass never returns them.
ENGINE_TAGS = frozenset({"tactic"})

_KINGSIDE = (chess.FILE_NAMES.index("f"), chess.FILE_NAMES.index("g"), chess.FILE_NAMES.index("h"))
_QUEENSIDE = (0, 1, 2)
_VALUES = {chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9}


def to_mask(tags: set[str] | list[str]) -> int:
    mask = 0
    for t in tags:
        mask |= BIT[t]
    return mask


def from_mask(mask: int) -> list[str]:
    return [t.id for t in THEMES if mask & BIT[t.id]]


def king_wing(board: chess.Board, color: chess.Color) -> str | None:
    """'king' or 'queen' when the king has gone to a wing (files f-h or a-c,
    on its first two ranks), else None."""
    sq = board.king(color)
    if sq is None:
        return None
    rank = chess.square_rank(sq) if color == chess.WHITE else 7 - chess.square_rank(sq)
    if rank > 1:
        return None
    f = chess.square_file(sq)
    if f in _KINGSIDE:
        return "king"
    if f in _QUEENSIDE:
        return "queen"
    return None


def _rel_rank(sq: int, color: chess.Color) -> int:
    """Rank from color's own side, 0 to 7."""
    r = chess.square_rank(sq)
    return r if color == chess.WHITE else 7 - r


def storming(board: chess.Board, attacker: chess.Color) -> bool:
    """attacker's pawns are advancing on the wing the other king lives on."""
    wing = king_wing(board, not attacker)
    if wing is None:
        return False
    files = _KINGSIDE if wing == "king" else _QUEENSIDE
    ranks = [
        _rel_rank(sq, attacker)
        for sq in board.pieces(chess.PAWN, attacker)
        if chess.square_file(sq) in files
    ]
    # Two pawns pushed at least two squares, one of them into the defender's
    # half (f4 and g5 against a king on g1), or one pawn on the defender's
    # 3rd rank. A fianchetto or a single ...f5 is not a storm.
    advanced = sum(1 for r in ranks if r >= 3)
    crossed = any(r >= 4 for r in ranks)
    deep = any(r >= 5 for r in ranks)
    return (advanced >= 2 and crossed) or deep


def _files(board: chess.Board, color: chess.Color) -> list[int]:
    return [chess.square_file(sq) for sq in board.pieces(chess.PAWN, color)]


def _isolated_d(board: chess.Board, color: chess.Color) -> bool:
    files = _files(board, color)
    return 3 in files and 2 not in files and 4 not in files


def _hanging(board: chess.Board, color: chess.Color) -> bool:
    pawns = board.pieces(chess.PAWN, color)
    files = _files(board, color)
    if 1 in files or 4 in files:
        return False
    for sq in pawns:
        if chess.square_file(sq) == 2:
            beside = chess.square(3, chess.square_rank(sq))
            if beside in pawns:
                return True
    return False


def _material(board: chess.Board, color: chess.Color) -> int:
    return sum(len(board.pieces(p, color)) * v for p, v in _VALUES.items())


def tags(board: chess.Board) -> set[str]:
    """Theme tags for the side to move. Engine-only tags are never set here."""
    us, them = board.turn, not board.turn
    out: set[str] = set()

    if storming(board, them):
        out.add("pawn_storm_against")
    if storming(board, us):
        out.add("pawn_storm_for")
    wu, wt = king_wing(board, us), king_wing(board, them)
    if wu and wt and wu != wt:
        out.add("opposite_castling")

    white_pawns = board.pieces(chess.PAWN, chess.WHITE)
    black_pawns = board.pieces(chess.PAWN, chess.BLACK)
    for sq in white_pawns:
        if chess.square_file(sq) in (3, 4) and sq + 8 < 64 and (sq + 8) in black_pawns:
            out.add("closed_center")
            break
    if not any(chess.square_file(sq) in (3, 4) for sq in white_pawns | black_pawns):
        out.add("open_center")
    if _isolated_d(board, us):
        out.add("iqp_us")
    if _isolated_d(board, them):
        out.add("iqp_them")
    if _hanging(board, us) or _hanging(board, them):
        out.add("hanging_pawns")
    qs_us = sum(1 for f in _files(board, us) if f <= 2)
    qs_them = sum(1 for f in _files(board, them) if f <= 2)
    if qs_us > qs_them:
        out.add("queenside_majority")
    if wu:
        kf = chess.square_file(board.king(us))  # type: ignore[arg-type]
        own = set(_files(board, us))
        if any(f not in own for f in range(max(0, kf - 1), min(7, kf + 1) + 1)):
            out.add("open_file_king")
    if len(board.pieces(chess.BISHOP, us)) >= 2 and len(board.pieces(chess.BISHOP, them)) < 2:
        out.add("bishop_pair")

    queens = board.pieces(chess.QUEEN, chess.WHITE) | board.pieces(chess.QUEEN, chess.BLACK)
    if not queens or max(_material(board, chess.WHITE), _material(board, chess.BLACK)) <= 8:
        out.add("endgame")
    minors_queens = sum(
        len(board.pieces(p, c))
        for p in (chess.KNIGHT, chess.BISHOP, chess.QUEEN)
        for c in (chess.WHITE, chess.BLACK)
    )
    rooks = board.pieces(chess.ROOK, chess.WHITE) | board.pieces(chess.ROOK, chess.BLACK)
    if minors_queens == 0 and rooks:
        out.add("rook_endgame")
    return out


def describe(board: chess.Board, tag: str) -> str:
    """A concrete sentence about why a tag applies here, for the coach prompt
    and the UI (e.g. which pawns are storming). Falls back to the rule."""
    us, them = board.turn, not board.turn
    side = {chess.WHITE: "White", chess.BLACK: "Black"}
    if tag in ("pawn_storm_against", "pawn_storm_for"):
        attacker = them if tag == "pawn_storm_against" else us
        wing = king_wing(board, not attacker)
        files = _KINGSIDE if wing == "king" else _QUEENSIDE
        pawns = sorted(
            chess.square_name(sq)
            for sq in board.pieces(chess.PAWN, attacker)
            if chess.square_file(sq) in files and _rel_rank(sq, attacker) >= 3
        )
        king = board.king(not attacker)
        where = chess.square_name(king) if king is not None else "?"
        return (
            f"{side[attacker]} pawns on {', '.join(pawns)} are advancing toward the "
            f"{side[not attacker]} king on {where}."
        )
    if tag == "open_file_king":
        kf = chess.square_file(board.king(us))  # type: ignore[arg-type]
        own = set(_files(board, us))
        open_files = [
            chess.FILE_NAMES[f] for f in range(max(0, kf - 1), min(7, kf + 1) + 1) if f not in own
        ]
        return f"{side[us]} has no pawn on the {', '.join(open_files)} file(s) by its king."
    return BY_ID[tag].rule[0].upper() + BY_ID[tag].rule[1:] + "."
