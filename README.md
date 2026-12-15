# LogiChess

An opening trainer that builds a repertoire from real Lichess game data, drills it with spaced repetition, and explains plans with an LLM grounded in engine output.

## Setup

```powershell
python -m venv .venv
.venv\Scripts\pip install -e ".[dev]"
```

## Ingest

Download a monthly dump from https://database.lichess.org/ (keep it compressed), then:

```powershell
.venv\Scripts\python -m ingest lichess_db_standard_rated_2026-11.pgn.zst --min-elo 1500 --max-elo 1900
```

This writes `data/lichess_2026-11_rapid_1500-1900.sqlite`. Rerun the same command to resume after an interruption. `--max-games N` stops early, which is handy for a quick sample.

## Drill UI

```powershell
cd web; npm install; cd ..
.venv\Scripts\python -m web.fetch_sounds
.venv\Scripts\python -m web
```

Then open http://localhost:8000. `web.fetch_sounds` is optional: it downloads Lichess's standard move sounds into `web/sounds/` (gitignored, since lila lists that sound set without a stated license). Without it the UI synthesizes its sounds.

## Your games

Put your usernames in `.env` once (`LICHESS_USERNAME=...`, `CHESSCOM_USERNAME=...`; `LICHESS_TOKEN` is optional), then:

```powershell
.venv\Scripts\python -m games fetch
.venv\Scripts\python -m games leaks pirc --time-class rapid --apply
```

`fetch` caches games in `data/games.sqlite` and only asks for new ones on later runs (`--months` sets how far back the first run goes, default 12). `leaks` shows where your games left the repertoire, counted across games, and the opponent replies it does not cover. `--apply` pushes those positions to the front of the drill queue, where the card says how often you went wrong there.

## Coach notes

```powershell
.venv\Scripts\python -m coach.precompute --repertoire pirc
```

Writes a short explanation for each branch point of the repertoire into `data/coach.sqlite`, using your signed-in `claude` CLI (`COACH_PROVIDER=claude_cli`, the default; set `COACH_MODEL=sonnet` to spend less of your plan). Every move a note mentions is checked against the given lines and legal moves; a note that names anything else is regenerated once, then dropped. Reruns skip notes whose prompt has not changed. The drill shows a note after you answer that position. `--dry-run` prints the first prompt without calling the model.

## Sessions

The UI opens on your sessions. A session is one thing you are studying, with its own drill deck, notes and progress. Start one by typing what you want ("Pirc vs e4", "help me practice responding to kingside pawn attacks in the King's Indian as Black") or by playing the first moves under Explore.

- **Opening sessions** build a repertoire from the database and engine, then teach it as a course in the Learn tab: one whole line at a time from move 1, main line first, each move with a coach's note on why it is played (the facts from the database and engine show until the note arrives). Step through it with Next or the arrow keys, then play it from memory; the opponent's replies play themselves, and a clean play-through marks the line learned. Your answers feed the spaced-repetition deck, so due lines come back for review. For a catalog opening the builder keeps the opening's setup (for a King's Indian: ...Nf6, ...g6, ...Bg7, ...d6, ...O-O) against other move orders when the engine rates it within 0.6 pawns of its best. "Prefer this line" in Explore keeps a line you like whatever the statistics say; rebuild from Notes, under Repertoire settings, to apply it.
- **Theme sessions** drill real positions that show a theme (pawn storm against your king, IQP, opposite castling, rook endgames, ...), found in your own games first and then in database games that follow the lines you play. Stockfish picks the answer; any move within 0.3 pawns of it counts.
- **Explore** shows database moves, Stockfish's top lines (as arrows on the board, thicker for stronger moves), your own record from the position, its theme tags, and an Explain button that asks the coach.
- **Notes** are yours: the coach reads them as context when it explains, and they never change which moves are drilled.

A typed request is read by keywords and, if the coach is set up, by the model, which may only choose from the opening catalog and theme list. Nothing it says becomes a move.

Theme sessions search an index of tagged positions. Your games are indexed automatically; index a slice of the dump once (about 2 minutes per 10,000 games):

```powershell
.venv\Scripts\python -m themes index --mine --dump data\raw\<dump>.pgn.zst --limit 50000
.venv\Scripts\python -m themes search pawn_storm_against --color black --opening kid
```

After changing the detectors, check them against the hand-labelled positions and retag the index (minutes, no dump needed):

```powershell
.venv\Scripts\python -m themes check
.venv\Scripts\python -m themes retag
.venv\Scripts\python -m themes sample pawn_storm_against --n 5
```

**Play it out.** After a drill answer, "Play it out" plays the position on against Maia at your level (set `PLAYER_RATING=1650` in `.env`, otherwise the middle of the database's band; without lc0 a weakened Stockfish plays). "Play from here" in Explore does the same from any position. When you finish, Stockfish marks your moves, the coach writes a short review, and your mistakes become cards in the session's drills.

The design and the plan for what comes next are in [docs/sessions-design.md](docs/sessions-design.md).

## Tests and lint

```powershell
.venv\Scripts\python -m pytest
.venv\Scripts\ruff check .
.venv\Scripts\ruff format --check .
```
