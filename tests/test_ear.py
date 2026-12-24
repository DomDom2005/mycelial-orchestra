"""Grzybowe ucho: ma slyszec rytm, gdy jest slad, i milczec, gdy go nie ma."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from mycelial_orchestra.config import ExperimentConfig, default_config
from mycelial_orchestra.devices.simulator import SimulatedMycelium
from mycelial_orchestra.ear import (
    EAR_RHYTHMS,
    EarData,
    EarSelector,
    LiveEar,
    check_ear_rhythms,
    ear_data,
    evaluate_ear,
    parse_ear_rhythms,
    response_features,
    write_ear_report,
)
from mycelial_orchestra.experiment import ExperimentRunner
from mycelial_orchestra.recording import Session, SessionWriter, load_session

GROUPS = ("live", "live", "killed", "substrate")


def _data(
    n_rounds: int, *, seed: int = 0, signal: dict[str, float] | None = None, drift: float = 0.0
) -> EarData:
    """Sztuczne tury: kazdy rytm zostawia wlasny wzorek o sile `signal[grupa]`."""
    rng = np.random.default_rng(seed)
    k, n_features = len(EAR_RHYTHMS), 14
    labels = np.concatenate([rng.permutation(k) for _ in range(n_rounds)])
    trace = np.random.default_rng(1).normal(size=(k, n_features))
    x = rng.normal(size=(len(GROUPS), k * n_rounds, n_features))
    x += drift * np.arange(k * n_rounds)[None, :, None]
    for i, group in enumerate(GROUPS):
        x[i] += (signal or {}).get(group, 0.0) * trace[labels]
    return EarData(
        features=x,
        labels=labels,
        rounds=np.repeat(np.arange(n_rounds), k),
        rhythms=EAR_RHYTHMS,
        channels=tuple(f"k{i}" for i in range(len(GROUPS))),
        groups=GROUPS,
    )


def test_kazda_runda_ma_kazdy_rytm_raz() -> None:
    selector = EarSelector(seed=5)
    plans = [selector.next_turn() for _ in range(40)]
    rounds = [tuple(p.rhythm.name for p in plans[i : i + 4]) for i in range(0, 40, 4)]
    assert all(sorted(r) == sorted(e.name for e in EAR_RHYTHMS) for r in rounds)
    assert len(set(rounds)) > 3  # kolejnosc jest losowa
    again = EarSelector(seed=5)
    assert [again.next_turn().rhythm.name for _ in range(40)] == [p.rhythm.name for p in plans]


@pytest.mark.parametrize(
    "text",
    ["x.x.x.x.", "x.x.x.x.,x.x.x.x.", "x.x.x.x.,xxx.....", "........,........"],
)
def test_zestaw_ktory_niczego_nie_dowodzi_jest_odrzucany(text: str) -> None:
    with pytest.raises(ValueError):
        check_ear_rhythms(parse_ear_rhythms(text))


def test_slad_tylko_w_zywej_grzybni_daje_mocny_wynik() -> None:
    result = evaluate_ear(_data(20, signal={"live": 1.0}), permutations=500)
    live, killed, substrate = result.groups
    assert live.together > 0.8
    assert live.p_value < 0.01
    assert killed.p_live_better is not None and killed.p_live_better < 0.01
    assert substrate.p_live_better is not None and substrate.p_live_better < 0.01
    assert "z żywej grzybni częściej" in result.verdict()
    assert int(result.confusion.sum()) == 80


def test_slad_elektroniki_we_wszystkich_pudelkach_nie_jest_zasluga_grzybni() -> None:
    signal = {"live": 1.0, "killed": 1.0, "substrate": 1.0}
    result = evaluate_ear(_data(20, signal=signal), permutations=500)
    assert "elektronikę" in result.verdict()


def test_sam_szum_i_starzenie_nie_daja_falszywych_alarmow() -> None:
    verdicts = [
        evaluate_ear(_data(12, seed=s, drift=0.05), permutations=200, seed=s) for s in range(60)
    ]
    false_alarms = sum(v.groups[0].p_value < 0.05 for v in verdicts)
    assert false_alarms <= 8  # spodziewamy sie trzech
    assert np.mean([v.groups[0].accuracy for v in verdicts]) == pytest.approx(0.25, abs=0.03)
    assert sum("częściej niż z każdej" in v.verdict() for v in verdicts) <= 1


def test_za_malo_rund_to_blad() -> None:
    with pytest.raises(ValueError, match="za malo danych"):
        evaluate_ear(_data(2))


def test_cechy_nie_widza_fazy_ze_sladem_impulsow() -> None:
    rng = np.random.default_rng(0)
    before, after = rng.normal(0, 1e-4, 300), rng.normal(0, 1e-4, 600)
    dirty = after.copy()
    dirty[:60] += 0.1
    a = response_features(before, after, 1.0, 60.0)
    b = response_features(before, dirty, 1.0, 60.0)
    assert np.allclose(a, b)
    # staly poziom elektrody tez nie ma znaczenia
    assert np.allclose(a, response_features(before + 0.02, after + 0.02, 1.0, 60.0))


def test_cechy_z_samych_brakow_sa_puste() -> None:
    assert np.isnan(response_features(np.full(300, np.nan), np.zeros(600), 1.0, 60.0)).all()


@pytest.fixture
def ear_session(tmp_path: Path) -> Session:
    cfg = default_config().scaled(0.5)
    device = SimulatedMycelium(cfg, seed=2)
    with device, SessionWriter(tmp_path / "ucho", cfg) as writer:
        runner = ExperimentRunner(cfg, device, writer, EarSelector(seed=1))
        runner.run(18)
    return load_session(tmp_path / "ucho")


def test_raport_z_nagranej_sesji(ear_session: Session) -> None:
    result, path = write_ear_report(ear_session, permutations=100)
    assert result.turns == 16
    assert result.skipped == 2  # ostatnia runda jest niepelna
    assert [g.boxes for g in result.groups] == [4, 2, 2]
    text = path.read_text(encoding="utf-8")
    assert "# Grzybowe ucho" in text
    assert json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))["tury"] == 16


def test_runda_z_awaria_wypada_w_calosci(ear_session: Session) -> None:
    ear_session.turns[5].ignored = ["killed1"]
    data = ear_data(ear_session)
    assert data.skipped == 6
    assert len(data.labels) == 12


def test_zwykla_sesja_nie_nadaje_sie_do_ucha(session: Session) -> None:
    with pytest.raises(ValueError, match="myco ear"):
        ear_data(session)


def test_ucho_na_zywo_zgaduje_tylko_z_przeszlosci(full_config: ExperimentConfig) -> None:
    channels = tuple(replace(full_config.channels[i], group=g) for i, g in enumerate(GROUPS))
    cfg = replace(full_config, channels=channels)
    data = _data(12, signal={"live": 1.5})
    ear = LiveEar(cfg)
    guesses = [
        ear.learn(data.features[:, t], EAR_RHYTHMS[data.labels[t]]) for t in range(len(data.labels))
    ]
    assert [g is None for g in guesses[:9]] == [True] * 8 + [False]
    hits, tries = ear.score["live"]
    assert tries == 40
    assert hits > 25
    assert ear.score["killed"][0] < 20


def test_licznik_ucha_dziala_w_trakcie_pomiaru(short_config: ExperimentConfig) -> None:
    ear = LiveEar(short_config)
    device = SimulatedMycelium(short_config, seed=1)
    with device:
        runner = ExperimentRunner(short_config, device, None, EarSelector(seed=1), listeners=[ear])
        outcomes = runner.run(12)
    assert ear.last is not None
    assert ear.last.truth == outcomes[-1].plan.rhythm
    assert Counter(tries for _, tries in ear.score.values()) == {4: 3}


def test_licznik_po_wznowieniu_pamieta_wczesniejsze_tury(ear_session: Session) -> None:
    live = LiveEar(ear_session.config)
    device = SimulatedMycelium(ear_session.config, seed=2)
    with device:
        ExperimentRunner(
            ear_session.config, device, None, EarSelector(seed=1), listeners=[live]
        ).run(18)
    replayed = LiveEar(ear_session.config)
    replayed.replay(ear_session)
    assert replayed.score == live.score
    assert replayed.score["live"][1] == 10
