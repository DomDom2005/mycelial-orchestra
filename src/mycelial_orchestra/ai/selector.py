"""Plan kolejnych tur: AI na przemian z losowaniem, plus cisza i zestaw probny.

Zeby porownanie AI z losowaniem bylo uczciwe, oba sposoby musza grac w tych
samych godzinach i tego samego dnia. Dlatego tury sa przeplatane, a nie
rozdzielone na "dzien AI" i "dzien losowy". Do tego dochodza tury kontrolne:

* `silence` - cisza, zeby zmierzyc, jak wyglada tura bez bodzca,
* `probe` - staly zestaw rytmow powtarzany kazdego dnia, do testu pamieci.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from ..config import AIConfig
from ..rhythms import SILENCE, Rhythm, probe_set
from .agents import Agent, RandomAgent, make_agent


@dataclass(frozen=True, slots=True)
class TurnPlan:
    """Co zagrac w nastepnej turze i kto to wybral."""

    index: int
    rhythm: Rhythm
    agent: str
    kind: str  # "ai", "random", "silence", "probe", "human"

    @property
    def is_catch_trial(self) -> bool:
        return self.kind == "silence"


class RhythmSelector:
    """Decyduje, co zagrac w kolejnej turze, i przekazuje nagrody agentowi.

    Parametry
    ---------
    library
        Pelna biblioteka rytmow.
    cfg
        Konfiguracja AI (rodzaj agenta, eksploracja, zapominanie, ziarno).
    silence_every
        Co ile tur wstawic cisze. 0 wylacza tury z cisza.
    probe_every
        Co ile tur zagrac rytm z zestawu probnego (test pamieci).
    """

    #: Od tylu zagranych fraz program przestaje siegac po gotowe rytmy.
    MIN_PHRASES = 3

    def __init__(
        self,
        library: Sequence[Rhythm],
        cfg: AIConfig | None = None,
        *,
        silence_every: int = 5,
        probe_every: int = 7,
        probe_size: int = 5,
    ) -> None:
        self.cfg = cfg or AIConfig()
        self.library = tuple(library)
        self.agent: Agent = make_agent(self.cfg.agent, self.library, self.cfg)
        self.baseline: Agent = RandomAgent(self.library, seed=self.cfg.random_seed + 1)
        self._probe_size = int(probe_size)
        self.silence_every = int(silence_every)
        self.probe_every = int(probe_every)
        self.probes = probe_set(
            self.library, size=min(probe_size, len(self.library)), seed=self.cfg.random_seed
        )
        self.phrases: tuple[Rhythm, ...] = ()
        self._index = 0
        self._probe_cursor = 0
        self.rewards: dict[str, list[float]] = {"ai": [], "random": [], "probe": [], "silence": []}

    # -- repertuar muzyka --------------------------------------------------
    def add_phrase(self, rhythm: Rhythm) -> None:
        """Dodaj zagrana fraze do biblioteki.

        Od `MIN_PHRASES` fraz program wybiera tylko sposrod nich: gra wtedy
        muzyke tego czlowieka, a nie gotowe rytmy.
        """
        self.phrases += (rhythm,)
        self.library += (rhythm,)
        self.agent.library += (rhythm,)
        self.baseline.library += (rhythm,)
        if len(self.phrases) >= self.MIN_PHRASES:
            self.probes = self.phrases[: self._probe_size]

    @property
    def _available(self) -> tuple[Rhythm, ...] | None:
        return self.phrases if len(self.phrases) >= self.MIN_PHRASES else None

    def ask_ai(self, index: int) -> TurnPlan:
        """Wybor AI na zyczenie grajacego."""
        rhythm = self.agent.propose(self._available)
        return TurnPlan(index=index, rhythm=rhythm, agent=self.agent.name, kind="ai")

    # -- wybor -------------------------------------------------------------
    def next_turn(self) -> TurnPlan:
        i = self._index
        self._index += 1
        if self.silence_every and i % self.silence_every == self.silence_every - 1:
            return TurnPlan(index=i, rhythm=SILENCE, agent="none", kind="silence")
        if self.probe_every and i % self.probe_every == 0 and self.probes:
            rhythm = self.probes[self._probe_cursor % len(self.probes)]
            self._probe_cursor += 1
            return TurnPlan(index=i, rhythm=rhythm, agent="probe", kind="probe")
        if self.cfg.interleave and i % 2 == 1:
            return self._random_turn(i)
        if not self.cfg.interleave and self.cfg.agent == "random":
            return self._random_turn(i)
        return self.ask_ai(i)

    def _random_turn(self, index: int) -> TurnPlan:
        rhythm = self.baseline.propose(self._available)
        return TurnPlan(index=index, rhythm=rhythm, agent="random", kind="random")

    # -- nauka -------------------------------------------------------------
    def observe(self, plan: TurnPlan, reward: float) -> None:
        """Przekaz nagrode. Uczy sie na kazdej turze z bodzcem, takze losowej.

        Agent uczy sie rowniez z tur losowych i probnych, bo to te same
        pomiary tej samej grzybni. Porownanie AI z losowaniem dotyczy tego,
        *kto wybiera* rytm, a nie tego, kto widzi dane.
        """
        self.rewards.setdefault(plan.kind, []).append(float(reward))
        if plan.kind == "silence":
            return
        self.agent.update(plan.rhythm, reward)

    # -- wyniki -------------------------------------------------------------
    def comparison(self) -> dict[str, float]:
        ai = np.array(self.rewards["ai"], dtype=float)
        rand = np.array(self.rewards["random"], dtype=float)
        ai = ai[np.isfinite(ai)]
        rand = rand[np.isfinite(rand)]
        return {
            "tury_ai": float(ai.size),
            "tury_losowe": float(rand.size),
            "srednia_ai": float(ai.mean()) if ai.size else float("nan"),
            "srednia_losowa": float(rand.mean()) if rand.size else float("nan"),
            "przewaga": float(ai.mean() - rand.mean()) if ai.size and rand.size else float("nan"),
        }

    def describe(self) -> dict[str, object]:
        return {
            "agent": self.agent.describe(),
            "biblioteka": len(self.library),
            "zestaw_probny": [r.name for r in self.probes],
            "porownanie": self.comparison(),
            "ranking": self.agent.ranking()[:5],
        }
