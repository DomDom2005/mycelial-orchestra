"""Sluchacze pomiaru: dzwiek, panel, straznik i ucho podlaczaja sie tak samo.

`ExperimentRunner` prowadzi pomiar i niczego o nich nie wie. Po kazdym kawalku
sygnalu i po kazdej turze wola metody z klasy `Listener`; kto czego nie
potrzebuje, zostawia metode pusta.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from .devices.base import Block
from .rhythms import Rhythm

if TYPE_CHECKING:
    from .ai.selector import TurnPlan
    from .experiment import TurnOutcome


class Listener:
    """Pusty sluchacz: podstawa dla prawdziwych."""

    #: Jak male kawalki sygnalu chce dostawac (sekundy sygnalu). None = obojetnie.
    chunk_s: float | None = None

    def on_turn_start(self, index: int, plan: TurnPlan | None) -> None:
        """Poczatek tury; `plan` to None, gdy rytm poda dopiero grajacy."""

    def on_block(self, phase: str, block: Block, phase_offset_s: float) -> None:
        """Nowy kawalek sygnalu, `phase_offset_s` sekund po poczatku fazy."""

    def on_waiting(self) -> None:
        """Cisza minela, a grajacy jeszcze nie podal rytmu."""

    def on_rhythm(self, plan: TurnPlan) -> None:
        """Rytm wlasnie zaczal grac."""

    def on_response(self, listen: Block, rhythm: Rhythm) -> None:
        """Koniec fazy sluchania."""

    def on_turn_end(self, outcome: TurnOutcome, baseline: Block, listen: Block) -> None:
        """Tura policzona."""

    def on_interruption(self, gap: Block, reason: str) -> None:
        """Zapis mial przerwe; `gap` to brakujace probki."""


class Listeners(Listener):
    """Przekazuje kazde zdarzenie wszystkim sluchaczom po kolei."""

    def __init__(self, members: Iterable[Listener] = ()) -> None:
        self.members = tuple(members)
        wishes = [m.chunk_s for m in self.members if m.chunk_s is not None]
        self.chunk_s = min(wishes) if wishes else None

    def on_turn_start(self, index: int, plan: TurnPlan | None) -> None:
        for m in self.members:
            m.on_turn_start(index, plan)

    def on_block(self, phase: str, block: Block, phase_offset_s: float) -> None:
        for m in self.members:
            m.on_block(phase, block, phase_offset_s)

    def on_waiting(self) -> None:
        for m in self.members:
            m.on_waiting()

    def on_rhythm(self, plan: TurnPlan) -> None:
        for m in self.members:
            m.on_rhythm(plan)

    def on_response(self, listen: Block, rhythm: Rhythm) -> None:
        for m in self.members:
            m.on_response(listen, rhythm)

    def on_turn_end(self, outcome: TurnOutcome, baseline: Block, listen: Block) -> None:
        for m in self.members:
            m.on_turn_end(outcome, baseline, listen)

    def on_interruption(self, gap: Block, reason: str) -> None:
        for m in self.members:
            m.on_interruption(gap, reason)
