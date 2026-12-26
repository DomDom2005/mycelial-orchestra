"""Sonifikacja: zamiana napiecia grzybni na muzyke.

Dwie drogi wyjscia:

* MIDI (`to_midi`) - plik do wgrania w dowolny program muzyczny; kazdy kanal
  pomiarowy dostaje osobny kanal MIDI,
* WAV (`to_wav`) - gotowy dzwiek, syntezowany tu na miejscu, bez zadnego
  zewnetrznego syntezatora.

Zasada mapowania jest jedna i ta sama w obu przypadkach:

* powolny poziom sygnalu wyznacza wysokosc dzwieku (stopien skali),
* skok napiecia zaczyna nute, a jego amplituda ustala glosnosc,
* czas jest przyspieszony `speedup` razy, bo grzybnia gra bardzo wolno,
* kazde pudelko gra na swoim instrumencie i w jego rejestrze (`orchestra.py`).

Kontrole (zabita grzybnia, samo podloze) tez da sie zagrac. Sluzy to do
slepego testu: sluchacz ma zgadnac, ktore nagranie jest od zywej grzybni.
"""

from __future__ import annotations

import math
import struct
import wave
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from .analysis import find_spikes, lowpass, sequence_for_sonification
from .config import SonifyConfig
from .orchestra import DEFAULT_VOLUME, INSTRUMENTS, OCTAVES, Orchestra, Seat, tone
from .recording import Session
from .rhythms import Rhythm

if TYPE_CHECKING:
    from .phrase import Phrase

#: Kanal MIDI, na ktorym brzmi to, co zagral muzyk.
PLAYER_CHANNEL = 15

SCALES: dict[str, tuple[int, ...]] = {
    "pentatonic_minor": (0, 3, 5, 7, 10),
    "pentatonic_major": (0, 2, 4, 7, 9),
    "dorian": (0, 2, 3, 5, 7, 9, 10),
    "aeolian": (0, 2, 3, 5, 7, 8, 10),
    "whole_tone": (0, 2, 4, 6, 8, 10),
    "chromatic": tuple(range(12)),
}


@dataclass(frozen=True, slots=True)
class Note:
    """Jedna nuta: czas w sekundach nagrania wyjsciowego."""

    t_s: float
    duration_s: float
    midi_note: int
    velocity: int
    channel: int
    source: str
    #: nazwa z `INSTRUMENTS`; pusta = proste brzmienie bez instrumentu
    instrument: str = ""
    #: glosnosc pudelka z orkiestry (0-1); osobno od sily samej nuty
    gain: float = 1.0

    @property
    def loudness(self) -> int:
        """Sila nuty dla MIDI, razem z glosnoscia pudelka; 0 = nie graj."""
        return max(1, round(self.velocity * self.gain)) if self.gain > 0 else 0

    @property
    def frequency_hz(self) -> float:
        return 440.0 * 2.0 ** ((self.midi_note - 69) / 12.0)


def scale_notes(scale: str, root_midi: int, octaves: int = 3) -> list[int]:
    """Lista nut skali w kilku oktawach, rosnaco."""
    if scale not in SCALES:
        raise ValueError(f"nieznana skala: {scale!r} (dostepne: {', '.join(sorted(SCALES))})")
    steps = SCALES[scale]
    out: list[int] = []
    for octave in range(octaves):
        out.extend(root_midi + 12 * octave + s for s in steps)
    return [n for n in out if 0 <= n <= 127]


def _pool(cfg: SonifyConfig, seat: Seat | None) -> list[int]:
    """Nuty do wyboru: trzy oktawy skali albo rejestr instrumentu."""
    if seat is None:
        return scale_notes(cfg.scale, cfg.root_midi)
    return scale_notes(cfg.scale, seat.sound.tuned(cfg).root_midi, OCTAVES)


def voice_channel(position: int, cfg: SonifyConfig) -> int:
    """Kanal MIDI pudelka; 9 pomijamy, bo to perkusja, a 15 nalezy do muzyka."""
    channel = position % min(cfg.channel_voices, PLAYER_CHANNEL - 1)
    return channel if channel < 9 else channel + 1


def signal_to_notes(
    x: np.ndarray,
    sample_rate_hz: float,
    *,
    cfg: SonifyConfig | None = None,
    channel: int = 0,
    source: str = "ch",
    min_notes_from_level: bool = True,
    seat: Seat | None = None,
) -> list[Note]:
    """Zamien jeden kanal na liste nut.

    Skoki napiecia daja nuty akcentowane. Jesli skokow nie ma (np. samo
    podloze), to przy `min_notes_from_level=True` sygnal i tak gra, tyle ze
    cicho i rowno - dzieki temu slepy test ma sens.

    `seat` to miejsce w orkiestrze: nuty dostaja jego instrument, rejestr i glosnosc.
    """
    cfg = cfg or SonifyConfig()
    if x.size == 0:
        return []
    notes_pool = _pool(cfg, seat)
    sound = {} if seat is None else {"instrument": seat.instrument, "gain": seat.gain}
    level = lowpass(x, sample_rate_hz, cutoff_hz=min(0.01, sample_rate_hz / 4))
    finite = level[np.isfinite(level)]
    if finite.size:
        lo, hi = float(np.quantile(finite, 0.02)), float(np.quantile(finite, 0.98))
    else:
        lo, hi = -1.0, 1.0
    span = max(hi - lo, 1e-9)

    def pitch_at(idx: int) -> int:
        value = float(level[min(idx, level.size - 1)])
        frac = float(np.clip((value - lo) / span, 0.0, 1.0))
        return notes_pool[int(round(frac * (len(notes_pool) - 1)))]

    out: list[Note] = []
    spikes = find_spikes(x, sample_rate_hz, threshold_sigma=2.5, min_duration_s=10.0)
    for sp in spikes:
        t_out = sp.start_idx / sample_rate_hz / cfg.speedup
        dur = max(0.15, sp.duration_s / cfg.speedup)
        vel = int(np.clip(60 + 60 * min(1.0, abs(sp.amplitude_v) / 0.005), 20, 127))
        out.append(
            Note(
                t_s=t_out,
                duration_s=dur,
                midi_note=pitch_at(sp.peak_idx),
                velocity=vel,
                channel=channel,
                source=source,
                **sound,
            )
        )

    if min_notes_from_level:
        step_s = 60.0 / max(cfg.tempo_bpm, 1.0)
        total_out_s = x.size / sample_rate_hz / cfg.speedup
        n_steps = int(total_out_s / step_s)
        for k in range(n_steps):
            t_out = k * step_s
            idx = int(t_out * cfg.speedup * sample_rate_hz)
            if any(abs(n.t_s - t_out) < step_s * 0.5 for n in out):
                continue
            out.append(
                Note(
                    t_s=t_out,
                    duration_s=step_s * 0.9,
                    midi_note=pitch_at(idx),
                    velocity=38,
                    channel=channel,
                    source=source,
                    **sound,
                )
            )
    out.sort(key=lambda n: n.t_s)
    return out


def session_to_notes(
    session: Session,
    *,
    channels: Sequence[str] | None = None,
    cfg: SonifyConfig | None = None,
    only_live: bool = False,
    orchestra: Orchestra | None = None,
) -> list[Note]:
    """Zamien cala sesje na nuty; kazde pudelko gra na swoim instrumencie.

    Bez `orchestra` sklad pochodzi z sesji (`Orchestra.of_session`). Pudelko
    wymienione w `channels` slychac zawsze, nawet jesli w panelu bylo wyciszone.
    """
    cfg = cfg or session.config.sonify
    orchestra = orchestra or Orchestra.of_session(session)
    names = list(channels) if channels else list(session.channel_names)
    if only_live:
        names = [n for n in names if session.group_of(n) == "live"]
    notes: list[Note] = []
    for name in names:
        prepared = sequence_for_sonification(session, name)
        seat = orchestra.seat(name)
        if channels and seat.volume == 0:
            seat = replace(seat, volume=DEFAULT_VOLUME)
        notes.extend(
            signal_to_notes(
                prepared,
                session.sample_rate_hz,
                cfg=cfg,
                channel=voice_channel(session.channel_names.index(name), cfg),
                source=name,
                seat=seat,
            )
        )
    notes.sort(key=lambda n: n.t_s)
    return notes


def concert_notes(session: Session, *, cfg: SonifyConfig | None = None) -> list[Note]:
    """Sesja tak, jak brzmiala w panelu: do albumu i filmu.

    Gra zapisany sklad, razem z kontrolami, jesli ktos je wlaczyl. Starsza sesja
    skladu nie ma, wiec gra sama zywa grzybnia, bo tylko ja bylo wtedy slychac.
    """
    return session_to_notes(session, cfg=cfg, orchestra=Orchestra.as_heard(session))


def rhythm_to_notes(
    rhythm: Rhythm,
    *,
    slot_s: float = 5.0,
    repeats: int = 3,
    speedup: float = 30.0,
    midi_note: int = 37,
    channel: int = 9,
) -> list[Note]:
    """Rytm czlowieka jako sciezka perkusyjna, w tej samej skali czasu."""
    out = []
    for t in rhythm.onset_times_s(slot_s, repeats):
        out.append(
            Note(
                t_s=t / speedup,
                duration_s=0.1,
                midi_note=midi_note,
                velocity=100,
                channel=channel,
                source=f"rytm:{rhythm.name}",
            )
        )
    return out


def phrase_to_notes(phrase: Phrase, *, channel: int = PLAYER_CHANNEL) -> list[Note]:
    """Fraza muzyka tak, jak ja uslyszal program."""
    return [
        Note(n.t_s, n.duration_s, n.midi_note, n.velocity, channel, source=f"fraza:{phrase.name}")
        for n in phrase.notes
    ]


def snap_to_beat(notes: Sequence[Note], step_s: float) -> list[Note]:
    """Przesun poczatki nut na siatke; dwie takie same nuty naraz graja raz."""
    out: dict[tuple[int, int, int], Note] = {}
    for n in notes:
        slot = int(round(n.t_s / step_s))
        place = (slot, n.midi_note, n.channel)
        if place not in out or n.velocity > out[place].velocity:
            out[place] = replace(n, t_s=slot * step_s)
    return sorted(out.values(), key=lambda n: n.t_s)


class Programs:
    """Pilnuje, jakim brzmieniem MIDI gra kazdy kanal."""

    def __init__(self, cfg: SonifyConfig) -> None:
        self._default = cfg.program
        self._current: dict[int, int] = {}

    def change(self, note: Note) -> int | None:
        """Numer brzmienia, na ktore trzeba przelaczyc kanal przed ta nuta, albo None."""
        if note.channel == 9:  # perkusja nie ma brzmien do wyboru
            return None
        if note.instrument:
            wanted = INSTRUMENTS[note.instrument].program
        else:
            # muzyka oddajemy brzmieniem pianina
            wanted = 0 if note.channel == PLAYER_CHANNEL else self._default
        if self._current.get(note.channel) == wanted:
            return None
        self._current[note.channel] = wanted
        return wanted


def to_midi(
    notes: Sequence[Note],
    path: str | Path,
    *,
    cfg: SonifyConfig | None = None,
    ticks_per_beat: int = 480,
) -> Path:
    """Zapisz nuty do pliku MIDI."""
    import mido

    cfg = cfg or SonifyConfig()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    mid = mido.MidiFile(ticks_per_beat=ticks_per_beat)
    track = mido.MidiTrack()
    mid.tracks.append(track)
    tempo = mido.bpm2tempo(cfg.tempo_bpm)
    track.append(mido.MetaMessage("set_tempo", tempo=tempo, time=0))
    track.append(mido.MetaMessage("track_name", name="mycelial-orchestra", time=0))
    programs = Programs(cfg)

    def to_ticks(seconds: float) -> int:
        return int(round(mido.second2tick(max(0.0, seconds), ticks_per_beat, tempo)))

    events: list[tuple[float, int, Note]] = []  # (czas, typ, nuta)
    for n in notes:
        if n.loudness:
            events.append((n.t_s, 1, n))
            events.append((n.t_s + n.duration_s, 0, n))
    events.sort(key=lambda e: (e[0], e[1]))

    last_tick = 0
    for t_s, kind, n in events:
        note, vel, ch = n.midi_note, n.loudness if kind else 0, n.channel
        tick = to_ticks(t_s)
        delta = max(0, tick - last_tick)
        last_tick = tick
        change = programs.change(n) if kind else None
        if change is not None:
            track.append(mido.Message("program_change", program=change, channel=ch, time=delta))
            delta = 0
        msg = "note_on" if kind == 1 else "note_off"
        track.append(mido.Message(msg, note=note, velocity=vel, channel=ch, time=delta))
    mid.save(str(path))
    return path


def render_wav(
    notes: Sequence[Note],
    *,
    cfg: SonifyConfig | None = None,
    duration_s: float | None = None,
) -> np.ndarray:
    """Zsyntezuj dzwiek (mono, float -1..1). Prosty syntezator addytywny."""
    cfg = cfg or SonifyConfig()
    sr = cfg.sample_rate_hz
    notes = [n for n in notes if n.gain > 0]
    #: rowne nuty powtarzaja sie tysiace razy, wiec kazda skladamy raz
    tones: dict[tuple[str, int, int], np.ndarray] = {}
    if duration_s is None:
        duration_s = max((n.t_s + n.duration_s for n in notes), default=1.0) + 1.0
    total = int(max(1, round(duration_s * sr)))
    buf = np.zeros(total, dtype=float)

    for n in notes:
        start = int(round(n.t_s * sr))
        amp = (n.velocity / 127.0) ** 1.4 * 0.25 * n.gain
        if n.instrument:
            same = (n.instrument, n.midi_note, int(round(n.duration_s * 1000)))
            if same not in tones:
                if len(tones) >= 200:  # najwyzej kilkaset MB przy dlugich nutach
                    tones.clear()
                tones[same] = tone(INSTRUMENTS[n.instrument], n.frequency_hz, n.duration_s, sr)
            sound = tones[same][: max(0, total - start)]
            buf[start : start + sound.size] += amp * sound
            continue
        length = int(round(n.duration_s * sr))
        if length <= 0 or start >= total:
            continue
        length = min(length, total - start)
        t = np.arange(length) / sr
        # kanal 9 to w MIDI perkusja: numer nuty nie jest tam wysokoscia
        freq = 880.0 if n.channel == 9 else n.frequency_hz
        wave_ = (
            np.sin(2 * np.pi * freq * t)
            + 0.35 * np.sin(2 * np.pi * 2 * freq * t)
            + 0.15 * np.sin(2 * np.pi * 3 * freq * t + 0.5)
        )
        # gitara i pianino odzywaja sie od razu, grzybnia narasta lagodnie
        attack = max(1, min(length, sr // 200) if n.channel == PLAYER_CHANNEL else length * 2 // 25)
        release = max(1, int(0.6 * length))
        env = np.ones(length)
        env[:attack] = np.linspace(0.0, 1.0, attack)
        env[-release:] = np.linspace(1.0, 0.0, release) ** 1.5
        buf[start : start + length] += amp * wave_ * env

    peak = float(np.max(np.abs(buf))) if buf.size else 0.0
    if peak > 1e-9:
        buf = buf / max(peak, 1.0)
        buf = np.tanh(1.2 * buf) * 0.95
    return buf


def to_wav(
    notes: Sequence[Note],
    path: str | Path,
    *,
    cfg: SonifyConfig | None = None,
    duration_s: float | None = None,
) -> Path:
    """Zapisz dzwiek do pliku WAV (16 bitow, mono)."""
    cfg = cfg or SonifyConfig()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    audio = render_wav(notes, cfg=cfg, duration_s=duration_s)
    pcm = np.clip(audio, -1.0, 1.0)
    data = (pcm * 32767).astype("<i2")
    with wave.open(str(path), "wb") as fh:
        fh.setnchannels(1)
        fh.setsampwidth(2)
        fh.setframerate(cfg.sample_rate_hz)
        fh.writeframes(data.tobytes())
    return path


def live_frame(
    recent: np.ndarray,
    sample_rate_hz: float,
    *,
    cfg: SonifyConfig | None = None,
    seat: Seat | None = None,
) -> dict[str, float]:
    """Parametry dzwieku dla grania na zywo z ostatnich sekund sygnalu.

    Zwraca wartosci, ktore instrument moze przeslac dalej: wysokosc, glosnosc i
    jasnosc barwy. Uzywane przez `myco play`.
    """
    cfg = cfg or SonifyConfig()
    if recent.size == 0 or not np.isfinite(recent).any():
        return {"midi_note": float(cfg.root_midi), "velocity": 0.0, "brightness": 0.0}
    y = recent[np.isfinite(recent)]
    pool = _pool(cfg, seat)
    # Wychylenie liczymy wzgledem mediany i MAD, bo napiecie igiel ma staly
    # przesuw o wiele wiekszy niz sam sygnal grzybni.
    median = float(np.median(y))
    sigma = float(1.4826 * np.median(np.abs(y - median))) or float(np.std(y)) or 1e-9
    level = float(np.mean(y[-max(1, int(sample_rate_hz * 10)) :])) - median
    z = level / sigma
    frac = float(np.clip(0.5 + z / 8.0, 0.0, 1.0))
    return {
        "midi_note": float(pool[int(round(frac * (len(pool) - 1)))]),
        "velocity": float(np.clip(30.0 + 15.0 * abs(z), 0, 110)),
        "brightness": float(np.clip(abs(z) / 4.0, 0.0, 1.0)),
        "level_mv": level * 1000.0,
    }


def blind_test_pairs(session: Session, *, cfg: SonifyConfig | None = None) -> list[tuple[str, str]]:
    """Pary (kanal, grupa) do slepego testu; kolejnosc ustalona ziarnem sesji."""
    cfg = cfg or session.config.sonify
    rng = np.random.default_rng(abs(hash(session.meta.get("created_utc", ""))) % (2**32))
    names = list(session.channel_names)
    rng.shuffle(names)
    return [(n, session.group_of(n)) for n in names]


def estimate_output_duration_s(session: Session, cfg: SonifyConfig | None = None) -> float:
    """Ile bedzie trwal utwor po przyspieszeniu."""
    cfg = cfg or session.config.sonify
    if session.n_samples == 0:
        return 0.0
    seconds = session.n_samples / session.sample_rate_hz
    return float(seconds / max(cfg.speedup, 1e-9))


def describe_mapping(cfg: SonifyConfig | None = None) -> dict[str, object]:
    """Opis mapowania, zapisywany obok nagrania, zeby dalo sie je odtworzyc."""
    cfg = cfg or SonifyConfig()
    return {
        "przyspieszenie": cfg.speedup,
        "skala": cfg.scale,
        "nuta_podstawowa": cfg.root_midi,
        "tempo_bpm": cfg.tempo_bpm,
        "wysokosc": "powolny poziom sygnalu -> stopien skali",
        "glosnosc": "amplituda skoku napiecia",
        "dlugosc_nuty": "czas trwania skoku podzielony przez przyspieszenie",
        "oktawy": 3,
        "nuty_w_skali": len(scale_notes(cfg.scale, cfg.root_midi)),
        "czas_nuty_podstawowej_s": round(60.0 / max(cfg.tempo_bpm, 1.0), 3),
        "czestotliwosc_podstawowa_hz": round(440.0 * math.pow(2, (cfg.root_midi - 69) / 12), 2),
    }


def _pack_preview(audio: np.ndarray, n: int = 8) -> bytes:  # pragma: no cover - pomocnicze
    return struct.pack(f"<{n}h", *(int(v * 32767) for v in audio[:n]))
