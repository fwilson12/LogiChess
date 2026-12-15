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

## Tests and lint

```powershell
.venv\Scripts\python -m pytest
.venv\Scripts\ruff check .
.venv\Scripts\ruff format --check .
```
