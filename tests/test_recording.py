"""Testy zapisu i odczytu sesji."""

from __future__ import annotations

import json
import os
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from mycelial_orchestra.config import ExperimentConfig
from mycelial_orchestra.devices.base import Block, StimulusEvent
from mycelial_orchestra.devices.simulator import SimulatedMycelium
from mycelial_orchestra.recording import (
    Session,
    SessionWriter,
    TurnRecord,
    list_sessions,
    load_session,
    merge_sessions,
)


def _block(config: ExperimentConfig, t0: float = 0.0, n: int = 10) -> Block:
    rng = np.random.default_rng(1)
    return Block(
        samples=rng.normal(0, 1e-4, (len(config.channels), n)),
        t0_s=t0,
        sample_rate_hz=config.turn.sample_rate_hz,
        temperature_c=21.5,
        humidity_pct=60.0,
    )


def test_zapis_i_odczyt_zachowuje_dane(tmp_path: Path, short_config: ExperimentConfig) -> None:
    block = _block(short_config, n=25)
    with SessionWriter(tmp_path / "s", short_config) as writer:
        writer.write_block(block)
        writer.write_turn(
            TurnRecord(
                index=0,
                day=1,
                rhythm_name="rowny",
                pattern="x.x.x.x.",
                agent="thompson",
                stimulus_mode="electrical",
                amplitude_v=0.5,
                t_start_s=0.0,
                t_end_s=25.0,
                phase_bounds_s={"baseline": [0.0, 10.0], "listen": [10.0, 25.0]},
                responses={"live1": 1.5},
            )
        )
    session = load_session(tmp_path / "s")
    assert session.signals.shape == (8, 25)
    assert np.allclose(session.signals, block.samples, atol=1e-12)
    assert session.channel_names == tuple(c.name for c in short_config.channels)
    assert session.turns[0].rhythm_name == "rowny"
    assert session.turns[0].responses["live1"] == 1.5
    assert session.group_of("killed1") == "killed"


def test_metadane_zawieraja_konfiguracje_i_wersje(
    tmp_path: Path, short_config: ExperimentConfig
) -> None:
    with SessionWriter(tmp_path / "s", short_config, device={"kind": "test"}) as writer:
        writer.write_block(_block(short_config))
    meta = json.loads((tmp_path / "s" / "session.json").read_text(encoding="utf-8"))
    assert meta["device"]["kind"] == "test"
    assert meta["software_version"]
    assert meta["n_samples"] == 10
    session = load_session(tmp_path / "s")
    assert session.config.to_dict() == short_config.to_dict()


def test_braki_danych_przezywaja_zapis(tmp_path: Path, short_config: ExperimentConfig) -> None:
    block = _block(short_config)
    block.samples[2, 3] = np.nan
    with SessionWriter(tmp_path / "s", short_config) as writer:
        writer.write_block(block)
    session = load_session(tmp_path / "s")
    assert np.isnan(session.signals[2, 3])
    assert session.summary()["braki_danych"] == 1


def test_zapis_skompresowany(tmp_path: Path, short_config: ExperimentConfig) -> None:
    with SessionWriter(tmp_path / "s", short_config, compress=True) as writer:
        writer.write_block(_block(short_config, n=100))
    assert (tmp_path / "s" / "signal.csv.gz").exists()
    assert load_session(tmp_path / "s").n_samples == 100


def test_zdarzenia_i_notatki(tmp_path: Path, short_config: ExperimentConfig) -> None:
    with SessionWriter(tmp_path / "s", short_config) as writer:
        writer.write_block(_block(short_config))
        writer.write_event(
            StimulusEvent(
                rhythm_name="r1",
                pattern="x.......",
                mode="electrical",
                amplitude_v=0.5,
                t_start_s=1.0,
                t_end_s=2.0,
            )
        )
        writer.note("wymiana probki live2", channel="live2")
    session = load_session(tmp_path / "s")
    assert len(session.events) == 2
    assert session.events[0]["rhythm_name"] == "r1"
    assert session.events[1]["type"] == "note"
    assert session.events[1]["channel"] == "live2"


def test_zly_ksztalt_bloku_jest_odrzucany(tmp_path: Path, short_config: ExperimentConfig) -> None:
    with (
        SessionWriter(tmp_path / "s", short_config) as writer,
        pytest.raises(ValueError, match="kanalow"),
    ):
        writer.write_block(Block(samples=np.zeros((3, 5)), t0_s=0.0, sample_rate_hz=1.0))


def test_zapis_przed_otwarciem_jest_odrzucany(
    tmp_path: Path, short_config: ExperimentConfig
) -> None:
    writer = SessionWriter(tmp_path / "s", short_config)
    with pytest.raises(RuntimeError, match="nie jest otwarta"):
        writer.write_block(_block(short_config))


def test_brak_sesji_daje_jasny_blad(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="session.json"):
        load_session(tmp_path / "nie-ma")


def test_wycinanie_po_czasie_i_fazach(session: Session) -> None:
    turn = session.turns[0]
    times, values = session.turn_window(turn, "baseline")
    assert times.size == values.shape[1] > 0
    assert times[0] >= turn.phase_bounds_s["baseline"][0]
    with pytest.raises(KeyError, match="fazy"):
        session.turn_window(turn, "solowka")
    with pytest.raises(KeyError, match="nie ma kanalu"):
        session.channel("live9")


def test_lista_sesji(tmp_path: Path, short_config: ExperimentConfig) -> None:
    for name in ("a", "b"):
        with SessionWriter(tmp_path / name, short_config) as writer:
            writer.write_block(_block(short_config))
    found = list_sessions(tmp_path)
    assert {p.name for p in found} == {"a", "b"}
    assert list_sessions(tmp_path / "nie-ma") == ()


def test_sklejanie_sesji_przesuwa_czas(tmp_path: Path, short_config: ExperimentConfig) -> None:
    paths = []
    for i, name in enumerate(("dzien1", "dzien2")):
        path = tmp_path / name
        with SessionWriter(path, short_config) as writer:
            writer.write_block(_block(short_config, n=20))
            writer.write_turn(
                TurnRecord(
                    index=0,
                    day=i + 1,
                    rhythm_name="r",
                    pattern="x.......",
                    agent="ai",
                    stimulus_mode="electrical",
                    amplitude_v=0.5,
                    t_start_s=0.0,
                    t_end_s=20.0,
                    phase_bounds_s={"baseline": [0.0, 10.0], "listen": [10.0, 20.0]},
                )
            )
        paths.append(path)
    merged = merge_sessions(paths)
    assert merged.n_samples == 40
    assert merged.times_s[-1] > merged.times_s[20]
    assert [t.index for t in merged.turns] == [0, 1]
    assert merged.turns[1].t_start_s >= merged.turns[0].t_end_s


def test_sklejanie_odrzuca_rozne_kanaly(tmp_path: Path, short_config: ExperimentConfig) -> None:
    from dataclasses import replace

    other = replace(short_config, channels=short_config.channels[:4])
    with SessionWriter(tmp_path / "a", short_config) as writer:
        writer.write_block(_block(short_config))
    with SessionWriter(tmp_path / "b", other) as writer:
        writer.write_block(_block(other))
    with pytest.raises(ValueError, match="rozne kanaly"):
        merge_sessions([tmp_path / "a", tmp_path / "b"])


def test_pusta_sesja_sie_wczytuje(tmp_path: Path, short_config: ExperimentConfig) -> None:
    with SessionWriter(tmp_path / "s", short_config):
        pass
    session = load_session(tmp_path / "s")
    assert session.n_samples == 0
    assert session.summary()["czas_h"] == 0.0


def test_sesja_z_symulatora_ma_ciagly_czas(tmp_path: Path, short_config: ExperimentConfig) -> None:
    with (
        SimulatedMycelium(short_config, seed=2) as device,
        SessionWriter(tmp_path / "s", short_config, device=device.describe()) as writer,
    ):
        for _ in range(3):
            writer.write_block(device.read(30))
    session = load_session(tmp_path / "s")
    diffs = np.diff(session.times_s)
    assert np.allclose(diffs, 1.0 / short_config.turn.sample_rate_hz)
    assert session.meta["device"]["simulated"] is True


def test_istniejaca_sesja_nie_ginie_przez_pomylke(
    tmp_path: Path, short_config: ExperimentConfig
) -> None:
    with SessionWriter(tmp_path / "s", short_config) as writer:
        writer.write_block(_block(short_config))
    with pytest.raises(FileExistsError, match="--resume"):
        SessionWriter(tmp_path / "s", short_config).open()
    assert load_session(tmp_path / "s").n_samples == 10


def test_wznowienie_zapisuje_przerwe_jako_braki(
    tmp_path: Path, short_config: ExperimentConfig
) -> None:
    path = tmp_path / "s"
    with SessionWriter(path, short_config) as writer:
        writer.write_block(_block(short_config))
    # zasilanie padlo w polowie wiersza, dwie minuty temu
    with (path / "signal.csv").open("a", encoding="utf-8") as fh:
        fh.write("10.000,21.0")
    two_minutes_ago = time.time() - 120.0
    os.utime(path / "signal.csv", (two_minutes_ago, two_minutes_ago))
    assert load_session(path).n_samples == 10

    with SessionWriter(path, short_config, resume=True) as writer:
        assert writer.next_t_s == pytest.approx(130.0, abs=2.0)
        writer.write_block(_block(short_config, t0=writer.next_t_s))
    session = load_session(path)
    assert np.allclose(np.diff(session.times_s), 1.0)
    assert np.isnan(session.signals[:, 10:-10]).all()
    assert np.isfinite(session.signals[:, :10]).all()
    assert np.isfinite(session.signals[:, -10:]).all()
    assert session.events[-1]["type"] == "resumed"
    assert len(session.meta["resumed_utc"]) == 1


def test_wznowienie_z_inna_konfiguracja_jest_odrzucane(
    tmp_path: Path, short_config: ExperimentConfig
) -> None:
    with SessionWriter(tmp_path / "s", short_config):
        pass
    other = replace(short_config, turn=replace(short_config.turn, listen_s=999.0))
    with pytest.raises(ValueError, match="inna konfiguracje"):
        SessionWriter(tmp_path / "s", other, resume=True).open()


def test_wznowienie_nie_patrzy_na_nazwe_eksperymentu(
    tmp_path: Path, short_config: ExperimentConfig
) -> None:
    path = tmp_path / "s"
    with SessionWriter(path, replace(short_config, name="dawna")) as writer:
        writer.write_block(_block(short_config))
    with SessionWriter(path, short_config, resume=True) as writer:
        assert writer.next_t_s > 0.0


def test_wznowienie_bez_sesji_zaczyna_nowa(tmp_path: Path, short_config: ExperimentConfig) -> None:
    with SessionWriter(tmp_path / "s", short_config, resume=True) as writer:
        assert writer.next_t_s == 0.0
        assert writer.earlier_turns == ()
