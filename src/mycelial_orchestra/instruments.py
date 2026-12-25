"""Instrumenty muzyka: gitara przez mikrofon i pianino przez MIDI.

Fraza zaczyna sie od pierwszego dzwieku i konczy po dwoch sekundach ciszy, wiec
podczas grania nie trzeba dotykac komputera. Rozpoznane frazy trafiaja do
repertuaru (`PhraseBook`): na dysk obok sesji i do biblioteki, z ktorej wybiera
AI.
"""

from __future__ import annotations

import contextlib
import queue
import re
import threading
import time
import wave
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

import numpy as np

from .ai.selector import RhythmSelector
from .phrase import MAX_PHRASE_S, NoteCollector, Phrase, PlayedNote, load_repertoire
from .rhythms import Rhythm
from .transcribe import ANALYSIS_RATE_HZ, transcribe

#: Tyle sekund ciszy konczy fraze.
END_SILENCE_S = 2.0
#: Tyle czekamy na pierwszy dzwiek.
START_TIMEOUT_S = 60.0

NOTHING_HEARD = "nic nie slysze: sprawdz, czy instrument jest podlaczony, i zagraj jeszcze raz"


# --------------------------------------------------------------- repertuar ---
class PhraseBook:
    """Repertuar jednej sesji: frazy zagrane do tej pory.

    Parametry
    ---------
    selector
        Wybor rytmow; kazda nowa fraza trafia do jego biblioteki.
    slots
        Na ile pol dzielimy fraze.
    folder
        Gdzie zapisywac frazy. Te, ktore juz tam sa, zostaja wczytane.
    """

    def __init__(self, selector: RhythmSelector, *, slots: int, folder: Path | None = None) -> None:
        self.selector = selector
        self.slots = slots
        self.folder = folder
        self._phrases: dict[str, Phrase] = {}
        self._lock = threading.Lock()
        self._last_number = 0
        if folder is not None and folder.is_dir():
            for phrase in load_repertoire(folder):
                self.add(phrase, save=False)

    def new_name(self) -> str:
        with self._lock:
            self._last_number += 1
            return f"fraza-{self._last_number:02d}"

    def add(self, phrase: Phrase, audio: np.ndarray | None = None, *, save: bool = True) -> Rhythm:
        """Dodaj fraze (jesli jej jeszcze nie ma) i zwroc rytm dla grzybni."""
        with self._lock:
            if phrase.name not in self._phrases:
                self._phrases[phrase.name] = phrase
                if number := re.fullmatch(r"fraza-(\d+)", phrase.name):
                    self._last_number = max(self._last_number, int(number[1]))
                self.selector.add_phrase(phrase.to_rhythm(self.slots))
                if save and self.folder is not None:
                    phrase.save(self.folder)
                    if audio is not None:  # lepszy algorytm moze kiedys uslyszec wiecej
                        _write_wav(self.folder / f"{phrase.name}.wav", audio)
        return phrase.to_rhythm(self.slots)

    def get(self, name: str) -> Phrase | None:
        with self._lock:
            return self._phrases.get(name)

    def phrases(self) -> list[Phrase]:
        with self._lock:
            return list(self._phrases.values())


def _write_wav(path: Path, audio: np.ndarray) -> None:
    with wave.open(str(path), "wb") as fh:
        fh.setnchannels(1)
        fh.setsampwidth(2)
        fh.setframerate(ANALYSIS_RATE_HZ)
        fh.writeframes((np.clip(audio, -1.0, 1.0) * 32767).astype("<i2").tobytes())


def describe(phrase: Phrase, slots: int) -> str:
    """Co program uslyszal, w dwoch wierszach."""
    rhythm = phrase.to_rhythm(slots)
    return (
        f"Uslyszalem: {len(phrase.strokes())} uderzen w {phrase.duration_s:.1f} s, "
        f"tonacja {phrase.key().name}\n"
        f"  dla grzybni: {rhythm.as_string()}  (sila {rhythm.levels_text})"
    )


# ---------------------------------------------------------------- mikrofon ---
def cut_phrase(chunks: Iterable[np.ndarray], rate_hz: int) -> np.ndarray:
    """Wytnij z ciaglego dzwieku jedna fraze: od pierwszego dzwieku do ciszy."""
    noise: list[float] = []
    lead: deque[np.ndarray] = deque()
    kept: list[np.ndarray] = []
    heard = peak = quiet = 0.0
    for chunk in chunks:
        seconds = chunk.size / rate_hz
        level = float(np.sqrt(np.mean(chunk**2))) if chunk.size else 0.0
        heard += seconds
        if not kept:
            floor = float(np.median(noise)) if noise else 0.0
            # pierwsze pol sekundy mowi, jak glosno jest w pokoju
            if heard > 0.5 and level > max(4.0 * floor, 0.004):
                kept = [*lead, chunk]
                peak, heard = level, 0.0
                continue
            noise.append(level)
            lead.append(chunk)
            while sum(c.size for c in lead) > 0.3 * rate_hz:
                lead.popleft()
            if heard > START_TIMEOUT_S:
                raise ValueError(NOTHING_HEARD)
            continue
        kept.append(chunk)
        peak = max(peak, level)
        floor = float(np.median(noise)) if noise else 0.0
        quiet = quiet + seconds if level < max(2.0 * floor, 0.04 * peak) else 0.0
        if quiet >= END_SILENCE_S or heard >= MAX_PHRASE_S:
            break
    if not kept:
        raise ValueError(NOTHING_HEARD)
    return np.concatenate(kept)


def microphone_available() -> bool:
    """Czy jest pakiet `sounddevice` i jakiekolwiek wejscie dzwieku."""
    try:
        import sounddevice

        return any(d["max_input_channels"] > 0 for d in sounddevice.query_devices())
    except Exception:  # brak pakietu, biblioteki PortAudio albo karty dzwiekowej
        return False


def _microphone_chunks() -> Iterator[np.ndarray]:  # pragma: no cover - wymaga mikrofonu
    try:
        import sounddevice
    except (ImportError, OSError) as exc:
        raise RuntimeError('mikrofon wymaga pakietu sounddevice: pip install -e ".[live]"') from exc
    incoming: queue.Queue[np.ndarray] = queue.Queue()

    def callback(data: Any, _frames: int, _time: Any, _status: Any) -> None:
        incoming.put(data[:, 0].astype(float).copy())

    with sounddevice.InputStream(
        samplerate=ANALYSIS_RATE_HZ, channels=1, blocksize=1024, callback=callback
    ):
        while True:
            yield incoming.get(timeout=5.0)


def hear_microphone(
    chunks: Callable[[], Iterator[np.ndarray]] = _microphone_chunks,
) -> tuple[list[PlayedNote], np.ndarray | None]:
    """Poczekaj na fraze zagrana do mikrofonu."""
    with contextlib.closing(chunks()) as stream:  # type: ignore[type-var]
        audio = cut_phrase(stream, ANALYSIS_RATE_HZ)
    return transcribe(audio, ANALYSIS_RATE_HZ), audio


# -------------------------------------------------------------------- MIDI ---
def hear_midi(
    port: Any,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[list[PlayedNote], np.ndarray | None]:
    """Poczekaj na fraze zagrana na klawiaturze MIDI."""
    for _ in port.iter_pending():  # to, co zagrano przed pytaniem, sie nie liczy
        pass
    collector = NoteCollector()
    start = clock()
    first: float | None = None
    while True:
        now = clock()
        for message in port.iter_pending():
            collector.feed(message, now)
        last = collector.last_event_s
        if last is None:
            if now - start > START_TIMEOUT_S:
                raise ValueError(NOTHING_HEARD)
        else:
            first = last if first is None else first
            if (collector.idle and now - last >= END_SILENCE_S) or now - first >= MAX_PHRASE_S:
                return collector.finish(now), None
        sleep(0.002)


def open_midi_input(name: str | None = None) -> Any:  # pragma: no cover - wymaga portu MIDI
    """Otworz pianino. Bez nazwy: pierwszy port, ktory nie jest wirtualny."""
    import mido

    try:
        names = mido.get_input_names()
    except ImportError as exc:
        raise RuntimeError(
            'pianino MIDI wymaga pakietu python-rtmidi: pip install -e ".[midi]"'
        ) from exc
    if name is None:
        real = [n for n in names if "through" not in n.lower()]
        if not real:
            raise RuntimeError("nie widze pianina: podlacz kabel USB, wlacz je i sprobuj ponownie")
        name = real[0]
    elif name not in names:
        raise ValueError(f"nie ma portu MIDI {name!r}; widze: {', '.join(names) or 'zadnego'}")
    try:
        return mido.open_input(name)
    except OSError as exc:
        raise RuntimeError(
            f"port {name!r} jest zajety: zamknij inne programy muzyczne i karty z panelem"
        ) from exc


# ------------------------------------------------------------- w terminalu ---
class PhraseCapture:
    """Pyta o fraze w terminalu: sluchaj, pokaz, co slychac, zagraj albo powtorz."""

    def __init__(
        self,
        book: PhraseBook,
        hear: Callable[[], tuple[list[PlayedNote], np.ndarray | None]],
        *,
        ask: Callable[[str], str] = input,
        say: Callable[[str], None] = print,
    ) -> None:
        self.book = book
        self.hear = hear
        self.ask = ask
        self.say = say

    def __call__(self, _slots: int) -> Rhythm:
        while True:
            self.say("Slucham. Zagraj fraze; dwie sekundy ciszy ja koncza.")
            notes, audio = self.hear()
            phrase = Phrase.from_notes(self.book.new_name(), notes)
            self.say(describe(phrase, self.book.slots))
            if self.ask("Enter = zagraj to grzybni, p = powtorz: ").strip().lower() != "p":
                return self.book.add(phrase, audio)
