# Training sessions: design and phased plan

Status: written 2026-12-15 before implementation, then updated to match what
was built. Phases 1 to 4 are built. Phase 5 has started: sharper theme
detection and play-outs against Maia are built; the rest is future work. Where the build
differed from the first draft, this document now describes the build.

## Goal

Turn LogiChess from "one repertoire, one drill queue" into a training
platform organized around **sessions**. A session is a piece of study with its
own goal, context and progress:

- "Pirc vs e4, I like the 4.f4 Nf6 Austrian lines" (an opening session)
- "Help me practice responding to kingside pawn attacks in the King's Indian
  as Black" (a theme session)

The user starts a session either by picking an opening on the board or by
typing a request. The system finds or builds the positions, drills them with
FSRS, explains them with the engine-grounded coach, and keeps notes on what
the user prefers and where they keep going wrong.

The hard rules from CLAUDE.md still hold everywhere:

- The model never chooses moves. Answers come from the engine and the
  databases. The model only (a) turns a request into a structured spec chosen
  from fixed vocabularies, and (b) explains positions it is given.
- Every move the model writes is parsed and checked against the positions it
  was given; a note with an unlisted move is dropped.

## Concepts

### Session

| Field        | Meaning                                                                |
| ------------ | ---------------------------------------------------------------------- |
| `id`         | short slug, also the drill deck name (`s-<id>`)                        |
| `title`      | what the user sees                                                     |
| `kind`       | `opening` or `theme`                                                   |
| `prompt`     | the request as typed, if any                                           |
| `spec`       | structured `SessionSpec` (below), the only thing the code acts on      |
| `context`    | free-form preferences the user adds ("I prefer ...c6 lines"), shown to the coach as context, never used to pick moves |
| `created_at`, `updated_at`, `archived` | bookkeeping                                |

### SessionSpec

The structured form of a request. Everything in it comes from a closed
vocabulary so the code can act on it without trusting free text:

```python
@dataclass
class SessionSpec:
    kind: str  # "opening" | "theme"
    color: str  # "white" | "black": the user's side
    opening: str | None  # id from sessions/openings.py catalog
    moves: list[str]  # UCI from the start: the opening's defining line
    preferred: list[list[str]]  # SAN lines the user wants kept (become forced lines)
    themes: list[str]  # ids from themes/features.py THEMES
    phase: str  # "opening" | "middlegame" | "endgame"
    time_classes: list[str]  # filter for the user's games
    size: int  # target number of positions (theme sessions)
```

### Opening catalog

`sessions/openings.py` holds ~70 named openings (name, ECO family, aliases,
SAN line). It is data, written once by hand, never generated at runtime. The
request parser may only point at catalog ids; it never writes moves. When a
request names an opening the catalog lacks, the session asks the user to play
the first moves on the board instead.

### Themes

`themes/features.py` computes a set of tags for a position from the board
alone (python-chess, no engine). Tags are relative to the side to move, so a
drill position "Black to move, facing a kingside pawn storm" has the tag
`pawn_storm_against`. First vocabulary:

| Tag                   | Detector (side to move = "us"), detector version 2                      |
| --------------------- | ---------------------------------------------------------------------- |
| `pawn_storm_against`  | our king castled, they still have a queen, and their pawns on that wing are coming: two pushed two squares with one in our half, one on our 3rd rank, or one already hitting the pawns in front of our king |
| `pawn_storm_for`      | the mirror: we are storming their king                                  |
| `opposite_castling`   | kings on opposite wings, both off the centre files                     |
| `closed_center`       | two pawn pairs on the c to f files locked head on, one of them on d or e |
| `open_center`         | no pawns on d and e files                                              |
| `iqp_us` / `iqp_them` | isolated d-pawn                                                         |
| `hanging_pawns`       | c+d pawns side by side with no b/e neighbours                          |
| `queenside_majority`  | more pawns on a-c (at least two), the opponent has the majority elsewhere, and no minority attack is hitting it |
| `open_file_king`      | a file next to our castled king with none of our pawns, and they have a queen or rook to use it (not in an endgame) |
| `bishop_pair`         | we have both bishops, they do not                                      |
| `endgame`             | no queens, or little material left                                     |
| `rook_endgame`        | only rooks and pawns                                                   |
| `tactic`              | engine-only tag: the best move beats the second best by 150+ cp. Added when a position is analysed, not by the board pass |
| `minority_attack`     | two queenside pawns and no c-pawn, b-pawn pushed against three pawns including a c-pawn (Carlsbad) |
| `passed_pawn_us` / `_them` | a passed pawn on its 5th rank or beyond                          |
| `king_center_us` / `_them` | past move 10 with queens on, the king still on d or e and unable to castle or with no pawn in front |

The detectors are deliberately simple and explainable. Tags are a bitmask
over the ordered theme list, so new themes are only ever appended.

`tests/fixtures/theme_labels.json` is a hand-labelled set: positions (by
moves or FEN) with the tags they must have and must not have, written from
the structures the detectors used to get wrong (a Yugoslav h-pawn storm,
false storms and open files in endgames, Carlsbad and French chains read as
"closed centre" or "queenside majority"). `python -m themes check` scores
the detectors against it, a test keeps it at zero wrong, and `python -m
themes sample <tag>` prints random indexed positions with analysis links for
eyeballing more. The index records its detector version; when the detectors
change, `python -m themes retag` recomputes every stored position from the
stored game moves (no dump needed).

## Data

New SQLite files in `data/` (gitignored like the rest). The position DB
format is untouched.

`data/sessions.sqlite`:

```sql
CREATE TABLE sessions (
  id TEXT PRIMARY KEY, title TEXT NOT NULL, kind TEXT NOT NULL,
  prompt TEXT, spec TEXT NOT NULL,          -- SessionSpec JSON
  context TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'ready',    -- building, ready, error
  message TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  archived INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE session_positions (           -- theme positions, with provenance
  session TEXT NOT NULL, key INTEGER NOT NULL,
  fen TEXT NOT NULL, source TEXT NOT NULL, -- mine | dump | db
  game_url TEXT, line TEXT NOT NULL,       -- SAN from the start of the source game
  tags TEXT NOT NULL,                      -- JSON list
  eval_cp INTEGER, best TEXT, accepted TEXT, -- engine answer and moves within margin
  PRIMARY KEY (session, key)
);
CREATE TABLE events (                      -- progress log and coach context
  session TEXT NOT NULL, at TEXT NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL
);
```

Drill state stays in `data/drill.sqlite`: a session's cards are a deck named
`s-<id>`. An opening session's deck comes from its repertoire, exactly as
today (the repertoire file is `data/repertoires/s-<id>.json`). A theme
session's cards come from `session_positions`. The cards table gains one
column, `accepted` (JSON list of UCI moves also counted as correct), since a
middlegame position often has two equally good moves.

`data/themes.sqlite`: the theme index, positions found in game collections.
Games are stored once (with their moves, for the "follows your lines"
ranking, and the catalog openings they passed through, by position);
positions point at them. A game keeps a position only when one of its tags
has not been stored in the last 12 plies, about 8 positions per game.

```sql
CREATE TABLE games (
  id INTEGER PRIMARY KEY, source TEXT, game_id TEXT, url TEXT,
  white TEXT, black TEXT, white_elo INTEGER, black_elo INTEGER, result TEXT,
  time_class TEXT, played_at TEXT,
  user_color TEXT,                            -- mine: the user's side
  openings TEXT,                              -- ' kid pirc ': catalog ids passed through
  moves TEXT,                                 -- UCI up to ply 80
  UNIQUE (source, game_id)
);
CREATE TABLE positions (
  game INTEGER, ply INTEGER, key INTEGER, fen TEXT,
  turn TEXT,                                  -- side to move, whose view the tags take
  tags INTEGER,                               -- bitmask over THEMES
  PRIMARY KEY (game, ply)
);
CREATE TABLE progress (source TEXT PRIMARY KEY, offset INTEGER, games INTEGER);
```

Coach explanations for positions outside a repertoire (explorer and theme
positions) go in a new `explanations` table in `data/coach.sqlite`, keyed by
`(key, kind)`, with the same provider, model, prompt hash and cache rules as
`notes`.

## Flows

### Opening session (phase 1 and 2)

1. User picks moves in the explorer (existing build view) or types a request
   that resolves to a catalog opening.
2. Session created with `kind=opening`; a build job runs the existing
   `Builder` with the user's preferred lines as forced lines.
3. Session page: Drill (FSRS over its deck), Explore (board + data), Lines
   (preferred lines, add from the explorer), Progress.

### Explore (phase 2)

For any position: database moves (frequency, score), engine top 3 lines
(Stockfish, cached), the user's own record from the position (games, score,
what they played), theme tags, model games count, and an "Explain" button
that asks the coach for a grounded note (cached; the model sees FEN, engine
lines, DB stats and tags). "Prefer this line" adds the current moves to the
session's preferred lines and offers a rebuild.

### Request to session (phase 3)

`sessions/intent.py` turns text into a `SessionSpec`:

1. A deterministic keyword pass (catalog aliases, colour words, theme
   phrases like "pawn storm", "kingside attack", "IQP", time controls). It
   alone handles most requests and needs no model.
2. If the coach provider is available, the model gets the request plus the
   catalog ids and theme ids, and must answer with JSON in that vocabulary.
   The answer is validated field by field; anything outside the vocabulary is
   dropped. The keyword result fills gaps.
3. The UI shows the parsed spec ("Theme session: King's Indian Defence, as
   Black, kingside pawn storm against you, middlegame") for the user to
   confirm or edit before anything is built.

### Theme session (phase 4)

1. Index the user's games (fast, all of them) and, offline, a slice of the
   dump: `python -m themes index --mine` and
   `python -m themes index --dump data/raw/<dump>.pgn.zst --limit 50000`.
   Positions are sampled every ply from ply 14 to 60, stored only if they
   carry at least one tag. Resumable by byte offset.
2. Search: positions with all requested tags, the user's side to move, and
   (if an opening is given) whose game passed through the opening's
   catalog position. Ranked: the user's own games first, then dump games
   whose first moves follow a line the user has played in that opening
   (longest shared prefix wins), then the rest by rating. One position per
   game, so a session is not ten moves of the same game.
3. Analyse each candidate with Stockfish (multipv 3). Keep positions where
   the side to move is not already lost or winning by a mile (|eval| under
   3 pawns) and record the best move plus every move within 30 cp as
   accepted. Tag `tactic` when the gap to the second line is 150+ cp.
4. Cards go into the session's deck; explanations are precomputed in the
   background (rate-limited, resumable), grounded in FEN, engine lines,
   tags and source game, and validated like repertoire notes.

### Feedback into the session

Every answer logs an event. Misses are counted per position and per tag, so
the session page can say "you miss 4 of 6 positions with an open h-file
against your king", and the next refill of the session prefers positions
with the tags the user misses most. New user games (after `games fetch`)
can refill a theme session from the latest games first.

## Phases

1. **Sessions core.** `sessions/` package: store, spec, catalog, deck
   naming, progress (cards learned, accuracy over the last 7 days, reviews,
   per-tag misses). Opening sessions wrap the existing builder. Drill store
   gains `accepted`. Tests.
2. **UI: sessions home and opening/explore sessions.** Sessions list as the
   start screen with progress; session page with Drill / Explore / Lines /
   Progress; explorer gains engine lines, the user's record, tags and an
   Explain button (`explanations` table). Existing repertoires show up as
   sessions automatically (adopted on startup), so nothing is lost.
3. **Requests.** Keyword parser plus optional model parser, spec
   confirmation in the UI.
4. **Theme search.** Feature detectors, theme index (user games and dump),
   search and ranking, engine vetting, theme session build job,
   precomputed explanations, per-tag progress.
5. **Further.** Built: sharper detectors with a labelled check set and
   versioned retagging; play-outs against Maia with engine and coach
   review feeding mistakes back into the deck. Still to do: puzzles from
   the Lichess puzzle CSV keyed by theme, endgame sessions from tablebase
   positions, a larger index (more dump months), per-user game review that
   proposes sessions on its own, and a learned classifier if the
   hand-written detectors stop being enough.

## Opening courses

The first opening sessions drilled the repertoire position by position in
FSRS order, which felt like puzzles from unrelated games with no reason
given. An opening session now opens on **Learn** (`sessions/course.py`,
`web/course_service.py`):

- The repertoire is cut into lines, root to leaf. Lines that stop at a
  transposition continue along the likeliest moves of the subtree they
  transpose into, so no line ends abruptly.
- Course order: lines that follow the opening's book moves first; the main
  line takes the likeliest reply at every turn; each next line is the one
  that leaves the lines already taught at the likeliest point, and is named
  by that move ("5.f4").
- **Watch**: step through the line; every move shows a note. One coach call
  per line returns an intro and a note per move as JSON
  (`coach.explain.build_line`), grounded in each move's database and engine
  facts and any earlier branch note; any move it names must be legal in a
  position of the line. Notes are cached in `explanations` with kind
  `line:<id>` and the prompt hash. Until they arrive (or without a coach)
  each move shows its facts in plain words.
- **Play it from memory**: from move 1, opponent moves play themselves; the
  first try at each of the user's moves is graded through the deck's card,
  so FSRS keeps scheduling. A clean play-through marks the line learned
  (`line_progress` in sessions.sqlite); a line with due cards comes back as
  "due for review" before new lines.
- The builder takes a **setup** (`Builder.build(style=...)`): the user's
  moves of the catalog line. Off the forced lines a setup move within
  `style_margin_cp` (60) of the engine's best is chosen, so a King's Indian
  stays a King's Indian against 2.Nf3 or the London.

The old position-by-position deck stays as **Review**. Theme sessions keep
the Drill tab; their Positions list was removed (its actions moved to
Progress), and the repertoire settings moved under Notes.

## Play-outs (phase 5)

A session position is a moment from a game; the drill asks for one move,
but the plan behind it only shows over the next ten. "Play it out" (after a
drill answer, or "Play from here" in the explorer) starts a game from the
position against Maia at the user's level (`PLAYER_RATING` in `.env`, else
the middle of the database's band). Maia's policy is sampled, not
maximised, with moves under 3% dropped, so games vary and stay human.
Without lc0 a depth-6 Stockfish picking among moves within 0.8 pawns of
its best stands in, and the panel names which opponent is playing.

Finishing starts a review job (`play/review.py`): Stockfish checks every
position at depth 14, the user's moves are marked `?!`, `?` and `??` at 50,
100 and 300 cp lost (evals capped at 10 pawns), and positions with a loss of
50 cp or more get the engine's best line. The coach gets the whole game with
evals and marks plus those lines (`coach.explain.build_review`) and writes a
short review; like every coach answer, any move it names must be legal in a
position it was shown, or the answer is retried and then dropped. Mistakes
of a pawn or more become cards in the session's deck (source `playout`,
ahead of other new cards), so the lesson comes back through FSRS. Games and
reviews live in `data/play.sqlite`; the session's Progress tab lists them.

## Risks and choices

- **Theme detection is heuristic.** The detectors will have false positives.
  Kept explainable (each tag has a one-line rule) and shown to the user next
  to each position, so a wrong tag is visible. The labelled set catches
  regressions; add a position to it whenever a wrong tag shows up.
- **Maia is not a person.** One node of policy plays like a club player
  most of the time but can miss simple tactics a human would see, or play
  oddly in endgames. Reviews judge the user's moves only, never the
  opponent's, so a lucky win does not hide a mistake.
- **Dump slice size.** Indexing 92k games every ply is slow in pure Python;
  we sample plies 14 to 60 and store only tagged positions, and the index is
  resumable. A few tens of thousands of games is plenty for a session.
- **Model availability.** Parsing and explanations both work without the
  model (keyword parser; sessions without notes). The UI never waits on it
  except for an explicit Explain click.
- **No LLM picking moves.** Requests resolve to catalog ids and theme ids
  only; answers are engine moves.
