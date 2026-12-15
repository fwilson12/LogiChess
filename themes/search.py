"""Find drill positions for a theme session, then let the engine vet them.

Search (no engine): positions in the theme index that carry every requested
tag, with the user's side to move, from games that passed through the
session's opening. One position per game, the first one where the theme
shows, so a session is not ten moves of the same game.

Ranking: the user's own games first (newest first), then database games by
how far their opening follows a line the user has actually played as that
colour (longest shared prefix with any of the user's games), then rating.
That is how "my KID positions" beats "some KID positions".

Vetting (engine): keep positions where the side to move is neither lost nor
already winning easily, and record the best move plus every move within
MARGIN_CP of it as accepted answers. A big gap between the best and second
best move tags the position as a tactic.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

import chess

from engine.types import Analysis
from repertoire.build import Analyzer
from themes.features import ENGINE_TAGS, from_mask, to_mask
from themes.index import ThemeIndex

MARGIN_CP = 30  # same margin the repertoire builder uses for "as good as best"
MAX_ABS_EVAL = 350  # past 3.5 pawns either way the position teaches little
TACTIC_GAP = 150
VET_DEPTH = 16
VET_LINES = 3


@dataclass
class Candidate:
    source: str  # mine or dump
    game_id: str
    url: str | None
    ply: int
    key: int
    fen: str
    tags: list[str]
    moves: list[str]  # UCI from the start, up to the position
    info: dict = field(default_factory=dict)
    shared: int = 0  # plies shared with one of the user's games
    elo: int = 0


@dataclass
class Vetted:
    candidate: Candidate
    analysis: Analysis
    best: str
    accepted: list[str]
    eval_cp: int
    tags: list[str]  # candidate tags plus engine tags


def _shared_prefix(a: list[str], b: list[str]) -> int:
    n = 0
    for x, y in zip(a, b, strict=False):
        if x != y:
            break
        n += 1
    return n


def search(
    index: ThemeIndex,
    themes: list[str],
    color: str,
    opening: str | None = None,
    phase: str = "middlegame",
    time_classes: Iterable[str] = (),
    exclude: set[int] = frozenset(),  # type: ignore[assignment]
    limit: int = 100,
) -> list[Candidate]:
    want = [t for t in themes if t not in ENGINE_TAGS]
    mask = to_mask(want)
    turn = "w" if color == "white" else "b"
    sql = (
        "SELECT g.source, g.game_id, g.url, g.white, g.black, g.white_elo, g.black_elo, "
        "g.result, g.played_at, g.moves, p.ply, p.key, p.fen, p.tags, g.user_color, "
        "g.time_class FROM positions p JOIN games g ON g.id = p.game "
        "WHERE p.turn = ? AND (p.tags & ?) = ?"
    )
    args: list[object] = [turn, mask, mask]
    if opening:
        sql += " AND g.openings LIKE ?"
        args.append(f"% {opening} %")
    # The user's games only count when the user had this colour.
    sql += " AND (g.source != 'mine' OR g.user_color = ?)"
    args.append(color)
    tcs = list(time_classes)
    if tcs:
        sql += f" AND (g.source != 'mine' OR g.time_class IN ({','.join('?' * len(tcs))}))"
        args += tcs
    sql += " ORDER BY p.game, p.ply"

    endgame_bit = to_mask(["endgame"])
    by_game: dict[tuple[str, str], Candidate] = {}
    for row in index.conn.execute(sql, args):
        (
            src,
            gid,
            url,
            white,
            black,
            welo,
            belo,
            result,
            played,
            moves,
            ply,
            key,
            fen,
            tags,
            _uc,
            tc,
        ) = row
        if (src, gid) in by_game or key in exclude:
            continue
        if phase == "middlegame" and tags & endgame_bit and "endgame" not in want:
            continue
        if phase == "endgame" and not tags & endgame_bit:
            continue
        uci = moves.split()[:ply]
        by_game[(src, gid)] = Candidate(
            source=src,
            game_id=gid,
            url=url,
            ply=ply,
            key=key,
            fen=fen,
            tags=from_mask(tags),
            moves=uci,
            info={
                "white": white,
                "black": black,
                "white_elo": welo,
                "black_elo": belo,
                "result": result,
                "played_at": played,
                "time_class": tc,
            },
            elo=((welo or 0) + (belo or 0)) // 2,
        )

    found = list(by_game.values())
    mine = [c for c in found if c.source == "mine"]
    lines = [c.moves for c in mine]
    # The user's lines in full, not just up to the tagged position.
    for (moves,) in index.conn.execute(
        "SELECT moves FROM games WHERE source = 'mine' AND user_color = ?", (color,)
    ):
        lines.append(moves.split()[:30])
    for c in found:
        if c.source != "mine" and lines:
            c.shared = max(_shared_prefix(c.moves, line) for line in lines)
    mine.sort(key=lambda c: c.info.get("played_at") or "", reverse=True)
    rest = sorted((c for c in found if c.source != "mine"), key=lambda c: (-c.shared, -c.elo))
    return (mine + rest)[:limit]


def vet(
    engine: Analyzer,
    candidates: Iterable[Candidate],
    want: int,
    depth: int = VET_DEPTH,
    progress: Callable[[int, int], None] | None = None,
) -> list[Vetted]:
    """Analyse candidates in order until `want` pass."""
    out: list[Vetted] = []
    checked = 0
    for c in candidates:
        if len(out) >= want:
            break
        checked += 1
        board = chess.Board(c.fen)
        if board.is_game_over() or board.legal_moves.count() < 2:
            continue
        analysis = engine.analyse(board, depth=depth, multipv=VET_LINES)
        if not analysis.lines:
            continue
        best = analysis.lines[0]
        if abs(best.cp) > MAX_ABS_EVAL:
            continue
        accepted = [line.move for line in analysis.within(MARGIN_CP)]
        tags = list(c.tags)
        if len(analysis.lines) > 1 and best.cp - analysis.lines[1].cp >= TACTIC_GAP:
            tags.append("tactic")
        out.append(Vetted(c, analysis, best.move, accepted, best.cp, tags))
        if progress:
            progress(checked, len(out))
    return out
