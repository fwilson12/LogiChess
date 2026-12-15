"""Turn a typed request into a SessionSpec.

Two passes:

1. Keywords: catalog aliases, colour words, theme phrases, time controls.
   Deterministic, instant, and enough for most requests.
2. The coach model, if one is configured: it gets the request plus the
   catalog ids and theme ids and must answer with JSON in that vocabulary.
   Every field is validated (SessionSpec.from_dict drops anything outside
   the vocabulary), and the keyword result fills whatever the model left out.

The model only classifies. It never writes moves: an opening comes from the
catalog, and a session's answers come from the engine.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field

from coach.providers import ExplainProvider, ProviderError
from games.store import TIME_CLASSES
from sessions import openings
from sessions.openings import normalize
from sessions.spec import SessionSpec
from themes.features import THEMES

log = logging.getLogger(__name__)

# Words that turn "pawn storm" into one aimed at the user rather than by them.
_DEFENSIVE = (
    "respond",
    "responding",
    "defend",
    "defending",
    "defence",
    "defense",
    "against",
    "facing",
    "face",
    "deal",
    "dealing",
    "handle",
    "handling",
    "survive",
    "surviving",
    "stop",
    "meet",
    "meeting",
    "react",
    "reacting",
    "under attack",
    "my king",
)
_OFFENSIVE = ("launch", "launching", "attack with", "attacking with", "storm their", "go for")
_FACING = ("against", "vs", "versus", "facing", "face", "meet", "meeting", "beat", "beating")
_TIME_WORDS = {
    "bullet": "bullet",
    "blitz": "blitz",
    "rapid": "rapid",
    "classical": "classical",
    "daily": "correspondence",
    "correspondence": "correspondence",
}


@dataclass
class Parsed:
    spec: SessionSpec
    source: str  # "keywords" or "model"
    notes: list[str] = field(default_factory=list)  # what could not be resolved

    def to_dict(self) -> dict:
        return {
            "spec": json.loads(self.spec.to_json()),
            "summary": self.spec.summary(),
            "source": self.source,
            "notes": self.notes,
        }


def _has(hay: str, phrase: str) -> bool:
    return f" {phrase} " in hay


def keyword_parse(text: str) -> Parsed:
    hay = f" {normalize(text)} "
    spec = SessionSpec()
    notes: list[str] = []
    data: dict = {}

    found = openings.find(text)
    if found:
        opening = found[0]
        data["opening"] = opening.id
        # "against the Sicilian": the user faces the opening, so plays the other side.
        alias_words = [normalize(a) for a in (*opening.aliases, opening.name)]
        facing = any(
            re.search(rf"\b(?:{'|'.join(_FACING)})\b(?:\s+\w+){{0,2}}\s+{re.escape(a)}\b", hay)
            for a in alias_words
        )
        data["color"] = (
            ("black" if opening.color == "white" else "white") if facing else opening.color
        )
        if len(found) > 1:
            notes.append(f"also mentioned: {', '.join(o.name for o in found[1:])}")

    if _has(hay, "as black") or _has(hay, "with black") or _has(hay, "black"):
        data["color"] = "black"
    said_black = _has(hay, "as black") or _has(hay, "with black")
    if not said_black and any(_has(hay, w) for w in ("as white", "with white", "white")):
        data["color"] = "white"

    themes: list[str] = []
    defensive = any(_has(hay, w) for w in _DEFENSIVE)
    offensive = any(_has(hay, w) for w in _OFFENSIVE)
    for theme in THEMES:
        if not any(_has(hay, p) for p in theme.phrases):
            continue
        if theme.id == "pawn_storm_against" and offensive and not defensive:
            continue
        if theme.id == "pawn_storm_for" and (defensive or not offensive):
            continue
        if theme.id == "iqp_them" and not _has(hay, "against"):
            continue
        if theme.id == "iqp_us" and _has(hay, "against"):
            continue
        themes.append(theme.id)
    data["themes"] = themes

    data["time_classes"] = [tc for word, tc in _TIME_WORDS.items() if _has(hay, word)]
    m = re.search(r"\b(\d{1,3})\s+positions?\b", hay)
    if m:
        data["size"] = int(m.group(1))

    if themes:
        data["kind"] = "theme"
        endgame = {"endgame", "rook_endgame"} & set(themes)
        data["phase"] = "endgame" if endgame else "middlegame"
    else:
        data["kind"] = "opening"
        data["phase"] = "opening"
        if not found:
            notes.append("no opening recognized: pick the first moves on the board")
    spec = SessionSpec.from_dict(data)
    return Parsed(spec, "keywords", notes)


def model_prompt(text: str) -> str:
    ids = ", ".join(f"{o.id} ({o.name})" for o in openings.CATALOG)
    themes = ", ".join(f"{t.id} ({t.label})" for t in THEMES)
    return (
        "Classify a chess training request. Answer with only a JSON object, no other text, "
        "with these keys:\n"
        '  "kind": "opening" (learn an opening\'s lines) or "theme" (practise a kind of '
        "position),\n"
        '  "color": "white" or "black", the side the student plays,\n'
        '  "opening": one id from the opening list, or null,\n'
        '  "themes": a list of ids from the theme list (empty for an opening session),\n'
        '  "phase": "opening", "middlegame" or "endgame",\n'
        f'  "time_classes": a list from {", ".join(TIME_CLASSES)}, usually empty.\n'
        "Themes are seen from the student's side: pawn_storm_against means the opponent is "
        "storming the student's king, pawn_storm_for means the student is storming.\n"
        f"Opening ids: {ids}.\nTheme ids: {themes}.\n\n"
        f"Request: {text.strip()[:500]}"
    )


def _extract_json(text: str) -> dict | None:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def parse(text: str, provider: ExplainProvider | None = None) -> Parsed:
    """Keywords first; then, with a provider, the model's reading where it is
    valid. A model failure falls back to the keyword reading."""
    base = keyword_parse(text)
    if provider is None:
        return base
    try:
        raw = provider.explain(model_prompt(text))
    except ProviderError as e:
        base.notes.append(f"coach unavailable, read by keywords ({e})")
        return base
    data = _extract_json(raw)
    if data is None:
        base.notes.append("coach answer was not JSON, read by keywords")
        return base
    model = SessionSpec.from_dict(data)
    merged = json.loads(base.spec.to_json())
    # Take each field the model answered validly; keep keywords elsewhere.
    if data.get("kind") == model.kind:
        merged["kind"] = model.kind
    if data.get("color") == model.color:
        merged["color"] = model.color
    if model.opening:
        merged["opening"] = model.opening
        merged["moves"] = []  # re-derived from the catalog id
    if model.themes or data.get("themes") == []:
        merged["themes"] = model.themes
    if data.get("phase") == model.phase:
        merged["phase"] = model.phase
    if model.time_classes:
        merged["time_classes"] = model.time_classes
    spec = SessionSpec.from_dict(merged)
    if spec.kind == "theme" and not spec.themes:
        spec.kind = "opening"
    notes = [n for n in base.notes if not n.startswith("no opening") or not spec.opening]
    return Parsed(spec, "model", notes)
