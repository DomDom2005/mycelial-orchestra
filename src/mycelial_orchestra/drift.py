"""Test pamieci: czy odpowiedzi na te same rytmy zmieniaja sie dzien po dniu.

Dla kazdego kanalu bierzemy wektor sredniej odpowiedzi na rytmy z zestawu
probnego w dniu pierwszym i w dniu ostatnim. Miara zmiany to odleglosc miedzy
tymi wektorami. Potem pytamy, czy zmiana w zywej grzybni jest wieksza niz w
kontrolach - bo samo podloze i zabita grzybnia tez dryfuja, wiec sama zmiana
niczego nie dowodzi.

Uwaga o liczbie prob. Przy 4 pudelkach z zywa grzybnia i 2 kontrolnych test
permutacyjny na poziomie pudelek ma najmniejsze mozliwe p rowne 1/15, czyli
okolo 0,067 - nie da sie osiagnac p < 0,05, nawet gdy roznica jest idealna.
Dlatego liczymy dwa testy:

* `tests` - na poziomie pudelek, uczciwy statystycznie, ale slaby,
* `pooled_tests` - na poziomie par (pudelko, rytm), wiecej prob, ale z
  pseudoreplikacja: pary z tego samego pudelka nie sa niezalezne.

Werdykt wymaga zgody obu: kierunek musi byc ten sam na poziomie pudelek, a
istotnosc pokazuje test na parach. Przy wiekszej liczbie pudelek nalezy
patrzec na `tests`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from . import stats as mstats
from .analysis import ResponseTable
from .config import Group


@dataclass(frozen=True, slots=True)
class ChannelDrift:
    """Zmiana odpowiedzi jednego kanalu miedzy dwoma dniami."""

    channel: str
    group: Group
    day_a: int
    day_b: int
    n_rhythms: int
    distance: float  # srednia bezwzgledna roznica z-score
    correlation: float  # korelacja miedzy dniami (1 = ten sam ksztalt odpowiedzi)
    mean_a: float
    mean_b: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "kanal": self.channel,
            "grupa": self.group,
            "dzien_a": self.day_a,
            "dzien_b": self.day_b,
            "rytmy": self.n_rhythms,
            "odleglosc": self.distance,
            "korelacja": self.correlation,
            "srednia_a": self.mean_a,
            "srednia_b": self.mean_b,
        }


@dataclass(slots=True)
class DriftReport:
    """Wynik etapu 6."""

    day_a: int
    day_b: int
    per_channel: list[ChannelDrift]
    tests: list[mstats.TestResult]
    shared_rhythms: tuple[str, ...]
    pooled_tests: list[mstats.TestResult] = field(default_factory=list)

    def group_values(self, group: Group) -> np.ndarray:
        return np.array([c.distance for c in self.per_channel if c.group == group], dtype=float)

    def verdict(self, alpha: float = 0.05) -> str:
        if not self.shared_rhythms:
            return "brak wspolnych rytmow w obu dniach: test pamieci niemozliwy"
        live = self.group_values("live")
        if live.size == 0:
            return "brak kanalow z zywa grzybnia"
        direction_ok = all(t.difference > 0 for t in self.tests)
        pooled_ok = bool(self.pooled_tests) and all(
            t.p_value < alpha and t.difference > 0 for t in self.pooled_tests
        )
        channel_ok = bool(self.tests) and all(
            t.p_value < alpha and t.difference > 0 for t in self.tests
        )
        if channel_ok:
            return (
                "poziom 4 osiagniety: odpowiedz zywej grzybni zmienila sie bardziej "
                "niz w kontrolach (test na poziomie pudelek)"
            )
        if direction_ok and pooled_ok:
            return (
                "poziom 4 osiagniety warunkowo: kierunek zgodny we wszystkich pudelkach, "
                "istotnosc z testu na parach (pudelko, rytm), wiec z pseudoreplikacja"
            )
        if any(t.difference > 0 for t in self.tests):
            return "czesciowo: zmiana wieksza tylko wobec czesci kontroli"
        return "poziom 4 nieosiagniety: zmiana nie odbiega od kontroli"

    def to_dict(self) -> dict[str, Any]:
        return {
            "dzien_a": self.day_a,
            "dzien_b": self.day_b,
            "wspolne_rytmy": list(self.shared_rhythms),
            "kanaly": [c.to_dict() for c in self.per_channel],
            "testy": [t.to_dict() for t in self.tests],
            "testy_na_parach": [t.to_dict() for t in self.pooled_tests],
            "werdykt": self.verdict(),
        }


def _profile(table: ResponseTable, channel: str, day: int, rhythms: Sequence[str]) -> np.ndarray:
    out = np.full(len(rhythms), np.nan)
    for j, rhythm in enumerate(rhythms):
        vals = table.values("z_score", channel=channel, day=day, rhythm=rhythm)
        vals = vals[np.isfinite(vals)]
        if vals.size:
            out[j] = float(vals.mean())
    return out


def shared_rhythms(table: ResponseTable, day_a: int, day_b: int) -> tuple[str, ...]:
    """Rytmy zagrane w obu dniach (bez ciszy)."""
    a = {r.rhythm_name for r in table.select(day=day_a, exclude_silence=True)}
    b = {r.rhythm_name for r in table.select(day=day_b, exclude_silence=True)}
    return tuple(sorted(a & b))


def compare_days(
    table: ResponseTable,
    *,
    day_a: int | None = None,
    day_b: int | None = None,
    permutations: int = 10_000,
    seed: int = 20270207,
) -> DriftReport:
    """Porownaj dwa dni. Bez podanych dni bierze pierwszy i ostatni."""
    days = sorted({r.day for r in table.rows})
    if len(days) < 2:
        return DriftReport(
            day_a=days[0] if days else 0,
            day_b=days[-1] if days else 0,
            per_channel=[],
            tests=[],
            shared_rhythms=(),
        )
    day_a = days[0] if day_a is None else day_a
    day_b = days[-1] if day_b is None else day_b
    rhythms = shared_rhythms(table, day_a, day_b)

    per_channel: list[ChannelDrift] = []
    for channel in table.channels():
        rows = [r for r in table.rows if r.channel == channel]
        if not rows:
            continue
        group: Group = rows[0].group
        pa = _profile(table, channel, day_a, rhythms)
        pb = _profile(table, channel, day_b, rhythms)
        mask = np.isfinite(pa) & np.isfinite(pb)
        if mask.sum() < 2:
            continue
        distance = float(np.mean(np.abs(pa[mask] - pb[mask])))
        if mask.sum() >= 3 and np.std(pa[mask]) > 0 and np.std(pb[mask]) > 0:
            corr = float(np.corrcoef(pa[mask], pb[mask])[0, 1])
        else:
            corr = float("nan")
        per_channel.append(
            ChannelDrift(
                channel=channel,
                group=group,
                day_a=day_a,
                day_b=day_b,
                n_rhythms=int(mask.sum()),
                distance=distance,
                correlation=corr,
                mean_a=float(np.nanmean(pa[mask])),
                mean_b=float(np.nanmean(pb[mask])),
            )
        )

    live = np.array([c.distance for c in per_channel if c.group == "live"], dtype=float)
    tests: list[mstats.TestResult] = []
    pooled_tests: list[mstats.TestResult] = []
    groups = {c.group for c in per_channel if c.group != "live"}
    pooled = _pooled_distances(table, rhythms, day_a, day_b)
    for group in sorted(groups):
        other = np.array([c.distance for c in per_channel if c.group == group], dtype=float)
        if live.size and other.size:
            tests.append(
                mstats.compare(
                    live,
                    other,
                    name=f"zmiana: live vs {group}",
                    n_permutations=permutations,
                    seed=seed,
                )
            )
        if pooled.get("live") is not None and pooled.get(group) is not None:
            pooled_tests.append(
                mstats.compare(
                    pooled["live"],
                    pooled[group],
                    name=f"zmiana (pary): live vs {group}",
                    n_permutations=permutations,
                    seed=seed,
                )
            )
    return DriftReport(
        day_a=day_a,
        day_b=day_b,
        per_channel=per_channel,
        tests=tests,
        shared_rhythms=rhythms,
        pooled_tests=pooled_tests,
    )


def _pooled_distances(
    table: ResponseTable, rhythms: Sequence[str], day_a: int, day_b: int
) -> dict[str, np.ndarray]:
    """Zmiana odpowiedzi dla kazdej pary (pudelko, rytm), pogrupowana po grupach."""
    out: dict[str, list[float]] = {}
    for channel in table.channels():
        rows = [r for r in table.rows if r.channel == channel]
        if not rows:
            continue
        group = rows[0].group
        pa = _profile(table, channel, day_a, rhythms)
        pb = _profile(table, channel, day_b, rhythms)
        mask = np.isfinite(pa) & np.isfinite(pb)
        if not mask.any():
            continue
        out.setdefault(group, []).extend(np.abs(pa[mask] - pb[mask]).tolist())
    return {k: np.asarray(v, dtype=float) for k, v in out.items() if v}


def learning_curve(table: ResponseTable, *, window: int = 10) -> dict[str, list[float]]:
    """Krzywa uczenia: srednia krocza nagrody dla tur AI i losowych."""
    out: dict[str, list[float]] = {}
    for agent in ("ai", "random", "thompson", "ucb"):
        rows = [r for r in table.select(group="live") if r.agent in (agent, f"{agent}")]
        if not rows:
            continue
        rows.sort(key=lambda r: r.turn_index)
        vals = np.array([r.z_score for r in rows], dtype=float)
        vals = np.nan_to_num(vals, nan=0.0)
        if vals.size == 0:
            continue
        kernel = np.ones(min(window, vals.size)) / min(window, vals.size)
        out[agent] = np.convolve(vals, kernel, mode="valid").tolist()
    return out


def ai_advantage_halves(
    table: ResponseTable,
    *,
    channel: str | None = None,
    permutations: int = 10_000,
    seed: int = 20270207,
) -> dict[str, Any]:
    """Przewaga AI nad losowaniem osobno w pierwszej i drugiej polowie sesji.

    Na poczatku AI musi probowac rytmow, ktorych jeszcze nie zna, wiec bywa
    gorsze od losowania. Jesli uczenie dziala, przewaga rosnie w drugiej
    polowie. Ten rozklad mowi wiecej niz jedna liczba z calej sesji.
    """
    rows = table.select(group="live", exclude_silence=True, channel=channel)
    if not rows:
        return {}
    turns = sorted({r.turn_index for r in rows})
    if len(turns) < 4:
        return {}
    cut = turns[len(turns) // 2]
    ai_agents = {"thompson", "ucb", "ai"}
    out: dict[str, Any] = {}
    for label, keep in (
        ("pierwsza_polowa", lambda r: r.turn_index < cut),
        ("druga_polowa", lambda r: r.turn_index >= cut),
    ):
        part = [r for r in rows if keep(r)]
        ai = np.array([r.z_score for r in part if r.agent in ai_agents], dtype=float)
        rand = np.array([r.z_score for r in part if r.agent == "random"], dtype=float)
        test = mstats.compare(
            ai, rand, name=f"AI vs losowo ({label})", n_permutations=permutations, seed=seed
        )
        out[label] = test.to_dict()
    return out


def ai_vs_random(
    table: ResponseTable,
    *,
    channel: str | None = None,
    permutations: int = 10_000,
    seed: int = 20270207,
) -> mstats.TestResult:
    """Etap 5: czy rytmy wybrane przez AI daja silniejsza odpowiedz niz losowe.

    `channel` ogranicza porownanie do jednego pudelka. Trzeba go podac, gdy
    agent uczyl sie pod jedno pudelko (`ai.reward_channel`): inaczej mierzymy
    efekt na pudelkach, ktorych agent wcale nie optymalizowal.
    """
    rows = table.select(group="live", exclude_silence=True, channel=channel)
    ai_agents = {"thompson", "ucb", "ai"}
    ai = np.array([r.z_score for r in rows if r.agent in ai_agents], dtype=float)
    rand = np.array([r.z_score for r in rows if r.agent == "random"], dtype=float)
    return mstats.compare(ai, rand, name="AI vs losowo", n_permutations=permutations, seed=seed)
