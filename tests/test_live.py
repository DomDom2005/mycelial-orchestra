"""Testy grania na zywo: rytm od czlowieka i dzwiek w trakcie tur."""

from __future__ import annotations

import os
import sys
import time
import wave
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from mycelial_orchestra import live
from mycelial_orchestra.ai.selector import RhythmSelector, TurnPlan
from mycelial_orchestra.cli import main
from mycelial_orchestra.config import ExperimentConfig, SonifyConfig
from mycelial_orchestra.devices.simulator import SimulatedMycelium
from mycelial_orchestra.experiment import ExperimentRunner
from mycelial_orchestra.recording import load_session
from mycelial_orchestra.rhythms import Rhythm, library
from mycelial_orchestra.sonify import Note, live_frame


class _Recorder:
    """Wyjscie, ktore tylko zapamietuje, co i kiedy mialo zagrac."""

    def __init__(self) -> None:
        self.clock = 0.0
        self.played: list[tuple[float, list[Note]]] = []

    def play(self, notes: Sequence[Note]) -> None:
        self.played.append((self.clock, list(notes)))

    def advance(self, seconds: float) -> None:
        self.clock += seconds

    def close(self) -> None:
        pass


@pytest.fixture
def selector(short_config: ExperimentConfig) -> RhythmSelector:
    return RhythmSelector(library(size=6, seed=1), short_config.ai)


# ----------------------------------------------------------------- wejscie ---
def test_kwantyzacja_wybacza_niedokladnosc() -> None:
    rhythm = live.quantize_taps([0.03, 1.02, 1.95, 9.0], slots=8, slot_s=0.35)
    assert rhythm.as_string() == "x..x..x."  # uderzenie po czasie nie liczy sie wcale
    assert rhythm.name == "wlasny-x..x..x."


def test_odpowiedzi_grajacego(selector: RhythmSelector) -> None:
    def plan(text: str) -> TurnPlan:
        return live.plan_from_text(text, selector, slots=8, index=0)

    assert (plan("x..x..x.").kind, plan("x..x..x.").agent) == ("human", "human")
    assert plan("synkopa").rhythm.name == "synkopa"
    assert plan("ai").kind == "ai"
    assert plan("cisza").kind == "silence"
    assert plan("........").kind == "silence"
    with pytest.raises(ValueError, match="ma 3 pol"):
        plan("x.x")
    with pytest.raises(ValueError, match="nieznany znak"):
        plan("bum")
    with pytest.raises(live.PlayFinished):
        plan("koniec")


def _poll(source: live.KeyboardInput) -> TurnPlan:
    for _ in range(500):
        plan = source()
        if plan is not None:
            return plan
        time.sleep(0.005)
    raise AssertionError("brak odpowiedzi")


def test_klawiatura_pyta_do_skutku(selector: RhythmSelector) -> None:
    answers = iter(["bum", "x.......", "", "koniec"])
    said: list[str] = []
    source = live.KeyboardInput(
        selector,
        slots=8,
        ask=lambda _prompt: next(answers),
        capture=lambda _slots: Rhythm.from_string("x", "xx......"),
        say=said.append,
    )
    assert _poll(source).rhythm.as_string() == "x......."
    assert "Nie udalo sie" in said[0]
    assert _poll(source).rhythm.as_string() == "xx......"  # pusty Enter = wystukiwanie
    with pytest.raises(live.PlayFinished):
        _poll(source)


def test_wystukiwanie_rytmu() -> None:
    class Keys:
        now = 0.0
        hits = [0.1, 2.4 + 0.02, 2.4 + 1.2]  # pierwszy jeszcze w trakcie odliczania

        def __enter__(self) -> Keys:
            return self

        def __exit__(self, *exc: object) -> None:
            pass

        def pressed(self) -> bool:
            if self.hits and self.hits[0] <= self.now:
                self.hits = self.hits[1:]
                return True
            return False

        def sleep(self, seconds: float) -> None:
            self.now += seconds

    keys = Keys()
    rhythm = live.tap_rhythm(
        8, slot_s=0.4, keys=keys, clock=lambda: keys.now, sleep=keys.sleep, say=lambda _t: None
    )
    assert rhythm.as_string() == "x..x...."


@pytest.mark.skipif(sys.platform == "win32", reason="termios jest tylko w systemach uniksowych")
def test_czytnik_klawiszy_na_prawdziwym_terminalu(monkeypatch: pytest.MonkeyPatch) -> None:
    import pty

    master, slave = pty.openpty()
    with os.fdopen(slave) as stdin:
        monkeypatch.setattr(sys, "stdin", stdin)
        with live.KeyReader() as keys:
            assert not keys.pressed()
            os.write(master, b"ab")
            time.sleep(0.05)
            assert keys.pressed()
            assert keys.pressed()
            assert not keys.pressed()
    os.close(master)


# ------------------------------------------------------------------- dzwiek ---
def _note(t_s: float, channel: int = 0) -> Note:
    return Note(t_s=t_s, duration_s=0.2, midi_note=60, velocity=100, channel=channel, source="test")


def test_mikser_naklada_dzwieki_zamiast_je_urywac() -> None:
    mixer = live.Mixer(SonifyConfig(sample_rate_hz=1000))
    mixer.add([_note(0.0)])
    first = mixer.pull(100)
    mixer.add([_note(0.0)])  # druga nuta wchodzi, gdy pierwsza jeszcze gra
    both = mixer.pull(100)
    assert np.abs(first).max() > 0
    assert np.abs(both).max() > np.abs(first).max()
    mixer.pull(mixer.pending)
    assert not mixer.pull(50).any()


def test_poziom_na_zywo_nie_zalezy_od_przesuniecia_elektrod() -> None:
    x = np.random.default_rng(1).normal(0.0, 1e-4, 300)
    x[-20:] += 2e-3
    assert live_frame(x, 1.0) == pytest.approx(live_frame(x + 0.05, 1.0))
    assert live_frame(x, 1.0)["velocity"] > live_frame(x[:-20], 1.0)["velocity"]


def test_midi_na_zywo_wysyla_i_gasi_nuty() -> None:
    class Port:
        def __init__(self) -> None:
            self.sent: list[Any] = []
            self.closed = False

        def send(self, message: Any) -> None:
            self.sent.append(message)

        def close(self) -> None:
            self.closed = True

    port = Port()
    out = live.MidiOutput(SonifyConfig(), port=port)
    out.play([Note(0.0, 0.02, 60, 100, 0, "a"), Note(0.05, 0.02, 64, 100, 0, "b")])
    time.sleep(0.3)
    out.close()
    kinds = [(m.type, m.note) for m in port.sent if m.type.startswith("note")]
    assert kinds == [("note_on", 60), ("note_off", 60), ("note_on", 64), ("note_off", 64)]
    assert port.closed


def test_muzyka_gra_w_trakcie_tury_i_milczy_w_czasie_impulsow(
    full_config: ExperimentConfig,
) -> None:
    recorder = _Recorder()
    player = live.LivePlayer(full_config, [recorder], speed=10.0)
    with SimulatedMycelium(full_config, seed=3) as device:
        runner = ExperimentRunner(full_config, device, listeners=[player])
        rhythm = Rhythm.from_string("r", "x..x..x.")
        runner.run_turn(TurnPlan(index=0, rhythm=rhythm, agent="human", kind="human"))
    assert recorder.clock == pytest.approx(full_config.turn.total_s / 10.0)

    turn = full_config.turn
    start = turn.baseline_s / 10.0
    quiet_until = (turn.baseline_s + turn.stimulus_s + full_config.analysis.guard_s) / 10.0
    muted = [notes for t, notes in recorder.played if start <= t < quiet_until]
    assert len(muted) == 1  # tylko sam rytm, zadnych nut z artefaktu
    assert {n.channel for n in muted[0]} == {9}

    phrase = max(recorder.played, key=lambda item: len(item[1]))
    assert phrase[0] == pytest.approx((turn.total_s - turn.rest_s) / 10.0)
    voices = {n.source: n for n in phrase[1] if n.instrument}
    assert set(voices) == {c.name for c in full_config.channels}
    assert len({n.instrument for n in voices.values()}) == 8  # kazde pudelko gra na czym innym
    heard = {name for name, n in voices.items() if n.gain > 0}
    assert heard == {"live1", "live2", "live3", "live4"}  # kontrole czekaja wyciszone


# --------------------------------------------------------------- cala sesja ---
def test_namysl_grajacego_nie_robi_dziury_w_danych(
    tmp_path: Path, short_config: ExperimentConfig, selector: RhythmSelector
) -> None:
    from mycelial_orchestra.recording import SessionWriter

    waits = iter([None] * 5)

    def slow() -> TurnPlan | None:
        try:
            return next(waits)
        except StopIteration:
            return live.plan_from_text("x..x..x.", selector, slots=8, index=0)

    path = tmp_path / "live"
    player = live.LivePlayer(short_config, [])
    with (
        SimulatedMycelium(short_config, seed=4) as device,
        SessionWriter(path, short_config, device=device.describe()) as writer,
    ):
        runner = ExperimentRunner(short_config, device, writer, selector, listeners=[player])
        runner.play(slow, max_turns=1)
    session = load_session(path)
    turn = session.turns[0]
    base = turn.phase_bounds_s["baseline"]
    assert base[1] - base[0] == pytest.approx(short_config.turn.baseline_s)
    assert base[1] == pytest.approx(turn.phase_bounds_s["stimulus"][0])
    assert base[0] > 0  # czekanie wydluzylo cisze, a odniesienie to jej koniec
    times = np.arange(session.n_samples) / session.sample_rate_hz
    assert times[-1] == pytest.approx(turn.t_end_s - 1 / session.sample_rate_hz)


def test_polecenie_play_zapisuje_sesje_i_dzwiek(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out, sound = tmp_path / "live", tmp_path / "live.wav"
    code = main(
        ["play", "--simulate", "--speed", "60", "--rhythms", "x..x..x.,ai,cisza"]
        + ["--record", str(sound), "--out", str(out)]
    )
    assert code == 0
    session = load_session(out)
    assert [t.agent for t in session.turns] == ["human", "thompson", "none"]
    with wave.open(str(sound)) as fh:
        seconds = fh.getnframes() / fh.getframerate()
        audio = np.frombuffer(fh.readframes(fh.getnframes()), dtype="<i2")
    assert seconds >= 3 * 1200 / 60
    assert np.abs(audio).max() > 3000
    capsys.readouterr()
    assert main(["report", str(out), "--permutations", "100"]) == 0


def test_run_i_listen_tez_nagrywaja_na_zywo(tmp_path: Path) -> None:
    for command in (["run", "--turns", "1"], ["listen", "--hours", "0.2"]):
        sound = tmp_path / f"{command[0]}.wav"
        args = [*command, "--simulate", "--speed", "60", "--record", str(sound)]
        assert main([*args, "--out", str(tmp_path / command[0])]) == 0
        assert sound.stat().st_size > 100_000
