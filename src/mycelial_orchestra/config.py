"""Konfiguracja eksperymentu: kanaly, grupy, czasy tury, parametry bodzca.

Konfiguracja jest czytana z pliku TOML (biblioteka standardowa, bez zaleznosci).
Wszystkie czasy sa w sekundach, napiecia w woltach, sygnal w woltach.
"""

from __future__ import annotations

import tomllib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

Group = Literal["live", "killed", "substrate", "resistor"]
GROUPS: tuple[Group, ...] = ("live", "killed", "substrate", "resistor")

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[2] / "configs" / "default.toml"


#: Na ile pol dzielimy zagrana fraze; tyle samo przyjmuje firmware (`kMaxSlots`).
MUSIC_SLOTS = 32
#: Ile pol ma rytm wystukany palcem.
TAP_SLOTS = 8


class ConfigError(ValueError):
    """Blad w pliku konfiguracyjnym."""


@dataclass(frozen=True, slots=True)
class ChannelConfig:
    """Jeden kanal pomiarowy = jedno pudelko = jedno wejscie roznicowe ADS1115."""

    index: int
    name: str
    group: Group
    adc_address: int = 0x48
    adc_mux: int = 0  # 0 = AIN0-AIN1, 3 = AIN2-AIN3 (kod MUX z rejestru konfiguracji)
    mux_channel: int = 0  # wyjscie multipleksera CD74HC4067 podajace bodziec
    notes: str = ""

    def __post_init__(self) -> None:
        if self.group not in GROUPS:
            raise ConfigError(f"kanal {self.name}: nieznana grupa {self.group!r}")
        if self.index < 0:
            raise ConfigError(f"kanal {self.name}: indeks nie moze byc ujemny")

    @property
    def is_control(self) -> bool:
        return self.group != "live"


@dataclass(frozen=True, slots=True)
class TurnConfig:
    """Struktura jednej tury. Domyslnie 20 minut: 5 + 2 + 10 + 3."""

    baseline_s: float = 300.0
    stimulus_s: float = 120.0
    listen_s: float = 600.0
    rest_s: float = 180.0
    sample_rate_hz: float = 1.0

    def __post_init__(self) -> None:
        for name in ("baseline_s", "stimulus_s", "listen_s", "rest_s"):
            if getattr(self, name) < 0:
                raise ConfigError(f"tura: {name} nie moze byc ujemne")
        if self.sample_rate_hz <= 0:
            raise ConfigError("tura: sample_rate_hz musi byc dodatnie")
        if self.total_s <= 0:
            raise ConfigError("tura: laczny czas tury musi byc dodatni")

    @property
    def total_s(self) -> float:
        return self.baseline_s + self.stimulus_s + self.listen_s + self.rest_s

    @property
    def n_samples(self) -> int:
        return int(round(self.total_s * self.sample_rate_hz))

    def window(self, phase: str) -> tuple[int, int]:
        """Zakres probek [start, stop) dla fazy tury."""
        b = int(round(self.baseline_s * self.sample_rate_hz))
        s = int(round(self.stimulus_s * self.sample_rate_hz))
        listen = int(round(self.listen_s * self.sample_rate_hz))
        spans = {
            "baseline": (0, b),
            "stimulus": (b, b + s),
            "listen": (b + s, b + s + listen),
            "rest": (b + s + listen, self.n_samples),
        }
        if phase not in spans:
            raise ConfigError(f"nieznana faza tury: {phase!r}")
        return spans[phase]


@dataclass(frozen=True, slots=True)
class StimulusConfig:
    """Parametry bodzca. Impuls jest dwufazowy, zeby ograniczyc elektrolize."""

    mode: Literal["electrical", "tap", "none"] = "electrical"
    amplitude_v: float = 0.5
    pulse_ms: float = 50.0  # dlugosc jednej polowki impulsu
    series_resistor_ohm: float = 10_000.0
    max_amplitude_v: float = 1.5
    slot_s: float = 5.0  # jedno pole rytmu
    slots: int = 8
    repeats: int = 3

    def __post_init__(self) -> None:
        if self.amplitude_v < 0:
            raise ConfigError("bodziec: amplitude_v nie moze byc ujemne")
        if self.amplitude_v > self.max_amplitude_v:
            raise ConfigError(
                f"bodziec: amplitude_v={self.amplitude_v} V przekracza limit "
                f"max_amplitude_v={self.max_amplitude_v} V (patrz README, sekcja bezpieczenstwa)"
            )
        if self.series_resistor_ohm < 1_000.0:
            raise ConfigError(
                "bodziec: opornik szeregowy ponizej 1 kOhm jest niedozwolony "
                "(limit pradu, patrz README, sekcja bezpieczenstwa)"
            )
        if self.slots <= 0 or self.repeats <= 0 or self.slot_s <= 0:
            raise ConfigError("bodziec: slots, repeats i slot_s musza byc dodatnie")

    @property
    def pattern_duration_s(self) -> float:
        return self.slots * self.slot_s * self.repeats

    def for_music(self) -> StimulusConfig:
        """Ta sama faza bodzca podzielona na `MUSIC_SLOTS` pol, bez powtorzen.

        Osiem pol wystarcza na stukanie, ale nie na fraze. Czas grania i limity
        zostaja bez zmian.
        """
        if self.slots == MUSIC_SLOTS:
            return self
        slot_s = self.pattern_duration_s / MUSIC_SLOTS
        return replace(self, slots=MUSIC_SLOTS, slot_s=slot_s, repeats=1)

    @property
    def peak_current_ua(self) -> float:
        """Gorne oszacowanie pradu przez probke przy zwarciu elektrod."""
        return 1e6 * self.amplitude_v / self.series_resistor_ohm


@dataclass(frozen=True, slots=True)
class AnalysisConfig:
    #: Okno mediany ruchomej do usuwania dryfu. Musi byc wyraznie dluzsze niz
    #: skok napiecia (dziesiatki sekund do kilku minut), inaczej filtr zjada
    #: wlasnie to, co chcemy zmierzyc.
    detrend_window_s: float = 600.0
    #: ile sekund na poczatku fazy sluchania pomijamy, zeby wyciac artefakt impulsow
    guard_s: float = 60.0
    spike_threshold_sigma: float = 3.0
    min_spike_duration_s: float = 20.0
    metric: Literal["activity", "spike_rate", "spike_amplitude", "range"] = "activity"
    permutations: int = 10_000
    alpha: float = 0.05
    random_seed: int = 20270117


@dataclass(frozen=True, slots=True)
class AIConfig:
    agent: Literal["thompson", "ucb", "random"] = "thompson"
    exploration: float = 1.0
    prior_variance: float = 1.0
    noise_variance: float = 1.0
    forget: float = 0.995  # zapominanie starych tur: sygnal grzybni dryfuje
    interleave: bool = True  # na przemian AI i losowo, w tych samych dniach
    #: Z czego liczymy nagrode dla agenta:
    #: "mean"   - srednia po wszystkich pudelkach z zywa grzybnia,
    #: "median" - mediana (odporna na jedno rozszalale pudelko),
    #: "max"    - najmocniej reagujace pudelko w danej turze.
    reward: Literal["mean", "median", "max"] = "mean"
    #: Nazwa jednego pudelka, pod ktore agent ma sie uczyc. Puste = wszystkie.
    #: Raport ocenia wtedy AI na tym samym pudelku. Na symulatorze przewaga nad
    #: losowaniem jest w obu trybach podobna (patrz README).
    reward_channel: str = ""
    random_seed: int = 20270207


@dataclass(frozen=True, slots=True)
class GuardConfig:
    """Progi straznika eksperymentu (patrz `guard.py`)."""

    #: odchylenie od zera, przy ktorym wejscie uznajemy za nasycone (wolty)
    saturation_v: float = 0.25
    #: szum z sekundy na sekunde, ponizej ktorego nigdy nie alarmujemy (mV)
    noise_floor_mv: float = 1.0
    #: ile razy szum musi przekroczyc zwykly poziom tego kanalu
    noise_factor: float = 8.0
    #: nagly skok poziomu, ktorego grzybnia nie zrobi, a poruszona igla tak (mV)
    jump_mv: float = 30.0
    #: o ile punktow procentowych moze spasc wilgotnosc, zanim ostrzezemy
    humidity_drop_pct: float = 12.0
    temperature_warn_c: float = 26.0
    #: co ile godzin wyslac "wszystko gra"; 0 wylacza
    heartbeat_h: float = 12.0
    #: co ile godzin przypominac o problemie, ktory nadal trwa
    remind_h: float = 6.0

    def __post_init__(self) -> None:
        for name in ("saturation_v", "noise_floor_mv", "noise_factor", "jump_mv"):
            if getattr(self, name) <= 0:
                raise ConfigError(f"guard.{name} musi byc dodatnie")
        if self.heartbeat_h < 0 or self.remind_h <= 0:
            raise ConfigError("guard.heartbeat_h i guard.remind_h nie moga byc ujemne")


@dataclass(frozen=True, slots=True)
class SonifyConfig:
    speedup: float = 30.0
    scale: str = "pentatonic_minor"
    root_midi: int = 48
    tempo_bpm: float = 60.0
    program: int = 89  # Pad 2 (warm)
    sample_rate_hz: int = 44_100
    channel_voices: int = 8


@dataclass(frozen=True, slots=True)
class ExperimentConfig:
    name: str = "mycelial-orchestra"
    channels: tuple[ChannelConfig, ...] = ()
    turn: TurnConfig = field(default_factory=TurnConfig)
    stimulus: StimulusConfig = field(default_factory=StimulusConfig)
    analysis: AnalysisConfig = field(default_factory=AnalysisConfig)
    ai: AIConfig = field(default_factory=AIConfig)
    sonify: SonifyConfig = field(default_factory=SonifyConfig)
    guard: GuardConfig = field(default_factory=GuardConfig)

    def __post_init__(self) -> None:
        if not self.channels:
            raise ConfigError("konfiguracja musi miec co najmniej jeden kanal")
        names = [c.name for c in self.channels]
        if len(set(names)) != len(names):
            raise ConfigError("nazwy kanalow musza byc unikalne")
        idx = [c.index for c in self.channels]
        if len(set(idx)) != len(idx):
            raise ConfigError("indeksy kanalow musza byc unikalne")
        if self.analysis.guard_s >= self.turn.listen_s:
            raise ConfigError(
                f"analysis.guard_s ({self.analysis.guard_s} s) nie moze byc dluzsze niz "
                f"faza sluchania ({self.turn.listen_s} s): po odcieciu artefaktu nie "
                "zostaloby nic do analizy"
            )

    # -- dostep do kanalow -------------------------------------------------
    def channel(self, name_or_index: str | int) -> ChannelConfig:
        for ch in self.channels:
            if ch.name == name_or_index or ch.index == name_or_index:
                return ch
        raise KeyError(f"nie ma kanalu {name_or_index!r}")

    def group_channels(self, group: Group) -> tuple[ChannelConfig, ...]:
        return tuple(c for c in self.channels if c.group == group)

    @property
    def live_channels(self) -> tuple[ChannelConfig, ...]:
        return self.group_channels("live")

    @property
    def control_channels(self) -> tuple[ChannelConfig, ...]:
        return tuple(c for c in self.channels if c.is_control)

    @property
    def groups_present(self) -> tuple[Group, ...]:
        seen: list[Group] = []
        for c in self.channels:
            if c.group not in seen:
                seen.append(c.group)
        return tuple(seen)

    def with_turn(self, **kwargs: Any) -> ExperimentConfig:
        return replace(self, turn=replace(self.turn, **kwargs))

    def scaled(self, factor: float) -> ExperimentConfig:
        """Ta sama konfiguracja z krotszymi fazami; do testow i prob na sucho.

        Skaluje wszystkie czasy naraz (fazy tury, pole rytmu, okno ochronne i
        okno usuwania dryfu), zeby proporcje zostaly takie same.
        """
        if factor <= 0:
            raise ConfigError("wspolczynnik skalowania musi byc dodatni")
        return replace(
            self,
            turn=replace(
                self.turn,
                baseline_s=self.turn.baseline_s * factor,
                stimulus_s=self.turn.stimulus_s * factor,
                listen_s=self.turn.listen_s * factor,
                rest_s=self.turn.rest_s * factor,
            ),
            stimulus=replace(self.stimulus, slot_s=self.stimulus.slot_s * factor),
            analysis=replace(
                self.analysis,
                guard_s=self.analysis.guard_s * factor,
                detrend_window_s=self.analysis.detrend_window_s * factor,
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "channels": [
                {
                    "index": c.index,
                    "name": c.name,
                    "group": c.group,
                    "adc_address": c.adc_address,
                    "adc_mux": c.adc_mux,
                    "mux_channel": c.mux_channel,
                    "notes": c.notes,
                }
                for c in self.channels
            ],
            "turn": _as_dict(self.turn),
            "stimulus": _as_dict(self.stimulus),
            "analysis": _as_dict(self.analysis),
            "ai": _as_dict(self.ai),
            "sonify": _as_dict(self.sonify),
            "guard": _as_dict(self.guard),
        }


def _as_dict(obj: Any) -> dict[str, Any]:
    return {f: getattr(obj, f) for f in obj.__slots__}


def _subset(data: dict[str, Any], key: str) -> dict[str, Any]:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise ConfigError(f"sekcja [{key}] musi byc tabela")
    return value


def _build(cls: Any, data: dict[str, Any], key: str) -> Any:
    raw = _subset(data, key)
    allowed = set(cls.__slots__)
    unknown = set(raw) - allowed
    if unknown:
        raise ConfigError(f"sekcja [{key}]: nieznane klucze {sorted(unknown)}")
    return cls(**raw)


def config_from_dict(data: dict[str, Any]) -> ExperimentConfig:
    raw_channels = data.get("channels", [])
    if not isinstance(raw_channels, list):
        raise ConfigError("sekcja [[channels]] musi byc lista tabel")
    channels = []
    for i, raw in enumerate(raw_channels):
        unknown = set(raw) - set(ChannelConfig.__slots__)
        if unknown:
            raise ConfigError(f"kanal #{i}: nieznane klucze {sorted(unknown)}")
        raw = dict(raw)
        raw.setdefault("index", i)
        raw.setdefault("name", f"ch{i}")
        channels.append(ChannelConfig(**raw))
    return ExperimentConfig(
        name=str(data.get("name", "mycelial-orchestra")),
        channels=tuple(channels),
        turn=_build(TurnConfig, data, "turn"),
        stimulus=_build(StimulusConfig, data, "stimulus"),
        analysis=_build(AnalysisConfig, data, "analysis"),
        ai=_build(AIConfig, data, "ai"),
        sonify=_build(SonifyConfig, data, "sonify"),
        guard=_build(GuardConfig, data, "guard"),
    )


def load_config(path: str | Path | None = None) -> ExperimentConfig:
    """Wczytaj konfiguracje z pliku TOML; bez sciezki uzywa configs/default.toml."""
    path = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    if not path.exists():
        raise ConfigError(f"nie ma pliku konfiguracyjnego {path}")
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    return config_from_dict(data)


def default_channels(
    live: int = 4, killed: int = 2, substrate: int = 2
) -> tuple[ChannelConfig, ...]:
    """Osiem pudelek na czterech modulach ADS1115, po dwa kanaly roznicowe na modul."""
    plan: list[tuple[str, Group]] = []
    plan += [(f"live{i + 1}", "live") for i in range(live)]
    plan += [(f"killed{i + 1}", "killed") for i in range(killed)]
    plan += [(f"substrate{i + 1}", "substrate") for i in range(substrate)]
    out = []
    for i, (name, group) in enumerate(plan):
        out.append(
            ChannelConfig(
                index=i,
                name=name,
                group=group,
                adc_address=0x48 + i // 2,
                adc_mux=0 if i % 2 == 0 else 3,
                mux_channel=i,
            )
        )
    return tuple(out)


def default_config(channels: Iterable[ChannelConfig] | None = None) -> ExperimentConfig:
    """Konfiguracja domyslna, uzywana przez symulator i testy."""
    chans: Sequence[ChannelConfig] = tuple(channels) if channels is not None else default_channels()
    return ExperimentConfig(channels=tuple(chans))
