"""Straznik eksperymentu: pilnuje pomiaru, ktory trwa dniami.

Co minute sygnalu sprawdza kazdy kanal i warunki otoczenia. O problemie mowi
raz, a potem dopiero wtedy, gdy minie albo gdy trwa juz dlugo. Ostrzezenia
trafiaja do odbiorcow (`handlers`): na ekran, do pliku zdarzen, do panelu i na
telefon (patrz `notify.py`).

Straznik widzi tylko napiecie, temperature i wilgotnosc powietrza przy
czujniku. Suche podloze rozpoznaje posrednio, po spadku wilgotnosci. Progi sa
w sekcji `[guard]` konfiguracji.
"""

from __future__ import annotations

import shutil
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

import numpy as np

from .config import ExperimentConfig
from .devices.base import Block
from .listeners import Listener

Level = Literal["info", "warning", "critical"]

#: Ponizej tylu bajtow wolnego miejsca zapis moze sie wkrotce urwac.
MIN_FREE_BYTES = 500_000_000
#: Tyle probek po obu stronach skoku musi potwierdzic, ze poziom sie zmienil.
JUMP_SIDE = 5


@dataclass(frozen=True, slots=True)
class Alert:
    """Jedna wiadomosc straznika."""

    #: nazwa problemu, np. "electrode:live2"; ta sama przy alarmie i odwolaniu
    key: str
    level: Level
    title: str
    message: str
    t_s: float
    #: True = problem wlasnie minal
    resolved: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class _Problem:
    """Stan jednego mozliwego problemu, z histereza."""

    bad: int = 0
    good: int = 0
    active: bool = False
    told_at_s: float = 0.0


class _ChannelWatch:
    """Ostatnie minuty jednego kanalu i to, co wiemy o jego zwyklym szumie."""

    def __init__(self) -> None:
        self.minutes: deque[np.ndarray] = deque(maxlen=5)
        self.noise_mv: deque[float] = deque(maxlen=60)
        #: ostatnie probki poprzedniej minuty, zeby nie zgubic skoku na jej granicy
        self.tail_mv = np.empty(0)


class Guard(Listener):
    """Sluchacz pomiaru, ktory szuka awarii.

    Parametry
    ---------
    config
        Konfiguracja eksperymentu z progami.
    handlers
        Funkcje, ktore dostaja kazde ostrzezenie.
    out_dir
        Katalog zapisu; pilnujemy wolnego miejsca na tym dysku.
    max_temperature_c
        Temperatura, przy ktorej program przestaje grac bodzce.
    """

    chunk_s = 60.0

    #: Ile kolejnych sprawdzen musi wyjsc zle, zanim ostrzezemy, i ile dobrze,
    #: zanim odwolamy.
    CONFIRM = 2
    CLEAR = 3
    #: Z tylu pierwszych minut bierzemy zwykla wilgotnosc.
    HUMIDITY_REFERENCE_MIN = 60

    def __init__(
        self,
        config: ExperimentConfig,
        handlers: Sequence[Callable[[Alert], None]] = (),
        *,
        out_dir: str | Path | None = None,
        max_temperature_c: float = 28.0,
    ) -> None:
        self.config = config
        self.cfg = config.guard
        self.handlers = list(handlers)
        self.out_dir = Path(out_dir) if out_dir is not None else None
        self.max_temperature_c = max_temperature_c
        self._rate = config.turn.sample_rate_hz
        self._watch = [_ChannelWatch() for _ in config.channels]
        self._problems: dict[str, _Problem] = {}
        self._pending: list[np.ndarray] = []
        self._pending_n = 0
        self._humidity: list[float] = []
        self._recent_humidity: deque[float] = deque(maxlen=10)
        self.t_s = 0.0
        self._started_s: float | None = None
        self._last_heartbeat_s = 0.0
        self.samples = 0
        self.missing = 0

    # -- odbior sygnalu ----------------------------------------------------
    def on_block(self, phase: str, block: Block, phase_offset_s: float) -> None:
        if self._started_s is None:
            self._started_s = self._last_heartbeat_s = block.t0_s
        self.t_s = block.t0_s + block.n_samples / block.sample_rate_hz
        self.samples += block.samples.size
        self.missing += int(np.isnan(block.samples).sum())
        # Impulsy widac w sygnale jako szum, wiec tej czesci nie oceniamy.
        artifact = phase == "stimulus" or (
            phase == "listen" and phase_offset_s < self.config.analysis.guard_s
        )
        if artifact:
            if self._pending:
                # Dziura, zeby zmiany z czasu impulsow nie wziac za nagly skok.
                self._pending.append(np.full((block.samples.shape[0], 1), np.nan))
            else:
                self._forget_tails()
        else:
            self._pending.append(block.samples)
            self._pending_n += block.n_samples
        if self._pending_n >= self.chunk_s * self._rate:
            minute = np.hstack(self._pending)
            self._pending, self._pending_n = [], 0
            self._check_channels(minute)
            self._check_environment(block.temperature_c, block.humidity_pct)
            self._check_disk()
            self._heartbeat()

    def on_interruption(self, gap: Block, reason: str) -> None:
        self.samples += gap.samples.size
        self.missing += gap.samples.size
        self.t_s = gap.t0_s + gap.n_samples / gap.sample_rate_hz
        self._pending, self._pending_n = [], 0
        self._forget_tails()

    def _forget_tails(self) -> None:
        for watch in self._watch:
            watch.tail_mv = np.empty(0)

    def connection(self, state: str, reason: str, gap_s: float) -> None:
        """Podlacz do `ResilientDevice.on_connection`."""
        if state == "lost":
            self._tell(
                Alert(
                    "connection",
                    "critical",
                    "Stracono łączność z układem",
                    f"Próbuję połączyć się ponownie. Sprawdź powerbank, kabel i Wi-Fi. ({reason})",
                    self.t_s,
                )
            )
        else:
            self._tell(
                Alert(
                    "connection",
                    "info",
                    "Łączność wróciła",
                    f"Zapis idzie dalej. Przerwa trwała {_duration(gap_s)}.",
                    self.t_s,
                    resolved=True,
                )
            )

    def say(self, level: Level, title: str, message: str, *, key: str = "status") -> None:
        """Wiadomosc spoza czujnikow, np. koniec pomiaru."""
        self._tell(Alert(key, level, title, message, self.t_s))

    # -- sprawdzenia -------------------------------------------------------
    def _check_channels(self, minute: np.ndarray) -> None:
        silent = np.isnan(minute).mean(axis=1) > 0.5
        for ch, watch, x, is_silent in zip(
            self.config.channels, self._watch, minute * 1000.0, silent, strict=True
        ):
            self._judge(
                f"silent:{ch.name}",
                bool(is_silent),
                "critical",
                f"{ch.name}: brak danych",
                "Moduł pomiarowy nie odpowiada. Sprawdź jego przewody.",
            )
            if is_silent:
                watch.minutes.clear()
                watch.tail_mv = np.empty(0)
                continue
            self._check_electrode(ch.name, watch, x[np.isfinite(x)], self._jump(watch, x))

    def _jump(self, watch: _ChannelWatch, x_mv: np.ndarray) -> float:
        x = np.concatenate((watch.tail_mv, x_mv))
        watch.tail_mv = x_mv[-2 * JUMP_SIDE :]
        return _largest_jump_mv(x)

    def _check_electrode(
        self, name: str, watch: _ChannelWatch, x_mv: np.ndarray, jump_mv: float
    ) -> None:
        cfg = self.cfg
        watch.minutes.append(x_mv)
        noise = _noise_mv(x_mv)
        saturated = float(np.mean(np.abs(x_mv) > cfg.saturation_v * 1000.0)) > 0.8
        usual = float(np.median(watch.noise_mv)) if len(watch.noise_mv) >= 5 else None
        noisy = usual is not None and noise > max(cfg.noise_floor_mv, cfg.noise_factor * usual)
        if saturated or noisy:
            detail = (
                "Napięcie wyszło poza zakres pomiaru."
                if saturated
                else f"Szum wzrósł z {_pl(usual or 0.0)} do {_pl(noise)} mV."
            )
        else:
            watch.noise_mv.append(noise)
            detail = ""
        self._judge(
            f"electrode:{name}",
            saturated or noisy,
            "critical",
            f"{name}: elektroda mogła odpaść",
            f"{detail} Sprawdź igły i krokodylki tego pudełka.",
        )
        # Skok poziomu widac tylko raz, wiec nie czeka na potwierdzenie.
        steady = not (saturated or noisy or self._is_active(f"electrode:{name}"))
        if steady and jump_mv > cfg.jump_mv:
            self._tell(
                Alert(
                    f"jump:{name}",
                    "warning",
                    f"{name}: nagły skok napięcia",
                    f"Poziom zmienił się o {_pl(jump_mv)} mV w sekundę lub dwie. "
                    "Ktoś mógł poruszyć igłę.",
                    self.t_s,
                )
            )
        # Nasycone wejscie tez stoi w miejscu, ale o nim juz powiedzielismy.
        frozen = (
            not saturated
            and len(watch.minutes) == watch.minutes.maxlen
            and bool(np.ptp(np.concatenate(tuple(watch.minutes))) == 0.0)
        )
        self._judge(
            f"frozen:{name}",
            frozen,
            "warning",
            f"{name}: wynik stoi w miejscu",
            "Od pięciu minut każda próbka jest identyczna. Sprawdź moduł pomiarowy.",
        )

    def _check_environment(self, temperature_c: float, humidity_pct: float) -> None:
        if np.isfinite(temperature_c):
            hot = temperature_c > self.cfg.temperature_warn_c
            too_hot = temperature_c > self.max_temperature_c
            self._judge(
                "heat",
                hot,
                "warning",
                "Robi się za ciepło",
                f"Przy czujniku jest {_pl(temperature_c)}°C. Powyżej "
                f"{_pl(self.max_temperature_c)}°C przestaję grać rytmy, "
                "a powyżej 30°C grzybnia się uszkadza.",
            )
            self._judge(
                "overheat",
                too_hot,
                "critical",
                "Za gorąco: rytmy wstrzymane",
                f"Przy czujniku jest {_pl(temperature_c)}°C. Przenieś pudełka w chłodniejsze "
                "miejsce. Zapis trwa, a rytmy wrócą same, gdy ostygnie.",
            )
        if np.isfinite(humidity_pct):
            self._recent_humidity.append(humidity_pct)
            now = float(np.median(self._recent_humidity))
            if len(self._humidity) < self.HUMIDITY_REFERENCE_MIN:
                self._humidity.append(humidity_pct)
                return
            usual = float(np.median(self._humidity))
            self._judge(
                "drying",
                usual - now > self.cfg.humidity_drop_pct,
                "warning",
                "Podłoże może wysychać",
                f"Wilgotność spadła z {usual:.0f}% do {now:.0f}%. Zajrzyj do pudełek i w razie "
                "potrzeby zwilż podłoże.",
            )

    def _check_disk(self) -> None:
        if self.out_dir is None or not self.out_dir.exists():
            return
        free = shutil.disk_usage(self.out_dir).free
        self._judge(
            "disk",
            free < MIN_FREE_BYTES,
            "critical",
            "Kończy się miejsce na dysku",
            f"Zostało {free // 1_000_000} MB. Zwolnij miejsce, bo zapis się urwie.",
        )

    def _heartbeat(self) -> None:
        every = self.cfg.heartbeat_h * 3600.0
        if every <= 0 or self.t_s - self._last_heartbeat_s < every:
            return
        self._last_heartbeat_s = self.t_s
        active = sum(p.active for p in self._problems.values())
        title = "Wszystko gra" if active == 0 else f"Pomiar trwa, otwarte problemy: {active}"
        self._tell(Alert("heartbeat", "info", title, self.progress_text(), self.t_s))

    def progress_text(self) -> str:
        """Ile juz zapisano i ile brakuje, jednym zdaniem."""
        elapsed = self.t_s - (self._started_s or 0.0)
        lost = 100.0 * self.missing / self.samples if self.samples else 0.0
        return f"Zapisano {_duration(elapsed)}, braki danych: {_pl(lost)}%."

    def is_broken(self, channel: str) -> bool:
        """Czy ten kanal ma teraz awarie, przez ktora jego sygnal nic nie znaczy."""
        return any(self._is_active(f"{kind}:{channel}") for kind in ("electrode", "silent"))

    # -- histereza ---------------------------------------------------------
    def _is_active(self, key: str) -> bool:
        problem = self._problems.get(key)
        return problem is not None and problem.active

    def _judge(self, key: str, bad: bool, level: Level, title: str, message: str) -> None:
        """Zmien stan problemu i powiadom, jesli jest o czym."""
        p = self._problems.setdefault(key, _Problem())
        p.bad = p.bad + 1 if bad else 0
        p.good = 0 if bad else p.good + 1
        if not p.active and p.bad >= self.CONFIRM:
            p.active = True
            p.told_at_s = self.t_s
            self._tell(Alert(key, level, title, message, self.t_s))
        elif p.active and bad and self.t_s - p.told_at_s >= self.cfg.remind_h * 3600.0:
            p.told_at_s = self.t_s
            self._tell(Alert(key, level, f"Nadal: {title}", message, self.t_s))
        elif p.active and p.good >= self.CLEAR:
            p.active = False
            self._tell(
                Alert(key, "info", f"Minęło: {title}", "Znów jest w normie.", self.t_s, True)
            )

    def _tell(self, alert: Alert) -> None:
        for handler in self.handlers:
            handler(alert)


def _noise_mv(x_mv: np.ndarray) -> float:
    """Szum z probki na probke, odporny na fale grzybni i pojedyncze skoki.

    Druga roznica usuwa takze nachylenie, wiec dluga, wysoka fala nie udaje szumu.
    """
    if x_mv.size < 4:
        return 0.0
    return float(1.4826 * np.median(np.abs(np.diff(x_mv, n=2))) / np.sqrt(6.0))


def _largest_jump_mv(x_mv: np.ndarray) -> float:
    """Najwieksza zmiana poziomu, ktora zaszla w dwie probki i zostala.

    Fala grzybni narasta wiele sekund, a poruszona igla przeskakuje od razu.
    Pojedyncza zaklocona probka tez sie nie liczy, bo poziom po niej wraca.
    """
    n = JUMP_SIDE
    if x_mv.size < 2 * n + 1:
        return 0.0
    w = np.lib.stride_tricks.sliding_window_view(x_mv, 2 * n + 1)
    fast = np.abs(w[:, n + 1] - w[:, n - 1])
    lasting = np.abs(np.median(w[:, n + 1 :], axis=1) - np.median(w[:, :n], axis=1))
    both = np.minimum(fast, lasting)
    return float(np.max(both[np.isfinite(both)], initial=0.0))


def _pl(value: float) -> str:
    """Liczba z przecinkiem, najwyzej dwie cyfry znaczace po nim."""
    digits = 0 if abs(value) >= 100 else 1 if abs(value) >= 1 or value == 0 else 2
    return f"{value:.{digits}f}".replace(".", ",")


def _duration(seconds: float) -> str:
    if seconds < 90:
        return f"{seconds:.0f} s"
    if seconds < 5400:
        return f"{seconds / 60:.0f} min"
    return f"{_pl(seconds / 3600)} h"
