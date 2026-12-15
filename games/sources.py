"""Fetch a user's games from Lichess and Chess.com into the local cache.

Both sites are public read APIs with rate limits. Requests are sequential,
send a descriptive User-Agent, and back off exponentially on 429 (Lichess
asks for a full minute's pause). Anything already cached is not fetched
again: Lichess is asked only for games after the newest one stored, and
Chess.com monthly archives that are over are fetched once.
"""

from __future__ import annotations

import io
import json
import os
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta

import chess.pgn
import httpx

from games.store import GameStore, StoredGame

USER_AGENT = "LogiChess/0.1 (personal opening trainer)"
LICHESS = "https://lichess.org"
CHESSCOM = "https://api.chess.com/pub"


def user_agent() -> str:
    # Chess.com asks API users to include a way to reach them. That is the
    # user's call, so it is opt-in through the environment, never a default.
    contact = os.environ.get("LOGICHESS_CONTACT")
    return f"{USER_AGENT[:-1]}; {contact})" if contact else USER_AGENT


def make_client(token: str | None = None) -> httpx.Client:
    headers = {"User-Agent": user_agent()}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return httpx.Client(headers=headers, timeout=60, follow_redirects=True)


class Fetcher:
    """GET with retries. 429 and 5xx wait and retry with doubling delays;
    a Retry-After header, when sent, sets the first wait."""

    def __init__(
        self,
        client: httpx.Client,
        first_wait: float = 60.0,
        max_tries: int = 5,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.client = client
        self.first_wait = first_wait
        self.max_tries = max_tries
        self.sleep = sleep

    def get(self, url: str, **kwargs: object) -> httpx.Response:
        wait = self.first_wait
        for attempt in range(self.max_tries):
            res = self.client.get(url, **kwargs)  # type: ignore[arg-type]
            if res.status_code != 429 and res.status_code < 500:
                return res
            if attempt == self.max_tries - 1:
                break
            retry_after = res.headers.get("Retry-After", "")
            self.sleep(float(retry_after) if retry_after.isdigit() else wait)
            wait *= 2
        res.raise_for_status()
        return res


def _result_header(pgn: str) -> str:
    headers = chess.pgn.read_headers(io.StringIO(pgn))
    return headers.get("Result", "*") if headers else "*"


# -- Lichess -----------------------------------------------------------------


def lichess_games(
    fetcher: Fetcher, username: str, since: datetime | None = None, max_games: int | None = None
) -> Iterator[StoredGame]:
    """Standard-chess games of `username`, newest first, ended after `since`."""
    params: dict[str, str] = {
        "pgnInJson": "true",
        "moves": "true",
        "tags": "true",
        "clocks": "false",
        "evals": "false",
        "opening": "false",
        # Variants have their own perf types, so listing the standard ones
        # filters them out on the server.
        "perfType": "ultraBullet,bullet,blitz,rapid,classical,correspondence",
    }
    if since:
        params["since"] = str(int(since.timestamp() * 1000) + 1)
    if max_games:
        params["max"] = str(max_games)
    res = fetcher.get(
        f"{LICHESS}/api/games/user/{username}",
        params=params,
        headers={"Accept": "application/x-ndjson"},
    )
    res.raise_for_status()
    me = username.lower()
    for line in res.text.splitlines():
        if not line.strip():
            continue
        g = json.loads(line)
        if g.get("variant", "standard") != "standard" or not g.get("pgn"):
            continue
        players = g["players"]
        white = players["white"].get("user", {}).get("name", "?")
        black = players["black"].get("user", {}).get("name", "?")
        color = "white" if white.lower() == me else "black"
        ended = g.get("lastMoveAt") or g["createdAt"]
        yield StoredGame(
            site="lichess",
            id=g["id"],
            username=me,
            color=color,
            opponent=black if color == "white" else white,
            result=_result_header(g["pgn"]),
            time_class=g.get("speed", "unknown").lower(),
            rated=bool(g.get("rated")),
            played_at=datetime.fromtimestamp(ended / 1000, UTC),
            url=f"{LICHESS}/{g['id']}",
            pgn=g["pgn"],
        )


def sync_lichess(
    store: GameStore, fetcher: Fetcher, username: str, since: datetime | None = None
) -> int:
    latest = store.latest("lichess", username)
    start = max(filter(None, (latest, since)), default=None)
    return store.add(lichess_games(fetcher, username, since=start))


# -- Chess.com ---------------------------------------------------------------

_CHESSCOM_CLASSES = {"daily": "correspondence"}


def _month_of(archive_url: str) -> str:
    year, month = archive_url.rstrip("/").split("/")[-2:]
    return f"{year}-{month}"


def chesscom_month(fetcher: Fetcher, archive_url: str, username: str) -> Iterator[StoredGame]:
    res = fetcher.get(archive_url)
    res.raise_for_status()
    me = username.lower()
    for g in res.json().get("games", []):
        if g.get("rules") != "chess" or not g.get("pgn"):
            continue
        white, black = g["white"]["username"], g["black"]["username"]
        color = "white" if white.lower() == me else "black"
        time_class = g.get("time_class", "unknown")
        yield StoredGame(
            site="chesscom",
            id=g["url"].rstrip("/").split("/")[-1],
            username=me,
            color=color,
            opponent=black if color == "white" else white,
            result=_result_header(g["pgn"]),
            time_class=_CHESSCOM_CLASSES.get(time_class, time_class),
            rated=bool(g.get("rated")),
            played_at=datetime.fromtimestamp(g["end_time"], UTC),
            url=g["url"],
            pgn=g["pgn"],
        )


def sync_chesscom(
    store: GameStore,
    fetcher: Fetcher,
    username: str,
    since: datetime | None = None,
    now: datetime | None = None,
) -> int:
    now = now or datetime.now(UTC)
    this_month = now.strftime("%Y-%m")
    first = since.strftime("%Y-%m") if since else None
    res = fetcher.get(f"{CHESSCOM}/player/{username.lower()}/games/archives")
    res.raise_for_status()
    added = 0
    for url in res.json().get("archives", []):
        month = _month_of(url)
        if first and month < first:
            continue
        if store.archive_complete("chesscom", username, month):
            continue
        added += store.add(chesscom_month(fetcher, url, username))
        store.mark_archive("chesscom", username, month, complete=month < this_month)
    return added


def default_since(months: int, now: datetime | None = None) -> datetime:
    return (now or datetime.now(UTC)) - timedelta(days=round(30.44 * months))
