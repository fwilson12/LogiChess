from __future__ import annotations

import chess

from themes.features import (
    BIT,
    THEMES,
    describe,
    from_mask,
    king_wing,
    tags,
    to_mask,
)


def after(sans: str) -> chess.Board:
    b = chess.Board()
    for s in sans.split():
        b.push_san(s)
    return b


# King's Indian, Mar del Plata: Black's f- and g-pawns roll at White's king.
MAR_DEL_PLATA = (
    "d4 Nf6 c4 g6 Nc3 Bg7 e4 d6 Nf3 O-O Be2 e5 O-O Nc6 d5 Ne7 Ne1 Nd7 Nd3 f5 Bd2 Nf6 f3 f4 g4 g5"
)


def test_mask_roundtrip_and_bits_stable() -> None:
    assert BIT["pawn_storm_against"] == 1  # stored in themes.sqlite: never reorder
    ids = ["tactic", "closed_center"]
    assert sorted(from_mask(to_mask(ids))) == sorted(ids)
    assert len({t.id for t in THEMES}) == len(THEMES)


def test_start_position_has_no_tags() -> None:
    assert tags(chess.Board()) == set()


def test_kid_storm_seen_from_both_sides() -> None:
    b = after(MAR_DEL_PLATA)  # White to move
    t = tags(b)
    assert "pawn_storm_against" in t
    assert "closed_center" in t
    assert "pawn_storm_for" not in t
    b.push_san("h4")  # now Black to move: Black is the one storming
    t = tags(b)
    assert "pawn_storm_for" in t and "pawn_storm_against" not in t
    assert "pawns" in describe(b, "pawn_storm_for") and "g1" in describe(b, "pawn_storm_for")


def test_fianchetto_alone_is_no_storm() -> None:
    b = after("e4 g6 d4 Bg7 Nf3 d6 Be2 Nf6 O-O O-O c3")
    assert "pawn_storm_against" not in tags(b)


def test_opposite_castling_and_king_wing() -> None:
    b = after("e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 g6 Be3 Bg7 f3 O-O Qd2 Nc6 O-O-O")
    assert king_wing(b, chess.WHITE) == "queen" and king_wing(b, chess.BLACK) == "king"
    assert "opposite_castling" in tags(b)


def test_iqp_and_open_center() -> None:
    # White d4 pawn with no c or e pawns: an isolani.
    b = chess.Board("r1bq1rk1/pp2bppp/2n1pn2/8/3P4/2NB1N2/PP3PPP/R1BQ1RK1 w - - 0 10")
    t = tags(b)
    assert "iqp_us" in t and "iqp_them" not in t
    b = chess.Board("4k3/pp3ppp/8/8/8/8/PP3PPP/4K3 w - - 0 1")
    t = tags(b)
    assert "open_center" in t and "endgame" in t


def test_rook_endgame() -> None:
    b = chess.Board("4k3/pp3ppp/8/8/8/8/PP3PPP/R3K3 w - - 0 1")
    assert {"rook_endgame", "endgame"} <= tags(b)


def test_labelled_positions_all_hold() -> None:
    from themes.check import check, load, report

    result = check(load())
    assert result.cases >= 15
    assert result.ok, report(result)
