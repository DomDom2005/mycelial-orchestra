"""Testy przebiegu eksperymentu: tury, fazy, bezpieczenstwo, raport."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from mycelial_orchestra import drift, report
from mycelial_orchestra.ai.selector import RhythmSelector
from mycelial_orchestra.analysis import response_table
from mycelial_orchestra.config import ExperimentConfig, default_config
from mycelial_orchestra.devices.simulator import SimulatedMycelium
from mycelial_orchestra.experiment import (
    ExperimentRunner,
    OnlineStandardizer,
    SafetyError,
    simulate_experiment,
)
from mycelial_orchestra.recording import Session, SessionWriter, load_session
from mycelial_orchestra.rhythms import library


# ----------------------------------------------------------- standaryzacja ---
def test_standaryzacja_uzywa_tur_z_cisza() -> None:
    std = OnlineStandardizer()
    for value in (1.0, 1.1, 0.9, 1.0):
        std.add("live1", value, is_silence=True)
    assert std.z("live1", 1.0) == pytest.approx(0.0, abs=0.5)
    assert std.z("live1", 5.0) > 3.0


def test_trzy_podobne_cisze_nie_rozdmuchuja_ocen() -> None:
    """Prawdziwa sesja z panelu: po trzeciej ciszy oceny skakaly z +-1 do +10."""
    live2 = [3.9, 2.9, 6.3, 5.4, 0.1, 2.7, 6.9, 3.3, -0.78, 2.3, 1.2, 2.4, -0.65]
    std = OnlineStandardizer()
    for i, value in enumerate(live2):
        std.add("live2", value, is_silence=i in (8, 12))
    before = std.z("live2", 4.0)
    std.add("live2", -0.7, is_silence=True)
    after = std.z("live2", 4.0)
    assert 0 < after < 3
    assert abs(after - before) < 1


def test_z_czasem_licza_sie_glownie_cisze() -> None:
    std = OnlineStandardizer()
    rng = np.random.default_rng(5)
    for _ in range(60):
        std.add("live1", float(rng.normal(0.0, 1.0)), is_silence=True)
        std.add("live1", float(rng.normal(8.0, 4.0)), is_silence=False)
    assert std.z("live1", 0.0) == pytest.approx(0.0, abs=0.6)
    assert std.z("live1", 8.0) > 4.0


def test_jeden_skok_elektrody_nie_tlumi_pozostalych_ocen() -> None:
    std = OnlineStandardizer()
    rng = np.random.default_rng(6)
    for i in range(30):
        std.add("live1", float(rng.normal()), is_silence=i % 5 == 0)
    before = std.z("live1", 5.0)
    std.add("live1", 500.0, is_silence=False)
    assert std.z("live1", 5.0) > 0.7 * before


def test_standaryzacja_radzi_sobie_bez_danych() -> None:
    std = OnlineStandardizer()
    assert np.isnan(std.z("live1", 1.0))
    std.add("live1", float("nan"), is_silence=True)
    assert np.isnan(std.z("live1", 1.0))


# ------------------------------------------------------------------- tury ---
def test_tura_zapisuje_wszystkie_fazy(tmp_path: Path, short_config: ExperimentConfig) -> None:
    with (
        SimulatedMycelium(short_config, seed=1) as device,
        SessionWriter(tmp_path / "s", short_config) as writer,
    ):
        runner = ExperimentRunner(short_config, device, writer)
        outcome = runner.run_turn(day=1)
    assert set(outcome.record.phase_bounds_s) == {"baseline", "stimulus", "listen", "rest"}
    session = load_session(tmp_path / "s")
    assert session.n_samples == short_config.turn.n_samples
    bounds = outcome.record.phase_bounds_s
    assert bounds["baseline"][0] == 0.0
    assert bounds["rest"][1] == pytest.approx(short_config.turn.total_s)


def test_odpowiedzi_sa_liczone_dla_kazdego_kanalu(short_config: ExperimentConfig) -> None:
    with SimulatedMycelium(short_config, seed=2) as device:
        runner = ExperimentRunner(short_config, device)
        outcome = runner.run_turn(day=1)
    assert set(outcome.record.responses) == {c.name for c in short_config.channels}
    assert np.isfinite(list(outcome.record.responses.values())).all()


def test_rytm_dluzszy_niz_faza_bodzca_jest_odrzucany() -> None:
    cfg = default_config()
    cfg = replace(cfg, stimulus=replace(cfg.stimulus, repeats=10))  # 400 s rytmu
    with SimulatedMycelium(cfg, seed=1) as device, pytest.raises(ValueError, match="skroc"):
        ExperimentRunner(cfg, device)


def test_przegrzanie_zatrzymuje_eksperyment(short_config: ExperimentConfig) -> None:
    with SimulatedMycelium(short_config, seed=1) as device:
        runner = ExperimentRunner(short_config, device, max_temperature_c=10.0)
        with pytest.raises(SafetyError, match="temperatura"):
            runner.run_turn(day=1)


def test_nagroda_moze_celowac_w_jedno_pudelko(short_config: ExperimentConfig) -> None:
    cfg = replace(short_config, ai=replace(short_config.ai, reward_channel="live2"))
    with SimulatedMycelium(cfg, seed=3) as device:
        runner = ExperimentRunner(cfg, device)
        outcome = runner.run_turn(day=1)
    expected = outcome.responses_z["live2"]
    assert outcome.reward == pytest.approx(expected if np.isfinite(expected) else 0.0)


def test_nagroda_z_nieznanego_kanalu_jest_bledem(short_config: ExperimentConfig) -> None:
    cfg = replace(short_config, ai=replace(short_config.ai, reward_channel="nie-ma"))
    with SimulatedMycelium(cfg, seed=3) as device:
        runner = ExperimentRunner(cfg, device)
        with pytest.raises(ValueError, match="reward_channel"):
            runner.run_turn(day=1)


def test_zatrzymanie_konczy_petle(short_config: ExperimentConfig) -> None:
    with SimulatedMycelium(short_config, seed=1) as device:
        runner = ExperimentRunner(short_config, device)
        runner.request_stop()
        assert runner.run(5) == []


def test_nasluch_bez_bodzcow(tmp_path: Path, short_config: ExperimentConfig) -> None:
    with (
        SimulatedMycelium(short_config, seed=1) as device,
        SessionWriter(tmp_path / "s", short_config) as writer,
    ):
        runner = ExperimentRunner(short_config, device, writer)
        written = runner.listen_only(300.0, chunk_s=60.0)
    assert written == 300
    session = load_session(tmp_path / "s")
    assert session.n_samples == 300
    assert session.turns == ()


def test_kilka_dni_z_przerwa(short_config: ExperimentConfig) -> None:
    selector = RhythmSelector(library(size=5, seed=1), short_config.ai)
    with SimulatedMycelium(short_config, seed=1) as device:
        runner = ExperimentRunner(short_config, device, selector=selector)
        outcomes = runner.run_days(3, 2, gap_s=86_400.0)
    assert len(outcomes) == 6
    assert sorted({o.record.day for o in outcomes}) == [1, 2]
    assert runner.summary()["tury"] == 6


def test_podsumowanie_zawiera_porownanie_agentow(short_config: ExperimentConfig) -> None:
    selector = RhythmSelector(library(size=6, seed=1), short_config.ai)
    with SimulatedMycelium(short_config, seed=1) as device:
        runner = ExperimentRunner(short_config, device, selector=selector)
        runner.run(6, day=1)
    summary = runner.summary()
    assert "selektor" in summary
    assert "porownanie" in summary["selektor"]
    assert summary["zgubione_probki"] == 0


def test_postep_jest_raportowany(short_config: ExperimentConfig) -> None:
    events: list[str] = []
    with SimulatedMycelium(short_config, seed=1) as device:
        runner = ExperimentRunner(
            short_config, device, progress=lambda name, payload: events.append(name)
        )
        runner.run(2, day=1)
    assert events.count("turn_start") == 2
    assert events.count("turn_end") == 2


# --------------------------------------------------------- caly przebieg ---
def test_symulacja_konczy_sie_sesja_na_dysku(tmp_path: Path) -> None:
    cfg = default_config().scaled(0.05)
    out = simulate_experiment(tmp_path / "sesja", turns_per_day=4, days=2, config=cfg, seed=1)
    session = load_session(out)
    assert len(session.turns) == 8
    assert session.days() == (1, 2)
    assert "runner_summary" in session.meta
    assert "hidden_tuning" in session.meta  # ukryte upodobania symulatora do porownania


def test_raport_ocenia_cztery_kryteria(session: Session) -> None:
    result = report.evaluate(session, permutations=200)
    numbers = [c["numer"] for c in result["kryteria"]]
    assert numbers == [1, 2, 3, 4]
    assert all(c["wynik"] in {"TAK", "NIE", "brak danych"} for c in result["kryteria"])
    markdown = report.to_markdown(result)
    assert "Kryteria sukcesu" in markdown
    assert "Test pamieci" in markdown
    assert "pseudoreplikacja" in markdown or "nie sa od siebie niezalezne" in markdown


def test_raport_zapisuje_pliki(tmp_path: Path, session: Session) -> None:
    path = report.write_report(session.path, tmp_path / "raport.md", permutations=100)
    assert path.exists()
    assert path.with_suffix(".json").exists()
    assert "Raport z sesji" in path.read_text(encoding="utf-8")


def test_test_pamieci_porownuje_dwa_dni(session: Session) -> None:
    table = response_table(session)
    result = drift.compare_days(table, permutations=200)
    assert result.day_a == 1
    assert result.day_b == 2
    assert {c.group for c in result.per_channel} == {"live", "killed", "substrate"}
    assert result.pooled_tests
    assert isinstance(result.verdict(), str)


def test_test_pamieci_bez_drugiego_dnia_jest_pusty(session: Session) -> None:
    table = response_table(session)
    table.rows = [r for r in table.rows if r.day == 1]
    result = drift.compare_days(table)
    assert result.per_channel == []
    assert "niemozliwy" in result.verdict()


def test_krzywa_uczenia_i_polowki(session: Session) -> None:
    table = response_table(session)
    halves = drift.ai_advantage_halves(table, permutations=100)
    assert set(halves) <= {"pierwsza_polowa", "druga_polowa"}
    curve = drift.learning_curve(table, window=3)
    assert all(isinstance(v, list) for v in curve.values())
