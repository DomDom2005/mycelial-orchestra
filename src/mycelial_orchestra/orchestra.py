"""Orkiestra: kazde pudelko gra na wlasnym instrumencie i ma wlasna glosnosc.

Sa tu trzy rzeczy:

* `INSTRUMENTS` - instrumenty opisane liczbami (skladowe tonu, wybrzmiewanie,
  rejestr). Z tego samego opisu dzwiek sklada przegladarka i plik WAV, wiec
  nagranie brzmi jak to, co bylo slychac na zywo,
* `Orchestra` - ktore pudelko gra na czym i jak glosno. Zmiany z panelu ida do
  katalogu sesji (zeby nagranie zagralo ten sam sklad) i do katalogu domowego
  (zeby nastepna sesja zaczela od tych samych ustawien),
* `tone` - synteza jednego dzwieku.

Glosnosc zmienia tylko to, co slychac. Pomiar i AI o niej nie wiedza.
"""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from .config import ChannelConfig, SonifyConfig
from .notify import settings_path

if TYPE_CHECKING:
    from .recording import Session

FILE_NAME = "orkiestra.json"
DEFAULT_VOLUME = 80
#: Kazdy instrument gra w dwoch oktawach swojego rejestru.
OCTAVES = 2


@dataclass(frozen=True, slots=True)
class Instrument:
    """Opis brzmienia, wspolny dla przegladarki i pliku WAV."""

    id: str
    label: str
    #: numer brzmienia General MIDI (od 0)
    program: int
    #: najnizsza nuta; stad w gore instrument szuka podstawy skali
    low: int
    #: (krotnosc czestotliwosci, sila) kolejnych skladowych
    partials: tuple[tuple[float, float], ...]
    #: True: uderzony albo szarpniety, wybrzmiewa sam; False: brzmi, poki trwa nuta
    struck: bool
    attack_s: float
    #: uderzony: czas zanikania; pozostale: wybrzmienie po koncu nuty
    ring_s: float
    #: wyrownanie glosnosci miedzy instrumentami
    level: float
    vibrato_cents: float = 0.0
    #: drugi, lekko rozstrojony glos: brzmienie zespolu
    detune_cents: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        """Dane dla przegladarki; sily skladowych sa juz znormalizowane."""
        return {
            "id": self.id,
            "label": self.label,
            "low": self.low,
            "partials": [[r, round(a, 5)] for r, a in self.balanced()],
            "struck": self.struck,
            "attack": self.attack_s,
            "ring": self.ring_s,
            "level": self.level,
            "vibrato": self.vibrato_cents,
            "detune": self.detune_cents,
        }

    def balanced(self) -> list[tuple[float, float]]:
        power = float(np.sqrt(sum(a * a for _, a in self.partials)))
        return [(r, a / power) for r, a in self.partials]

    def tuned(self, cfg: SonifyConfig) -> SonifyConfig:
        """Ta sama tonacja, ale w rejestrze tego instrumentu."""
        return replace(cfg, root_midi=self.low + (cfg.root_midi - self.low) % 12)


# Kolejnosc ma znaczenie: tak dostaja instrumenty kolejne pudelka, wiec
# sasiednie roznia sie i rejestrem, i sposobem wydobycia dzwieku.
_ALL = (
    Instrument(
        "bas", "bas", 32, 28,
        ((1, 1.0), (2, 0.8), (3, 0.6), (4, 0.35), (5, 0.18)),
        struck=True, attack_s=0.008, ring_s=0.9, level=2.2,
    ),
    Instrument(
        "smyczki", "smyczki", 48, 43,
        ((1, 1.0), (2, 0.55), (3, 0.4), (4, 0.28), (5, 0.2), (6, 0.14), (7, 0.09), (8, 0.06)),
        struck=False, attack_s=0.25, ring_s=0.6, level=0.9, vibrato_cents=8.0, detune_cents=7.0,
    ),
    Instrument(
        "dzwonki", "dzwonki", 9, 72,
        ((1, 1.0), (2.76, 0.45), (5.4, 0.2), (8.93, 0.06)),
        struck=True, attack_s=0.003, ring_s=0.8, level=0.7,
    ),
    Instrument(
        "flet", "flet", 73, 60,
        ((1, 1.0), (2, 0.22), (3, 0.08), (4, 0.02)),
        struck=False, attack_s=0.09, ring_s=0.25, level=0.6, vibrato_cents=14.0,
    ),
    Instrument(
        "harfa", "harfa", 46, 48,
        ((1, 1.0), (2, 0.4), (3, 0.2), (4, 0.1), (5, 0.05)),
        struck=True, attack_s=0.004, ring_s=0.6, level=1.4,
    ),
    Instrument(
        "organy", "organy", 19, 43,
        ((1, 1.0), (2, 0.7), (4, 0.4), (6, 0.12), (8, 0.18)),
        struck=False, attack_s=0.04, ring_s=0.15, level=0.8,
    ),
    Instrument(
        "marimba", "marimba", 12, 50,
        ((1, 1.0), (3.93, 0.28), (9.2, 0.07)),
        struck=True, attack_s=0.003, ring_s=0.28, level=1.7,
    ),
    Instrument(
        "klarnet", "klarnet", 71, 50,
        ((1, 1.0), (2, 0.05), (3, 0.55), (5, 0.3), (7, 0.14), (9, 0.06)),
        struck=False, attack_s=0.06, ring_s=0.2, level=0.65, vibrato_cents=4.0,
    ),
    Instrument(
        "syntezator", "miękki syntezator", 89, 48,
        ((1, 1.0), (2, 0.35), (3, 0.15)),
        struck=False, attack_s=0.4, ring_s=1.0, level=0.95, detune_cents=9.0,
    ),
)  # fmt: skip
INSTRUMENTS: dict[str, Instrument] = {i.id: i for i in _ALL}
_VIBRATO_HZ = 5.0


def tone(
    instrument: Instrument, frequency_hz: float, duration_s: float, sample_rate_hz: int
) -> np.ndarray:
    """Jeden dzwiek razem z wybrzmieniem. To samo robi `web/orchestra.js`."""
    ring = instrument.ring_s
    length = 4.0 * ring if instrument.struck else duration_s + ring
    t = np.arange(max(1, int(round(length * sample_rate_hz)))) / sample_rate_hz
    # obwiednia: narastanie, a potem zanikanie (uderzone od razu, reszta po koncu nuty)
    attack = instrument.attack_s if instrument.struck else min(instrument.attack_s, duration_s / 3)
    rise = np.minimum(1.0, t / max(attack, 1e-4))
    fade = np.minimum(1.0, (t[-1] - t) / 0.02)
    phase = 2 * np.pi * frequency_hz * t
    if instrument.vibrato_cents:
        depth = 2 ** (instrument.vibrato_cents / 1200) - 1
        phase += depth * frequency_hz / _VIBRATO_HZ * (1 - np.cos(2 * np.pi * _VIBRATO_HZ * t))
    out = np.zeros(t.size)
    if instrument.struck:
        for ratio, amount in instrument.balanced():
            if ratio * frequency_hz < sample_rate_hz / 2:
                # wyzsze skladowe gasna szybciej, jak w prawdziwej strunie i sztabce
                out += amount * np.sin(ratio * phase) * np.exp(-t * np.sqrt(ratio) / ring)
    else:
        spread = instrument.detune_cents
        voices = [2 ** (c / 1200) for c in ((-spread, spread) if spread else (0.0,))]
        for ratio, amount in instrument.balanced():
            if ratio * frequency_hz < sample_rate_hz / 2.1:
                for voice in voices:
                    out += amount / np.sqrt(len(voices)) * np.sin(ratio * voice * phase)
        out *= np.exp(-np.maximum(0.0, t - duration_s) / (ring / 3))
    return instrument.level * rise * np.maximum(0.0, fade) * out


# ----------------------------------------------------------------- sklad ---
@dataclass(frozen=True, slots=True)
class Seat:
    """Miejsce w orkiestrze: instrument i glosnosc (0-100) jednego pudelka."""

    instrument: str
    volume: int

    @property
    def sound(self) -> Instrument:
        return INSTRUMENTS[self.instrument]

    @property
    def gain(self) -> float:
        # ucho slyszy glosnosc nieliniowo: kwadrat daje rowny suwak
        return (self.volume / 100.0) ** 2


class Orchestra:
    """Sklad orkiestry. Zmienia go watek serwera, a czyta watek pomiaru.

    Parametry
    ---------
    channels
        Pudelka w kolejnosci z konfiguracji.
    seats
        Zapisany sklad; czego w nim brakuje, dostaje ustawienia domyslne.
    session_dir, home_file
        Dokad zapisywac zmiany; None = nigdzie.
    """

    def __init__(
        self,
        channels: Sequence[ChannelConfig],
        seats: Mapping[str, Seat] | None = None,
        *,
        session_dir: Path | None = None,
        home_file: Path | None = None,
    ) -> None:
        saved = seats or {}
        self._seats = {
            name: saved.get(name, seat) for name, seat in default_seats(channels).items()
        }
        self._session_dir = session_dir
        self._home_file = home_file
        self._lock = threading.Lock()

    @classmethod
    def open(cls, channels: Sequence[ChannelConfig], session_dir: Path) -> Orchestra:
        """Sklad wznawianej sesji, a dla nowej ten, ktory byl ustawiony ostatnio."""
        home = settings_path().with_name(FILE_NAME)
        saved = load_seats(session_dir / FILE_NAME)
        if saved is None:
            saved = load_seats(home)
        return cls(channels, saved, session_dir=session_dir, home_file=home)

    @classmethod
    def of_session(cls, session: Session) -> Orchestra:
        """Sklad do analizy sluchem: ten z sesji, a bez niego wszyscy po rowno.

        Sesja, ktorej nikt nie sluchal na zywo, nie ma zapisanego skladu. Graja
        wtedy wszystkie pudelka, takze kontrolne.
        """
        channels = session.config.channels
        saved = load_seats(session.path / FILE_NAME)
        if saved is None:
            saved = {n: replace(s, volume=100) for n, s in default_seats(channels).items()}
        return cls(channels, saved)

    @classmethod
    def as_heard(cls, session: Session) -> Orchestra:
        """Sklad do albumu i filmu: jak w panelu, a wiec domyslnie bez kontroli."""
        return cls(session.config.channels, load_seats(session.path / FILE_NAME))

    def seat(self, name: str) -> Seat:
        return self._seats[name]

    def tune(self, name: str, *, instrument: Any = None, volume: Any = None) -> None:
        """Zmien instrument albo glosnosc jednego pudelka i zapisz to."""
        with self._lock:
            seat = self._seats.get(name)
            if seat is None:
                raise ValueError(f"nie ma pudelka {name!r}")
            if instrument is not None:
                if not isinstance(instrument, str) or instrument not in INSTRUMENTS:
                    raise ValueError(f"nie znam instrumentu {instrument!r}")
                seat = replace(seat, instrument=instrument)
            if volume is not None:
                if not _is_volume(volume):
                    raise ValueError("glosnosc musi byc liczba od 0 do 100")
                seat = replace(seat, volume=round(volume))
            self._seats[name] = seat
            self._save()

    def save(self) -> None:
        """Zapisz sklad w sesji: od teraz ktos jej slucha."""
        with self._lock:
            self._save(home=False)

    def _save(self, *, home: bool = True) -> None:
        # Pelny dysk albo zablokowany plik nie moze zatrzymac ani muzyki, ani pomiaru.
        try:
            if self._session_dir is not None:
                _write(self._session_dir / FILE_NAME, self._seats)
            if home and self._home_file is not None:
                # inne pudelka (z innej konfiguracji) zachowuja swoje ustawienia
                others = load_seats(self._home_file) or {}
                _write(self._home_file, {**others, **self._seats})
        except OSError as exc:
            print(f"Nie udalo sie zapisac ustawien orkiestry: {exc}", file=sys.stderr)

    def to_list(self) -> list[dict[str, Any]]:
        """Sklad dla strony, w kolejnosci pudelek."""
        return [
            {"name": name, "instrument": s.instrument, "volume": s.volume}
            for name, s in list(self._seats.items())
        ]


def default_seats(channels: Iterable[ChannelConfig]) -> dict[str, Seat]:
    """Kazde pudelko dostaje inny instrument; kontrole czekaja wyciszone.

    Kontrole wlacza sie suwakiem. Domyslnie slychac tylko zywa grzybnie, bo
    inaczej zabita graloby w niej jak rowny z rownym.
    """
    channels = tuple(channels)
    any_live = any(c.group == "live" for c in channels)
    names = list(INSTRUMENTS)
    return {
        c.name: Seat(
            names[i % len(names)], DEFAULT_VOLUME if c.group == "live" or not any_live else 0
        )
        for i, c in enumerate(channels)
    }


def _is_volume(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and 0 <= value <= 100


def load_seats(path: Path) -> dict[str, Seat] | None:
    """Zapisany sklad albo None. Nieczytelne wpisy pomijamy: to tylko ustawienia dzwieku."""
    try:
        boxes = json.loads(path.read_text(encoding="utf-8"))["boxes"]
        return {
            str(name): Seat(row["instrument"], round(row["volume"]))
            for name, row in boxes.items()
            if row["instrument"] in INSTRUMENTS and _is_volume(row["volume"])
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _write(path: Path, seats: Mapping[str, Seat]) -> None:
    boxes = {n: {"instrument": s.instrument, "volume": s.volume} for n, s in seats.items()}
    path.parent.mkdir(parents=True, exist_ok=True)
    draft = path.with_name(path.name + ".tmp")  # urwany zapis nie zniszczy poprzedniego
    draft.write_text(json.dumps({"boxes": boxes}, indent=2, ensure_ascii=False), encoding="utf-8")
    draft.replace(path)
