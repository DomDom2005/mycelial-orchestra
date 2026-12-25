"""Rytmy: reprezentacja, biblioteka rytmow i cechy liczbowe dla AI.

Rytm to ciag pol (slotow). Pole 1 = uderzenie, 0 = cisza. Jedno pole trwa
`StimulusConfig.slot_s` sekund, caly wzor jest powtarzany `repeats` razy.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from .phrase import Phrase

#: Pelna sila i pelna dlugosc impulsu; nizsze wartosci to dziewiate czesci.
MAX_LEVEL = 9

FEATURE_NAMES: tuple[str, ...] = (
    "bias",
    "density",
    "max_gap",
    "mean_gap",
    "gap_regularity",
    "syncopation",
    "burstiness",
    "first_half_bias",
)


@dataclass(frozen=True, slots=True)
class Rhythm:
    """Jeden rytm: nazwa i wzor pol.

    Rytm z zagranej frazy ma dodatkowo dla kazdego pola sile impulsu
    (`levels`, z glosnosci) i jego dlugosc (`tones`, z wysokosci dzwieku), obie
    od 1 do 9 dziewiatych wartosci z konfiguracji. Moga ja wiec tylko
    zmniejszyc. Pusta krotka znaczy "wszystkie uderzenia jednakowe".
    """

    name: str
    pattern: tuple[int, ...]
    levels: tuple[int, ...] = ()
    tones: tuple[int, ...] = ()
    #: fraza, z ktorej powstal rytm: z niej odpowiedz bierze tonacje i tempo
    phrase: Phrase | None = field(default=None, compare=False, repr=False)

    def __post_init__(self) -> None:
        if not self.pattern:
            raise ValueError("rytm musi miec co najmniej jedno pole")
        if any(p not in (0, 1) for p in self.pattern):
            raise ValueError("pola rytmu moga byc tylko 0 albo 1")
        for values in (self.levels, self.tones):
            if values and (
                len(values) != len(self.pattern)
                or any((v > 0) != bool(p) for v, p in zip(values, self.pattern, strict=True))
                or not all(0 <= v <= MAX_LEVEL for v in values)
            ):
                raise ValueError("sila i dlugosc impulsow musza pasowac do pol rytmu (1-9)")

    @classmethod
    def from_string(cls, name: str, pattern: str, levels: str = "", tones: str = "") -> Rhythm:
        """Wzor jako tekst, np. 'x..x..x.' albo '10010010'; sila i dlugosc jako cyfry."""
        cleaned = pattern.replace(" ", "").replace("|", "")
        slots = []
        for ch in cleaned:
            if ch in "x1X#":
                slots.append(1)
            elif ch in ".0-_":
                slots.append(0)
            else:
                raise ValueError(f"nieznany znak we wzorze rytmu: {ch!r}")
        return cls(
            name=name,
            pattern=tuple(slots),
            levels=tuple(int(c) for c in levels),
            tones=tuple(int(c) for c in tones),
        )

    def __len__(self) -> int:
        return len(self.pattern)

    @property
    def n_onsets(self) -> int:
        return int(sum(self.pattern))

    @property
    def is_silence(self) -> bool:
        return self.n_onsets == 0

    def as_string(self) -> str:
        return "".join("x" if p else "." for p in self.pattern)

    @property
    def levels_text(self) -> str:
        return "".join(str(v) for v in self.levels)

    @property
    def tones_text(self) -> str:
        return "".join(str(v) for v in self.tones)

    @property
    def mean_level(self) -> float:
        """Srednia sila uderzen wzgledem pelnej amplitudy (1.0 = wszystkie pelne)."""
        if not self.levels or self.is_silence:
            return 1.0
        return sum(self.levels) / (MAX_LEVEL * self.n_onsets)

    def tiled(self, slots: int) -> Rhythm:
        """Ten sam rytm powtorzony tyle razy, zeby wypelnil siatke `slots` pol."""
        if len(self) == slots:
            return self
        if slots % len(self):
            raise ValueError(f"rytm ma {len(self)} pol, a powinien miec {slots}")
        n = slots // len(self)
        return replace(self, pattern=self.pattern * n, levels=self.levels * n, tones=self.tones * n)

    def repeated(self, repeats: int) -> tuple[int, ...]:
        return tuple(self.pattern) * repeats

    def onset_times_s(self, slot_s: float, repeats: int = 1) -> tuple[float, ...]:
        """Momenty uderzen (sekundy od poczatku grania rytmu)."""
        slots = self.repeated(repeats)
        return tuple(i * slot_s for i, v in enumerate(slots) if v)

    def digest(self) -> str:
        return hashlib.sha1(self.as_string().encode()).hexdigest()[:8]

    def features(self) -> np.ndarray:
        """Wektor cech uzywany przez modele AI. Pierwsza cecha to wyraz wolny."""
        pat = np.asarray(self.pattern, dtype=float)
        n = pat.size
        onsets = np.flatnonzero(pat)
        density = float(pat.mean())

        if onsets.size >= 2:
            # odstepy miedzy uderzeniami, liczone cyklicznie (rytm sie powtarza)
            gaps = np.diff(np.concatenate([onsets, [onsets[0] + n]])).astype(float)
            mean_gap = float(gaps.mean()) / n
            max_gap = float(gaps.max()) / n
            gap_regularity = 1.0 - float(gaps.std() / (gaps.mean() + 1e-9))
            burstiness = float((gaps.std() - gaps.mean()) / (gaps.std() + gaps.mean() + 1e-9))
        else:
            mean_gap = 1.0
            max_gap = 1.0
            gap_regularity = 1.0
            burstiness = 0.0

        # synkopa: uderzenia na polach nieparzystych (poza "mocna" czescia taktu)
        weak = pat[1::2].sum()
        syncopation = float(weak) / max(1.0, float(pat.sum()))
        half = n // 2
        first = float(pat[:half].sum())
        second = float(pat[half:].sum())
        first_half_bias = (first - second) / max(1.0, first + second)

        return np.array(
            [
                1.0,
                density,
                max_gap,
                mean_gap,
                gap_regularity,
                syncopation,
                burstiness,
                first_half_bias,
            ],
            dtype=float,
        )


SILENCE = Rhythm.from_string("cisza", "........")

#: Biblioteka podstawowa z etapu 4 planu: cztery rytmy plus cisza.
CORE_LIBRARY: tuple[Rhythm, ...] = (
    SILENCE,
    Rhythm.from_string("rowny", "x.x.x.x."),
    Rhythm.from_string("gesty", "xxxxxxxx"),
    Rhythm.from_string("rzadki", "x......."),
    Rhythm.from_string("synkopa", "x..x..x."),
)


def library(size: int = 16, seed: int = 20270117, slots: int = 8) -> tuple[Rhythm, ...]:
    """Biblioteka rytmow dla etapu AI: rdzen plus powtarzalnie losowane wzory.

    Ta sama wartosc `seed` zawsze daje te sama biblioteke, zeby dalo sie
    porownywac dni i powtorzyc eksperyment.
    """
    if size < 1:
        raise ValueError("biblioteka musi miec co najmniej jeden rytm")
    core = [r for r in CORE_LIBRARY if len(r) == slots]
    out: list[Rhythm] = core[:size]
    seen = {r.as_string() for r in out}
    rng = np.random.default_rng(seed)
    while len(out) < size:
        k = int(rng.integers(1, slots + 1))
        idx = rng.choice(slots, size=k, replace=False)
        pat = np.zeros(slots, dtype=int)
        pat[idx] = 1
        r = Rhythm(name=f"r{len(out):02d}", pattern=tuple(int(v) for v in pat))
        if r.as_string() in seen:
            continue
        seen.add(r.as_string())
        out.append(r)
    return tuple(out)


def probe_set(lib: Sequence[Rhythm], size: int = 5, seed: int = 20270207) -> tuple[Rhythm, ...]:
    """Staly zestaw rytmow do testu pamieci (etap 6): te same w dniu 1 i 5."""
    if size > len(lib):
        raise ValueError("zestaw probny nie moze byc wiekszy niz biblioteka")
    rng = np.random.default_rng(seed)
    non_silent = [r for r in lib if not r.is_silence]
    if len(non_silent) < size:
        non_silent = list(lib)
    idx = rng.choice(len(non_silent), size=size, replace=False)
    return tuple(non_silent[int(i)] for i in sorted(idx))


def feature_matrix(rhythms: Sequence[Rhythm]) -> np.ndarray:
    """Macierz cech (liczba rytmow x liczba cech)."""
    if not rhythms:
        return np.zeros((0, len(FEATURE_NAMES)))
    return np.vstack([r.features() for r in rhythms])
