"""Fraza: to, co muzyk naprawde zagral na gitarze albo pianinie.

Fraza ma dwa zastosowania:

* dla grzybni zamienia sie w bodziec (`to_rhythm`): kiedy pada dzwiek, jak
  mocny jest impuls (glosnosc) i jak dlugi (wysokosc),
* dla sluchacza daje tonacje, rejestr i tempo, w ktorych zabrzmi odpowiedz.

Tonacje i skale wybiera program na podstawie gry muzyka, a nie grzybnia. Od
grzybni zalezy, ktory stopien skali zabrzmi, kiedy i jak glosno.
"""

from __future__ import annotations

import json
import re
import wave
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np

from .config import SonifyConfig
from .rhythms import MAX_LEVEL, Rhythm

#: Najdluzsza fraza, jaka przyjmujemy (sekundy).
MAX_PHRASE_S = 30.0
#: Dzwieki blizej siebie niz tyle to jeden akord.
CHORD_S = 0.05
#: Najcichszy dzwiek frazy dostaje 4/9 amplitudy: slabszy impuls moglby zginac.
QUIETEST_LEVEL = 4
#: Najwyzszy dzwiek dostaje 3/9 dlugosci impulsu, najnizszy pelna.
SHORTEST_TONE = 3
#: Zakres wysokosci rozkladany na dlugosc impulsu: od E2 (gitara) do E6.
LOW_NOTE, HIGH_NOTE = 40, 88

NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "B", "H")
# Profile Krumhansl-Kesslera: jak mocno kazdy dzwiek nalezy do tonacji.
_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])


@dataclass(frozen=True, slots=True)
class PlayedNote:
    """Jeden dzwiek zagrany przez muzyka."""

    t_s: float
    duration_s: float
    midi_note: int
    velocity: int

    def __post_init__(self) -> None:
        if not (np.isfinite(self.t_s) and np.isfinite(self.duration_s)):
            raise ValueError("czas nuty musi byc liczba")
        if not 0 <= self.midi_note <= 127 or not 1 <= self.velocity <= 127:
            raise ValueError("nuta poza zakresem MIDI")


@dataclass(frozen=True, slots=True)
class Key:
    """Tonacja: dzwiek podstawowy (0 = C) i tryb."""

    tonic: int
    minor: bool

    @property
    def name(self) -> str:
        """Po polsku: wielka litera w dur, mala w moll, `H` zamiast angielskiego `B`."""
        note = NOTE_NAMES[self.tonic].replace("#", "is")
        return f"{note.lower()}-moll" if self.minor else f"{note}-dur"


@dataclass(frozen=True, slots=True)
class Phrase:
    """Nuty jednej frazy; pierwsza zaczyna sie w chwili 0."""

    name: str
    notes: tuple[PlayedNote, ...]

    @classmethod
    def from_notes(cls, name: str, notes: Iterable[PlayedNote]) -> Phrase:
        """Uporzadkuj nuty i przesun poczatek do zera; za dluga fraze przytnij."""
        if not re.fullmatch(r"[\w-]{1,40}", name):
            raise ValueError("nazwa frazy moze miec tylko litery, cyfry, _ i - (do 40 znakow)")
        ordered = sorted(notes, key=lambda n: (n.t_s, n.midi_note))
        if not ordered:
            raise ValueError("nie slysze zadnych dzwiekow, zagraj glosniej albo blizej mikrofonu")
        start = ordered[0].t_s
        kept = [replace(n, t_s=n.t_s - start) for n in ordered if n.t_s - start < MAX_PHRASE_S]
        return cls(name=name, notes=tuple(kept))

    # -- muzyka ------------------------------------------------------------
    @property
    def duration_s(self) -> float:
        return max(n.t_s + n.duration_s for n in self.notes)

    def strokes(self) -> list[tuple[PlayedNote, ...]]:
        """Uderzenia: dzwieki zagrane razem licza sie jako jedno."""
        out: list[list[PlayedNote]] = []
        for n in self.notes:
            if out and n.t_s - out[-1][0].t_s <= CHORD_S:
                out[-1].append(n)
            else:
                out.append([n])
        return [tuple(s) for s in out]

    def key(self) -> Key:
        """Najbardziej prawdopodobna tonacja; dluzsze i glosniejsze dzwieki waza wiecej."""
        weight = np.zeros(12)
        for n in self.notes:
            weight[n.midi_note % 12] += min(n.duration_s, 2.0) * n.velocity
        # Ostatni bas zwykle jest dzwiekiem podstawowym.
        weight[min(self.strokes()[-1], key=lambda n: n.midi_note).midi_note % 12] *= 1.3
        scores = [
            (float(np.dot(weight, _z(np.roll(profile, tonic)))), tonic, minor)
            for minor, profile in ((False, _MAJOR), (True, _MINOR))
            for tonic in range(12)
        ]
        _, tonic, minor = max(scores)
        return Key(tonic=tonic, minor=minor)

    def step_s(self, slots: int) -> float:
        """Dlugosc jednego pola siatki, na ktorej uderzenia leza najrowniej.

        Szukamy podzialu, w ktorym cala fraza sie miesci i zajmuje co najmniej
        pol siatki. Nie trzeba grac z metronomem.
        """
        times = np.array([s[0].t_s for s in self.strokes()])
        last = float(times[-1])
        if last <= 0:
            return 0.25
        candidates = last / np.arange(slots - 1, max(1, slots // 2 - 1) - 1, -1)
        best, best_cost = float(candidates[0]), float("inf")
        for step in candidates:
            position = times / step
            nearest = np.round(position)
            cost = float(np.mean(np.abs(position - nearest)))
            cost += 0.5 * (nearest.size - np.unique(nearest).size) / nearest.size
            if cost < best_cost - 0.01:  # przy remisie wygrywa drobniejsza siatka
                best, best_cost = float(step), cost
        return best

    def sonify_config(self, base: SonifyConfig, slots: int) -> SonifyConfig:
        """Ustawienia odpowiedzi: tonacja, rejestr i tempo tej frazy."""
        key = self.key()
        middle = float(np.median([n.midi_note for n in self.notes]))
        # Trzy oktawy skali maja miec srodek tam, gdzie gral muzyk.
        root = int(round((middle - 18 - key.tonic) / 12)) * 12 + key.tonic
        root = min(max(root, 24 + key.tonic), 60 + key.tonic)
        beat = self.step_s(slots)
        while beat < 0.3:
            beat *= 2
        while beat > 1.0:
            beat /= 2
        return replace(
            base,
            scale="pentatonic_minor" if key.minor else "pentatonic_major",
            root_midi=root,
            tempo_bpm=60.0 / beat,
        )

    # -- bodziec -----------------------------------------------------------
    def to_rhythm(self, slots: int) -> Rhythm:
        """Bodziec dla grzybni: pola, sila i dlugosc impulsow."""
        step = self.step_s(slots)
        loudest = max(n.velocity for n in self.notes)
        levels, tones = [0] * slots, [0] * slots
        for stroke in self.strokes():
            i = min(slots - 1, int(round(stroke[0].t_s / step)))
            loud = max(n.velocity for n in stroke) / loudest
            level = QUIETEST_LEVEL + round((MAX_LEVEL - QUIETEST_LEVEL) * loud)
            if level > levels[i]:
                levels[i] = level
                # w akordzie liczy sie dzwiek najglosniejszy, a przy remisie najwyzszy
                lead = max(stroke, key=lambda n: (n.velocity, n.midi_note))
                tones[i] = tone_level(lead.midi_note)
        return Rhythm(
            name=self.name,
            pattern=tuple(int(v > 0) for v in levels),
            levels=tuple(levels),
            tones=tuple(tones),
            phrase=self,
        )

    # -- zapis -------------------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "key": self.key().name,
            "notes": [
                [round(n.t_s, 3), round(n.duration_s, 3), n.midi_note, n.velocity]
                for n in self.notes
            ],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Phrase:
        return cls.from_notes(str(data["name"]), notes_from_rows(data["notes"]))

    def save(self, folder: str | Path) -> Path:
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{self.name}.json"
        path.write_text(json.dumps(self.to_dict(), ensure_ascii=False), encoding="utf-8")
        return path


def tone_level(midi_note: int) -> int:
    """Wysokosc jako dlugosc impulsu w dziewiatych czesciach: niski dzwiek = dlugi impuls."""
    part = float(np.clip((midi_note - LOW_NOTE) / (HIGH_NOTE - LOW_NOTE), 0.0, 1.0))
    return MAX_LEVEL - round((MAX_LEVEL - SHORTEST_TONE) * part)


def _z(profile: np.ndarray) -> np.ndarray:
    return (profile - profile.mean()) / profile.std()


def notes_from_rows(rows: Any) -> list[PlayedNote]:
    """Nuty z listy `[czas, dlugosc, numer MIDI, glosnosc]`, np. z przegladarki."""
    if not isinstance(rows, list) or len(rows) > 2000:
        raise ValueError("oczekiwano listy nut")
    out = []
    for row in rows:
        if not isinstance(row, list) or len(row) != 4:
            raise ValueError("nuta to cztery liczby: czas, dlugosc, wysokosc, glosnosc")
        try:
            t, duration, note, velocity = (float(v) for v in row)
            out.append(PlayedNote(t, min(max(duration, 0.05), 10.0), int(note), int(velocity)))
        except (TypeError, OverflowError) as exc:
            raise ValueError("nuta musi skladac sie z liczb") from exc
    return out


# ------------------------------------------------------------------- pliki ---
def read_wav(path: str | Path) -> tuple[np.ndarray, int]:
    """Nagranie z pliku WAV (16, 24 albo 32 bity) jako liczby od -1 do 1."""
    try:
        with wave.open(str(path), "rb") as fh:
            width, rate, channels = fh.getsampwidth(), fh.getframerate(), fh.getnchannels()
            raw = fh.readframes(min(fh.getnframes(), int(rate * 2 * MAX_PHRASE_S)))
    except (wave.Error, EOFError) as exc:
        raise ValueError(f"{path}: to nie jest zwykly plik WAV ({exc})") from exc
    if width == 3:
        padded = np.zeros((len(raw) // 3, 4), dtype=np.uint8)
        padded[:, 1:] = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3)
        x = padded.reshape(-1).view("<i4") / 2.0**31
    elif width in (2, 4):
        x = np.frombuffer(raw, dtype=f"<i{width}") / 2.0 ** (8 * width - 1)
    else:
        raise ValueError(f"{path}: obsluguje WAV 16, 24 i 32 bity, a ten ma {8 * width}")
    return x.reshape(-1, channels).mean(axis=1), rate


def read_midi(path: str | Path) -> list[PlayedNote]:
    """Nuty z pliku MIDI, bez perkusji."""
    import mido

    try:
        messages = list(mido.MidiFile(str(path)))
    except (OSError, EOFError, ValueError, KeyError, IndexError) as exc:
        raise ValueError(f"{path}: nie umiem odczytac tego pliku MIDI ({exc})") from exc
    collector = NoteCollector()
    now = 0.0
    for message in messages:
        now += message.time
        if getattr(message, "channel", None) != 9:
            collector.feed(message, now)
    return collector.finish(now)


class NoteCollector:
    """Sklada wiadomosci MIDI (nacisniecie, puszczenie klawisza) w nuty."""

    def __init__(self) -> None:
        self.notes: list[PlayedNote] = []
        self._held: dict[int, tuple[float, int]] = {}
        self.last_event_s: float | None = None

    def feed(self, message: Any, now_s: float) -> None:
        if message.type not in ("note_on", "note_off"):
            return
        self.last_event_s = now_s
        self._release(message.note, now_s)
        # wiele klawiatur puszczenie klawisza wysyla jako note_on z glosnoscia 0
        if message.type == "note_on" and message.velocity > 0:
            self._held[message.note] = (now_s, message.velocity)

    def _release(self, note: int, now_s: float) -> None:
        if note in self._held:
            start, velocity = self._held.pop(note)
            self.notes.append(PlayedNote(start, max(0.05, now_s - start), note, velocity))

    @property
    def idle(self) -> bool:
        """Zaden klawisz nie jest wcisniety."""
        return not self._held

    def finish(self, now_s: float) -> list[PlayedNote]:
        for note in list(self._held):
            self._release(note, now_s)
        return sorted(self.notes, key=lambda n: n.t_s)


def safe_name(text: str) -> str:
    """Nazwa frazy z nazwy pliku."""
    return re.sub(r"[^\w-]+", "-", text).strip("-")[:40] or "fraza"


def load_phrase(path: str | Path) -> Phrase:
    """Fraza z pliku: `.json` (zapisana wczesniej), `.mid` albo `.wav`."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".json":
        try:
            return Phrase.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"{path}: to nie jest zapisana fraza ({exc})") from exc
    name = safe_name(path.stem)
    if suffix in (".mid", ".midi"):
        return Phrase.from_notes(name, read_midi(path))
    if suffix == ".wav":
        from .transcribe import transcribe

        return Phrase.from_notes(name, transcribe(*read_wav(path)))
    raise ValueError(f"{path}: znam pliki .wav, .mid i .json (telefon nagrywa m4a: wgraj w panelu)")


def load_repertoire(folder: str | Path) -> tuple[Phrase, ...]:
    """Wszystkie frazy z katalogu, alfabetycznie. Z nich wybiera AI."""
    folder = Path(folder)
    if not folder.is_dir():
        raise ValueError(f"nie ma katalogu z frazami {folder}")
    paths = sorted(p for p in folder.iterdir() if p.suffix.lower() in {".json", ".mid", ".wav"})
    phrases: dict[str, Phrase] = {}
    for path in paths:
        if path.suffix.lower() == ".wav" and path.with_suffix(".json").exists():
            continue  # nagranie, z ktorego powstala zapisana juz fraza
        phrase = load_phrase(path)
        if phrase.name in phrases:
            raise ValueError(f"w {folder} sa dwie frazy o nazwie {phrase.name!r}")
        phrases[phrase.name] = phrase
    return tuple(phrases.values())


def repertoire_rhythms(phrases: Sequence[Phrase], slots: int) -> tuple[Rhythm, ...]:
    return tuple(p.to_rhythm(slots) for p in phrases)
