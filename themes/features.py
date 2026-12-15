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
        "your king is castled, the opponent still has a queen, and their pawns on that wing "
        "are coming: two pushed two squares with one in your half, one on your 3rd rank, or "
        "one already hitting the pawns in front of your king",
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
        "the enemy king is castled, you still have a queen, and your pawns on that wing are "
        "coming: two pushed two squares with one in their half, one on their 3rd rank, or "
        "one already hitting the pawns in front of their king",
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
        "two pawn pairs on the c to f files are locked head on, at least one of them on the "
        "d or e file",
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
        "you have more pawns on the a to c files and the opponent has more in the centre and "
        "on the kingside, and no minority attack is hitting yours",
        ("queenside majority", "pawn majority", "majority"),
    ),
    Theme(
        "open_file_king",
        "Open file by your king",
        "your castled king has a file next to it (or its own) with none of your pawns, and "
        "the opponent has a queen or rook to use it (not in an endgame)",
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
    # Added in detector version 2. Append only (bitmask positions are stored).
    Theme(
        "minority_attack",
        "Minority attack",
        "a side with two queenside pawns and no c-pawn has pushed its b-pawn against three "
        "pawns including a c-pawn (the Carlsbad plan)",
        ("minority attack", "carlsbad", "carlsbad structure"),
    ),
    Theme(
        "passed_pawn_us",
        "Your passed pawn",
        "you have a passed pawn on your 5th rank or beyond",
        ("passed pawn", "passed pawns", "passer", "passers"),
    ),
    Theme(
        "passed_pawn_them",
        "Against a passed pawn",
        "the opponent has a passed pawn on their 5th rank or beyond",
        ("passed pawn", "passed pawns", "passer", "passers", "stop a passed pawn"),
    ),
    Theme(
        "king_center_us",
        "Your king in the centre",
        "past move 10 with queens on, your king is still on the d or e file and either cannot "
        "castle or has no pawn of its own in front of it",
        ("king in the center", "king in the centre", "uncastled king", "stuck king"),
    ),
    Theme(
        "king_center_them",
        "Their king in the centre",
        "past move 10 with queens on, the opponent's king is still on the d or e file and "
        "either cannot castle or has no pawn of its own in front of it",
        (
            "king in the center",
            "king in the centre",
            "uncastled king",
            "attack the king in the center",
            "attack the king in the centre",
        ),
    ),
)

# Bumped whenever a detector changes, so stored tags can be recomputed
# (python -m themes retag).
DETECTOR_VERSION = 2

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


def _shield(board: chess.Board, defender: chess.Color) -> chess.SquareSet:
    """The defender's pawns on the king's file and the files beside it."""
    king = board.king(defender)
    if king is None:
        return chess.SquareSet()
    kf = chess.square_file(king)
    return chess.SquareSet(
        sq for sq in board.pieces(chess.PAWN, defender) if abs(chess.square_file(sq) - kf) <= 1
    )


def storm_pawns(board: chess.Board, attacker: chess.Color) -> list[int]:
    """attacker's pawns on the wing of the other king, pushed two squares or more."""
    wing = king_wing(board, not attacker)
    if wing is None:
        return []
    files = _KINGSIDE if wing == "king" else _QUEENSIDE
    return [
        sq
        for sq in board.pieces(chess.PAWN, attacker)
        if chess.square_file(sq) in files and _rel_rank(sq, attacker) >= 3
    ]


def storming(board: chess.Board, attacker: chess.Color) -> bool:
    """attacker's pawns are advancing on the wing the other king lives on.

    Version 2 rules, from the labelled set in tests/fixtures/theme_labels.json:
    - only with the attacker's queen on the board: pawns marching up the board
      in an endgame are a race, not an attack (v1 tagged pawn endgames);
    - a single pawn already hitting the king's pawn cover (h5 against g6)
      counts, since that lever is the storm (v1 missed the Yugoslav Dragon).
    """
    if not board.pieces(chess.QUEEN, attacker):
        return False
    pawns = storm_pawns(board, attacker)
    if not pawns:
        return False
    ranks = [_rel_rank(sq, attacker) for sq in pawns]
    # Two pawns pushed at least two squares, one of them into the defender's
    # half (f4 and g5 against a king on g1), or one pawn on the defender's
    # 3rd rank. A fianchetto or a single ...f5 is not a storm.
    advanced = len(ranks)
    crossed = any(r >= 4 for r in ranks)
    deep = any(r >= 5 for r in ranks)
    shield = _shield(board, not attacker)
    lever = any(board.attacks(sq) & shield for sq in pawns if _rel_rank(sq, attacker) >= 4)
    return (advanced >= 2 and crossed) or deep or lever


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


def _blocked_pairs(board: chess.Board) -> list[int]:
    """Files (c to f) where a white pawn is blocked head on by a black pawn."""
    black = board.pieces(chess.PAWN, chess.BLACK)
    return [
        chess.square_file(sq)
        for sq in board.pieces(chess.PAWN, chess.WHITE)
        if 2 <= chess.square_file(sq) <= 5 and sq + 8 < 64 and (sq + 8) in black
    ]


def _minority(board: chess.Board, attacker: chess.Color) -> bool:
    mine = [sq for sq in board.pieces(chess.PAWN, attacker) if chess.square_file(sq) <= 2]
    theirs = [sq for sq in board.pieces(chess.PAWN, not attacker) if chess.square_file(sq) <= 2]
    if len(mine) != 2 or len(theirs) != 3:
        return False
    if any(chess.square_file(sq) == 2 for sq in mine):
        return False
    if not any(chess.square_file(sq) == 2 for sq in theirs):
        return False
    return any(chess.square_file(sq) == 1 and _rel_rank(sq, attacker) >= 3 for sq in mine)


def passed_pawns(board: chess.Board, color: chess.Color, min_rank: int = 4) -> list[int]:
    """color's passed pawns on its 5th rank (relative rank index 4) or beyond."""
    enemy = board.pieces(chess.PAWN, not color)
    out = []
    for sq in board.pieces(chess.PAWN, color):
        r = _rel_rank(sq, color)
        if r < min_rank:
            continue
        f = chess.square_file(sq)
        ahead = [e for e in enemy if abs(chess.square_file(e) - f) <= 1 and _rel_rank(e, color) > r]
        if not ahead:
            out.append(sq)
    return out


def king_in_center(board: chess.Board, color: chess.Color) -> bool:
    if board.fullmove_number <= 10 or not board.pieces(chess.QUEEN, not color):
        return False
    king = board.king(color)
    if king is None or _rel_rank(king, color) > 1 or chess.square_file(king) not in (3, 4):
        return False
    can_castle = board.has_castling_rights(color)
    kf = chess.square_file(king)
    covered = any(
        chess.square_file(sq) == kf and _rel_rank(sq, color) > _rel_rank(king, color)
        for sq in board.pieces(chess.PAWN, color)
    )
    return not can_castle or not covered


def is_endgame(board: chess.Board) -> bool:
    queens = board.pieces(chess.QUEEN, chess.WHITE) | board.pieces(chess.QUEEN, chess.BLACK)
    return not queens or max(_material(board, chess.WHITE), _material(board, chess.BLACK)) <= 8


def tags(board: chess.Board) -> set[str]:
    """Theme tags for the side to move. Engine-only tags are never set here."""
    us, them = board.turn, not board.turn
    out: set[str] = set()
    endgame = is_endgame(board)

    if storming(board, them):
        out.add("pawn_storm_against")
    if storming(board, us):
        out.add("pawn_storm_for")
    wu, wt = king_wing(board, us), king_wing(board, them)
    if wu and wt and wu != wt:
        out.add("opposite_castling")

    white_pawns = board.pieces(chess.PAWN, chess.WHITE)
    black_pawns = board.pieces(chess.PAWN, chess.BLACK)
    blocked = _blocked_pairs(board)
    if len(blocked) >= 2 and any(f in (3, 4) for f in blocked):
        out.add("closed_center")
    if not any(chess.square_file(sq) in (3, 4) for sq in white_pawns | black_pawns):
        out.add("open_center")
    if _isolated_d(board, us):
        out.add("iqp_us")
    if _isolated_d(board, them):
        out.add("iqp_them")
    if _hanging(board, us) or _hanging(board, them):
        out.add("hanging_pawns")
    minority = _minority(board, us) or _minority(board, them)
    if minority:
        out.add("minority_attack")
    files_us, files_them = _files(board, us), _files(board, them)
    qs_us = sum(1 for f in files_us if f <= 2)
    qs_them = sum(1 for f in files_them if f <= 2)
    rest_us, rest_them = len(files_us) - qs_us, len(files_them) - qs_them
    # A majority only means something against the opponent's majority
    # elsewhere (the Open Sicilian trade-off); being simply a pawn up, or
    # the target of a minority attack, is something else.
    if qs_us > qs_them and qs_us >= 2 and rest_them > rest_us and not minority:
        out.add("queenside_majority")
    heavy = board.pieces(chess.QUEEN, them) | board.pieces(chess.ROOK, them)
    if wu and heavy and not endgame:
        kf = chess.square_file(board.king(us))  # type: ignore[arg-type]
        own = set(files_us)
        if any(f not in own for f in range(max(0, kf - 1), min(7, kf + 1) + 1)):
            out.add("open_file_king")
    if len(board.pieces(chess.BISHOP, us)) >= 2 and len(board.pieces(chess.BISHOP, them)) < 2:
        out.add("bishop_pair")
    if passed_pawns(board, us):
        out.add("passed_pawn_us")
    if passed_pawns(board, them):
        out.add("passed_pawn_them")
    if king_in_center(board, us):
        out.add("king_center_us")
    if king_in_center(board, them):
        out.add("king_center_them")

    if endgame:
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
        pawns = sorted(chess.square_name(sq) for sq in storm_pawns(board, attacker))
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
    if tag in ("passed_pawn_us", "passed_pawn_them"):
        color = us if tag == "passed_pawn_us" else them
        names = ", ".join(chess.square_name(sq) for sq in passed_pawns(board, color))
        return f"{side[color]} has a passed pawn on {names}."
    if tag in ("king_center_us", "king_center_them"):
        color = us if tag == "king_center_us" else them
        king = board.king(color)
        where = chess.square_name(king) if king is not None else "?"
        return f"The {side[color]} king is still on {where} with queens on the board."
    if tag == "minority_attack":
        who = us if _minority(board, us) else them
        return f"{side[who]} is pushing two queenside pawns against three (a minority attack)."
    return BY_ID[tag].rule[0].upper() + BY_ID[tag].rule[1:] + "."
