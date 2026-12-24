"""Przerwy w lacznosci i wznawianie: nic z zapisu nie ginie i nic sie nie rozjezdza."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import numpy as np
import pytest

from mycelial_orchestra.ai.selector import RhythmSelector
from mycelial_orchestra.config import ExperimentConfig
from mycelial_orchestra.devices.resilient import RecordingInterrupted, ResilientDevice
from mycelial_orchestra.devices.simulator import Fault, SimulatedMycelium
from mycelial_orchestra.experiment import ExperimentRunner
from mycelial_orchestra.recording import SessionWriter, load_session
from mycelial_orchestra.rhythms import library


def _device(cfg: ExperimentConfig, *faults: Fault, seed: int = 3) -> ResilientDevice:
    return ResilientDevice(SimulatedMycelium(cfg, seed=seed, faults=list(faults)))


def _selector(cfg: ExperimentConfig) -> RhythmSelector:
    return RhythmSelector(library(size=6, seed=3), cfg.ai)


def _drop(at_s: float, duration_s: float) -> Fault:
    return Fault("disconnect", at_s, duration_s)


def test_przerwa_wraca_jako_blok_brakow(short_config: ExperimentConfig) -> None:
    states: list[tuple[str, float]] = []
    device = _device(short_config, _drop(100.0, 60.0))
    device.on_connection = lambda state, reason, gap: states.append((state, gap))
    with device:
        assert device.read(100).t0_s == 0.0
        with pytest.raises(RecordingInterrupted) as stop:
            device.read(10)
        gap = stop.value.gap
        assert gap.t0_s == 100.0
        assert 60 <= gap.n_samples <= 91
        assert np.isnan(gap.samples).all()
        after = device.read(10)
        assert after.t0_s == 100.0 + gap.n_samples
        assert np.isfinite(after.samples).all()
    assert [s for s, _ in states] == ["lost", "restored"]


def test_blad_przy_pierwszym_otwarciu_widac_od_razu(short_config: ExperimentConfig) -> None:
    with pytest.raises(ConnectionError):
        _device(short_config, _drop(0.0, 10.0)).open()


def test_ctrl_c_dziala_takze_w_trakcie_awarii(short_config: ExperimentConfig) -> None:
    device = _device(short_config, _drop(100.0, float("inf")))
    with device:
        runner = ExperimentRunner(short_config, device)
        waited = []
        inner_wait = device.inner.wait

        def wait(seconds: float) -> None:
            waited.append(seconds)
            if sum(waited) > 40.0:
                runner.request_stop()
            inner_wait(seconds)

        device.inner.wait = wait  # type: ignore[method-assign]
        assert runner.listen_only(3600.0) <= 120
    assert sum(waited) < 45.0


def test_nasluch_z_przerwa_ma_ciagly_czas(tmp_path: Path, short_config: ExperimentConfig) -> None:
    device = _device(short_config, _drop(300.0, 200.0))
    with device, SessionWriter(tmp_path / "s", short_config) as writer:
        ExperimentRunner(short_config, device, writer).listen_only(1200.0)
    session = load_session(tmp_path / "s")
    assert np.allclose(np.diff(session.times_s), 1.0)
    assert session.n_samples == 1200
    assert 200 <= int(np.isnan(session.signals[0]).sum()) <= 300
    assert [e["type"] for e in session.events] == ["interruption"]


@pytest.mark.parametrize("at_s", [65.0, 77.0, 90.0, 115.0])
def test_przerwana_tura_jest_powtorzona_z_tym_samym_rytmem(
    tmp_path: Path, short_config: ExperimentConfig, at_s: float
) -> None:
    """Awaria w ciszy, w rytmie, w sluchaniu i w przerwie po turze."""
    device = _device(short_config, _drop(at_s, 30.0))
    with device, SessionWriter(tmp_path / "s", short_config) as writer:
        runner = ExperimentRunner(short_config, device, writer, _selector(short_config))
        outcomes = runner.run(5)
    planned = _selector(short_config)
    expected = [planned.next_turn().rhythm.as_string() for _ in range(2)]
    session = load_session(tmp_path / "s")
    assert len(outcomes) == 5
    assert [t.index for t in session.turns] == [0, 1, 2, 3, 4]
    assert [t.pattern for t in session.turns][:2] == expected
    for turn in session.turns:
        for phase in ("baseline", "stimulus", "listen", "rest"):
            _, x = session.turn_window(turn, phase)
            assert np.isfinite(x).all()


def _play(
    path: Path, cfg: ExperimentConfig, plan: Sequence[int], *, turns: int
) -> list[tuple[str, str]]:
    """Zagraj `turns` tur; `plan` mowi, po ilu turach program byl zabijany."""
    done = 0
    for stop_after in [*plan, turns]:
        device = _device(cfg)
        with device, SessionWriter(path, cfg, resume=True) as writer:
            device.clock_s = writer.next_t_s
            runner = ExperimentRunner(cfg, device, writer, _selector(cfg))
            runner.restore(writer.earlier_turns)
            assert runner.turn_index == done
            runner.run(stop_after - done)
        done = stop_after
    return [(t.agent, t.pattern) for t in load_session(path).turns]


def test_wznowiona_sesja_ma_wszystkie_tury_i_nie_miesza_planu(
    tmp_path: Path, short_config: ExperimentConfig
) -> None:
    whole = _play(tmp_path / "cala", short_config, [], turns=12)
    parts = _play(tmp_path / "w-kawalkach", short_config, [3, 7], turns=12)
    assert len(parts) == 12
    # kto gra i kiedy (AI, los, cisza, powtorka) nie zalezy od przerw
    assert [a for a, _ in parts] == [a for a, _ in whole]
    assert parts[:3] == whole[:3]


def test_odtworzenie_daje_ten_sam_nastepny_ruch(
    tmp_path: Path, short_config: ExperimentConfig
) -> None:
    device = _device(short_config)
    selector = _selector(short_config)
    with device, SessionWriter(tmp_path / "s", short_config) as writer:
        ExperimentRunner(short_config, device, writer, selector).run(9)
    again = _selector(short_config)
    runner = ExperimentRunner(short_config, _device(short_config), None, again)
    runner.restore(load_session(tmp_path / "s").turns)
    for _ in range(4):
        a, b = selector.next_turn(), again.next_turn()
        assert (a.agent, a.rhythm.as_string()) == (b.agent, b.rhythm.as_string())
        selector.observe(a, 0.5)
        again.observe(b, 0.5)


def test_wznowienie_z_innym_ziarnem_jest_odrzucane(
    tmp_path: Path, short_config: ExperimentConfig
) -> None:
    with _device(short_config) as device, SessionWriter(tmp_path / "s", short_config) as writer:
        ExperimentRunner(short_config, device, writer, _selector(short_config)).run(4)
    other = RhythmSelector(library(size=6, seed=99), short_config.ai)
    runner = ExperimentRunner(short_config, _device(short_config), None, other)
    with pytest.raises(ValueError, match="tymi samymi opcjami"):
        runner.restore(load_session(tmp_path / "s").turns)


def test_dni_licza_sie_dalej_po_wznowieniu(tmp_path: Path, short_config: ExperimentConfig) -> None:
    path = tmp_path / "s"
    with _device(short_config) as device, SessionWriter(path, short_config) as writer:
        runner = ExperimentRunner(short_config, device, writer, _selector(short_config))
        runner.run_days(3, 1)
        runner.run(1, day=2)
    device = _device(short_config)
    with device, SessionWriter(path, short_config, resume=True) as writer:
        device.clock_s = writer.next_t_s
        runner = ExperimentRunner(short_config, device, writer, _selector(short_config))
        runner.restore(writer.earlier_turns)
        runner.run_days(3, 3, gap_s=600.0)
    assert [t.day for t in load_session(path).turns] == [1, 1, 1, 2, 2, 2, 3, 3, 3]


def test_upal_wstrzymuje_rytmy_a_nie_zapis(tmp_path: Path, short_config: ExperimentConfig) -> None:
    heat = Fault("heat", 0.0, 1800.0)
    device = _device(short_config, heat)
    with device, SessionWriter(tmp_path / "s", short_config) as writer:
        runner = ExperimentRunner(
            short_config, device, writer, _selector(short_config), pause_when_hot=True
        )
        outcomes = runner.run(30)
    session = load_session(tmp_path / "s")
    assert len(outcomes) == 30
    assert np.allclose(np.diff(session.times_s), 1.0)
    hot = [t for t in session.turns if t.temperature_c > 28.0]
    assert hot == []
    assert session.temperature_c.max() > 28.0
