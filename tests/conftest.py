"""Wspolne elementy testow: krotka konfiguracja i gotowa sesja z symulatora."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from mycelial_orchestra.ai.selector import RhythmSelector
from mycelial_orchestra.config import ExperimentConfig, default_config
from mycelial_orchestra.devices.simulator import SimulatedMycelium
from mycelial_orchestra.experiment import ExperimentRunner
from mycelial_orchestra.recording import Session, SessionWriter, load_session
from mycelial_orchestra.rhythms import library


@pytest.fixture
def short_config() -> ExperimentConfig:
    """Tura skrocona do minuty (te same proporcje faz), zeby testy byly szybkie."""
    cfg = default_config().scaled(0.05)
    return replace(cfg, analysis=replace(cfg.analysis, permutations=200))


@pytest.fixture
def full_config() -> ExperimentConfig:
    """Pelna tura 20-minutowa, jak w prawdziwym eksperymencie."""
    return default_config()


@pytest.fixture
def session(tmp_path: Path, short_config: ExperimentConfig) -> Session:
    """Sesja z dwoma dniami po 8 tur, zapisana na dysku."""
    path = tmp_path / "sesja"
    device = SimulatedMycelium(short_config, seed=11)
    selector = RhythmSelector(library(size=6, seed=3), short_config.ai)
    with device, SessionWriter(path, short_config, device=device.describe()) as writer:
        runner = ExperimentRunner(short_config, device, writer, selector)
        runner.run_days(8, 2, gap_s=86_400.0)
    return load_session(path)


@pytest.fixture(autouse=True)
def _own_notification_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Testy nigdy nie czytaja ani nie zmieniaja prawdziwego tematu powiadomien."""
    monkeypatch.setenv("MYCO_HOME", str(tmp_path / "myco-home"))
