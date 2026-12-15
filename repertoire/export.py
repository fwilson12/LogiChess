"""Write a repertoire as PGN (for humans and other tools) and JSON (for the drill)."""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

import chess
import chess.pgn

from repertoire.build import Repertoire, RepNode, Settings


def _comment(node: RepNode) -> str:
    if node.transposition:
        return "Transposes to a position covered elsewhere."
    if not node.ours and node.reason == "maia":
        return f"Maia predicts {node.frequency:.0%} ({node.games} games in the database)"
    if not node.ours:
        return f"{node.frequency:.0%} of games ({node.games})"
    parts = [f"Chosen by {node.reason}"]
    if node.eval_cp is not None:
        parts.append(f"eval {node.eval_cp / 100:+.2f}")
    if node.games:
        parts.append(f"scores {node.score:.0%} in {node.games} games")
    if node.trap_cp is not None:
        parts.append(f"trap {node.trap_cp:.0f}cp")
    return ", ".join(parts)


def _add(parent: chess.pgn.GameNode, nodes: list[RepNode]) -> None:
    for node in nodes:
        child = parent.add_variation(chess.Move.from_uci(node.uci), comment=_comment(node))
        _add(child, node.children)


def to_pgn(rep: Repertoire) -> str:
    game = chess.pgn.Game()
    game.headers["Event"] = f"LogiChess repertoire: {rep.name}"
    game.headers["White"] = "Repertoire" if rep.color == chess.WHITE else "Opponent"
    game.headers["Black"] = "Repertoire" if rep.color == chess.BLACK else "Opponent"
    for key in ("Site", "Date", "Round", "Result"):
        del game.headers[key]
    node: chess.pgn.GameNode = game
    for san in rep.prefix:
        node = node.add_variation(node.board().parse_san(san))
    _add(node, rep.children)
    return str(game) + "\n"


def to_dict(rep: Repertoire) -> dict:
    return {
        "name": rep.name,
        "color": "white" if rep.color == chess.WHITE else "black",
        "prefix": rep.prefix,
        "settings": asdict(rep.settings),
        "children": [asdict(n) for n in rep.children],
    }


def _node_from_dict(d: dict) -> RepNode:
    return RepNode(**{**d, "children": [_node_from_dict(c) for c in d["children"]]})


def from_dict(d: dict) -> Repertoire:
    return Repertoire(
        name=d["name"],
        color=chess.WHITE if d["color"] == "white" else chess.BLACK,
        prefix=d["prefix"],
        settings=Settings(**d["settings"]),
        children=[_node_from_dict(c) for c in d["children"]],
    )


def save(rep: Repertoire, out_dir: str | Path) -> tuple[Path, Path]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    pgn_path = out_dir / f"{rep.name}.pgn"
    json_path = out_dir / f"{rep.name}.json"
    pgn_path.write_text(to_pgn(rep), encoding="utf-8")
    json_path.write_text(json.dumps(to_dict(rep), indent=1), encoding="utf-8")
    return pgn_path, json_path


def load(path: str | Path) -> Repertoire:
    return from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


def count(rep: Repertoire) -> tuple[int, int]:
    """(our moves, opponent moves) in the tree."""
    ours = theirs = 0
    stack = list(rep.children)
    while stack:
        n = stack.pop()
        if n.ours:
            ours += 1
        else:
            theirs += 1
        stack.extend(n.children)
    return ours, theirs
