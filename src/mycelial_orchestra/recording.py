"""Zapis i odczyt sesji pomiarowej.

Sesja to katalog::

    nazwa-sesji/
        session.json     metadane: konfiguracja, urzadzenie, czas startu, wersja
        signal.csv[.gz]  t_s, temperature_c, humidity_pct i po jednej kolumnie na kanal (wolty)
        turns.jsonl      po jednym wierszu na ture: rytm, agent, granice faz, metryki
        events.jsonl     bodzce, notatki, awarie

Format jest tekstowy, zeby dalo sie go otworzyc w dowolnym programie i zeby
dane przezyly zmiany tego kodu.
"""

from __future__ import annotations

import csv
import gzip
import json
import platform
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

import numpy as np

from . import __version__
from .config import ExperimentConfig, config_from_dict
from .devices.base import Block, StimulusEvent

SIGNAL_HEADER_FIXED = ("t_s", "temperature_c", "humidity_pct")


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(slots=True)
class TurnRecord:
    """Jedna tura: co zagrano, kiedy i z jakim skutkiem."""

    index: int
    day: int
    rhythm_name: str
    pattern: str
    agent: str
    stimulus_mode: str
    amplitude_v: float
    t_start_s: float
    t_end_s: float
    phase_bounds_s: dict[str, list[float]] = field(default_factory=dict)
    responses: dict[str, float] = field(default_factory=dict)
    temperature_c: float = float("nan")
    humidity_pct: float = float("nan")
    notes: str = ""

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> TurnRecord:
        known = {f for f in cls.__slots__}
        return cls(**{k: v for k, v in data.items() if k in known})


@dataclass(slots=True)
class Session:
    """Wczytana sesja: metadane, sygnal i tury."""

    path: Path
    meta: dict[str, Any]
    times_s: np.ndarray
    signals: np.ndarray  # (kanaly, probki), wolty
    channel_names: tuple[str, ...]
    temperature_c: np.ndarray
    humidity_pct: np.ndarray
    turns: tuple[TurnRecord, ...]
    events: tuple[dict[str, Any], ...] = ()

    @property
    def config(self) -> ExperimentConfig:
        return config_from_dict(self.meta["config"])

    @property
    def sample_rate_hz(self) -> float:
        return float(self.meta["sample_rate_hz"])

    @property
    def n_samples(self) -> int:
        return int(self.signals.shape[1])

    def channel(self, name: str) -> np.ndarray:
        try:
            idx = self.channel_names.index(name)
        except ValueError as exc:
            raise KeyError(f"nie ma kanalu {name!r} w sesji {self.path}") from exc
        return self.signals[idx]

    def group_of(self, name: str) -> str:
        return self.config.channel(name).group

    def slice_seconds(self, t_from: float, t_to: float) -> tuple[np.ndarray, np.ndarray]:
        """Wytnij fragment sygnalu po czasie (sekundy od startu sesji)."""
        mask = (self.times_s >= t_from) & (self.times_s < t_to)
        return self.times_s[mask], self.signals[:, mask]

    def turn_window(self, turn: TurnRecord, phase: str) -> tuple[np.ndarray, np.ndarray]:
        bounds = turn.phase_bounds_s.get(phase)
        if bounds is None:
            raise KeyError(f"tura {turn.index} nie ma fazy {phase!r}")
        return self.slice_seconds(float(bounds[0]), float(bounds[1]))

    def days(self) -> tuple[int, ...]:
        return tuple(sorted({t.day for t in self.turns}))

    def summary(self) -> dict[str, Any]:
        groups: dict[str, int] = {}
        for name in self.channel_names:
            groups[self.group_of(name)] = groups.get(self.group_of(name), 0) + 1
        return {
            "sciezka": str(self.path),
            "kanaly": len(self.channel_names),
            "grupy": groups,
            "probki": self.n_samples,
            "czas_h": round(float(self.times_s[-1] - self.times_s[0]) / 3600.0, 2)
            if self.n_samples > 1
            else 0.0,
            "tury": len(self.turns),
            "dni": list(self.days()),
            "braki_danych": int(np.isnan(self.signals).sum()),
        }


class SessionWriter:
    """Zapisuje sesje w trakcie pomiaru. Dane ida na dysk po kazdym bloku."""

    def __init__(
        self,
        path: str | Path,
        config: ExperimentConfig,
        *,
        device: Mapping[str, Any] | None = None,
        compress: bool = False,
        extra_meta: Mapping[str, Any] | None = None,
    ) -> None:
        self.path = Path(path)
        self.config = config
        self.compress = compress
        self._signal_fh: TextIO | None = None
        self._writer: Any = None
        self._turns_fh: TextIO | None = None
        self._events_fh: TextIO | None = None
        self._n_samples = 0
        self.meta: dict[str, Any] = {
            "name": config.name,
            "created_utc": _utc_now(),
            "software_version": __version__,
            "python": platform.python_version(),
            "platform": platform.platform(),
            "sample_rate_hz": config.turn.sample_rate_hz,
            "channels": [c.name for c in config.channels],
            "groups": {c.name: c.group for c in config.channels},
            "device": dict(device or {}),
            "config": config.to_dict(),
        }
        if extra_meta:
            self.meta.update(dict(extra_meta))

    # -- cykl zycia --------------------------------------------------------
    def open(self) -> SessionWriter:
        self.path.mkdir(parents=True, exist_ok=True)
        signal_path = self.path / ("signal.csv.gz" if self.compress else "signal.csv")
        # plik zostaje otwarty na caly czas trwania sesji i zamyka go close(),
        # bo dane dopisujemy blok po bloku przez wiele godzin
        if self.compress:
            self._signal_fh = gzip.open(  # noqa: SIM115
                signal_path, "wt", newline="", encoding="utf-8"
            )
        else:
            self._signal_fh = signal_path.open("w", newline="", encoding="utf-8")  # noqa: SIM115
        self._writer = csv.writer(self._signal_fh)
        self._writer.writerow(
            [*SIGNAL_HEADER_FIXED, *(f"ch_{c.name}" for c in self.config.channels)]
        )
        self._turns_fh = (self.path / "turns.jsonl").open("w", encoding="utf-8")
        self._events_fh = (self.path / "events.jsonl").open("w", encoding="utf-8")
        self._write_meta()
        return self

    def close(self) -> None:
        self.meta["closed_utc"] = _utc_now()
        self.meta["n_samples"] = self._n_samples
        for fh in (self._signal_fh, self._turns_fh, self._events_fh):
            if fh is not None:
                fh.close()
        self._signal_fh = self._turns_fh = self._events_fh = None
        self._write_meta()

    def __enter__(self) -> SessionWriter:
        return self.open()

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _write_meta(self) -> None:
        (self.path / "session.json").write_text(
            json.dumps(self.meta, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    # -- zapis -------------------------------------------------------------
    def write_block(self, block: Block) -> None:
        if self._writer is None or self._signal_fh is None:
            raise RuntimeError("sesja nie jest otwarta")
        if block.n_channels != len(self.config.channels):
            raise ValueError(
                f"blok ma {block.n_channels} kanalow, a konfiguracja {len(self.config.channels)}"
            )
        times = block.times_s
        for k in range(block.n_samples):
            row = [
                f"{times[k]:.3f}",
                f"{block.temperature_c:.3f}",
                f"{block.humidity_pct:.3f}",
            ]
            row.extend(_fmt(v) for v in block.samples[:, k])
            self._writer.writerow(row)
        self._n_samples += block.n_samples
        self._signal_fh.flush()

    def write_turn(self, turn: TurnRecord) -> None:
        if self._turns_fh is None:
            raise RuntimeError("sesja nie jest otwarta")
        self._turns_fh.write(json.dumps(turn.to_json(), ensure_ascii=False) + "\n")
        self._turns_fh.flush()

    def write_event(self, event: StimulusEvent | Mapping[str, Any]) -> None:
        if self._events_fh is None:
            raise RuntimeError("sesja nie jest otwarta")
        data = asdict(event) if isinstance(event, StimulusEvent) else dict(event)
        data.setdefault("logged_utc", _utc_now())
        self._events_fh.write(json.dumps(data, ensure_ascii=False, default=str) + "\n")
        self._events_fh.flush()

    def note(self, text: str, **fields: Any) -> None:
        self.write_event({"type": "note", "text": text, **fields})


def _fmt(value: float) -> str:
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return ""
    return f"{value:.9g}"


def load_session(path: str | Path) -> Session:
    """Wczytaj sesje zapisana przez `SessionWriter`."""
    path = Path(path)
    meta_path = path / "session.json"
    if not meta_path.exists():
        raise FileNotFoundError(f"{path} nie wyglada na sesje (brak session.json)")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))

    signal_path = path / "signal.csv"
    if not signal_path.exists():
        signal_path = path / "signal.csv.gz"
    if not signal_path.exists():
        raise FileNotFoundError(f"{path} nie ma pliku signal.csv ani signal.csv.gz")

    opener = gzip.open if signal_path.suffix == ".gz" else open
    with opener(signal_path, "rt", encoding="utf-8", newline="") as fh:  # type: ignore[operator]
        reader = csv.reader(fh)
        header = next(reader)
        rows = [row for row in reader if row]

    channel_names = tuple(h[3:] for h in header[3:])
    if not rows:
        times = np.zeros(0)
        signals = np.zeros((len(channel_names), 0))
        temp = np.zeros(0)
        hum = np.zeros(0)
    else:
        arr = np.array(
            [[float(v) if v not in ("", "nan") else np.nan for v in row] for row in rows],
            dtype=float,
        )
        times = arr[:, 0]
        temp = arr[:, 1]
        hum = arr[:, 2]
        signals = arr[:, 3:].T

    turns = tuple(
        TurnRecord.from_json(json.loads(line)) for line in _read_lines(path / "turns.jsonl")
    )
    events = tuple(json.loads(line) for line in _read_lines(path / "events.jsonl"))
    return Session(
        path=path,
        meta=meta,
        times_s=times,
        signals=signals,
        channel_names=channel_names,
        temperature_c=temp,
        humidity_pct=hum,
        turns=turns,
        events=events,
    )


def _read_lines(path: Path) -> Iterator[str]:
    if not path.exists():
        return iter(())
    return (line for line in path.read_text(encoding="utf-8").splitlines() if line.strip())


def list_sessions(root: str | Path) -> tuple[Path, ...]:
    """Znajdz katalogi sesji pod podana sciezka."""
    root = Path(root)
    if not root.exists():
        return ()
    found = [p.parent for p in sorted(root.glob("**/session.json"))]
    return tuple(found)


def merge_sessions(paths: Sequence[str | Path]) -> Session:
    """Sklej kilka sesji w jedna (np. kolejne dni tego samego eksperymentu)."""
    if not paths:
        raise ValueError("nie podano zadnej sesji")
    sessions = [load_session(p) for p in paths]
    names = sessions[0].channel_names
    for s in sessions[1:]:
        if s.channel_names != names:
            raise ValueError("sesje maja rozne kanaly, nie da sie ich skleic")
    offset = 0.0
    times: list[np.ndarray] = []
    sigs: list[np.ndarray] = []
    temps: list[np.ndarray] = []
    hums: list[np.ndarray] = []
    turns: list[TurnRecord] = []
    events: list[dict[str, Any]] = []
    index = 0
    for s in sessions:
        if s.n_samples:
            times.append(s.times_s + offset)
            sigs.append(s.signals)
            temps.append(s.temperature_c)
            hums.append(s.humidity_pct)
        for t in s.turns:
            shifted = TurnRecord.from_json(t.to_json())
            shifted.index = index
            shifted.t_start_s = t.t_start_s + offset
            shifted.t_end_s = t.t_end_s + offset
            shifted.phase_bounds_s = {
                k: [v[0] + offset, v[1] + offset] for k, v in t.phase_bounds_s.items()
            }
            turns.append(shifted)
            index += 1
        events.extend(s.events)
        if s.n_samples:
            offset = float(times[-1][-1]) + 1.0 / s.sample_rate_hz
    return Session(
        path=Path(paths[0]),
        meta=sessions[0].meta,
        times_s=np.concatenate(times) if times else np.zeros(0),
        signals=np.hstack(sigs) if sigs else np.zeros((len(names), 0)),
        channel_names=names,
        temperature_c=np.concatenate(temps) if temps else np.zeros(0),
        humidity_pct=np.concatenate(hums) if hums else np.zeros(0),
        turns=tuple(turns),
        events=tuple(events),
    )
