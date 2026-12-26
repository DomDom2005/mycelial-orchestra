"""Album: lista dawnych sesji, odsluch i zapis do MP3.

Sesje to dane pomiarowe, dlatego album otwiera ich pliki tylko do odczytu.
Gotowe nagrania trzyma w pamieci i niczego nie dopisuje do katalogu sesji.

Gra ta sama orkiestra, co w panelu (`sonify.concert_notes`), z trzema roznicami:

* przerwy w lacznosci sa wyciete, bo nie ma w nich czego grac,
* w czasie impulsow i tuz po nich napiecie to slad elektroniki, wiec zamiast
  niego slychac sam rytm, w tej samej skali czasu,
* sesja dluzsza niz `MAX_TRACK_S` po przyspieszeniu gra odpowiednio szybciej,
  zeby dwie doby nasluchu nie trwaly poltorej godziny.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import tempfile
import threading
import time
import wave
import zlib
from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import quote

import numpy as np

from .config import SonifyConfig, config_from_dict
from .orchestra import FILE_NAME as ORCHESTRA_FILE
from .recording import Session, list_sessions, load_session
from .sonify import Note, concert_notes, to_wav

#: Najdluzsze nagranie, w sekundach muzyki.
MAX_TRACK_S = 600.0
#: Z krotszej sesji nie ma czego sluchac.
MIN_TRACK_S = 2.0
#: Sesja innego programu, do ktorej ktos pisal tak niedawno, pewnie wciaz trwa.
FRESH_S = 120.0
#: Ile gotowych nagran czeka w pamieci na ponowny odsluch.
MAX_CACHED = 3
#: Uderzenia rytmu blizej siebie niz tyle zlewalyby sie w brzeczenie.
MIN_HIT_GAP_S = 0.08
HIT_NOTE, HIT_CHANNEL, HIT_VELOCITY = 37, 9, 64


LIST_PATH = "/api/album"
TRACK_PATH = "/album.mp3"
PATHS = frozenset({LIST_PATH, TRACK_PATH})


@dataclass(frozen=True, slots=True)
class Reply:
    """Odpowiedz dla serwera panelu."""

    status: int
    body: bytes
    content_type: str
    headers: dict[str, str]


@dataclass(frozen=True, slots=True)
class _Signal:
    """To, co o pliku z sygnalem da sie powiedziec bez wczytywania liczb."""

    recorded: int  # probki, w ktorych choc jeden kanal ma dane
    stamp: tuple[int, int]


class Album:
    """Sesje z katalogu danych.

    Parametry
    ---------
    current
        Katalog sesji, ktora wlasnie sie nagrywa. Album szuka tez obok niej, na
        wypadek gdyby `--out` wskazywal poza `root`.
    root
        Katalog, w ktorym program zapisuje sesje, przeszukiwany w glab.
    """

    def __init__(self, current: str | Path | None = None, root: str | Path = "data") -> None:
        self.root = Path(root)
        self.current = Path(current).resolve() if current is not None else None
        self._signals: dict[Path, _Signal] = {}
        self._tracks: OrderedDict[tuple[Any, ...], bytes] = OrderedDict()
        self._listing = threading.Lock()
        self._rendering = threading.Lock()

    # -- lista -------------------------------------------------------------
    def _paths(self) -> dict[str, Path]:
        """Katalogi sesji pod krotkimi nazwami, zeby strona nie podawala sciezek."""
        found = [p.resolve() for p in list_sessions(self.root)]
        if self.current is not None:
            found += [p.parent for p in self.current.parent.glob("*/session.json")]
        return {hashlib.sha1(str(p).encode()).hexdigest()[:12]: p for p in found}

    def folders(self) -> dict[str, Path]:
        """Katalogi wszystkich sesji, takze uszkodzonych, pod tymi samymi nazwami co lista."""
        return self._paths()

    def entries(self) -> list[dict[str, Any]]:
        """Opis kazdej sesji, od najnowszej. Uszkodzona tez jest na liscie."""
        with self._listing:
            rows = [self._entry(key, path) for key, path in self._paths().items()]
        return sorted(rows, key=lambda r: str(r["created"]), reverse=True)

    def _entry(self, key: str, path: Path) -> dict[str, Any]:
        row: dict[str, Any] = {
            "id": key,
            "folder": path.name,
            "created": "",
            "state": "broken",
            "simulated": None,
            "live": True,
            "recorded_s": 0.0,
            "music_s": 0.0,
            "turns": 0,
        }
        try:
            row["created"] = created_at(path).isoformat()
            meta = json.loads((path / "session.json").read_text(encoding="utf-8"))
            row["simulated"] = meta.get("device", {}).get("simulated")
            rate = float(meta["sample_rate_hz"])
            signal_path = _signal_path(path)
            signal = self._signal(signal_path)
            row["recorded_s"] = signal.recorded / rate
            row["turns"] = _count_turns(path / "turns.jsonl")
            config = config_from_dict(meta["config"])
            row["live"] = bool(config.live_channels)
            cfg = config.sonify
            row["music_s"] = row["recorded_s"] / _track_speedup(cfg, row["recorded_s"])
            row["state"] = self._state(path, meta, signal, row["music_s"])
            if not row["live"] and row["state"] in ("done", "cut"):
                row["state"] = "dry"  # proba na opornikach: kontrole sa wyciszone, bylaby cisza
        except (OSError, EOFError, zlib.error, ValueError, KeyError, TypeError, AttributeError):
            pass  # zostaje "broken" z tym, co udalo sie odczytac
        return row

    def _state(self, path: Path, meta: dict[str, Any], signal: _Signal, music_s: float) -> str:
        if not _is_closed(meta):
            fresh = time.time() - signal.stamp[0] / 1e9 < FRESH_S
            if path == self.current or fresh:
                return "recording"
        if music_s < MIN_TRACK_S:
            return "short"
        return "done" if _is_closed(meta) else "cut"

    def _signal(self, path: Path) -> _Signal:
        """Policz probki; wynik pamietamy, dopoki plik sie nie zmieni."""
        stamp = file_stamp(path)
        known = self._signals.get(path)
        if known is None or known.stamp != stamp:
            known = self._signals[path] = _Signal(_count_recorded(path), stamp)
        return known

    # -- nagranie ----------------------------------------------------------
    def track(self, key: str) -> tuple[bytes, str]:
        """MP3 z calej sesji i nazwa pliku. ValueError mowi, czemu sie nie da."""
        path = self._paths().get(key)
        if path is None:
            raise LookupError("nie ma już tej sesji na dysku")
        with self._listing:
            state = self._entry(key, path)["state"]
        if state not in ("done", "cut"):
            raise ValueError(_WHY_NOT[state])
        created = created_at(path).astimezone()
        name = f"Mycelial Orchestra {created:%Y-%m-%d %H.%M.%S}.mp3"
        place = (key, file_stamp(_signal_path(path)), file_stamp(path / ORCHESTRA_FILE))
        with self._rendering:  # przegladarka pyta o to samo kilka razy naraz
            data = self._tracks.pop(place, None)
            if data is None:
                data = render_mp3(load_session(path))
            self._tracks[place] = data
            while len(self._tracks) > MAX_CACHED:
                self._tracks.popitem(last=False)
        return data, name

    # -- HTTP --------------------------------------------------------------
    def respond(self, path: str, query: dict[str, list[str]], byte_range: str | None) -> Reply:
        """Odpowiedz na GET pod jednym z `PATHS`."""
        if path == LIST_PATH:
            return _json_reply(HTTPStatus.OK, {"sessions": self.entries()})
        try:
            data, name = self.track(query.get("id", [""])[0])
        except LookupError as exc:
            return _json_reply(HTTPStatus.NOT_FOUND, {"error": str(exc.args[0])})
        except MemoryError:
            return _json_reply(
                HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "za mało pamięci na tak długą sesję"}
            )
        except (OSError, EOFError, zlib.error, ValueError, TypeError, RuntimeError) as exc:
            return _json_reply(HTTPStatus.CONFLICT, {"error": str(exc)})
        headers = {"Accept-Ranges": "bytes"}
        if "save" in query:
            headers["Content-Disposition"] = (
                f"attachment; filename=\"{name}\"; filename*=UTF-8''{quote(name)}"
            )
        part = _parse_range(byte_range, len(data))
        if part is None:
            return Reply(HTTPStatus.OK, data, "audio/mpeg", headers)
        start, stop = part
        if start >= stop:
            headers["Content-Range"] = f"bytes */{len(data)}"
            return Reply(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE, b"", "audio/mpeg", headers)
        headers["Content-Range"] = f"bytes {start}-{stop - 1}/{len(data)}"
        return Reply(HTTPStatus.PARTIAL_CONTENT, data[start:stop], "audio/mpeg", headers)


_WHY_NOT = {
    "recording": "ta sesja jeszcze się nagrywa, posłuchasz jej, gdy się skończy",
    "short": "ta sesja jest za krótka, żeby coś zagrać",
    "broken": "pliki tej sesji są uszkodzone",
    "dry": "w tej sesji nie ma żywej grzybni, więc nie ma czego słuchać",
}


# ------------------------------------------------------------------ odczyt ---
def _signal_path(path: Path) -> Path:
    plain = path / "signal.csv"
    return plain if plain.exists() else path / "signal.csv.gz"


def file_stamp(path: Path) -> tuple[int, int]:
    """Po tym poznajemy, ze plik sie zmienil; (0, 0), gdy go nie ma."""
    try:
        info = path.stat()
    except FileNotFoundError:
        return 0, 0
    return info.st_mtime_ns, info.st_size


def created_at(path: Path) -> datetime:
    """Poczatek sesji; gdy metadane sa uszkodzone, data pliku."""
    meta_path = path / "session.json"
    try:
        text = json.loads(meta_path.read_text(encoding="utf-8"))["created_utc"]
        created = datetime.fromisoformat(text)
        return created if created.tzinfo else created.replace(tzinfo=UTC)
    except (ValueError, KeyError, TypeError):
        return datetime.fromtimestamp(meta_path.stat().st_mtime, UTC)


def _is_closed(meta: dict[str, Any]) -> bool:
    """Czy zapis skonczyl sie normalnie, takze po ostatnim wznowieniu."""
    closed = str(meta.get("closed_utc") or "")
    resumed = meta.get("resumed_utc") or [""]
    return bool(closed) and closed >= str(resumed[-1])


def _count_recorded(path: Path) -> int:
    """Probki, w ktorych jest choc jedno napiecie. Przerwy maja same przecinki."""
    count = 0
    with gzip.open(path, "rb") if path.suffix == ".gz" else path.open("rb") as fh:
        try:
            header = fh.readline()
            commas = header.count(b",")
            empty = b"," * (commas - 2)
            for line in fh:
                if line.count(b",") == commas and not line.rstrip().endswith(empty):
                    count += 1
        except (EOFError, zlib.error):
            pass  # urwany plik .gz: liczy sie to, co przed urwaniem
    return count


def _count_turns(path: Path) -> int:
    return path.read_bytes().count(b"\n") if path.exists() else 0


# ------------------------------------------------------------------ muzyka ---
def _track_speedup(cfg: SonifyConfig, recorded_s: float) -> float:
    return max(cfg.speedup, recorded_s / MAX_TRACK_S)


def album_notes(session: Session) -> tuple[list[Note], SonifyConfig]:
    """Nuty orkiestry razem z rytmami, na ktore odpowiadala."""
    config = session.config
    there = np.isfinite(session.signals)
    kept = there.any(axis=0)
    signals = session.signals[:, kept]
    times = session.times_s[kept]
    if not times.size:
        raise ValueError("w tej sesji nie ma żadnych pomiarów")
    rate = session.sample_rate_hz
    cfg = replace(config.sonify, speedup=_track_speedup(config.sonify, times.size / rate))

    stimuli = [e for e in session.events if "onsets_s" in e]
    artifact = np.zeros(times.size, dtype=bool)
    for event in stimuli:
        until = float(event["t_end_s"]) + config.analysis.guard_s
        artifact |= (times >= float(event["t_start_s"])) & (times < until)

    # przez slad impulsow i pojedyncze braki prowadzimy prosta, zeby nie ustalaly skali
    clean = np.empty_like(signals)
    silent = set()
    where = np.arange(times.size)
    for i, name in enumerate(session.channel_names):
        good = np.isfinite(signals[i]) & ~artifact
        if good.any():
            clean[i] = np.interp(where, where[good], signals[i][good])
        else:
            clean[i] = 0.0
            silent.add(name)
    trimmed = replace(session, times_s=times, signals=clean)

    notes = [
        n
        for n in concert_notes(trimmed, cfg=cfg)
        if n.source not in silent
        and not artifact[min(int(n.t_s * cfg.speedup * rate + 0.5), times.size - 1)]
    ]
    last = -1.0
    for event in stimuli:
        for onset in event["onsets_s"]:
            index = int(np.searchsorted(times, float(event["t_start_s"]) + float(onset)))
            t = index / rate / cfg.speedup
            if index < times.size and t - last >= MIN_HIT_GAP_S:
                last = t
                notes.append(Note(t, 0.1, HIT_NOTE, HIT_VELOCITY, HIT_CHANNEL, "rytm"))
    notes.sort(key=lambda n: n.t_s)
    return notes, cfg


def render_mp3(session: Session) -> bytes:
    """Cala sesja jako plik MP3."""
    try:
        import lameenc
    except ImportError as exc:
        raise RuntimeError("brakuje pakietu do MP3: pip install lameenc") from exc

    notes, cfg = album_notes(session)
    with tempfile.TemporaryDirectory() as tmp:
        path = to_wav(notes, Path(tmp) / "sesja.wav", cfg=cfg)
        with wave.open(str(path), "rb") as fh:
            channels, rate = fh.getnchannels(), fh.getframerate()
            pcm = fh.readframes(fh.getnframes())
    encoder = lameenc.Encoder()
    encoder.silence()
    encoder.set_channels(channels)
    encoder.set_in_sample_rate(rate)
    encoder.set_bit_rate(128 if channels == 1 else 192)
    encoder.set_quality(5)  # 2 brzmi tak samo, a trwa dwa razy dluzej
    return bytes(encoder.encode(pcm)) + bytes(encoder.flush())


# -------------------------------------------------------------------- HTTP ---
def _json_reply(status: int, data: dict[str, Any]) -> Reply:
    body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return Reply(status, body, "application/json; charset=utf-8", {})


def _parse_range(text: str | None, size: int) -> tuple[int, int] | None:
    """`bytes=0-99` jako (0, 100). None: brak naglowka albo nie umiemy go czytac."""
    unit, _, span = (text or "").partition("=")
    first, dash, last = span.partition("-")
    if unit.strip() != "bytes" or not dash or "," in span:
        return None
    try:
        if not first.strip():
            return max(0, size - int(last)), size
        return int(first), min(size, int(last) + 1) if last.strip() else size
    except ValueError:
        return None
