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
import time
import zlib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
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
    #: kanaly z awaria: ich odpowiedz jest zapisana, ale AI sie na niej nie uczylo
    ignored: list[str] = field(default_factory=list)
    #: sila i dlugosc impulsow zagranej frazy (cyfry 0-9); puste = wszystkie pelne
    levels: str = ""
    tones: str = ""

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
    """Zapisuje sesje w trakcie pomiaru. Dane ida na dysk po kazdym bloku.

    Parametry
    ---------
    overwrite
        True zastepuje sesje, ktora juz jest w tym katalogu. Domyslnie to blad,
        bo skasowanie dwoch dni nasluchu przez pomylke byloby nie do odrobienia.
    resume
        True dopisuje do sesji z tego katalogu, a czas od ostatniej probki
        zapisuje jako braki. Gdy sesji jeszcze nie ma, zaczyna nowa.
    """

    def __init__(
        self,
        path: str | Path,
        config: ExperimentConfig,
        *,
        device: Mapping[str, Any] | None = None,
        compress: bool = False,
        extra_meta: Mapping[str, Any] | None = None,
        overwrite: bool = False,
        resume: bool = False,
    ) -> None:
        self.path = Path(path)
        self.overwrite = overwrite
        self.resume = resume
        #: od tej sekundy zaczyna sie to, co dopiero zapiszemy
        self.next_t_s = 0.0
        #: tury zapisane przed wznowieniem
        self.earlier_turns: tuple[TurnRecord, ...] = ()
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
        exists = (self.path / "session.json").exists()
        if exists and not self.overwrite and not self.resume:
            raise FileExistsError(
                f"w {self.path} jest juz zapisana sesja: dodaj --resume, zeby ja dokonczyc, "
                "albo podaj inny katalog w --out"
            )
        gap = self._prepare_resume() if exists and self.resume else None
        mode = "a" if gap is not None else "w"
        signal_path = self.path / ("signal.csv.gz" if self.compress else "signal.csv")
        # plik zostaje otwarty na caly czas trwania sesji i zamyka go close(),
        # bo dane dopisujemy blok po bloku przez wiele godzin
        if self.compress:
            self._signal_fh = gzip.open(  # noqa: SIM115
                signal_path, "wt", newline="", encoding="utf-8"
            )
        else:
            self._signal_fh = signal_path.open(mode, newline="", encoding="utf-8")  # noqa: SIM115
        self._writer = csv.writer(self._signal_fh)
        self._turns_fh = (self.path / "turns.jsonl").open(mode, encoding="utf-8")
        self._events_fh = (self.path / "events.jsonl").open(mode, encoding="utf-8")
        if gap is None:
            self._writer.writerow(self._header())
        else:
            self.write_block(gap)
            self.write_event(
                {"type": "resumed", "t_s": gap.t0_s, "duration_s": gap.n_samples / self._rate}
            )
        self._write_meta()
        return self

    @property
    def _rate(self) -> float:
        return self.config.turn.sample_rate_hz

    def _header(self) -> list[str]:
        return [*SIGNAL_HEADER_FIXED, *(f"ch_{c.name}" for c in self.config.channels)]

    def _prepare_resume(self) -> Block:
        """Sprawdz stara sesje, usun urwany koniec i policz, ile trwala przerwa."""
        signal_path = self.path / "signal.csv"
        if self.compress or not signal_path.exists():
            raise ValueError("wznawianie nie dziala dla sesji zapisanej z --compress")
        previous = json.loads((self.path / "session.json").read_text(encoding="utf-8"))
        # sama nazwa eksperymentu nie wplywa na pomiar, wiec moze byc inna
        recorded = replace(config_from_dict(previous["config"]), name=self.config.name)
        if recorded != self.config:
            raise ValueError(
                f"sesja w {self.path} ma inna konfiguracje: wznow ja z tymi samymi opcjami"
            )
        stopped = signal_path.stat().st_mtime
        for name in ("signal.csv", "turns.jsonl", "events.jsonl"):
            _drop_torn_tail(self.path / name)
        rows, last_t = _count_rows(signal_path)
        self._n_samples = rows
        self.next_t_s = last_t + 1.0 / self._rate if rows else 0.0
        self.earlier_turns = read_turns(self.path)
        n = max(0, int(round((time.time() - stopped) * self._rate)))
        self.meta = {
            **previous,
            "resumed_utc": [*previous.get("resumed_utc", []), _utc_now()],
        }
        gap = Block(
            samples=np.full((len(self.config.channels), n), np.nan),
            t0_s=self.next_t_s,
            sample_rate_hz=self._rate,
        )
        self.next_t_s += n / self._rate
        return gap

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


def _drop_torn_tail(path: Path) -> None:
    """Obetnij ostatni wiersz, jesli zasilanie padlo w polowie jego zapisu."""
    if not path.exists():
        return
    with path.open("rb+") as fh:
        size = fh.seek(0, 2)
        keep = size
        while keep > 0:
            start = max(0, keep - 4096)
            fh.seek(start)
            newline = fh.read(keep - start).rfind(b"\n")
            if newline >= 0:
                keep = start + newline + 1
                break
            keep = start
        if keep < size:
            fh.truncate(keep)


def _count_rows(signal_path: Path) -> tuple[int, float]:
    """Liczba probek w pliku i czas ostatniej z nich."""
    rows, last = -1, ""  # pierwszy wiersz to naglowek
    with signal_path.open(encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                rows += 1
                last = line
    return max(rows, 0), float(last.split(",")[0]) if rows > 0 else 0.0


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

    header, rows = _read_signal(signal_path)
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

    turns = read_turns(path)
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


def _read_signal(path: Path) -> tuple[list[str], list[list[str]]]:
    """Naglowek i wiersze sygnalu, bez konca urwanego w polowie zapisu."""
    opener = gzip.open if path.suffix == ".gz" else open
    header: list[str] = []
    rows: list[list[str]] = []
    with opener(path, "rt", encoding="utf-8", newline="") as fh:  # type: ignore[operator]
        # sesja moze wlasnie trwac: wiersz bez konca linii jest zapisany do polowy
        reader = csv.reader(line for line in fh if line.endswith("\n"))
        try:
            header = next(reader, [])
            rows.extend(row for row in reader if row)
        except (EOFError, zlib.error):
            pass  # niedomkniety plik .gz: zostaje to, co zdazylo sie zapisac
    # po zaniku zasilania Windows potrafi zostawic na koncu pliku same zera
    if rows and (len(rows[-1]) != len(header) or "\0" in rows[-1][-1]):
        rows.pop()
    return header, rows


def _read_lines(path: Path) -> Iterator[str]:
    if not path.exists():
        return iter(())
    # wiersz bez znaku konca linii to urwany zapis
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    return (line for line in lines if line.strip() and line.endswith("\n"))


def read_turns(path: Path) -> tuple[TurnRecord, ...]:
    """Same tury sesji, bez sygnalu; dziala tez w trakcie zapisu."""
    return tuple(
        TurnRecord.from_json(json.loads(line)) for line in _read_lines(path / "turns.jsonl")
    )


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
