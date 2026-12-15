"""Session workflows over the other modules: create, build, report progress.

Free of HTTP, like web/service.py, so it can be tested directly.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import chess

from drill import DrillStore
from repertoire import Builder, Repertoire, Settings, count, load, save
from repertoire.build import Analyzer
from sessions import openings
from sessions.spec import SessionSpec
from sessions.store import Session, SessionStore
from tree import PositionDB


def spec_from_repertoire(rep: Repertoire) -> SessionSpec:
    board = chess.Board()
    moves = []
    for san in rep.prefix:
        move = board.parse_san(san)
        moves.append(move.uci())
        board.push(move)
    found = openings.identify(board)
    return SessionSpec(
        kind="opening",
        color="white" if rep.color == chess.WHITE else "black",
        opening=found.id if found else None,
        moves=moves,
    )


def adopt_repertoires(store: SessionStore, rep_dir: Path) -> list[str]:
    """Give every saved repertoire without a session one, keeping its name as
    the deck so its drill history carries over. Returns the new session ids."""
    added = []
    for path in sorted(rep_dir.glob("*.json")):
        if store.by_deck(path.stem) is not None:
            continue
        rep = load(path)
        spec = spec_from_repertoire(rep)
        sid = path.stem if store.get(path.stem) is None else store.unique_id(path.stem)
        title = rep.name.replace("-", " ").replace("_", " ").capitalize()
        store.create(title, spec, id=sid, deck=path.stem)
        store.log(sid, "adopted", {"repertoire": path.stem})
        added.append(sid)
    return added


def first_our_move(moves: list[str], color: chess.Color) -> int:
    """Index of the first move our side plays in a UCI line."""
    board = chess.Board()
    for i, uci in enumerate(moves):
        if board.turn == color:
            return i
        board.push(board.parse_uci(uci))
    raise ValueError("the line has no move for the chosen side")


def build_args(spec: SessionSpec) -> tuple[chess.Color, list[str], list[list[str]]]:
    """Builder arguments for an opening session: (color, prefix, forced lines).

    The opening starts at our first move. Every move played after it, and
    every preferred line, is forced, so the lines the user chose stay intact.
    A preferred line that disagrees with the start line where both have our
    move is dropped (the start line wins): forced lines must agree.
    """
    color = chess.WHITE if spec.color == "white" else chess.BLACK
    sans = spec.start_sans()
    cut = first_our_move(spec.moves, color)
    prefix = sans[: cut + 1]
    force: list[list[str]] = [sans] if len(sans) > cut + 1 else []
    chosen: dict[str, str] = {}  # board epd -> our move, to catch disagreements

    def agrees(line: list[str]) -> bool:
        b = chess.Board()
        mine: dict[str, str] = {}
        for san in line:
            move = b.parse_san(san)
            if b.turn == color:
                epd = b.epd()
                if chosen.get(epd, move.uci()) != move.uci():
                    return False
                mine[epd] = move.uci()
            b.push(move)
        chosen.update(mine)
        return True

    force = [f for f in force if agrees(f)]
    agrees(prefix)
    force += [line for line in spec.preferred if agrees(line)]
    return color, prefix, force


def setup_moves(spec: SessionSpec) -> set[str]:
    """Our moves in the catalog line of the session's opening (or its start
    line), as SAN: the setup the repertoire should keep where it can."""
    color = chess.WHITE if spec.color == "white" else chess.BLACK
    found = openings.get(spec.opening) if spec.opening else None
    sans = list(found.moves) if found and found.color == spec.color else spec.start_sans()
    board = chess.Board()
    out: set[str] = set()
    for san in sans:
        if board.turn == color:
            out.add(san.rstrip("+#"))
        board.push_san(san)
    # Castling short belongs to nearly every setup that fianchettoes or
    # develops the king's knight; adding it keeps the king safe in sidelines.
    if out & {"g6", "Nf6", "Nf3", "g3"}:
        out.add("O-O")
    return out


def build_opening(
    session: Session,
    db: PositionDB,
    engine: Analyzer,
    rep_dir: Path,
    drill: DrillStore,
    predictor=None,
    settings: Settings | None = None,
) -> dict:
    """Build (or rebuild) an opening session's repertoire and sync its deck."""
    color, prefix, force = build_args(session.spec)
    rep = Builder(db, engine, settings or Settings(), predictor).build(
        session.deck, color, prefix, force, style=setup_moves(session.spec)
    )
    save(rep, rep_dir)
    added, changed, removed = drill.sync(rep)
    ours, theirs = count(rep)
    return {
        "moves": ours,
        "replies": theirs,
        "cards_added": added,
        "cards_changed": changed,
        "cards_removed": removed,
    }


def progress(session: Session, drill: DrillStore, store: SessionStore) -> dict:
    """Deck progress plus where the user keeps going wrong: per theme tag for
    theme sessions, per position for both."""
    out = drill.progress(session.deck)
    misses = drill.misses(session.deck)
    cards = {c.key: c for c in drill.cards(session.deck)}
    worst = sorted(
        ((k, w, t) for k, (w, t) in misses.items() if w and k in cards),
        key=lambda x: (-x[1], -x[2]),
    )[:5]
    out["weakest"] = [
        {"key": str(k), "line": cards[k].line, "san": cards[k].san, "wrong": w, "seen": t}
        for k, w, t in worst
    ]
    if session.kind == "theme":
        wrong: Counter[str] = Counter()
        seen: Counter[str] = Counter()
        for pos in store.positions(session.id):
            w, t = misses.get(pos.key, (0, 0))
            for tag in pos.tags:
                wrong[tag] += w
                seen[tag] += t
        out["tags"] = [
            {"tag": tag, "wrong": wrong[tag], "seen": seen[tag]}
            for tag in sorted(seen, key=lambda t: (-wrong[t], -seen[t]))
            if seen[tag]
        ]
    return out
