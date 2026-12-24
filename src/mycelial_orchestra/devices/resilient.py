"""Urzadzenie, ktore przezywa zerwane polaczenie.

Pomiar trwa dniami, a w tym czasie ktos wyciagnie kabel, powerbank sie wylaczy
albo router sie zrestartuje. `ResilientDevice` opakowuje dowolne urzadzenie,
laczy sie ponownie tak dlugo, az sie uda, i mierzy, ile trwala przerwa.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

import numpy as np

from ..config import ChannelConfig, StimulusConfig
from ..rhythms import Rhythm
from .base import Block, Device, StimulusEvent

#: Kolejne odstepy miedzy probami polaczenia; ostatni powtarza sie bez konca.
RETRY_DELAYS_S = (1.0, 2.0, 5.0, 10.0, 30.0)


class RecordingInterrupted(Exception):
    """Zapis mial przerwe. `gap` to blok samych brakow na czas przerwy.

    Polaczenie juz dziala (chyba ze poproszono o zatrzymanie), ale to, co
    dzialo sie w przerwie, przepadlo. Kto czyta dane, ten decyduje, co z tym
    zrobic: nasluch idzie dalej, a przerwana ture trzeba powtorzyc.
    """

    def __init__(self, gap: Block, reason: str) -> None:
        super().__init__(f"przerwa w zapisie: {reason}")
        self.gap = gap
        self.reason = reason


class ResilientDevice(Device):
    """Opakowanie z ponownym laczeniem i wlasnym, ciaglym zegarem zapisu.

    Parametry
    ---------
    inner
        Urzadzenie, ktorego pilnujemy.
    clock_start_s
        Od ktorej sekundy liczyc czas (przy wznawianiu sesji z dysku).

    Blad przy pierwszym `open` przechodzi dalej: zly numer portu ma byc widac
    od razu, a nie po godzinie prob.
    """

    def __init__(self, inner: Device, *, clock_start_s: float = 0.0) -> None:
        super().__init__(inner.config)
        self.inner = inner
        self.clock_s = float(clock_start_s)
        #: wolane z ("lost", powod) i ("restored", czas przerwy w sekundach)
        self.on_connection: Callable[[str, str, float], None] = lambda state, reason, s: None
        #: pytane w trakcie laczenia; True konczy proby
        self.should_stop: Callable[[], bool] = lambda: False
        self._last_good_s = 0.0

    # -- cykl zycia --------------------------------------------------------
    def open(self) -> None:
        self.inner.open()
        super().open()
        self._last_good_s = self.inner.now_s()

    def close(self) -> None:
        super().close()
        try:
            self.inner.close()
        except OSError:  # polaczenia juz nie ma, wiec nie ma tez czego zamykac
            self.inner.abandon()

    # -- dane --------------------------------------------------------------
    def read(self, n_samples: int) -> Block:
        try:
            block = self.inner.read(n_samples)
        except OSError as exc:  # takze TimeoutError i bledy portu szeregowego
            raise self._recover(exc) from exc
        t0 = self.clock_s
        self.clock_s += block.n_samples / block.sample_rate_hz
        self._last_good_s = self.inner.now_s()
        return replace(block, t0_s=t0)

    def stimulate(
        self,
        rhythm: Rhythm,
        stimulus: StimulusConfig,
        channels: tuple[ChannelConfig, ...] | None = None,
    ) -> StimulusEvent:
        try:
            event = self.inner.stimulate(rhythm, stimulus, channels)
        except OSError as exc:
            raise self._recover(exc) from exc
        duration = event.t_end_s - event.t_start_s
        return replace(event, t_start_s=self.clock_s, t_end_s=self.clock_s + duration)

    def _recover(self, error: OSError) -> RecordingInterrupted:
        reason = str(error) or type(error).__name__
        self.on_connection("lost", reason, 0.0)
        attempt = 0
        connected = False
        while not connected and not self.should_stop():
            self.inner.abandon()
            self._wait(RETRY_DELAYS_S[min(attempt, len(RETRY_DELAYS_S) - 1)])
            attempt += 1
            try:
                self.inner.open()
                connected = True
            except OSError:
                continue
        rate = self.config.turn.sample_rate_hz
        now = self.inner.now_s()
        n = max(0, int(round((now - self._last_good_s) * rate)))
        gap = Block(
            samples=np.full((len(self.channels), n), np.nan),
            t0_s=self.clock_s,
            sample_rate_hz=rate,
            dropped=n * len(self.channels),
        )
        self.clock_s += n / rate
        self._last_good_s = now
        if connected:
            # rytm sprzed przerwy moze jeszcze grac, a ture i tak powtorzymy
            self.inner.silence()
            self.on_connection("restored", reason, n / rate)
        return RecordingInterrupted(gap, reason)

    def _wait(self, seconds: float) -> None:
        """Czekaj po sekundzie, zeby Ctrl+C dzialalo takze w trakcie awarii."""
        while seconds > 0 and not self.should_stop():
            step = min(1.0, seconds)
            self.inner.wait(step)
            seconds -= step

    # -- przekazywanie dalej -----------------------------------------------
    def silence(self) -> None:
        self.inner.silence()

    def now_s(self) -> float:
        return self.inner.now_s()

    def wait(self, seconds: float) -> None:
        self.inner.wait(seconds)

    def fast_forward(self, seconds: float) -> bool:
        if not self.inner.fast_forward(seconds):
            return False
        self.clock_s += seconds
        self._last_good_s = self.inner.now_s()
        return True

    @property
    def kind(self) -> str:
        return self.inner.kind

    def describe(self) -> dict[str, object]:
        return self.inner.describe()
