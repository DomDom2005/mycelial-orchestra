"""Straznik: kazda awaria ma dac jedno ostrzezenie, a zdrowy pomiar zadnego."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from mycelial_orchestra import guard as guard_module
from mycelial_orchestra.config import ExperimentConfig, default_config
from mycelial_orchestra.devices.base import Block
from mycelial_orchestra.devices.resilient import ResilientDevice
from mycelial_orchestra.devices.simulator import Fault, SimulatedMycelium
from mycelial_orchestra.experiment import ExperimentRunner
from mycelial_orchestra.guard import Alert, Guard


def _listen(hours: float, *faults: str, seed: int = 1) -> list[Alert]:
    cfg = default_config()
    alerts: list[Alert] = []
    guard = Guard(cfg, [alerts.append])
    inner = SimulatedMycelium(cfg, seed=seed, faults=[Fault.parse(f) for f in faults])
    device = ResilientDevice(inner)
    device.on_connection = guard.connection
    with device:
        ExperimentRunner(cfg, device, listeners=[guard], pause_when_hot=True).listen_only(
            hours * 3600.0
        )
    return alerts


def _minute(cfg: ExperimentConfig, minute: int, samples_v: np.ndarray, **env: float) -> Block:
    return Block(
        samples=samples_v,
        t0_s=60.0 * minute,
        sample_rate_hz=1.0,
        temperature_c=env.get("temperature_c", 21.0),
        humidity_pct=env.get("humidity_pct", 60.0),
    )


def _noise(cfg: ExperimentConfig, seed: int, sigma_v: float = 2e-5) -> np.ndarray:
    return np.random.default_rng(seed).normal(0.0, sigma_v, size=(len(cfg.channels), 60))


@pytest.mark.parametrize(
    ("fault", "key", "level"),
    [
        ("electrode:live2@1", "electrode:live2", "critical"),
        ("drying@1.2", "drying", "warning"),
        ("heat@1", "heat", "warning"),
        ("disconnect@1+0.2", "connection", "critical"),
    ],
)
def test_awaria_daje_jedno_ostrzezenie(fault: str, key: str, level: str) -> None:
    alerts = _listen(4.0, fault)
    found = [a for a in alerts if a.key == key and not a.resolved]
    assert len(found) == 1
    assert found[0].level == level
    assert found[0].t_s >= 3600.0


def test_odpadla_elektroda_jest_wykryta_w_kilka_minut_i_odwolana() -> None:
    alerts = [a for a in _listen(3.0, "electrode:live2@1+0.5") if a.key == "electrode:live2"]
    assert [a.resolved for a in alerts] == [False, True]
    assert alerts[0].t_s - 3600.0 <= 180.0
    assert 0.0 <= alerts[1].t_s - 1.5 * 3600.0 <= 300.0


def test_powrot_lacznosci_podaje_dlugosc_przerwy() -> None:
    alerts = [a for a in _listen(3.0, "disconnect@1+0.5") if a.key == "connection"]
    assert [a.resolved for a in alerts] == [False, True]
    assert "30 min" in alerts[1].message


def test_zdrowa_grzybnia_nie_budzi_w_nocy() -> None:
    kinds = Counter(a.key for seed in range(3) for a in _listen(24.0, seed=seed))
    assert set(kinds) == {"heartbeat"}


def test_wszystko_gra_przychodzi_co_kilka_godzin() -> None:
    beats = [a for a in _listen(25.0) if a.key == "heartbeat"]
    assert [round(a.t_s / 3600.0) for a in beats] == [12, 24]
    assert beats[0].title == "Wszystko gra"


def test_jedna_zla_minuta_to_jeszcze_nie_alarm(full_config: ExperimentConfig) -> None:
    alerts: list[Alert] = []
    guard = Guard(full_config, [alerts.append])
    for minute in range(20):
        x = _noise(full_config, minute)
        if minute == 10:
            x[0] = _noise(full_config, 99, sigma_v=5e-3)[0]
        guard.on_block("rest", _minute(full_config, minute, x), 0.0)
    assert [a for a in alerts if a.key.startswith("electrode")] == []


def test_przypomina_o_problemie_ktory_trwa(full_config: ExperimentConfig) -> None:
    cfg = replace(full_config, guard=replace(full_config.guard, remind_h=1.0, heartbeat_h=0.0))
    alerts: list[Alert] = []
    guard = Guard(cfg, [alerts.append])
    for minute in range(130):
        x = _noise(cfg, minute)
        x[3] = 0.3  # nasycone wejscie
        guard.on_block("rest", _minute(cfg, minute, x), 0.0)
    assert [a.title.startswith("Nadal") for a in alerts] == [False, True, True]
    assert guard.is_broken(cfg.channels[3].name)
    assert not guard.is_broken(cfg.channels[0].name)


def test_skok_poziomu_widac_ale_impulsy_i_fale_nie(full_config: ExperimentConfig) -> None:
    alerts: list[Alert] = []
    guard = Guard(full_config, [alerts.append])
    wave = 0.06 * np.sin(np.linspace(0.0, np.pi, 600))  # 60 mV, ale powoli
    for minute in range(10):
        x = _noise(full_config, minute) + wave[60 * minute : 60 * minute + 60]
        guard.on_block("rest", _minute(full_config, minute, x), 0.0)
    # w czasie rytmu sygnal lata od impulsow, a po nim ma prawo byc gdzie indziej
    guard.on_block("stimulus", _minute(full_config, 10, _noise(full_config, 10, 0.05)), 0.0)
    for minute in range(11, 14):
        x = _noise(full_config, minute) + 0.05
        guard.on_block("rest", _minute(full_config, minute, x), 0.0)
    assert alerts == []

    x = _noise(full_config, 14) + 0.05
    x[2, 59:] += 0.04  # skok na samej granicy minuty
    guard.on_block("rest", _minute(full_config, 14, x), 0.0)
    x = _noise(full_config, 15) + 0.05
    x[2] += 0.04
    guard.on_block("rest", _minute(full_config, 15, x), 0.0)
    assert [a.key for a in alerts] == [f"jump:{full_config.channels[2].name}"]


def test_brak_danych_i_zamrozony_wynik(full_config: ExperimentConfig) -> None:
    alerts: list[Alert] = []
    guard = Guard(full_config, [alerts.append])
    for minute in range(10):
        x = _noise(full_config, minute)
        x[0] = np.nan
        x[1] = 1e-4
        guard.on_block("rest", _minute(full_config, minute, x), 0.0)
    names = [c.name for c in full_config.channels]
    assert [a.key for a in alerts] == [f"silent:{names[0]}", f"frozen:{names[1]}"]


def test_konczace_sie_miejsce_na_dysku(
    full_config: ExperimentConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(guard_module, "MIN_FREE_BYTES", 10**18)
    alerts: list[Alert] = []
    guard = Guard(full_config, [alerts.append], out_dir=tmp_path)
    for minute in range(5):
        guard.on_block("rest", _minute(full_config, minute, _noise(full_config, minute)), 0.0)
    assert [a.key for a in alerts] == ["disk"]


def test_ai_nie_uczy_sie_szumu_odpadnietej_elektrody() -> None:
    cfg = default_config()
    inner = SimulatedMycelium(cfg, seed=1, faults=[Fault.parse("electrode:live2@1")])
    guard = Guard(cfg)
    with inner:
        runner = ExperimentRunner(cfg, inner, listeners=[guard], is_broken=guard.is_broken)
        outcomes = runner.run(6)
    last = outcomes[-1]
    assert last.record.ignored == ["live2"]
    assert np.isnan(last.responses_z["live2"])
    assert abs(last.reward) < 10.0


@pytest.mark.parametrize("text", ["electrode@1", "drying:live1@1", "pozar@1", "heat"])
def test_zle_opisana_awaria_jest_odrzucana(text: str) -> None:
    with pytest.raises(ValueError):
        Fault.parse(text)
