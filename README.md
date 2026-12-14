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

## Tests and lint

```powershell
.venv\Scripts\python -m pytest
.venv\Scripts\ruff check .
.venv\Scripts\ruff format --check .
```
