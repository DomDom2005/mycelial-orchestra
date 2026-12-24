"""Testy rytmow i ich cech."""

from __future__ import annotations

import numpy as np
import pytest

from mycelial_orchestra.rhythms import (
    CORE_LIBRARY,
    FEATURE_NAMES,
    SILENCE,
    Rhythm,
    feature_matrix,
    library,
    probe_set,
)


def test_wzor_z_tekstu_i_z_powrotem() -> None:
    r = Rhythm.from_string("test", "x.x.x.x.")
    assert r.pattern == (1, 0, 1, 0, 1, 0, 1, 0)
    assert r.as_string() == "x.x.x.x."
    assert Rhythm.from_string("t", "10101010").pattern == r.pattern


def test_nieznany_znak_jest_odrzucany() -> None:
    with pytest.raises(ValueError, match="nieznany znak"):
        Rhythm.from_string("zly", "x.z.")


def test_pusty_wzor_jest_odrzucany() -> None:
    with pytest.raises(ValueError, match="co najmniej jedno pole"):
        Rhythm(name="pusty", pattern=())


def test_cisza_jest_rozpoznawana() -> None:
    assert SILENCE.is_silence
    assert not Rhythm.from_string("x", "x.......").is_silence


def test_momenty_uderzen() -> None:
    r = Rhythm.from_string("t", "x..x")
    assert r.onset_times_s(5.0, repeats=2) == (0.0, 15.0, 20.0, 35.0)


def test_cechy_maja_wlasciwa_dlugosc_i_sa_skonczone() -> None:
    for r in CORE_LIBRARY:
        feats = r.features()
        assert feats.shape == (len(FEATURE_NAMES),)
        assert np.isfinite(feats).all()
        assert feats[0] == 1.0  # wyraz wolny


def test_cechy_rozrozniaja_rytmy() -> None:
    gesty = Rhythm.from_string("gesty", "xxxxxxxx").features()
    rzadki = Rhythm.from_string("rzadki", "x.......").features()
    assert gesty[1] > rzadki[1]  # gestosc
    assert not np.allclose(gesty, rzadki)


def test_cechy_nie_sa_zdublowane() -> None:
    """Dwie identyczne kolumny cech nic nie wnosza, a psuja model."""
    matrix = feature_matrix(library(size=16, seed=5))
    for i in range(1, matrix.shape[1]):
        for j in range(i + 1, matrix.shape[1]):
            assert not np.allclose(matrix[:, i], matrix[:, j]), (
                f"cechy {FEATURE_NAMES[i]} i {FEATURE_NAMES[j]} sa identyczne"
            )


def test_biblioteka_jest_powtarzalna_i_bez_duplikatow() -> None:
    a = library(size=12, seed=42)
    b = library(size=12, seed=42)
    assert [r.as_string() for r in a] == [r.as_string() for r in b]
    assert len({r.as_string() for r in a}) == 12
    assert library(size=12, seed=43) != a


def test_zestaw_probny_jest_staly_i_bez_ciszy() -> None:
    lib = library(size=12, seed=7)
    probes = probe_set(lib, size=5, seed=7)
    assert len(probes) == 5
    assert probe_set(lib, size=5, seed=7) == probes
    assert all(not r.is_silence for r in probes)


def test_zestaw_probny_nie_moze_byc_wiekszy_niz_biblioteka() -> None:
    with pytest.raises(ValueError, match="wiekszy"):
        probe_set(library(size=3, seed=1), size=5)
