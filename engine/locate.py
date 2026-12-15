"""Find the Stockfish binary.

Release builds are named after the CPU target (for example
stockfish-windows-x86-64-avx2.exe), and the winget package keeps that name,
so looking up plain "stockfish" on PATH is not enough.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from dotenv import load_dotenv


class StockfishNotFound(RuntimeError):
    pass


def _matches(name: str) -> bool:
    name = name.lower()
    if not name.startswith("stockfish"):
        return False
    return name.endswith(".exe") if sys.platform == "win32" else "." not in name


def _search_dir(directory: Path) -> Path | None:
    try:
        candidates = sorted(p for p in directory.iterdir() if p.is_file() and _matches(p.name))
    except OSError:
        return None
    return candidates[0] if candidates else None


def find_stockfish() -> Path:
    """STOCKFISH_PATH from the environment or .env, then PATH, then the winget folder."""
    load_dotenv()
    env = os.environ.get("STOCKFISH_PATH")
    if env:
        path = Path(env)
        if path.is_file():
            return path
        raise StockfishNotFound(f"STOCKFISH_PATH is set to {env}, which is not a file")

    exact = shutil.which("stockfish")
    if exact:
        return Path(exact)

    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if entry and (found := _search_dir(Path(entry))):
            return found

    # A shell started before `winget install` has a stale PATH, so look where
    # winget puts the package as a last resort.
    local = os.environ.get("LOCALAPPDATA")
    if local:
        for pkg in sorted(
            (Path(local) / "Microsoft/WinGet/Packages").glob("Stockfish.Stockfish_*")
        ):
            for sub in (pkg, *(p for p in pkg.iterdir() if p.is_dir())):
                if found := _search_dir(sub):
                    return found

    raise StockfishNotFound(
        "Stockfish not found. Install it (winget install --id Stockfish.Stockfish -e) "
        "or set STOCKFISH_PATH in .env."
    )
