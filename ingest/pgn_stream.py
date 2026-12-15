"""Stream raw games out of a (possibly zstd-compressed) PGN file.

We split the text into games ourselves instead of using chess.pgn.read_game,
because the header filter rejects most games in a monthly dump and parsing
their movetext would waste most of the run. Move legality is still handled by
python-chess when a game passes the filter.
"""

from __future__ import annotations

import io
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

import zstandard

_HEADER_RE = re.compile(rb'^\[(\w+)\s+"(.*)"\]\s*$')
_SKIP_CHUNK = 1 << 20


@dataclass(slots=True)
class RawGame:
    headers: dict[str, str]
    movetext: str
    # Offsets in the *decompressed* stream. end_offset is where the next game
    # starts, so it is the right place to resume from once this game is saved.
    start_offset: int
    end_offset: int


def open_stream(path: str | Path) -> BinaryIO:
    """Open a .pgn or .pgn.zst file as a buffered binary stream of PGN text."""
    path = Path(path)
    raw = open(path, "rb")  # noqa: SIM115 (ownership passes to the returned stream)
    if path.suffix == ".zst":
        # read_across_frames: some dumps are written as several zstd frames.
        reader = zstandard.ZstdDecompressor().stream_reader(raw, read_across_frames=True)
        return io.BufferedReader(reader, buffer_size=1 << 20)
    return io.BufferedReader(raw, buffer_size=1 << 20)


def skip_bytes(stream: BinaryIO, n: int) -> None:
    """Discard n bytes. zstd streams cannot seek, so resuming means re-reading
    the decompressed prefix. That is fast compared to parsing it again."""
    while n > 0:
        chunk = stream.read(min(n, _SKIP_CHUNK))
        if not chunk:
            raise EOFError("resume offset is past the end of the input")
        n -= len(chunk)


def iter_games(
    stream: BinaryIO, start_offset: int = 0, drop_last: bool = False
) -> Iterator[RawGame]:
    """Yield games in order. The stream must already be positioned at start_offset.

    drop_last skips the final game, for inputs cut off mid-file. A truncated
    .zst ends silently at the last complete block, so that game is likely cut
    short, and its result header would credit a half-played game.
    """
    offset = start_offset
    headers: dict[str, str] = {}
    moves: list[str] = []
    game_start = offset
    in_game = False

    for line in stream:
        line_start = offset
        offset += len(line)

        if line.startswith(b"[Event "):
            if in_game:
                yield RawGame(headers, "\n".join(moves), game_start, line_start)
            headers, moves = {}, []
            game_start = line_start
            in_game = True

        if line.startswith(b"["):
            m = _HEADER_RE.match(line)
            if m:
                headers[m.group(1).decode("utf-8", "replace")] = m.group(2).decode(
                    "utf-8", "replace"
                )
                continue

        stripped = line.strip()
        if stripped and in_game:
            moves.append(stripped.decode("utf-8", "replace"))

    if in_game and not drop_last:
        yield RawGame(headers, "\n".join(moves), game_start, offset)
