"""Testy sonifikacji: nuty, MIDI, WAV."""

from __future__ import annotations

import wave
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from mycelial_orchestra import sonify
from mycelial_orchestra.config import SonifyConfig
from mycelial_orchestra.recording import Session
from mycelial_orchestra.rhythms import Rhythm


def _signal(n: int = 1200) -> np.ndarray:
    rng = np.random.default_rng(1)
    x = rng.normal(0, 2e-5, n)
    t = np.arange(n)
    for start in (200, 700):
        mask = t >= start
        rel = t[mask] - start
        x[mask] += 0.004 * (1 - np.exp(-rel / 5)) * np.exp(-rel / 80)
    return x


def test_skala_ma_rosnace_nuty_w_zakresie_midi() -> None:
    notes = sonify.scale_notes("pentatonic_minor", 48, octaves=3)
    assert notes == sorted(notes)
    assert all(0 <= n <= 127 for n in notes)
    assert len(notes) == 15
    with pytest.raises(ValueError, match="nieznana skala"):
        sonify.scale_notes("nieistniejaca", 48)


def test_sygnal_daje_nuty_w_skali() -> None:
    cfg = SonifyConfig(speedup=30.0)
    notes = sonify.signal_to_notes(_signal(), 1.0, cfg=cfg, source="live1")
    pool = set(sonify.scale_notes(cfg.scale, cfg.root_midi))
    assert notes
    assert all(n.midi_note in pool for n in notes)
    assert all(n.source == "live1" for n in notes)
    assert all(20 <= n.velocity <= 127 for n in notes)


def test_nuty_sa_uporzadkowane_w_czasie() -> None:
    notes = sonify.signal_to_notes(_signal(), 1.0)
    times = [n.t_s for n in notes]
    assert times == sorted(times)


def test_przyspieszenie_skraca_utwor() -> None:
    fast = sonify.signal_to_notes(_signal(), 1.0, cfg=SonifyConfig(speedup=60.0))
    slow = sonify.signal_to_notes(_signal(), 1.0, cfg=SonifyConfig(speedup=10.0))
    assert max(n.t_s for n in fast) < max(n.t_s for n in slow)


def test_skok_napiecia_daje_glosniejsza_nute() -> None:
    cfg = SonifyConfig()
    quiet = sonify.signal_to_notes(np.zeros(600) + 1e-6, 1.0, cfg=cfg)
    loud = sonify.signal_to_notes(_signal(600), 1.0, cfg=cfg)
    assert max((n.velocity for n in loud), default=0) > max((n.velocity for n in quiet), default=0)


def test_pusty_sygnal_nie_wybucha() -> None:
    assert sonify.signal_to_notes(np.zeros(0), 1.0) == []


def test_rytm_czlowieka_trafia_na_kanal_perkusyjny() -> None:
    notes = sonify.rhythm_to_notes(Rhythm.from_string("r", "x..x"), slot_s=5.0, repeats=2)
    assert len(notes) == 4
    assert all(n.channel == 9 for n in notes)


def test_sesja_daje_nuty_z_kazdego_kanalu(session: Session) -> None:
    notes = sonify.session_to_notes(session)
    sources = {n.source for n in notes}
    assert sources == set(session.channel_names)
    only_live = sonify.session_to_notes(session, only_live=True)
    assert {n.source for n in only_live} == {"live1", "live2", "live3", "live4"}


def test_zapis_midi(tmp_path: Path, session: Session) -> None:
    import mido

    notes = sonify.session_to_notes(session)
    path = sonify.to_midi(notes, tmp_path / "test.mid")
    assert path.exists()
    mid = mido.MidiFile(str(path))
    note_ons = [m for m in mid.tracks[0] if m.type == "note_on"]
    assert len(note_ons) == len(notes)
    assert mid.length > 0


def test_zapis_wav(tmp_path: Path) -> None:
    cfg = SonifyConfig(sample_rate_hz=8000)
    notes = sonify.signal_to_notes(_signal(), 1.0, cfg=cfg)
    path = sonify.to_wav(notes, tmp_path / "test.wav", cfg=cfg)
    with wave.open(str(path)) as fh:
        assert fh.getnchannels() == 1
        assert fh.getsampwidth() == 2
        assert fh.getframerate() == 8000
        assert fh.getnframes() > 0


def test_dzwiek_nie_przesterowuje() -> None:
    cfg = SonifyConfig(sample_rate_hz=8000)
    notes = sonify.signal_to_notes(_signal(), 1.0, cfg=cfg)
    audio = sonify.render_wav(notes, cfg=cfg)
    assert np.max(np.abs(audio)) <= 1.0
    assert np.max(np.abs(audio)) > 0.01


def test_dzwiek_bez_nut_jest_cichy() -> None:
    audio = sonify.render_wav([], cfg=SonifyConfig(sample_rate_hz=8000), duration_s=0.5)
    assert np.max(np.abs(audio)) == 0.0


def test_parametry_na_zywo() -> None:
    frame = sonify.live_frame(_signal(300), 1.0)
    assert 0 <= frame["velocity"] <= 127
    assert 0 <= frame["midi_note"] <= 127
    pusty = sonify.live_frame(np.zeros(0), 1.0)
    assert pusty["velocity"] == 0.0


def test_opis_mapowania_jest_kompletny() -> None:
    desc = sonify.describe_mapping(SonifyConfig(speedup=30.0))
    assert desc["przyspieszenie"] == 30.0
    assert "wysokosc" in desc
    assert desc["czestotliwosc_podstawowa_hz"] == pytest.approx(130.81, abs=0.1)


def test_dlugosc_utworu_zalezy_od_przyspieszenia(session: Session) -> None:
    cfg = session.config.sonify
    long = sonify.estimate_output_duration_s(session, replace(cfg, speedup=10.0))
    short = sonify.estimate_output_duration_s(session, replace(cfg, speedup=60.0))
    assert long > short > 0


def test_slepy_test_ma_wszystkie_kanaly(session: Session) -> None:
    pairs = sonify.blind_test_pairs(session)
    assert {name for name, _ in pairs} == set(session.channel_names)
    assert {group for _, group in pairs} == {"live", "killed", "substrate"}
