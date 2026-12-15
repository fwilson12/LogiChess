from __future__ import annotations

from dataclasses import asdict, dataclass

# Mates are folded into centipawns for sorting and margin checks. Anything
# beyond this magnitude is a forced mate; use Line.mate for the exact distance.
MATE_CP = 100_000


@dataclass(frozen=True, slots=True)
class Line:
    """One principal variation. Scores are from the side to move's point of view."""

    pv: list[str]  # UCI moves, first is the candidate move
    cp: int  # centipawns, mates mapped to +/- (MATE_CP - plies)
    mate: int | None = None  # moves to mate, negative if the side to move gets mated

    @property
    def move(self) -> str:
        return self.pv[0]

    @property
    def pawns(self) -> float:
        return self.cp / 100

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class Analysis:
    epd: str
    depth: int
    engine: str
    lines: list[Line]  # best first

    @property
    def best(self) -> Line | None:
        return self.lines[0] if self.lines else None

    def within(self, margin_cp: int) -> list[Line]:
        """Lines whose eval is within margin_cp of the best line."""
        if not self.lines:
            return []
        floor = self.lines[0].cp - margin_cp
        return [line for line in self.lines if line.cp >= floor]
