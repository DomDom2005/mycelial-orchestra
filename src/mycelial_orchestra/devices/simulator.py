"""Symulator grzybni: pozwala uruchomic caly eksperyment bez sprzetu.

Model jest celowo prosty i jawny. Nie udaje biologii, tylko odtwarza te cechy
sygnalu, ktore musi umiec obsluzyc oprogramowanie:

* powolny dryf linii bazowej (proces Ornsteina-Uhlenbecka) i szum przetwornika,
* rzadkie skoki napiecia trwajace dziesiatki sekund do kilku minut,
* reakcje na bodziec tylko w grupie `live`, z opoznieniem i zanikiem,
* przyzwyczajenie do powtarzanego rytmu,
* powolna zmiana "upodoban" z dnia na dzien (do testu pamieci),
* wspolny artefakt elektryczny w czasie impulsow we wszystkich kanalach,
* wplyw temperatury i wilgotnosci na wszystkie kanaly naraz.

Wartosci domyslne sa rzedu wielkosci z pomiarow boczniaka (skoki pojedyncze
miliwolty, czas trwania dziesiatki sekund, probkowanie 1 Hz), ale sa zalozeniem
tego symulatora, a nie danymi z literatury.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal, get_args

import numpy as np

from ..config import ChannelConfig, ExperimentConfig, Group, StimulusConfig, default_config
from ..rhythms import FEATURE_NAMES, Rhythm
from .base import Block, Device, StimulusEvent


@dataclass(frozen=True, slots=True)
class GroupProfile:
    """Parametry sygnalu dla jednej grupy pudelek."""

    drift_sigma_v: float
    drift_tau_s: float
    noise_sigma_v: float
    spike_rate_hz: float
    spike_amp_v: float
    spike_amp_spread: float
    spike_duration_s: float
    responds: bool
    temp_coupling_v_per_c: float
    #: wolna fala potencjalu po bodzcu, na jednostke pobudzenia (wolty)
    response_amp_v: float = 0.0


PROFILES: dict[Group, GroupProfile] = {
    "live": GroupProfile(
        drift_sigma_v=1.0e-3,
        drift_tau_s=3600.0,
        noise_sigma_v=2.0e-5,
        spike_rate_hz=1.0 / 600.0,
        spike_amp_v=3.0e-3,
        spike_amp_spread=0.8,
        spike_duration_s=90.0,
        responds=True,
        temp_coupling_v_per_c=2.0e-4,
        response_amp_v=6.0e-4,
    ),
    "killed": GroupProfile(
        drift_sigma_v=4.0e-4,
        drift_tau_s=5400.0,
        noise_sigma_v=2.0e-5,
        spike_rate_hz=1.0 / 3600.0,
        spike_amp_v=4.0e-4,
        spike_amp_spread=0.5,
        spike_duration_s=60.0,
        responds=False,
        temp_coupling_v_per_c=2.0e-4,
    ),
    "substrate": GroupProfile(
        drift_sigma_v=2.0e-4,
        drift_tau_s=7200.0,
        noise_sigma_v=2.0e-5,
        spike_rate_hz=0.0,
        spike_amp_v=0.0,
        spike_amp_spread=0.1,
        spike_duration_s=60.0,
        responds=False,
        temp_coupling_v_per_c=2.5e-4,
    ),
    "resistor": GroupProfile(
        drift_sigma_v=1.0e-5,
        drift_tau_s=7200.0,
        noise_sigma_v=1.5e-5,
        spike_rate_hz=0.0,
        spike_amp_v=0.0,
        spike_amp_spread=0.1,
        spike_duration_s=60.0,
        responds=False,
        temp_coupling_v_per_c=0.0,
    ),
}


FaultKind = Literal["electrode", "drying", "heat", "disconnect"]


@dataclass(frozen=True, slots=True)
class Fault:
    """Awaria zaplanowana w symulatorze.

    * `electrode` - odpadla elektroda: silny szum i poziom daleko od zera,
    * `drying` - podloze wysycha: wilgotnosc spada o 8 punktow na godzine,
    * `heat` - w pokoju robi sie goraco,
    * `disconnect` - uklad znika i nie daje sie otworzyc, az awaria minie.
    """

    kind: FaultKind
    at_s: float
    duration_s: float = float("inf")
    channel: str = ""

    def __post_init__(self) -> None:
        if self.kind not in get_args(FaultKind):
            raise ValueError(f"nieznana awaria {self.kind!r}: {', '.join(get_args(FaultKind))}")
        if (self.kind == "electrode") != bool(self.channel):
            raise ValueError("awaria electrode wymaga nazwy kanalu, a pozostale jej nie maja")

    def active(self, t_s: float) -> bool:
        return self.at_s <= t_s < self.at_s + self.duration_s

    @classmethod
    def parse(cls, text: str) -> Fault:
        """`rodzaj[:kanal]@start_h[+czas_h]`, np. `electrode:live2@1.5` albo `disconnect@2+0.5`."""
        head, sep, when = text.partition("@")
        if not sep:
            raise ValueError(f"awaria {text!r}: brakuje '@' i godziny, np. disconnect@2+0.5")
        kind, _, channel = head.partition(":")
        start, _, duration = when.partition("+")
        return cls(
            kind=kind,  # type: ignore[arg-type]
            at_s=float(start) * 3600.0,
            duration_s=float(duration) * 3600.0 if duration else float("inf"),
            channel=channel,
        )


@dataclass(slots=True)
class _ChannelState:
    channel: ChannelConfig
    profile: GroupProfile
    drift: float = 0.0
    excitation: float = 0.0
    #: aktywne skoki: (czas poczatku w sekundach, amplituda, tau narastania, tau zaniku)
    pending_spikes: list[tuple[float, float, float, float]] = field(default_factory=list)
    tuning: np.ndarray = field(default_factory=lambda: np.zeros(len(FEATURE_NAMES)))
    gain: float = 1.0
    habituation: dict[str, float] = field(default_factory=dict)
    dead: bool = False


class SimulatedMycelium(Device):
    """Udaje osiem pudelek: zywa grzybnia, zabita grzybnia i samo podloze.

    Parametry
    ---------
    config
        Konfiguracja eksperymentu (kanaly, czasy tury).
    seed
        Ziarno losowe. To samo ziarno daje ten sam przebieg.
    realtime
        `False` (domyslnie) liczy czas wirtualnie, wiec doba pomiarow zajmuje
        sekundy. `True` czeka naprawde, do prob na zywo.
    speed
        Ile razy szybciej niz naprawde plynie czas przy `realtime=True`.
    response_strength
        Mnoznik sily reakcji zywej grzybni. `0.0` daje grzybnie, ktora nie
        reaguje na nic (scenariusz "etap 4 sie nie udal").
    day_drift
        Jak bardzo "upodobania" grzybni zmieniaja sie w ciagu doby.
    failure_rate
        Prawdopodobienstwo na probke, ze kanal chwilowo zgubi dane.
    faults
        Zaplanowane awarie, do prob straznika eksperymentu.
    """

    def __init__(
        self,
        config: ExperimentConfig | None = None,
        *,
        seed: int = 20270117,
        realtime: bool = False,
        speed: float = 1.0,
        response_strength: float = 1.0,
        day_drift: float = 0.35,
        habituation_strength: float = 0.4,
        failure_rate: float = 0.0,
        start_time_s: float = 0.0,
        faults: Sequence[Fault] = (),
    ) -> None:
        super().__init__(config or default_config())
        self.rng = np.random.default_rng(seed)
        if speed <= 0:
            raise ValueError("speed musi byc dodatnie")
        self.realtime = realtime
        self.speed = float(speed)
        self.response_strength = float(response_strength)
        self.day_drift = float(day_drift)
        self.habituation_strength = float(habituation_strength)
        self.failure_rate = float(failure_rate)
        self.t_s = float(start_time_s)
        self.faults = tuple(faults)
        for fault in self.faults:
            if fault.channel:
                self.config.channel(fault.channel)  # rzuci bledem przy literowce
        self._weather_seed = seed
        self.stimulus_artifact_v = 1.5e-3
        self._artifact_until_s = -1.0
        self._states: list[_ChannelState] = []
        self._init_states()

    # -- stan poczatkowy ---------------------------------------------------
    def _init_states(self) -> None:
        self._states = []
        n_feat = len(FEATURE_NAMES)
        for ch in self.channels:
            profile = PROFILES[ch.group]
            tuning = np.zeros(n_feat)
            if profile.responds:
                # kazde pudelko lubi cos innego; wyraz wolny zostaje zerowy
                tuning[1:] = self.rng.normal(0.0, 1.0, size=n_feat - 1)
                tuning /= np.linalg.norm(tuning) + 1e-9
            state = _ChannelState(
                channel=ch,
                profile=profile,
                drift=float(self.rng.normal(0.0, profile.drift_sigma_v)),
                tuning=tuning,
                gain=float(np.clip(self.rng.normal(1.0, 0.25), 0.3, 2.0)),
            )
            self._states.append(state)

    # -- otoczenie ---------------------------------------------------------
    def _environment(self, t_s: float) -> tuple[float, float]:
        """Dobowy cykl temperatury i wilgotnosci w pokoju, bez skokow miedzy odczytami."""
        day = 2 * np.pi * t_s / 86_400.0
        wobble = self._weather(t_s)
        temp = 21.0 + 1.8 * np.sin(day - 1.0) + 0.2 * wobble[0]
        hum = 62.0 - 4.0 * np.sin(day - 1.0) + 0.5 * wobble[1]
        for fault in self.faults:
            if fault.active(t_s):
                hours = (t_s - fault.at_s) / 3600.0
                if fault.kind == "heat":
                    temp += min(10.0, 20.0 * hours)
                elif fault.kind == "drying":
                    hum -= 8.0 * hours
        return float(temp), float(np.clip(hum, 20.0, 99.0))

    def _weather(self, t_s: float) -> np.ndarray:
        """Losowe wahania, ktore zmieniaja sie plynnie miedzy wezlami co 10 minut.

        Losowanie przy kazdym odczycie dawaloby skok temperatury (a z nia
        napiecia) na granicy blokow, wiec sygnal zalezalby od tego, jak malymi
        kawalkami czyta go program.
        """
        knot, part = divmod(t_s / 600.0, 1.0)
        left, right = (
            np.random.default_rng([self._weather_seed, int(k)]).normal(size=2)
            for k in (knot, knot + 1)
        )
        return left + part * (right - left)

    def _raise_if_disconnected(self) -> None:
        if any(f.kind == "disconnect" and f.active(self.t_s) for f in self.faults):
            raise ConnectionError("symulowana awaria: uklad nie odpowiada")

    # -- odczyt ------------------------------------------------------------
    def open(self) -> None:
        self._raise_if_disconnected()
        super().open()

    def read(self, n_samples: int) -> Block:
        if not self.is_open:
            raise RuntimeError("urzadzenie nie jest otwarte (uzyj open() albo with)")
        if n_samples <= 0:
            raise ValueError("n_samples musi byc dodatnie")
        self._raise_if_disconnected()
        rate = self.config.turn.sample_rate_hz
        dt = 1.0 / rate
        t0 = self.t_s
        times = t0 + np.arange(n_samples) * dt
        temp, hum = self._environment(t0 + 0.5 * n_samples * dt)

        out = np.zeros((len(self._states), n_samples), dtype=float)
        common = self._common_mode(times, temp)

        for i, st in enumerate(self._states):
            out[i] = self._channel_block(st, times, dt, temp) + common
            for fault in self.faults:
                if fault.channel == st.channel.name and fault.active(t0):
                    out[i] += 0.12 + self.rng.normal(0.0, 4.0e-3, size=n_samples)

        dropped = 0
        if self.failure_rate > 0:
            mask = self.rng.random(out.shape) < self.failure_rate
            dropped = int(mask.sum())
            out[mask] = np.nan

        self.t_s = float(t0 + n_samples * dt)
        if self.realtime:
            time.sleep(n_samples * dt / self.speed)
        return Block(
            samples=out,
            t0_s=t0,
            sample_rate_hz=rate,
            temperature_c=temp,
            humidity_pct=hum,
            dropped=dropped,
        )

    def _common_mode(self, times: np.ndarray, temp: float) -> np.ndarray:
        """Artefakt impulsow: widac go we wszystkich kanalach, takze w kontrolach."""
        art = np.zeros(times.size)
        if self._artifact_until_s > times[0]:
            mask = times < self._artifact_until_s
            art[mask] = self.stimulus_artifact_v * np.exp(
                -(self._artifact_until_s - times[mask]) / 60.0
            )
        hum_noise = 1.0e-5 * np.sin(2 * np.pi * 50.0 * times)
        return art + hum_noise + 1.0e-5 * (temp - 21.0)

    def _channel_block(
        self, st: _ChannelState, times: np.ndarray, dt: float, temp: float
    ) -> np.ndarray:
        p = st.profile
        n = times.size
        sig = np.zeros(n)

        # dryf: proces OU, liczony rekurencyjnie
        a = float(np.exp(-dt / p.drift_tau_s))
        step = p.drift_sigma_v * np.sqrt(max(1e-12, 1.0 - a * a))
        noise = self.rng.normal(0.0, 1.0, size=n)
        drift = np.empty(n)
        x = st.drift
        for k in range(n):
            x = a * x + step * noise[k]
            drift[k] = x
        st.drift = float(x)

        # pobudzenie po bodzcu: zanik wykladniczy
        tau_exc = 300.0
        exc = np.empty(n)
        e = st.excitation
        for k in range(n):
            e *= np.exp(-dt / tau_exc)
            exc[k] = e
        st.excitation = float(e)

        # nowe skoki: niejednorodny proces Poissona
        if p.spike_rate_hz > 0 and not st.dead:
            rate = p.spike_rate_hz * (1.0 + exc)
            hits = self.rng.random(n) < np.clip(rate * dt, 0.0, 0.5)
            for k in np.flatnonzero(hits):
                amp = (
                    p.spike_amp_v
                    * float(self.rng.lognormal(0.0, p.spike_amp_spread))
                    * (1.0 + 0.6 * exc[k])
                )
                dur = p.spike_duration_s * float(self.rng.lognormal(0.0, 0.4))
                sign = 1.0 if self.rng.random() < 0.75 else -1.0
                st.pending_spikes.append(
                    (float(times[k]), sign * amp, max(2.0, 0.15 * dur), max(5.0, dur))
                )

        # ksztalt skokow (takze tych rozpoczetych w poprzednim bloku)
        keep: list[tuple[float, float, float, float]] = []
        for t_start, amp, tau_rise, tau_decay in st.pending_spikes:
            rel = times - t_start
            active = rel >= 0
            if active.any():
                shape = np.zeros(n)
                r = rel[active]
                shape[active] = (1.0 - np.exp(-r / tau_rise)) * np.exp(-r / tau_decay)
                sig += amp * shape
            if t_start + 6.0 * tau_decay > times[-1]:
                keep.append((t_start, amp, tau_rise, tau_decay))
        st.pending_spikes = keep

        # wolna fala odpowiedzi: widoczna tylko w kanalach, ktore reaguja
        if p.response_amp_v > 0 and not st.dead:
            wobble = self.rng.normal(0.0, 0.25, size=n)
            sig += p.response_amp_v * exc * (1.0 + wobble)

        sig += drift
        sig += self.rng.normal(0.0, p.noise_sigma_v, size=n)
        sig += p.temp_coupling_v_per_c * (temp - 21.0)
        return sig

    # -- bodziec -----------------------------------------------------------
    def stimulate(
        self,
        rhythm: Rhythm,
        stimulus: StimulusConfig,
        channels: tuple[ChannelConfig, ...] | None = None,
    ) -> StimulusEvent:
        if not self.is_open:
            raise RuntimeError("urzadzenie nie jest otwarte (uzyj open() albo with)")
        targets = channels or self.channels
        t_start = self.t_s
        onsets = rhythm.onset_times_s(stimulus.slot_s, stimulus.repeats)
        duration = stimulus.pattern_duration_s
        names = {c.name for c in targets}

        if stimulus.mode == "electrical" and not rhythm.is_silence:
            self._artifact_until_s = t_start + duration + 30.0

        for st in self._states:
            if st.channel.name not in names:
                continue
            st.excitation += self._response(st, rhythm, stimulus)

        self._day_drift(duration)
        return StimulusEvent(
            rhythm_name=rhythm.name,
            pattern=rhythm.as_string(),
            levels=rhythm.levels_text if stimulus.mode == "electrical" else "",
            tones=rhythm.tones_text if stimulus.mode == "electrical" else "",
            mode=stimulus.mode,
            amplitude_v=stimulus.amplitude_v if not rhythm.is_silence else 0.0,
            t_start_s=t_start,
            t_end_s=t_start + duration,
            onsets_s=onsets,
            channels=tuple(c.name for c in targets),
            meta={"simulated": "true"},
        )

    def _response(self, st: _ChannelState, rhythm: Rhythm, stimulus: StimulusConfig) -> float:
        """Jak mocno to pudelko odpowie na ten rytm."""
        if not st.profile.responds or st.dead or rhythm.is_silence:
            return 0.0
        if stimulus.mode == "none":
            return 0.0
        feats = rhythm.features()
        match = float(np.dot(st.tuning, feats))
        drive = 1.0 / (1.0 + np.exp(-2.0 * match))  # 0..1
        # slabszy bodziec = slabsza odpowiedz; stukanie dziala troche lepiej
        if stimulus.mode == "tap":
            level = 1.0
        else:
            # ciche granie to slabsze impulsy; wysokosc dzwiekow w symulatorze nic nie zmienia
            level = float(np.clip(stimulus.amplitude_v * rhythm.mean_level / 0.5, 0.0, 3.0))
        hab = st.habituation.get(rhythm.as_string(), 0.0)
        st.habituation = {k: v * 0.9 for k, v in st.habituation.items()}
        st.habituation[rhythm.as_string()] = hab + 1.0
        hab_factor = 1.0 / (1.0 + self.habituation_strength * hab)
        noise = float(self.rng.normal(1.0, 0.25))
        value = 2.5 * self.response_strength * st.gain * drive * level * hab_factor * noise
        return max(0.0, value)

    def _day_drift(self, elapsed_s: float) -> None:
        """Powolna zmiana upodoban: po kilku dniach ten sam rytm dziala inaczej."""
        if self.day_drift <= 0:
            return
        scale = self.day_drift * np.sqrt(max(0.0, elapsed_s) / 86_400.0)
        if scale <= 0:
            return
        for st in self._states:
            if not st.profile.responds:
                continue
            st.tuning = st.tuning + self.rng.normal(0.0, scale, size=st.tuning.size)
            st.tuning[0] = 0.0
            st.tuning /= np.linalg.norm(st.tuning) + 1e-9

    # -- awarie do testow --------------------------------------------------
    def kill_channel(self, name: str) -> None:
        """Udaj, ze probka wyschla albo zaplesniala."""
        for st in self._states:
            if st.channel.name == name:
                st.dead = True
                return
        raise KeyError(name)

    def advance(self, seconds: float) -> None:
        """Przesun zegar bez zapisywania danych (np. przerwa miedzy dniami)."""
        if seconds < 0:
            raise ValueError("czas nie moze byc ujemny")
        self.t_s += float(seconds)
        self._day_drift(seconds)

    def fast_forward(self, seconds: float) -> bool:
        if self.realtime:
            return False
        self.advance(seconds)
        return True

    def now_s(self) -> float:
        return self.t_s

    def wait(self, seconds: float) -> None:
        if self.realtime:
            time.sleep(seconds / self.speed)
        self.advance(seconds)

    def tuning_table(self) -> dict[str, dict[str, float]]:
        """Ukryte upodobania kazdego pudelka (do sprawdzania, czy AI je znalazla)."""
        return {
            st.channel.name: dict(zip(FEATURE_NAMES, st.tuning.tolist(), strict=True))
            for st in self._states
        }

    def describe(self) -> dict[str, object]:
        out = super().describe()
        out.update(
            {
                "simulated": True,
                "response_strength": self.response_strength,
                "day_drift": self.day_drift,
                "realtime": self.realtime,
            }
        )
        return out
