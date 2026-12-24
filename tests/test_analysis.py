"""Testy analizy sygnalu i statystyki."""

from __future__ import annotations

import numpy as np
import pytest

from mycelial_orchestra import analysis, stats
from mycelial_orchestra.config import AnalysisConfig
from mycelial_orchestra.recording import Session


def _spike(n: int, start: int, amplitude: float, duration: int) -> np.ndarray:
    x = np.zeros(n)
    t = np.arange(n) - start
    mask = t >= 0
    x[mask] = amplitude * (1 - np.exp(-t[mask] / 5.0)) * np.exp(-t[mask] / duration)
    return x


# ------------------------------------------------------------- przetwarzanie ---
def test_uzupelnianie_krotkich_dziur() -> None:
    x = np.arange(100, dtype=float)
    x[10:13] = np.nan
    filled = analysis.fill_gaps(x, max_gap=30)
    assert np.isfinite(filled).all()
    assert filled[11] == pytest.approx(11.0)


def test_dlugie_dziury_zostaja_brakiem() -> None:
    x = np.arange(100, dtype=float)
    x[10:60] = np.nan
    filled = analysis.fill_gaps(x, max_gap=10)
    assert np.isnan(filled[10:60]).all()


def test_usuwanie_dryfu_zostawia_skoki() -> None:
    n = 3600
    drift = np.linspace(0, 0.01, n)  # 10 mV dryfu przez godzine
    spike = _spike(n, 1800, 0.003, 60)
    y = analysis.detrend(drift + spike, 1.0, window_s=600.0)
    assert abs(float(np.median(y))) < 2e-4
    assert y.max() > 0.7 * spike.max()  # skok przezyl filtr prawie w calosci


def test_za_krotkie_okno_zjada_odpowiedz() -> None:
    """Dlaczego domyslne okno dryfu ma 600 s, a nie 120 s."""
    n = 3600
    spike = _spike(n, 1800, 0.003, 60)
    long_window = analysis.detrend(spike, 1.0, window_s=600.0).max()
    short_window = analysis.detrend(spike, 1.0, window_s=60.0).max()
    assert short_window < 0.7 * long_window


def test_wykrywanie_skokow() -> None:
    rng = np.random.default_rng(1)
    n = 1800
    x = rng.normal(0, 2e-5, n)
    for start in (300, 900, 1400):
        x = x + _spike(n, start, 0.003, 60)
    spikes = analysis.find_spikes(x, 1.0, threshold_sigma=3.0, min_duration_s=20.0)
    assert len(spikes) == 3
    assert all(s.duration_s >= 20.0 for s in spikes)
    assert all(abs(s.amplitude_v) > 5e-4 for s in spikes)


def test_sam_szum_nie_daje_skokow() -> None:
    rng = np.random.default_rng(2)
    x = rng.normal(0, 2e-5, 3600)
    spikes = analysis.find_spikes(x, 1.0, threshold_sigma=4.0, min_duration_s=30.0)
    assert len(spikes) <= 1  # dopuszczamy jeden przypadkowy


def test_aktywnosc_rosnie_z_amplituda() -> None:
    rng = np.random.default_rng(3)
    quiet = rng.normal(0, 2e-5, 1200)
    loud = quiet + _spike(1200, 400, 0.005, 120)
    assert analysis.activity(loud, 1.0) > analysis.activity(quiet, 1.0)


def test_metryki_sa_skonczone_dla_pustego_szumu() -> None:
    rng = np.random.default_rng(4)
    x = rng.normal(0, 2e-5, 600)
    for metric in analysis.METRICS:
        value = analysis.window_metric(x, 1.0, metric)  # type: ignore[arg-type]
        assert np.isfinite(value)


def test_nieznana_metryka_jest_odrzucana() -> None:
    with pytest.raises(ValueError, match="nieznana metryka"):
        analysis.window_metric(np.zeros(10), 1.0, "cos")  # type: ignore[arg-type]


# ------------------------------------------------------------------ sesja ---
def test_tabela_odpowiedzi_ma_wiersz_na_kanal_i_ture(session: Session) -> None:
    table = analysis.response_table(session)
    assert len(table) == len(session.turns) * len(session.channel_names)
    assert set(table.groups()) == {"live", "killed", "substrate"}
    assert all(np.isfinite(r.response) for r in table.rows)


def test_okno_ochronne_skraca_okno_sluchania(session: Session) -> None:
    """Bez okna ochronnego do analizy wchodzi artefakt impulsow."""
    turn = session.turns[1]
    _, with_guard = analysis._phase(session, turn, "listen", "live1", guard_s=30.0)
    _, without = analysis._phase(session, turn, "listen", "live1", guard_s=0.0)
    assert with_guard.size < without.size


def test_porownanie_grup_zwraca_testy_z_poprawka(session: Session) -> None:
    table = analysis.response_table(session)
    result = analysis.compare_groups(table, cfg=AnalysisConfig(permutations=200))
    names = [t.name for t in result.tests]
    assert "live vs killed" in names
    assert "live vs substrate" in names
    assert set(result.significant_after_correction) == set(names)
    assert isinstance(result.verdict(), str)


def test_kontrola_jakosci_liczy_szum_i_braki(session: Session) -> None:
    quality = analysis.quality_report(session)
    assert set(quality["kanaly"]) == set(session.channel_names)
    for values in quality["kanaly"].values():
        assert values["braki_pct"] == pytest.approx(0.0)
        assert values["szum_mv"] > 0


def test_ranking_rytmow_nie_jest_pusty(session: Session) -> None:
    table = analysis.response_table(session)
    ranking = analysis.rank_rhythms(table, top=3)
    assert 1 <= len(ranking) <= 3


def test_sygnal_do_sonifikacji_jest_znormalizowany(session: Session) -> None:
    y = analysis.sequence_for_sonification(session, "live1")
    assert y.size == session.n_samples
    assert np.all(np.abs(y) <= 1.0)


def test_sprawdzenie_otoczenia_zwraca_korelacje(session: Session) -> None:
    table = analysis.response_table(session)
    env = analysis.environment_check(table)
    assert set(env) == {"korelacja_temperatura", "korelacja_wilgotnosc"}


# ------------------------------------------------------------- statystyka ---
def test_test_permutacyjny_wykrywa_prawdziwa_roznice() -> None:
    rng = np.random.default_rng(5)
    a = rng.normal(1.0, 1.0, 40)
    b = rng.normal(0.0, 1.0, 40)
    diff, p = stats.permutation_test(a, b, n_permutations=2000, seed=1)
    assert diff > 0.5
    assert p < 0.01


def test_test_permutacyjny_nie_wykrywa_roznicy_tam_gdzie_jej_nie_ma() -> None:
    rng = np.random.default_rng(6)
    a = rng.normal(0.0, 1.0, 50)
    b = rng.normal(0.0, 1.0, 50)
    _, p = stats.permutation_test(a, b, n_permutations=2000, seed=2)
    assert p > 0.05


def test_delta_cliffa_na_skrajnych_przypadkach() -> None:
    assert stats.cliffs_delta([5, 6, 7], [1, 2, 3]) == pytest.approx(1.0)
    assert stats.cliffs_delta([1, 2, 3], [5, 6, 7]) == pytest.approx(-1.0)
    assert stats.cliffs_delta([1, 2, 3], [1, 2, 3]) == pytest.approx(0.0)


def test_przedzial_ufnosci_obejmuje_prawdziwa_roznice() -> None:
    rng = np.random.default_rng(7)
    a = rng.normal(2.0, 1.0, 60)
    b = rng.normal(0.0, 1.0, 60)
    lo, hi = stats.bootstrap_ci(a, b, n_boot=1000, seed=3)
    assert lo < 2.0 < hi


def test_poprawka_benjaminiego_hochberga() -> None:
    flags = stats.benjamini_hochberg([0.001, 0.01, 0.2, 0.9], alpha=0.05)
    assert flags.tolist() == [True, True, False, False]
    assert stats.benjamini_hochberg([]).size == 0
    adjusted = stats.adjusted_p_values([0.001, 0.01, 0.2, 0.9])
    assert adjusted[0] < adjusted[1] < adjusted[2] <= adjusted[3]
    assert np.all(adjusted <= 1.0)


def test_liczba_tur_rosnie_gdy_efekt_maleje() -> None:
    assert stats.required_turns(0.2) > stats.required_turns(0.8)
    assert stats.required_turns(0.8) == pytest.approx(25, abs=2)
    with pytest.raises(ValueError, match="dodatni"):
        stats.required_turns(0.0)


def test_porownanie_bez_danych_nie_wybucha() -> None:
    result = stats.compare([], [1.0, 2.0], name="puste")
    assert result.method == "brak danych"
    assert np.isnan(result.p_value)
