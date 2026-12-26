"""Granie na zywo: rytm od czlowieka i dzwiek w trakcie tur.

Trzy czesci:

* wejscie - `KeyboardInput` pyta grajacego o fraze z instrumentu (patrz
  `instruments.py`) albo o rytm wystukany lub wpisany, a `ScriptedInput`
  podaje rytmy z listy, do prob i testow,
* `LivePlayer` - zamienia naplywajacy sygnal na nuty. W ciszy, sluchaniu i
  przerwie gra pojedyncze dzwieki z biezacego poziomu napiecia, a po fazie
  sluchania cala odpowiedz jako przyspieszona fraze. Gdy muzyk zagral cos na
  instrumencie, odpowiedz brzmi w tej samej tonacji i tempie,
* wyjscie - glosnik, MIDI albo plik WAV.

Pytanie o rytm idzie w osobnym watku. W tym czasie zapis trwa dalej, wiec
namysl grajacego nie robi dziury w danych, a faza ciszy tylko sie wydluza.
"""

from __future__ import annotations

import heapq
import itertools
import queue
import threading
import time
import wave
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol

import numpy as np

from .ai.selector import RhythmSelector, TurnPlan
from .analysis import detrend
from .config import TAP_SLOTS, ExperimentConfig, SonifyConfig
from .devices.base import Block
from .listeners import Listener
from .orchestra import Orchestra
from .rhythms import SILENCE, Rhythm
from .sonify import (
    Note,
    Programs,
    live_frame,
    phrase_to_notes,
    render_wav,
    rhythm_to_notes,
    signal_to_notes,
    snap_to_beat,
    voice_channel,
)

#: Dlugosc jednego pola przy wystukiwaniu i odtwarzaniu rytmu dla ucha (sekundy).
TAP_SLOT_S = 0.35


class PlayFinished(Exception):
    """Grajacy skonczyl: nie zaczynamy kolejnej tury."""


# ----------------------------------------------------------------- wejscie ---
def quantize_taps(times_s: Sequence[float], slots: int, slot_s: float = TAP_SLOT_S) -> Rhythm:
    """Zamien momenty uderzen na wzor pol; kazde trafia do najblizszego pola."""
    pattern = [0] * slots
    for t in times_s:
        index = int(round(t / slot_s))
        if 0 <= index < slots:
            pattern[index] = 1
    return _human_rhythm(tuple(pattern))


def _human_rhythm(pattern: tuple[int, ...]) -> Rhythm:
    rhythm = Rhythm(name="wlasny", pattern=pattern)
    if rhythm.is_silence:
        return Rhythm(name=SILENCE.name, pattern=pattern)
    # ten sam wzor ma zawsze te sama nazwe, zeby analiza mogla go zliczac
    return Rhythm(name=f"wlasny-{rhythm.as_string()}", pattern=pattern)


def plan_from_text(text: str, selector: RhythmSelector, *, slots: int, index: int) -> TurnPlan:
    """Zrozum odpowiedz grajacego: `ai`, `cisza`, `koniec`, nazwa albo wzor rytmu."""
    word = text.strip().lower()
    if word in {"koniec", "q"}:
        raise PlayFinished
    if word == "ai":
        return selector.ask_ai(index)
    if word == "cisza":
        rhythm = Rhythm(name=SILENCE.name, pattern=(0,) * slots)
    else:
        known = {r.name.lower(): r for r in selector.library}
        rhythm = known.get(word) or _human_rhythm(Rhythm.from_string("x", word).pattern)
    return human_plan(rhythm, slots=slots, index=index)


def human_plan(rhythm: Rhythm, *, slots: int, index: int) -> TurnPlan:
    """Tura z rytmem od czlowieka; krotki rytm powtarza sie, az wypelni siatke."""
    if len(rhythm) == TAP_SLOTS:
        rhythm = rhythm.tiled(slots)
    if len(rhythm) != slots:
        raise ValueError(f"rytm ma {len(rhythm)} pol, a powinien miec {min(slots, TAP_SLOTS)}")
    if rhythm.is_silence:
        return TurnPlan(index=index, rhythm=rhythm, agent="none", kind="silence")
    return TurnPlan(index=index, rhythm=rhythm, agent="human", kind="human")


class ScriptedInput:
    """Rytmy z gotowej listy; po ostatnim konczy granie."""

    def __init__(self, entries: Sequence[str], selector: RhythmSelector, *, slots: int) -> None:
        self.selector = selector
        self.slots = slots
        self._entries = iter(enumerate(entries))

    def __call__(self) -> TurnPlan | None:
        try:
            index, text = next(self._entries)
        except StopIteration:
            raise PlayFinished from None
        return plan_from_text(text, self.selector, slots=self.slots, index=index)


class KeyboardInput:
    """Pyta grajacego w tle. Wywolanie zwraca plan tury albo None, gdy jeszcze mysli."""

    PROMPT = "Twoja kolej [Enter = {enter}, x..x..x., ai, cisza, koniec]: "

    def __init__(
        self,
        selector: RhythmSelector,
        *,
        slots: int,
        ask: Callable[[str], str] = input,
        capture: Callable[[int], Rhythm] | None = None,
        enter: str = "wystukaj rytm",
        say: Callable[[str], None] = print,
    ) -> None:
        self.selector = selector
        self.slots = slots
        self.ask = ask
        self.capture = capture or tap_rhythm
        self.prompt = self.PROMPT.format(enter=enter)
        self.say = say
        self._answers: queue.Queue[str | Rhythm | Exception] = queue.Queue()
        self._waiting = False
        self._index = 0

    def _worker(self) -> None:
        try:
            text = self.ask(self.prompt)
            self._answers.put(text if text.strip() else self.capture(TAP_SLOTS))
        except EOFError:
            self._answers.put(PlayFinished())
        except Exception as exc:  # blad ma dotrzec do petli glownej, a nie zginac w watku
            self._answers.put(exc)

    def __call__(self) -> TurnPlan | None:
        if not self._waiting:
            self._waiting = True
            threading.Thread(target=self._worker, daemon=True).start()
        try:
            answer = self._answers.get_nowait()
        except queue.Empty:
            return None
        self._waiting = False
        if isinstance(answer, Exception) and not isinstance(answer, ValueError):
            raise answer
        try:
            if isinstance(answer, ValueError):  # np. nic nie bylo slychac: pytamy jeszcze raz
                raise answer
            if isinstance(answer, Rhythm):
                plan = human_plan(answer, slots=self.slots, index=self._index)
            else:
                plan = plan_from_text(answer, self.selector, slots=self.slots, index=self._index)
        except ValueError as exc:
            self.say(f"Nie udalo sie: {exc}. Sprobuj jeszcze raz.")
            return None
        self._index += 1
        self.say(f"Gram: {plan.rhythm.as_string()}  ({plan.agent})")
        return plan


def tap_rhythm(
    slots: int,
    *,
    slot_s: float = TAP_SLOT_S,
    keys: Any = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    say: Callable[[str], None] = lambda text: print(text, end="", flush=True),
) -> Rhythm:
    """Wystukaj rytm dowolnym klawiszem w takt odliczania."""
    with keys or KeyReader() as reader:
        say("Stukaj dowolnym klawiszem. Uwaga: ")
        for count in ("3 ", "2 ", "1 "):
            say(count)
            sleep(2 * slot_s)
        while reader.pressed():  # klawisze wcisniete podczas odliczania sie nie licza
            pass
        start = clock()
        taps: list[float] = []
        shown = 0
        # pol pola zapasu, zeby lekko spozniony ostatni klawisz tez sie zmiescil
        while (elapsed := clock() - start) < (slots - 0.5) * slot_s:
            if shown < slots and elapsed >= shown * slot_s:
                shown += 1
                say(f"[{shown}]")
            while reader.pressed():
                taps.append(elapsed)
            sleep(0.005)
        say("\n")
    return quantize_taps(taps, slots, slot_s)


class KeyReader:
    """Odczyt klawiszy bez Entera: `msvcrt` w Windows, `termios` gdzie indziej."""

    def __enter__(self) -> KeyReader:
        self._restore: Callable[[], None] = lambda: None
        try:
            import msvcrt
        except ImportError:
            self._open_posix()
        else:  # pragma: no cover - tylko Windows
            self._windows: Any = msvcrt
            self.pressed = self._pressed_windows  # type: ignore[method-assign]
        return self

    def _open_posix(self) -> None:
        import sys
        import termios
        import tty

        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        tty.setcbreak(fd)
        self._fd = fd
        self._restore = lambda: termios.tcsetattr(fd, termios.TCSADRAIN, old)

    def pressed(self) -> bool:
        """Czy od ostatniego pytania wcisnieto klawisz (po jednym na wywolanie)."""
        import os
        import select

        ready, _, _ = select.select([self._fd], [], [], 0)
        return bool(ready) and bool(os.read(self._fd, 1))

    def _pressed_windows(self) -> bool:  # pragma: no cover - tylko Windows
        if self._windows.kbhit():
            self._windows.getwch()
            return True
        return False

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._restore()


# ----------------------------------------------------------------- wyjscie ---
class SoundOutput(Protocol):
    """Dokad ida nuty. Czasy nut licza sie od chwili wywolania `play`."""

    def play(self, notes: Sequence[Note]) -> None: ...

    def advance(self, seconds: float) -> None:
        """Uplynelo tyle czasu odsluchu (potrzebne tylko przy zapisie do pliku)."""

    def close(self) -> None: ...


class Mixer:
    """Sumuje dzwieki, ktore zaczynaja sie w roznych chwilach i nachodza na siebie."""

    def __init__(self, cfg: SonifyConfig | None = None) -> None:
        self.cfg = cfg or SonifyConfig()
        self._buffer = np.zeros(0)
        self._lock = threading.Lock()

    def add(self, notes: Sequence[Note]) -> None:
        if not notes:
            return
        audio = render_wav(notes, cfg=self.cfg)
        with self._lock:
            if audio.size > self._buffer.size:
                self._buffer = np.pad(self._buffer, (0, audio.size - self._buffer.size))
            self._buffer[: audio.size] += audio

    def pull(self, frames: int) -> np.ndarray:
        """Zabierz kolejne probki; gdy nic nie gra, zwraca cisze."""
        with self._lock:
            out = self._buffer[:frames]
            self._buffer = self._buffer[frames:]
        if out.size < frames:
            out = np.pad(out, (0, frames - out.size))
        return np.tanh(out)

    @property
    def pending(self) -> int:
        with self._lock:
            return int(self._buffer.size)


class SpeakerOutput:  # pragma: no cover - wymaga karty dzwiekowej
    """Glosnik komputera. Wymaga pakietu `sounddevice`."""

    def __init__(self, cfg: SonifyConfig) -> None:
        try:
            import sounddevice
        except (ImportError, OSError) as exc:
            raise RuntimeError(
                'dzwiek na zywo wymaga pakietu sounddevice: pip install -e ".[live]"'
            ) from exc
        self.mixer = Mixer(cfg)

        def callback(outdata: Any, frames: int, _time: Any, _status: Any) -> None:
            outdata[:, 0] = self.mixer.pull(frames)

        self._stream = sounddevice.OutputStream(
            samplerate=cfg.sample_rate_hz, channels=1, callback=callback
        )
        self._stream.start()

    def play(self, notes: Sequence[Note]) -> None:
        self.mixer.add(notes)

    def advance(self, seconds: float) -> None:
        pass

    def close(self) -> None:
        self._stream.stop()
        self._stream.close()


class MidiOutput:
    """Port MIDI, np. do programu muzycznego. Wymaga pakietu `python-rtmidi`."""

    def __init__(self, cfg: SonifyConfig, port_name: str | None = None, *, port: Any = None):
        import mido

        self._mido = mido
        if port is None:  # pragma: no cover - wymaga portu MIDI
            try:
                port = mido.open_output(port_name)
            except ImportError as exc:
                raise RuntimeError(
                    'MIDI na zywo wymaga pakietu python-rtmidi: pip install -e ".[midi]"'
                ) from exc
        self._port = port
        self._events: list[tuple[float, int, Any]] = []
        self._order = itertools.count()
        self._wake = threading.Condition()
        self._closed = False
        self._programs = Programs(cfg)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def play(self, notes: Sequence[Note]) -> None:
        now = time.monotonic()
        with self._wake:
            for n in notes:
                if not n.loudness:
                    continue
                program = self._programs.change(n)
                if program is not None:
                    change = self._mido.Message(
                        "program_change", program=program, channel=n.channel
                    )
                    heapq.heappush(self._events, (now + n.t_s, next(self._order), change))
                on = self._mido.Message(
                    "note_on", note=n.midi_note, velocity=n.loudness, channel=n.channel
                )
                off = self._mido.Message("note_off", note=n.midi_note, channel=n.channel)
                heapq.heappush(self._events, (now + n.t_s, next(self._order), on))
                heapq.heappush(self._events, (now + n.t_s + n.duration_s, next(self._order), off))
            self._wake.notify()

    def _run(self) -> None:
        while True:
            with self._wake:
                if self._closed:
                    return
                if not self._events:
                    self._wake.wait()
                    continue
                delay = self._events[0][0] - time.monotonic()
                if delay > 0:
                    self._wake.wait(delay)
                    continue
                message = heapq.heappop(self._events)[2]
            self._port.send(message)

    def advance(self, seconds: float) -> None:
        pass

    def close(self) -> None:
        with self._wake:
            self._closed = True
            self._wake.notify()
        self._thread.join(timeout=2.0)
        for channel in range(16):  # nie zostawiaj wiszacych nut
            self._port.send(
                self._mido.Message("control_change", control=123, value=0, channel=channel)
            )
        self._port.close()


class WavOutput:
    """Zapisuje do pliku WAV to, co slychac na zywo. Pisze na biezaco, nie z pamieci."""

    def __init__(self, cfg: SonifyConfig, path: str | Path) -> None:
        self.mixer = Mixer(cfg)
        self._rate = cfg.sample_rate_hz
        self._debt = 0.0
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file = wave.open(str(path), "wb")  # noqa: SIM115 - zamyka `close`
        self._file.setnchannels(1)
        self._file.setsampwidth(2)
        self._file.setframerate(self._rate)

    def play(self, notes: Sequence[Note]) -> None:
        self.mixer.add(notes)

    def advance(self, seconds: float) -> None:
        self._debt += seconds * self._rate
        frames = int(self._debt)
        self._debt -= frames
        self._write(frames)

    def _write(self, frames: int) -> None:
        while frames > 0:
            n = min(frames, self._rate * 10)
            pcm = (self.mixer.pull(n) * 32767).astype("<i2")
            self._file.writeframes(pcm.tobytes())
            frames -= n

    def close(self) -> None:
        self._write(self.mixer.pending)  # wybrzmienie ostatnich nut
        self._file.close()


# ------------------------------------------------------------------ granie ---
class LivePlayer(Listener):
    """Slucha przebiegu eksperymentu i gra. Podlacza sie go do `ExperimentRunner`.

    Parametry
    ---------
    speed
        Ile sekund sygnalu mija w jednej sekundzie odsluchu. 1 przy prawdziwym
        ukladzie, wiecej przy przyspieszonym symulatorze.
    history_s
        Dlugosc sygnalu, wzgledem ktorego oceniamy biezacy poziom.
    orchestra
        Kto na czym gra i jak glosno; domyslnie kazde pudelko na innym
        instrumencie, a kontrole wyciszone.
    """

    #: Co ile sekund odsluchu pada kolejna nuta na zywo.
    NOTE_EVERY_S = 2.0

    def __init__(
        self,
        cfg: ExperimentConfig,
        outputs: Sequence[SoundOutput],
        *,
        speed: float = 1.0,
        history_s: float = 600.0,
        orchestra: Orchestra | None = None,
    ) -> None:
        self.cfg = cfg
        self.orchestra = orchestra or Orchestra(cfg.channels)
        self.outputs = tuple(outputs)
        self.speed = speed
        self._keep = max(2, int(round(history_s * cfg.turn.sample_rate_hz)))
        self._history = np.zeros((len(cfg.channels), 0))
        self._rhythm: Rhythm | None = None
        #: tonacja i tempo ostatniej zagranej frazy; zanim ktos zagra, z konfiguracji
        self._sonify = cfg.sonify
        self.chunk_s = self.NOTE_EVERY_S * speed
        #: ile sekund sygnalu minelo od ostatniej nuty
        self._since_note_s = 0.0

    def _play(self, notes: Sequence[Note]) -> None:
        if notes:
            for out in self.outputs:
                out.play(notes)

    def on_rhythm(self, plan: TurnPlan) -> None:
        """Zagraj wybrany rytm od razu, w tempie dla ucha."""
        self._take(plan.rhythm)
        self._play(self._lead()[0])

    def _take(self, rhythm: Rhythm) -> None:
        self._rhythm = rhythm
        if rhythm.phrase is not None:
            self._sonify = rhythm.phrase.sonify_config(self.cfg.sonify, len(rhythm))

    def _lead(self) -> tuple[list[Note], float]:
        """To, na co grzybnia odpowiada, i po ilu sekundach moze wejsc odpowiedz."""
        rhythm = self._rhythm
        if rhythm is None:
            return [], 0.0
        beat = 60.0 / self._sonify.tempo_bpm
        if rhythm.phrase is not None:
            # odpowiedz wchodzi na miare, a nie w srodku wybrzmiewania
            length = float(np.ceil(rhythm.phrase.duration_s / beat)) * beat
            return phrase_to_notes(rhythm.phrase), length
        head = Rhythm(rhythm.name, rhythm.pattern[:TAP_SLOTS])
        if len(rhythm) % TAP_SLOTS == 0 and head.tiled(len(rhythm)).pattern == rhythm.pattern:
            rhythm = head  # wystukany rytm wypelnia siatke powtorzeniami: raz wystarczy
        notes = rhythm_to_notes(rhythm, slot_s=TAP_SLOT_S, repeats=1, speedup=1.0)
        return notes, len(rhythm) * TAP_SLOT_S

    def on_block(self, phase: str, block: Block, phase_offset_s: float) -> None:
        # W czasie impulsow i tuz po nich napiecie to artefakt elektroniki.
        artifact = phase == "stimulus" or (
            phase == "listen" and phase_offset_s < self.cfg.analysis.guard_s
        )
        if not artifact:
            self._history = np.hstack([self._history, block.samples])[:, -self._keep :]
            # Ktos inny moze czytac drobniej niz my, a nuta ma padac co NOTE_EVERY_S.
            self._since_note_s += block.n_samples / block.sample_rate_hz
            if self._since_note_s >= self.chunk_s - 1e-6:
                self._since_note_s = 0.0
                self._play(self._live_notes(block.sample_rate_hz))
        for out in self.outputs:
            out.advance(block.n_samples / block.sample_rate_hz / self.speed)

    def _live_notes(self, rate: float) -> list[Note]:
        notes = []
        for i, box in enumerate(self.cfg.channels):
            seat = self.orchestra.seat(box.name)
            frame = live_frame(self._history[i], rate, cfg=self._sonify, seat=seat)
            if frame["velocity"] <= 0:
                continue
            notes.append(
                Note(
                    t_s=0.0,
                    duration_s=self.NOTE_EVERY_S * 1.2,
                    midi_note=int(frame["midi_note"]),
                    velocity=int(frame["velocity"]),
                    channel=voice_channel(i, self.cfg.sonify),
                    source=box.name,
                    instrument=seat.instrument,
                    gain=seat.gain,
                )
            )
        return notes

    def on_response(self, listen: Block, rhythm: Rhythm) -> None:
        """Koniec sluchania: rytm, a po nim odpowiedz grzybni jako fraza."""
        rate = listen.sample_rate_hz
        guard = min(int(round(self.cfg.analysis.guard_s * rate)), listen.n_samples - 1)
        self._take(rhythm)
        lead, offset = self._lead()
        phrase: list[Note] = []
        for i, box in enumerate(self.cfg.channels):
            x = listen.samples[i][guard:]
            if not np.isfinite(x).any():
                continue
            phrase.extend(
                signal_to_notes(
                    detrend(x, rate, self.cfg.analysis.detrend_window_s),
                    rate,
                    cfg=self._sonify,
                    channel=voice_channel(i, self.cfg.sonify),
                    source=box.name,
                    seat=self.orchestra.seat(box.name),
                )
            )
        if self._sonify is not self.cfg.sonify:
            phrase = snap_to_beat(phrase, 60.0 / self._sonify.tempo_bpm / 2)
        self._play(lead + [replace(n, t_s=n.t_s + offset) for n in phrase])

    def close(self) -> None:
        for out in self.outputs:
            out.close()

    def __enter__(self) -> LivePlayer:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
