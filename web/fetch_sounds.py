"""Download Lichess's standard move sounds into web/sounds/.

Run with: python -m web.fetch_sounds

The files are fetched rather than committed because lila's COPYING.md lists
"the other sounds in public/sound" (which includes the standard set) under its
non-free exceptions, without a stated license. Keeping them out of git means
the repository never redistributes them; each install pulls its own copy.
The UI falls back to synthesized sounds when the folder is missing.
"""

from __future__ import annotations

import sys
import urllib.request
from pathlib import Path

BASE = "https://raw.githubusercontent.com/lichess-org/lila/master/public/sound/standard/"
NAMES = ("Move", "Capture", "Error")
DEST = Path(__file__).parent / "sounds"
USER_AGENT = "LogiChess/0.1 (personal opening trainer; sound fetch)"


def fetch(dest: Path = DEST) -> list[Path]:
    dest.mkdir(parents=True, exist_ok=True)
    written = []
    for name in NAMES:
        req = urllib.request.Request(BASE + name + ".mp3", headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=30) as res:
            data = res.read()
        path = dest / f"{name}.mp3"
        path.write_bytes(data)
        written.append(path)
    return written


def main() -> int:
    for path in fetch():
        print(f"{path} ({path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
