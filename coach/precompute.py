"""Generate branch-point notes for a repertoire, offline.

    python -m coach.precompute --repertoire pirc [--limit 20] [--dry-run]

Walks the repertoire's branch points (most common first), builds a grounded
prompt for each, asks the provider, validates every move in the answer, and
stores the note. Notes whose prompt is unchanged are skipped, so the script
is resumable and cheap to rerun. Calls are sequential with a delay between
them because claude_cli draws on the shared Pro usage limit.
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

from coach.prompts import BranchPoint, Prompt, analyse, branch_points, build_prompt
from coach.providers import ExplainProvider, ProviderError, get_provider
from coach.store import DEFAULT_DB, NoteStore
from coach.validate import bad_moves
from repertoire.build import Analyzer, Repertoire
from repertoire.export import load
from tree.query import PositionDB

RETRY_NOTE = (
    "\n\nYour previous answer named moves that are not in the lists above: {bad}. "
    "Rewrite the note using only moves that appear above."
)


@dataclass
class Summary:
    written: int = 0
    cached: int = 0
    rejected: int = 0
    failed: int = 0


def explain_validated(provider: ExplainProvider, prompt: Prompt, tries: int = 2) -> str | None:
    """Ask, check moves, and ask once more with the offending moves named.
    Returns None when no answer passes."""
    text = prompt.text
    for _ in range(tries):
        answer = provider.explain(text)
        bad = bad_moves(answer, prompt.allowed)
        if not bad:
            return answer
        text = prompt.text + RETRY_NOTE.format(bad=", ".join(sorted(set(bad))))
    return None


def run(
    rep: Repertoire,
    engine: Analyzer,
    db: PositionDB | None,
    store: NoteStore,
    provider: ExplainProvider,
    limit: int | None = None,
    delay: float = 3.0,
    sleep: Callable[[float], None] = time.sleep,
    log: Callable[[str], None] = print,
) -> Summary:
    summary = Summary()
    points: list[BranchPoint] = branch_points(rep)
    calls = 0
    for i, bp in enumerate(points, 1):
        prompt = build_prompt(bp, rep, analyse(engine, bp.board), db)
        label = f"[{i}/{len(points)}] {' '.join(bp.line)} {bp.node.san}"
        if store.prompt_hash(bp.key) == prompt.hash:
            summary.cached += 1
            continue
        if limit is not None and calls >= limit:
            break
        if calls:
            sleep(delay)
        calls += 1
        try:
            text = explain_validated(provider, prompt)
        except ProviderError as e:
            summary.failed += 1
            log(f"{label}: provider error: {e}")
            continue
        if text is None:
            summary.rejected += 1
            log(f"{label}: rejected (named moves outside the given lines)")
            continue
        store.put(bp.key, rep.name, bp.node.uci, text, provider.name, provider.model, prompt.hash)
        summary.written += 1
        log(f"{label}: ok")
    return summary


def newest_db() -> Path | None:
    dbs = sorted(Path("data").glob("lichess_*.sqlite"), key=lambda p: p.stat().st_mtime)
    return dbs[-1] if dbs else None


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    p = argparse.ArgumentParser(
        prog="python -m coach.precompute", description=__doc__.split("\n")[0]
    )
    p.add_argument("--repertoire", required=True, help="name, e.g. pirc")
    p.add_argument("--rep-dir", type=Path, default=Path("data") / "repertoires")
    p.add_argument("--db", type=Path, help="position DB (default: newest in data/)")
    p.add_argument("--notes-db", type=Path, default=DEFAULT_DB)
    p.add_argument("--provider", help="override COACH_PROVIDER")
    p.add_argument("--limit", type=int, help="stop after this many LLM calls")
    p.add_argument("--delay", type=float, default=3.0, help="seconds between calls")
    p.add_argument("--dry-run", action="store_true", help="print the first prompt and counts")
    args = p.parse_args(argv)

    from engine import Engine  # lazy: Stockfish starts only when needed

    rep = load(args.rep_dir / f"{args.repertoire}.json")
    db_path = args.db or newest_db()
    db = PositionDB(db_path) if db_path else None
    with Engine() as engine, NoteStore(args.notes_db) as store:
        if args.dry_run:
            points = branch_points(rep)
            stale = 0
            for i, bp in enumerate(points):
                prompt = build_prompt(bp, rep, analyse(engine, bp.board), db)
                if i == 0:
                    print(prompt.text, end="\n\n")
                stale += store.prompt_hash(bp.key) != prompt.hash
            print(f"{len(points)} branch points, {stale} need a note")
            return 0
        try:
            provider = get_provider(args.provider)
        except ProviderError as e:
            print(e, file=sys.stderr)
            return 2
        s = run(rep, engine, db, store, provider, limit=args.limit, delay=args.delay)
    print(
        f"{s.written} written, {s.cached} unchanged, {s.rejected} rejected, {s.failed} failed "
        f"({provider.name}, {provider.model})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
