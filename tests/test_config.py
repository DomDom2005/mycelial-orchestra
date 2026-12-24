"""Testy konfiguracji, w tym limitow bezpieczenstwa."""

from __future__ import annotations

import textwrap
from dataclasses import replace
from pathlib import Path

import pytest

from mycelial_orchestra.config import (
    ConfigError,
    StimulusConfig,
    TurnConfig,
    config_from_dict,
    default_channels,
    default_config,
    load_config,
)


def test_default_config_ma_osiem_pudelek_i_trzy_grupy() -> None:
    cfg = default_config()
    assert len(cfg.channels) == 8
    assert len(cfg.live_channels) == 4
    assert len(cfg.group_channels("killed")) == 2
    assert len(cfg.group_channels("substrate")) == 2
    assert len(cfg.control_channels) == 4


def test_plik_domyslny_zgadza_sie_z_kodem() -> None:
    from_file = load_config()
    assert [c.name for c in from_file.channels] == [c.name for c in default_channels()]
    assert from_file.turn.total_s == 1200.0


def test_rytm_miesci_sie_w_fazie_bodzca() -> None:
    cfg = load_config()
    assert cfg.stimulus.pattern_duration_s <= cfg.turn.stimulus_s


def test_okna_faz_nie_zachodza_na_siebie() -> None:
    turn = TurnConfig()
    windows = [turn.window(p) for p in ("baseline", "stimulus", "listen", "rest")]
    assert windows[0][0] == 0
    for (_, stop), (start, _) in zip(windows[:-1], windows[1:], strict=True):
        assert stop == start
    assert windows[-1][1] == turn.n_samples


def test_amplituda_ponad_limit_jest_odrzucana() -> None:
    with pytest.raises(ConfigError, match="max_amplitude_v"):
        StimulusConfig(amplitude_v=2.0)


def test_za_maly_opornik_jest_odrzucany() -> None:
    with pytest.raises(ConfigError, match="opornik"):
        StimulusConfig(series_resistor_ohm=100.0)


def test_prad_szczytowy_jest_policzony_poprawnie() -> None:
    stim = StimulusConfig(amplitude_v=0.5, series_resistor_ohm=10_000.0)
    assert stim.peak_current_ua == pytest.approx(50.0)


def test_nieznana_grupa_jest_odrzucana() -> None:
    with pytest.raises(ConfigError, match="grupa"):
        config_from_dict({"channels": [{"name": "a", "group": "zombie"}]})


def test_powtorzona_nazwa_kanalu_jest_odrzucana() -> None:
    with pytest.raises(ConfigError, match="unikalne"):
        config_from_dict(
            {"channels": [{"name": "a", "group": "live"}, {"name": "a", "group": "live"}]}
        )


def test_nieznany_klucz_w_sekcji_jest_odrzucany() -> None:
    with pytest.raises(ConfigError, match="nieznane klucze"):
        config_from_dict({"channels": [{"name": "a", "group": "live"}], "turn": {"baseline_h": 1}})


def test_wczytanie_pliku_z_dysku(tmp_path: Path) -> None:
    path = tmp_path / "test.toml"
    path.write_text(
        textwrap.dedent(
            """
            name = "proba"
            [[channels]]
            name = "a"
            group = "live"
            [[channels]]
            name = "b"
            group = "substrate"
            [turn]
            baseline_s = 10.0
            listen_s = 20.0
            [analysis]
            guard_s = 5.0
            """
        ),
        encoding="utf-8",
    )
    cfg = load_config(path)
    assert cfg.name == "proba"
    assert cfg.turn.baseline_s == 10.0
    assert cfg.channel("b").group == "substrate"


def test_okno_ochronne_dluzsze_niz_sluchanie_jest_odrzucane() -> None:
    with pytest.raises(ConfigError, match="guard_s"):
        config_from_dict(
            {
                "channels": [{"name": "a", "group": "live"}],
                "turn": {"listen_s": 30.0},
                "analysis": {"guard_s": 60.0},
            }
        )


def test_skalowanie_zachowuje_proporcje() -> None:
    cfg = default_config()
    small = cfg.scaled(0.1)
    assert small.turn.total_s == pytest.approx(cfg.turn.total_s * 0.1)
    assert small.analysis.guard_s == pytest.approx(cfg.analysis.guard_s * 0.1)
    assert small.stimulus.pattern_duration_s <= small.turn.stimulus_s + 1e-9
    with pytest.raises(ConfigError, match="dodatni"):
        cfg.scaled(0.0)


def test_brak_pliku_daje_jasny_blad(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="nie ma pliku"):
        load_config(tmp_path / "nie-ma.toml")


def test_konfiguracja_da_sie_zapisac_i_odtworzyc() -> None:
    cfg = replace(default_config(), name="runda")
    assert config_from_dict(cfg.to_dict()).to_dict() == cfg.to_dict()


def test_adresy_adc_sa_rozlozone_po_czterech_modulach() -> None:
    channels = default_channels()
    assert sorted({c.adc_address for c in channels}) == [0x48, 0x49, 0x4A, 0x4B]
    assert sorted({c.mux_channel for c in channels}) == list(range(8))
