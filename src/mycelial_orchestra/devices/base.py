"""Wspolny interfejs urzadzen pomiarowych: symulator i prawdziwy ESP32."""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Self

import numpy as np

from ..config import ChannelConfig, ExperimentConfig, StimulusConfig
from ..rhythms import Rhythm


@dataclass(slots=True)
class Block:
    """Kawalek zapisu: napiecia kanalow plus warunki otoczenia."""

    #: ksztalt (liczba kanalow, liczba probek), wolty
    samples: np.ndarray
    #: czas pierwszej probki, sekundy od startu sesji
    t0_s: float
    sample_rate_hz: float
    temperature_c: float = float("nan")
    humidity_pct: float = float("nan")
    dropped: int = 0

    def __post_init__(self) -> None:
        if self.samples.ndim != 2:
            raise ValueError("samples musi miec ksztalt (kanaly, probki)")

    @property
    def n_channels(self) -> int:
        return int(self.samples.shape[0])

    @property
    def n_samples(self) -> int:
        return int(self.samples.shape[1])

    @property
    def times_s(self) -> np.ndarray:
        return self.t0_s + np.arange(self.n_samples) / self.sample_rate_hz

    def tail(self, n_samples: int) -> Block:
        """Ostatnie `n_samples` probek jako osobny blok."""
        skip = max(0, self.n_samples - n_samples)
        samples = self.samples[:, skip:]
        return replace(
            self,
            samples=samples,
            t0_s=self.t0_s + skip / self.sample_rate_hz,
            dropped=int(np.isnan(samples).sum()),
        )


def concat_blocks(blocks: Sequence[Block]) -> Block:
    """Sklej nastepujace po sobie bloki; warunki otoczenia bierzemy z ostatniego."""
    if not blocks:
        raise ValueError("nie ma czego sklejac")
    last = blocks[-1]
    return Block(
        samples=np.hstack([b.samples for b in blocks]),
        t0_s=blocks[0].t0_s,
        sample_rate_hz=last.sample_rate_hz,
        temperature_c=last.temperature_c,
        humidity_pct=last.humidity_pct,
        dropped=sum(b.dropped for b in blocks),
    )


@dataclass(slots=True)
class StimulusEvent:
    """Zapis tego, co faktycznie zagralismy."""

    rhythm_name: str
    pattern: str
    mode: str
    amplitude_v: float
    t_start_s: float
    t_end_s: float
    onsets_s: tuple[float, ...] = ()
    channels: tuple[str, ...] = ()
    meta: dict[str, float | str] = field(default_factory=dict)
    #: sila i dlugosc impulsow w dziewiatych czesciach; puste = wszystkie pelne
    levels: str = ""
    tones: str = ""


class Device(ABC):
    """Zrodlo danych i nadajnik bodzcow.

    Implementacje: `SimulatedMycelium` (bez sprzetu) i `ESP32Device` (port
    szeregowy albo TCP). Kod eksperymentu nie wie, ktore z nich dostal.
    """

    def __init__(self, config: ExperimentConfig) -> None:
        self.config = config
        self._open = False

    # -- cykl zycia --------------------------------------------------------
    def open(self) -> None:
        self._open = True

    def close(self) -> None:
        self._open = False

    def __enter__(self) -> Self:
        self.open()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def abandon(self) -> None:
        """Porzuc zerwane polaczenie, nie probujac juz nic wysylac."""
        self._open = False

    @property
    def is_open(self) -> bool:
        return self._open

    @property
    def channels(self) -> tuple[ChannelConfig, ...]:
        return self.config.channels

    # -- dane --------------------------------------------------------------
    @abstractmethod
    def read(self, n_samples: int) -> Block:
        """Zwroc kolejne `n_samples` probek ze wszystkich kanalow."""

    @abstractmethod
    def stimulate(
        self,
        rhythm: Rhythm,
        stimulus: StimulusConfig,
        channels: tuple[ChannelConfig, ...] | None = None,
    ) -> StimulusEvent:
        """Zagraj rytm; zwroc zapis tego, co poszlo do pudelek."""

    def silence(self) -> None:  # noqa: B027 - pusta metoda to poprawna domyslna
        """Przerwij trwajacy bodziec. Domyslnie nie ma czego przerywac."""

    # -- czas --------------------------------------------------------------
    def now_s(self) -> float:
        """Zegar, ktorym mierzymy przerwy w lacznosci. Symulator ma wlasny."""
        return time.monotonic()

    def wait(self, seconds: float) -> None:
        """Poczekaj, np. przed kolejna proba polaczenia."""
        time.sleep(seconds)

    def fast_forward(self, seconds: float) -> bool:
        """Przeskocz przerwe bez zapisu. False = tego urzadzenia nie da sie przewinac."""
        return False

    # -- informacje --------------------------------------------------------
    @property
    def kind(self) -> str:
        return type(self).__name__

    def describe(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "channels": [c.name for c in self.channels],
            "sample_rate_hz": self.config.turn.sample_rate_hz,
        }

    def self_test(self) -> dict[str, object]:
        """Szybki test: czy da sie odczytac kilka probek bez bledu."""
        was_open = self.is_open
        if not was_open:
            self.open()
        try:
            block = self.read(max(1, int(round(self.config.turn.sample_rate_hz))))
            finite = bool(np.isfinite(block.samples).all())
            return {
                "ok": finite and block.n_channels == len(self.channels),
                "n_channels": block.n_channels,
                "n_samples": block.n_samples,
                "all_finite": finite,
                "rms_mv": float(np.sqrt(np.mean(block.samples**2)) * 1000.0),
            }
        finally:
            if not was_open:
                self.close()
