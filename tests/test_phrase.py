"""Muzyka z gitary i pianina: rozpoznawanie, bodziec dla grzybni i odpowiedz."""

from __future__ import annotations

import wave
from collections.abc import Iterator, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import mido
import numpy as np
import pytest

from mycelial_orchestra import live
from mycelial_orchestra.ai.selector import RhythmSelector, TurnPlan
from mycelial_orchestra.cli import main
from mycelial_orchestra.config import SonifyConfig, StimulusConfig, default_config
from mycelial_orchestra.devices.simulator import SimulatedMycelium
from mycelial_orchestra.experiment import ExperimentRunner
from mycelial_orchestra.instruments import PhraseBook, PhraseCapture, cut_phrase, hear_midi
from mycelial_orchestra.phrase import (
    Key,
    Phrase,
    PlayedNote,
    load_phrase,
    load_repertoire,
    notes_from_rows,
    tone_level,
)
from mycelial_orchestra.recording import load_session
from mycelial_orchestra.rhythms import Rhythm, library
from mycelial_orchestra.sonify import PLAYER_CHANNEL, Note, scale_notes
from mycelial_orchestra.transcribe import ANALYSIS_RATE_HZ as RATE
from mycelial_orchestra.transcribe import find_onsets, transcribe

A_MINOR = [57, 60, 64, 69, 67, 64, 62, 60, 59, 57]


def _pluck(midi: int, seconds: float, rng: np.random.Generator) -> np.ndarray:
    """Szarpnieta struna: algorytm Karplusa-Stronga."""
    period = int(round(RATE / (440 * 2 ** ((midi - 69) / 12))))
    line = rng.uniform(-1, 1, period)
    out = np.empty(int(seconds * RATE))
    for start in range(0, out.size, period):
        part = out[start : start + period]
        part[:] = line[: part.size]
        line = 0.498 * (line + np.roll(line, 1))
    return out


def _hammer(midi: int, seconds: float, _rng: np.random.Generator) -> np.ndarray:
    """Cos w rodzaju pianina: gasnace harmoniczne, wyzsze gasna szybciej."""
    t = np.arange(int(seconds * RATE)) / RATE
    f0 = 440 * 2 ** ((midi - 69) / 12)
    tone = sum(
        np.sin(2 * np.pi * f0 * k * t) * np.exp(-t * (1.5 + k)) / k**1.2
        for k in range(1, 9)
        if f0 * k < RATE / 2
    )
    return np.asarray(tone) * np.minimum(1.0, t / 0.003)


def _record(
    notes: Sequence[tuple[float, int, float]], instrument: Any = _pluck, *, noise: float = 1e-3
) -> np.ndarray:
    rng = np.random.default_rng(3)
    audio = np.zeros(int((notes[-1][0] + 2.0) * RATE))
    for t, midi, loud in notes:
        tone = instrument(midi, 0.8, rng) * loud * 0.3
        tone[-1000:] *= np.linspace(1, 0, 1000)  # urwany dzwiek trzasnalby jak uderzenie
        start = int(t * RATE)
        audio[start : start + tone.size] += tone[: audio.size - start]
    return audio + rng.normal(0.0, noise, audio.size)


def _phrase(times: Sequence[float], pitches: Sequence[int], name: str = "riff") -> Phrase:
    pairs = zip(times, pitches, strict=True)
    return Phrase.from_notes(name, [PlayedNote(t, 0.3, p, 90) for t, p in pairs])


def _write_wav(path: Path, audio: np.ndarray, *, width: int = 2, channels: int = 1) -> Path:
    whole = np.repeat((audio * (2 ** (8 * width - 1) - 1)).astype("<i4"), channels)
    raw = whole.view(np.uint8).reshape(-1, 4)[:, :width].tobytes()
    with wave.open(str(path), "wb") as fh:
        fh.setnchannels(channels)
        fh.setsampwidth(width)
        fh.setframerate(RATE)
        fh.writeframes(raw)
    return path


# ---------------------------------------------------------- rozpoznawanie ---
@pytest.mark.parametrize("instrument", [_pluck, _hammer])
def test_melodia_z_nagrania(instrument: Any) -> None:
    times = [0.3 + 0.35 * i for i in range(len(A_MINOR))]
    audio = _record([(t, m, 1.0) for t, m in zip(times, A_MINOR, strict=True)], instrument)
    onsets = find_onsets(audio)
    assert len(onsets) == len(times)
    assert np.allclose(onsets, times, atol=0.03)
    phrase = Phrase.from_notes("a", transcribe(audio, RATE))
    strongest = [max(s, key=lambda n: n.velocity).midi_note for s in phrase.strokes()]
    assert sum(a == b for a, b in zip(strongest, A_MINOR, strict=True)) >= 9
    assert phrase.key() == Key(tonic=9, minor=True)


def test_bicie_po_strunach_to_jedno_uderzenie() -> None:
    notes = [
        (0.2 + 0.6 * i + 0.008 * k, p, 1.0) for i in range(4) for k, p in enumerate((40, 47, 52))
    ]
    phrase = Phrase.from_notes("a", transcribe(_record(notes), RATE))
    assert len(phrase.strokes()) == 4


def test_glosne_i_ciche_uderzenia_sie_roznia() -> None:
    notes = [(0.2 + 0.5 * i, 57, 1.0 if i % 2 == 0 else 0.25) for i in range(6)]
    rhythm = Phrase.from_notes("a", transcribe(_record(notes), RATE)).to_rhythm(32)
    levels = [v for v in rhythm.levels if v]
    assert len(levels) == 6
    assert min(levels[::2]) > max(levels[1::2])


@pytest.mark.parametrize("scale", [0.0, 1e-4])
def test_cisza_to_brak_nut(scale: float) -> None:
    audio = np.random.default_rng(1).normal(0.0, 1.0, RATE) * scale
    assert transcribe(audio, RATE) == []
    with pytest.raises(ValueError, match="nie slysze"):
        Phrase.from_notes("a", [])


def test_inna_czestotliwosc_i_stereo_daja_to_samo() -> None:
    audio = _record([(0.2, 57, 1.0), (0.7, 64, 1.0)], _hammer)
    twice = np.repeat(audio, 2)
    stereo = np.stack([twice, twice], axis=1)
    assert [n.midi_note for n in transcribe(stereo, 2 * RATE)][:1] == [57]


# ----------------------------------------------------------------- fraza ---
def test_siatka_znajduje_tempo_bez_metronomu() -> None:
    rng = np.random.default_rng(2)
    beats = np.array([0, 2, 3, 4, 6, 8, 10, 11, 12, 14, 16, 20, 24])
    times = beats * 0.21 + rng.normal(0.0, 0.012, beats.size)
    rhythm = _phrase(times, [60] * beats.size).to_rhythm(32)
    assert np.flatnonzero(rhythm.pattern).tolist() == beats.tolist()


def test_szybka_i_wolna_wersja_to_ten_sam_rytm() -> None:
    times = np.array([0, 1, 1.5, 2, 3, 3.5, 4, 6])
    slow, fast = (_phrase(times * k, [60] * 8).to_rhythm(32) for k in (0.8, 0.4))
    assert slow.pattern == fast.pattern


def test_wysokosc_zmienia_dlugosc_impulsu() -> None:
    low, high = _phrase([0, 1], [40, 64]).to_rhythm(32), _phrase([0, 1], [64, 88]).to_rhythm(32)
    assert low.pattern == high.pattern
    assert low.tones != high.tones
    assert (tone_level(20), tone_level(40), tone_level(88), tone_level(110)) == (9, 9, 3, 3)


@pytest.mark.parametrize("tonic", range(12))
@pytest.mark.parametrize("minor", [False, True])
def test_tonacja(tonic: int, minor: bool) -> None:
    steps = [0, 3, 7, 12, 8, 5, 3, 2, 0] if minor else [0, 4, 7, 12, 9, 5, 4, 2, 0]
    phrase = _phrase(np.arange(9) * 0.3, [48 + tonic + s for s in steps])
    assert phrase.key() == Key(tonic, minor)


def test_nazwy_tonacji_po_polsku() -> None:
    assert [Key(9, True).name, Key(6, True).name, Key(11, False).name] == [
        "a-moll",
        "fis-moll",
        "H-dur",
    ]


def test_jedno_uderzenie_tez_jest_fraza() -> None:
    rhythm = _phrase([0.0], [60]).to_rhythm(32)
    assert rhythm.n_onsets == 1
    assert _phrase([0.0], [60]).sonify_config(SonifyConfig(), 32).tempo_bpm > 0


def test_fraza_miesci_sie_w_limitach_bodzca() -> None:
    """Nawet najgestsza muzyka nie moze dac wiecej napiecia ani dluzszych impulsow."""
    base = StimulusConfig()
    music = base.for_music()
    assert music.pattern_duration_s == pytest.approx(base.pattern_duration_s)
    assert music.amplitude_v == base.amplitude_v
    assert 2 * music.pulse_ms / 1000 / music.slot_s < 0.10
    assert 2 * 8 * 2 * music.pulse_ms / 1000 <= music.slot_s
    rhythm = _phrase(np.arange(32) * 0.1, [40] * 32).to_rhythm(music.slots)
    assert max(rhythm.levels) <= 9
    assert max(rhythm.tones) <= 9
    with pytest.raises(ValueError, match="sila"):
        replace(rhythm, levels=(10,) * 32)
    with pytest.raises(ValueError, match="sila"):
        Rhythm("a", (1, 0), levels=(9, 9))


def test_zapis_i_odczyt(tmp_path: Path) -> None:
    phrase = _phrase([0, 0.5, 1.0], [57, 60, 64], "moj-riff")
    again = load_phrase(phrase.save(tmp_path))
    assert again.to_rhythm(32) == phrase.to_rhythm(32)
    with pytest.raises(ValueError, match="nazwa"):
        _phrase([0], [60], "../../zle")
    (tmp_path / "zly.json").write_text("{}")
    with pytest.raises(ValueError, match="nie jest zapisana fraza"):
        load_phrase(tmp_path / "zly.json")


@pytest.mark.parametrize(("width", "channels"), [(2, 1), (3, 2), (4, 1)])
def test_pliki_wav(tmp_path: Path, width: int, channels: int) -> None:
    audio = _record([(0.2, 57, 1.0), (0.7, 64, 1.0), (1.2, 57, 1.0)], _hammer)
    path = _write_wav(tmp_path / "Mój riff 1.wav", audio, width=width, channels=channels)
    phrase = load_phrase(path)
    assert phrase.name == "Mój-riff-1"
    assert len(phrase.strokes()) == 3


def test_plik_midi_bez_perkusji(tmp_path: Path) -> None:
    midi = mido.MidiFile(ticks_per_beat=480)
    track = mido.MidiTrack()
    midi.tracks.append(track)
    for note, channel in ((60, 0), (36, 9), (64, 0)):
        track.append(mido.Message("note_on", note=note, velocity=80, channel=channel, time=0))
        track.append(mido.Message("note_on", note=note, velocity=0, channel=channel, time=480))
    midi.save(str(tmp_path / "a.mid"))
    notes = load_phrase(tmp_path / "a.mid").notes
    assert [(n.midi_note, n.t_s, n.duration_s) for n in notes] == [(60, 0.0, 0.5), (64, 1.0, 0.5)]


@pytest.mark.parametrize(
    "rows", ["x", [[1, 2, 3]], [[0, 1, 200, 80]], [["a", 1, 60, 80]], [[float("nan"), 1, 60, 80]]]
)
def test_zle_nuty_z_przegladarki(rows: Any) -> None:
    with pytest.raises(ValueError):
        notes_from_rows(rows)


# ------------------------------------------------------------- instrumenty ---
def _chunks(audio: np.ndarray) -> Iterator[np.ndarray]:
    yield from (audio[i : i + 1024] for i in range(0, audio.size, 1024))


def test_mikrofon_wycina_fraze_z_ciszy() -> None:
    music = _record([(0.0, 57, 1.0), (0.5, 60, 0.6), (1.4, 64, 0.8)])
    quiet = np.random.default_rng(1).normal(0.0, 1e-3, 5 * RATE)
    audio = cut_phrase(_chunks(np.concatenate([quiet[: 2 * RATE], music, quiet])), RATE)
    assert 3.0 < audio.size / RATE < 6.0  # bez pieciu sekund ciszy na koncu
    assert len(Phrase.from_notes("a", transcribe(audio, RATE)).strokes()) == 3
    with pytest.raises(ValueError, match="nic nie slysze"):
        cut_phrase(_chunks(quiet), RATE)


class _Piano:
    """Udaje port MIDI z wlasnym zegarem."""

    def __init__(self, events: list[tuple[float, str, int, int]]) -> None:
        self.now = 0.0
        self.events = events

    def iter_pending(self) -> Iterator[mido.Message]:
        while self.events and self.events[0][0] <= self.now:
            _, kind, note, velocity = self.events.pop(0)
            yield mido.Message(kind, note=note, velocity=velocity)

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def test_pianino_midi_konczy_fraze_po_ciszy() -> None:
    piano = _Piano(
        [
            (0.0, "note_on", 50, 90),  # zagrane przed pytaniem
            (1.0, "note_on", 60, 90),
            (1.5, "note_on", 60, 0),  # puszczenie klawisza jako glosnosc 0
            (2.0, "note_on", 64, 40),
            (5.0, "note_off", 64, 0),  # trzymany klawisz to nie cisza
            (9.0, "note_on", 67, 90),  # juz nastepna fraza
        ]
    )
    notes, audio = hear_midi(piano, clock=lambda: piano.now, sleep=piano.sleep)
    assert audio is None
    assert [(n.midi_note, n.velocity) for n in notes] == [(60, 90), (64, 40)]
    assert notes[1].duration_s == pytest.approx(3.0, abs=0.01)
    assert piano.now == pytest.approx(7.0, abs=0.01)


def test_w_terminalu_mozna_powtorzyc_fraze(tmp_path: Path) -> None:
    selector = RhythmSelector([r.tiled(32) for r in library(size=6, seed=1)])
    book = PhraseBook(selector, slots=32, folder=tmp_path / "frazy")
    takes = iter([[PlayedNote(0, 1, 60, 90)], [PlayedNote(0, 1, 64, 90), PlayedNote(1, 1, 67, 90)]])
    answers = iter(["p", ""])
    capture = PhraseCapture(
        book,
        lambda: (next(takes), np.zeros(100)),
        ask=lambda _prompt: next(answers),
        say=lambda _text: None,
    )
    assert capture(8).n_onsets == 2
    assert [p.name for p in book.phrases()] == ["fraza-02"]  # odrzucona nie trafia do repertuaru
    assert (tmp_path / "frazy" / "fraza-02.wav").exists()
    again = PhraseBook(selector, slots=32, folder=tmp_path / "frazy")
    assert [p.name for p in again.phrases()] == ["fraza-02"]
    assert again.new_name() == "fraza-03"


def test_nieudane_nagranie_nie_konczy_grania() -> None:
    selector = RhythmSelector([r.tiled(32) for r in library(size=6, seed=1)])
    results: Iterator[Any] = iter([ValueError("nic nie slysze"), _phrase([0, 1], [60, 64])])
    said: list[str] = []

    def capture(_slots: int) -> Rhythm:
        result = next(results)
        if isinstance(result, Exception):
            raise result
        return result.to_rhythm(32)

    source = live.KeyboardInput(
        selector, slots=32, ask=lambda _p: "", capture=capture, say=said.append
    )
    plan = None
    for _ in range(2000):
        if (plan := source()) is not None:
            break
        live.time.sleep(0.001)
    assert plan is not None and plan.kind == "human"
    assert plan.rhythm.phrase is not None
    assert "nic nie slysze" in said[0]


# ---------------------------------------------------------------- AI i tura ---
def test_ai_wybiera_z_fraz_muzyka() -> None:
    selector = RhythmSelector([r.tiled(32) for r in library(size=6, seed=1)])
    book = PhraseBook(selector, slots=32)
    for i in range(2):
        book.add(_phrase([0, 1 + i], [60, 64], f"riff-{i}"))
    ready = {selector.ask_ai(0).rhythm.name for _ in range(40)}
    assert not ready <= {"riff-0", "riff-1"}  # dwie frazy to za maly wybor
    book.add(_phrase([0, 1, 2, 5], [60, 64, 65, 67], "riff-2"))
    book.add(_phrase([0, 1, 2, 5], [60, 64, 65, 67], "riff-2"))
    assert len(book.phrases()) == 3
    plans = [selector.next_turn() for _ in range(30)]
    names = {p.rhythm.name for p in plans if p.kind != "silence"}
    assert names == {"riff-0", "riff-1", "riff-2"}


def test_odpowiedz_brzmi_w_tonacji_i_tempie_frazy() -> None:
    cfg = default_config()
    cfg = replace(cfg, stimulus=cfg.stimulus.for_music())
    phrase = _phrase(np.arange(10) * 0.4, [m + 1 for m in A_MINOR])  # b-moll
    played: list[list[Note]] = []

    class Out:
        def play(self, notes: Sequence[Note]) -> None:
            played.append(list(notes))

        def advance(self, seconds: float) -> None: ...

        def close(self) -> None: ...

    with SimulatedMycelium(cfg, seed=3) as device:
        runner = ExperimentRunner(cfg, device, listeners=[live.LivePlayer(cfg, [Out()])])
        rhythm = phrase.to_rhythm(cfg.stimulus.slots)
        runner.run_turn(TurnPlan(index=0, rhythm=rhythm, agent="human", kind="human"))
    answer = max(played, key=len)
    mine = [n for n in answer if n.channel == PLAYER_CHANNEL]
    fungus = [n for n in answer if n.channel != PLAYER_CHANNEL]
    assert [n.midi_note for n in mine] == [n.midi_note for n in phrase.notes]
    assert fungus and min(n.t_s for n in fungus) >= phrase.duration_s
    sound = phrase.sonify_config(cfg.sonify, 32)
    in_key = {m % 12 for m in scale_notes("pentatonic_minor", sound.root_midi)}
    assert {n.midi_note % 12 for n in fungus} <= in_key  # kazdy instrument w swoim rejestrze
    assert sound.root_midi % 12 == 10
    half_beat = 30.0 / sound.tempo_bpm
    start = min(n.t_s for n in fungus)
    steps = [(n.t_s - start) / half_beat for n in fungus]
    assert np.allclose(steps, np.round(steps), atol=1e-6)


def test_ciche_granie_to_slabsza_odpowiedz_symulatora() -> None:
    def excitation(rhythm: Rhythm) -> float:
        cfg = default_config()
        with SimulatedMycelium(cfg, seed=5) as device:
            device.stimulate(rhythm, cfg.stimulus.for_music())
            return sum(s.excitation for s in device._states)

    loud = Rhythm("a", (1, 0) * 16)
    assert excitation(replace(loud, levels=(4, 0) * 16)) < 0.6 * excitation(loud)


# --------------------------------------------------------------- polecenia ---
def test_repertuar_od_nagrania_do_eksperymentu(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source, saved, out = tmp_path / "nagrania", tmp_path / "frazy", tmp_path / "sesja"
    source.mkdir()
    for i, step in enumerate((0.25, 0.4, 0.6)):
        audio = _record([(0.2 + step * k, A_MINOR[k + i], 1.0) for k in range(5 + i)])
        _write_wav(source / f"riff{i}.wav", audio)
    files = [str(p) for p in sorted(source.iterdir())]
    listen = tmp_path / "odsluch"
    assert main(["phrase", *files, "--save", str(saved), "--listen", str(listen)]) == 0
    assert "tonacja" in capsys.readouterr().out
    assert len(list(listen.glob("*.wav"))) == 3
    assert len(load_repertoire(saved)) == 3

    command = ["run", "--simulate", "--phrases", str(saved), "--turns", "6", "--out", str(out)]
    assert main(command) == 0
    turns = load_session(out).turns
    assert {t.rhythm_name for t in turns if t.agent != "none"} <= {"riff0", "riff1", "riff2"}
    assert all(len(t.levels) == 32 for t in turns if t.agent != "none")
    assert main([*command, "--resume"]) == 0  # wznowienie odtwarza te same wybory
    assert main(["report", str(out), "--permutations", "50"]) == 0


def test_granie_fraz_i_wznowienie(tmp_path: Path) -> None:
    saved, out = tmp_path / "frazy", tmp_path / "live"
    _phrase([0, 0.5, 1.0], [57, 60, 64], "Riff").save(saved)
    command = ["play", "--simulate", "--phrases", str(saved), "--out", str(out)]
    assert main([*command, "--rhythms", "Riff,x..x..x."]) == 0
    assert main([*command, "--rhythms", "riff", "--resume"]) == 0
    turns = load_session(out).turns
    assert [t.rhythm_name for t in turns] == ["Riff", "wlasny-x..x..x.", "Riff"]
    assert turns[0].levels and not turns[1].levels
    assert turns[1].pattern == "x..x..x." * 4
    assert (out / "frazy" / "Riff.json").exists()


def test_bledy_sa_zrozumiale(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "a.m4a").write_bytes(b"x")
    (tmp_path / "b.wav").write_bytes(b"to nie wav")
    (tmp_path / "c.mid").write_bytes(b"to nie midi")
    for name, words in (("a.m4a", "wgraj w panelu"), ("b.wav", "WAV"), ("c.mid", "MIDI")):
        assert main(["phrase", str(tmp_path / name)]) == 1
        assert words in capsys.readouterr().err
    assert main(["run", "--simulate", "--phrases", str(tmp_path / "nie-ma")]) == 1
    assert "nie ma katalogu" in capsys.readouterr().err
