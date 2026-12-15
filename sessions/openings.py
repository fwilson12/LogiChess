"""A hand-written catalog of named openings.

This is data, not output from a model: a request like "King's Indian as
Black" resolves to a catalog id, and the id's moves define the session. The
request parser may only point at ids listed here; it never writes moves.

`color` is the side that usually chooses the opening (the side a user means
when they say "I play the Pirc"). `aliases` are lowercase phrases matched in
requests, longest first, so "kings indian attack" beats "kings indian".
"""

from __future__ import annotations

from dataclasses import dataclass

import chess


@dataclass(frozen=True, slots=True)
class Opening:
    id: str
    name: str
    eco: str
    color: str  # "white" or "black"
    moves: tuple[str, ...]  # SAN from the start position
    aliases: tuple[str, ...] = ()

    def board(self) -> chess.Board:
        b = chess.Board()
        for san in self.moves:
            b.push_san(san)
        return b

    def uci(self) -> list[str]:
        b = chess.Board()
        out = []
        for san in self.moves:
            move = b.parse_san(san)
            out.append(move.uci())
            b.push(move)
        return out


def _o(id: str, name: str, eco: str, color: str, moves: str, *aliases: str) -> Opening:
    return Opening(id, name, eco, color, tuple(moves.split()), tuple(aliases))


# fmt: off
CATALOG: tuple[Opening, ...] = (
    # 1.e4 e5
    _o("italian", "Italian Game", "C50", "white", "e4 e5 Nf3 Nc6 Bc4", "italian", "giuoco piano"),
    _o("evans", "Evans Gambit", "C51", "white", "e4 e5 Nf3 Nc6 Bc4 Bc5 b4",
       "evans gambit", "evans"),
    _o("two-knights", "Two Knights Defence", "C55", "black", "e4 e5 Nf3 Nc6 Bc4 Nf6",
       "two knights", "two knights defense", "two knights defence"),
    _o("ruy-lopez", "Ruy Lopez", "C60", "white", "e4 e5 Nf3 Nc6 Bb5",
       "ruy lopez", "spanish", "ruy"),
    _o("berlin", "Berlin Defence", "C65", "black", "e4 e5 Nf3 Nc6 Bb5 Nf6", "berlin"),
    _o("marshall", "Marshall Attack", "C89", "black",
       "e4 e5 Nf3 Nc6 Bb5 a6 Ba4 Nf6 O-O Be7 Re1 b5 Bb3 O-O c3 d5", "marshall attack", "marshall"),
    _o("scotch", "Scotch Game", "C45", "white", "e4 e5 Nf3 Nc6 d4", "scotch"),
    _o("petroff", "Petrov Defence", "C42", "black", "e4 e5 Nf3 Nf6",
       "petrov", "petroff", "russian defence", "russian defense"),
    _o("philidor", "Philidor Defence", "C41", "black", "e4 e5 Nf3 d6", "philidor"),
    _o("kings-gambit", "King's Gambit", "C30", "white", "e4 e5 f4", "kings gambit"),
    _o("vienna", "Vienna Game", "C25", "white", "e4 e5 Nc3", "vienna"),
    _o("four-knights", "Four Knights Game", "C47", "white", "e4 e5 Nf3 Nc6 Nc3 Nf6",
       "four knights"),
    _o("ponziani", "Ponziani Opening", "C44", "white", "e4 e5 Nf3 Nc6 c3", "ponziani"),
    _o("stafford", "Stafford Gambit", "C42", "black", "e4 e5 Nf3 Nf6 Nxe5 Nc6", "stafford"),
    _o("latvian", "Latvian Gambit", "C40", "black", "e4 e5 Nf3 f5", "latvian"),
    # 1.e4, other replies
    _o("sicilian", "Sicilian Defence", "B20", "black", "e4 c5", "sicilian"),
    _o("najdorf", "Sicilian Najdorf", "B90", "black", "e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 a6",
       "najdorf"),
    _o("dragon", "Sicilian Dragon", "B70", "black", "e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 g6",
       "dragon", "sicilian dragon"),
    _o("sveshnikov", "Sicilian Sveshnikov", "B33", "black",
       "e4 c5 Nf3 Nc6 d4 cxd4 Nxd4 Nf6 Nc3 e5", "sveshnikov"),
    _o("taimanov", "Sicilian Taimanov", "B46", "black", "e4 c5 Nf3 e6 d4 cxd4 Nxd4 Nc6",
       "taimanov"),
    _o("kan", "Sicilian Kan", "B41", "black", "e4 c5 Nf3 e6 d4 cxd4 Nxd4 a6", "kan", "paulsen"),
    _o("accelerated-dragon", "Accelerated Dragon", "B34", "black",
       "e4 c5 Nf3 Nc6 d4 cxd4 Nxd4 g6", "accelerated dragon"),
    _o("alapin", "Sicilian Alapin", "B22", "white", "e4 c5 c3", "alapin", "c3 sicilian"),
    _o("smith-morra", "Smith-Morra Gambit", "B21", "white", "e4 c5 d4 cxd4 c3",
       "smith morra", "smith-morra", "morra"),
    _o("grand-prix", "Grand Prix Attack", "B23", "white", "e4 c5 Nc3 Nc6 f4", "grand prix"),
    _o("closed-sicilian", "Closed Sicilian", "B23", "white", "e4 c5 Nc3", "closed sicilian"),
    _o("rossolimo", "Rossolimo", "B31", "white", "e4 c5 Nf3 Nc6 Bb5", "rossolimo"),
    _o("french", "French Defence", "C00", "black", "e4 e6", "french"),
    _o("french-winawer", "French Winawer", "C15", "black", "e4 e6 d4 d5 Nc3 Bb4", "winawer"),
    _o("french-advance", "French Advance", "C02", "white", "e4 e6 d4 d5 e5", "french advance"),
    _o("french-tarrasch", "French Tarrasch", "C03", "white", "e4 e6 d4 d5 Nd2", "tarrasch french",
       "french tarrasch"),
    _o("caro-kann", "Caro-Kann Defence", "B10", "black", "e4 c6", "caro kann", "caro-kann", "caro"),
    _o("caro-advance", "Caro-Kann Advance", "B12", "white", "e4 c6 d4 d5 e5",
       "caro kann advance", "advance caro"),
    _o("pirc", "Pirc Defence", "B07", "black", "e4 d6 d4 Nf6 Nc3 g6", "pirc"),
    _o("austrian", "Pirc Austrian Attack", "B09", "white", "e4 d6 d4 Nf6 Nc3 g6 f4",
       "austrian attack", "austrian"),
    _o("modern", "Modern Defence", "B06", "black", "e4 g6", "modern defence", "modern defense",
       "modern"),
    _o("scandinavian", "Scandinavian Defence", "B01", "black", "e4 d5", "scandinavian",
       "center counter", "centre counter"),
    _o("alekhine", "Alekhine Defence", "B02", "black", "e4 Nf6", "alekhine"),
    _o("owen", "Owen Defence", "B00", "black", "e4 b6", "owen"),
    # 1.d4 d5
    _o("queens-gambit", "Queen's Gambit", "D06", "white", "d4 d5 c4", "queens gambit"),
    _o("qgd", "Queen's Gambit Declined", "D30", "black", "d4 d5 c4 e6",
       "queens gambit declined", "qgd"),
    _o("qga", "Queen's Gambit Accepted", "D20", "black", "d4 d5 c4 dxc4",
       "queens gambit accepted", "qga"),
    _o("slav", "Slav Defence", "D10", "black", "d4 d5 c4 c6", "slav"),
    _o("semi-slav", "Semi-Slav Defence", "D43", "black", "d4 d5 c4 c6 Nf3 Nf6 Nc3 e6",
       "semi slav", "semi-slav"),
    _o("albin", "Albin Countergambit", "D08", "black", "d4 d5 c4 e5", "albin"),
    _o("london", "London System", "D02", "white", "d4 d5 Bf4", "london"),
    _o("jobava", "Jobava London", "D00", "white", "d4 d5 Nc3 Nf6 Bf4", "jobava"),
    _o("colle", "Colle System", "D04", "white", "d4 d5 Nf3 Nf6 e3", "colle"),
    _o("blackmar-diemer", "Blackmar-Diemer Gambit", "D00", "white", "d4 d5 e4",
       "blackmar diemer", "blackmar-diemer", "bdg"),
    _o("tarrasch", "Tarrasch Defence", "D32", "black", "d4 d5 c4 e6 Nc3 c5", "tarrasch defence",
       "tarrasch defense"),
    # 1.d4 Nf6
    _o("kid", "King's Indian Defence", "E60", "black", "d4 Nf6 c4 g6 Nc3 Bg7 e4 d6",
       "kings indian defence", "kings indian defense", "kings indian", "kid",
       # A bare "Indian" at club level nearly always means the King's Indian.
       "indian game", "indian"),
    _o("grunfeld", "Grunfeld Defence", "D80", "black", "d4 Nf6 c4 g6 Nc3 d5", "grunfeld",
       "gruenfeld"),
    _o("nimzo", "Nimzo-Indian Defence", "E20", "black", "d4 Nf6 c4 e6 Nc3 Bb4", "nimzo indian",
       "nimzo-indian", "nimzo"),
    _o("qid", "Queen's Indian Defence", "E12", "black", "d4 Nf6 c4 e6 Nf3 b6",
       "queens indian", "qid"),
    _o("bogo", "Bogo-Indian Defence", "E11", "black", "d4 Nf6 c4 e6 Nf3 Bb4", "bogo indian",
       "bogo-indian", "bogo"),
    _o("catalan", "Catalan", "E01", "white", "d4 Nf6 c4 e6 g3", "catalan"),
    _o("benoni", "Modern Benoni", "A60", "black", "d4 Nf6 c4 c5 d5 e6", "benoni", "modern benoni"),
    _o("benko", "Benko Gambit", "A57", "black", "d4 Nf6 c4 c5 d5 b5", "benko", "volga"),
    _o("old-indian", "Old Indian Defence", "A53", "black", "d4 Nf6 c4 d6", "old indian"),
    _o("budapest", "Budapest Gambit", "A51", "black", "d4 Nf6 c4 e5", "budapest"),
    _o("trompowsky", "Trompowsky Attack", "A45", "white", "d4 Nf6 Bg5", "trompowsky", "trompovsky",
       "tromp"),
    _o("dutch", "Dutch Defence", "A80", "black", "d4 f5", "dutch"),
    _o("leningrad-dutch", "Leningrad Dutch", "A87", "black", "d4 f5 c4 Nf6 g3 g6",
       "leningrad dutch", "leningrad"),
    _o("stonewall-dutch", "Stonewall Dutch", "A90", "black", "d4 f5 c4 Nf6 g3 e6 Bg2 d5",
       "stonewall dutch", "stonewall"),
    # Flank openings
    _o("english", "English Opening", "A10", "white", "c4", "english"),
    _o("reversed-sicilian", "English, Reversed Sicilian", "A20", "white", "c4 e5",
       "reversed sicilian"),
    _o("reti", "Reti Opening", "A04", "white", "Nf3", "reti", "zukertort"),
    _o("kia", "King's Indian Attack", "A07", "white", "Nf3 d5 g3", "kings indian attack", "kia"),
    _o("birds", "Bird's Opening", "A02", "white", "f4", "birds opening", "bird opening", "bird"),
    _o("larsen", "Nimzo-Larsen Attack", "A01", "white", "b3", "larsen", "nimzo larsen"),
    _o("grob", "Grob", "A00", "white", "g4", "grob"),
)
# fmt: on

BY_ID: dict[str, Opening] = {o.id: o for o in CATALOG}


def get(opening_id: str) -> Opening | None:
    return BY_ID.get(opening_id)


def normalize(text: str) -> str:
    """Lowercase, apostrophes dropped, hyphens and punctuation to spaces, so
    "King's Indian" and "kings-indian" both read "kings indian"."""
    out = text.lower().replace("'", "").replace("’", "")
    out = "".join(c if c.isalnum() else " " for c in out)
    return " ".join(out.split())


def find(text: str) -> list[Opening]:
    """Catalog openings named in free text, longest alias match first. A
    match must start and end on word boundaries."""
    hay = f" {normalize(text)} "
    hits: list[tuple[int, int, Opening]] = []
    taken: list[tuple[int, int]] = []
    pairs = sorted(
        ((normalize(a), o) for o in CATALOG for a in (*o.aliases, o.name)),
        key=lambda p: -len(p[0]),
    )
    for alias, opening in pairs:
        needle = f" {alias} "
        start = hay.find(needle)
        if start < 0:
            continue
        span = (start + 1, start + len(needle) - 1)  # the word, not its spaces
        if any(s < span[1] and span[0] < e for s, e in taken):
            continue  # inside a longer match already found
        taken.append(span)
        if all(o.id != opening.id for _, _, o in hits):
            hits.append((start, -len(alias), opening))
    return [o for _, _, o in sorted(hits, key=lambda h: (h[0], h[1]))]


def identify(board: chess.Board) -> Opening | None:
    """The most specific catalog opening whose position the game passed
    through: the longest catalog line that is a prefix of the game's moves
    (by move order) or whose final position matches the board (transposition)."""
    from ingest.db import position_key

    played = [m.uci() for m in board.move_stack]
    best: Opening | None = None
    target = position_key(board)
    for o in CATALOG:
        line = o.uci()
        if (played[: len(line)] == line or position_key(o.board()) == target) and (
            best is None or len(o.moves) > len(best.moves)
        ):
            best = o
    return best
