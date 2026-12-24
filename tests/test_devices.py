"""Testy urzadzen: symulator, protokol szeregowy i obsluga ESP32."""

from __future__ import annotations

import numpy as np
import pytest

from mycelial_orchestra.config import ExperimentConfig, default_config
from mycelial_orchestra.devices.esp32 import (
    PGA_RANGES,
    ESP32Device,
    expected_noise_floor_uv,
    pga_for_range,
)
from mycelial_orchestra.devices.link import (
    EnvMessage,
    LogMessage,
    LoopbackLink,
    ProtocolError,
    SampleMessage,
    format_configure,
    format_stimulus,
    parse_line,
)
from mycelial_orchestra.devices.simulator import SimulatedMycelium
from mycelial_orchestra.rhythms import SILENCE, Rhythm, library


# ------------------------------------------------------------- symulator ---
def test_symulator_zwraca_wlasciwy_ksztalt(short_config: ExperimentConfig) -> None:
    with SimulatedMycelium(short_config, seed=1) as dev:
        block = dev.read(30)
    assert block.samples.shape == (8, 30)
    assert np.isfinite(block.samples).all()
    assert block.sample_rate_hz == short_config.turn.sample_rate_hz


def test_symulator_jest_powtarzalny(short_config: ExperimentConfig) -> None:
    with SimulatedMycelium(short_config, seed=5) as a, SimulatedMycelium(short_config, seed=5) as b:
        assert np.allclose(a.read(50).samples, b.read(50).samples)
    with SimulatedMycelium(short_config, seed=6) as c, SimulatedMycelium(short_config, seed=7) as d:
        assert not np.allclose(c.read(50).samples, d.read(50).samples)


def test_symulator_nie_dziala_przed_otwarciem(short_config: ExperimentConfig) -> None:
    dev = SimulatedMycelium(short_config, seed=1)
    with pytest.raises(RuntimeError, match="nie jest otwarte"):
        dev.read(5)


def test_zywa_grzybnia_ma_wieksza_amplitude_niz_podloze(
    short_config: ExperimentConfig,
) -> None:
    with SimulatedMycelium(short_config, seed=3) as dev:
        block = dev.read(3600)
    cfg = short_config
    live = [block.samples[c.index] for c in cfg.live_channels]
    substrate = [block.samples[c.index] for c in cfg.group_channels("substrate")]
    assert np.mean([np.std(x) for x in live]) > np.mean([np.std(x) for x in substrate])


def test_bodziec_pobudza_tylko_zywa_grzybnie(short_config: ExperimentConfig) -> None:
    rhythm = Rhythm.from_string("gesty", "xxxxxxxx")
    with SimulatedMycelium(short_config, seed=4) as dev:
        dev.read(60)
        before = {c.name: np.std(dev.read(120).samples[c.index]) for c in short_config.channels}
        dev.stimulate(rhythm, short_config.stimulus)
        after_block = dev.read(300)
    live_idx = [c.index for c in short_config.live_channels]
    killed_idx = [c.index for c in short_config.group_channels("killed")]
    live_change = np.mean([np.std(after_block.samples[i]) for i in live_idx])
    killed_change = np.mean([np.std(after_block.samples[i]) for i in killed_idx])
    assert live_change > killed_change
    assert set(before) == {c.name for c in short_config.channels}


def test_cisza_nie_pobudza(short_config: ExperimentConfig) -> None:
    with SimulatedMycelium(short_config, seed=4) as dev:
        event = dev.stimulate(SILENCE, short_config.stimulus)
    assert event.amplitude_v == 0.0
    assert event.onsets_s == ()


def test_grzybnia_bez_reakcji_nie_odpowiada(short_config: ExperimentConfig) -> None:
    """Scenariusz 'etap 4 sie nie udal': program ma dzialac tak samo."""
    with SimulatedMycelium(short_config, seed=4, response_strength=0.0) as dev:
        dev.read(60)
        dev.stimulate(Rhythm.from_string("gesty", "xxxxxxxx"), short_config.stimulus)
        block = dev.read(300)
    assert np.isfinite(block.samples).all()


def test_przyzwyczajenie_oslabia_odpowiedz(short_config: ExperimentConfig) -> None:
    rhythm = Rhythm.from_string("gesty", "xxxxxxxx")
    dev = SimulatedMycelium(short_config, seed=8, habituation_strength=1.0)
    with dev:
        first = dev.stimulate(rhythm, short_config.stimulus)
        state_after_first = [s.excitation for s in dev._states if s.profile.responds]
        dev.read(10)
        dev.stimulate(rhythm, short_config.stimulus)
        state_after_second = [s.excitation for s in dev._states if s.profile.responds]
    assert first.rhythm_name == rhythm.name
    # drugie zagranie tego samego rytmu dokłada mniej pobudzenia niz pierwsze
    added = np.array(state_after_second) - np.array(state_after_first)
    assert added.mean() < np.array(state_after_first).mean()


def test_martwy_kanal_nie_generuje_skokow(short_config: ExperimentConfig) -> None:
    with SimulatedMycelium(short_config, seed=9) as dev:
        dev.kill_channel("live1")
        dev.stimulate(Rhythm.from_string("g", "xxxxxxxx"), short_config.stimulus)
        block = dev.read(600)
    idx = short_config.channel("live1").index
    other = short_config.channel("live2").index
    assert np.std(block.samples[idx]) < np.std(block.samples[other])


def test_awarie_daja_braki_danych(short_config: ExperimentConfig) -> None:
    with SimulatedMycelium(short_config, seed=10, failure_rate=0.1) as dev:
        block = dev.read(200)
    assert block.dropped > 0
    assert np.isnan(block.samples).any()


def test_self_test_symulatora(short_config: ExperimentConfig) -> None:
    result = SimulatedMycelium(short_config, seed=1).self_test()
    assert result["ok"] is True
    assert result["n_channels"] == 8


# -------------------------------------------------------------- protokol ---
def test_parsowanie_linii_z_danymi() -> None:
    msg = parse_line("D 7 1234 100 -200 300 -400 500 -600 700 -800")
    assert isinstance(msg, SampleMessage)
    assert msg.seq == 7
    assert msg.t_ms == 1234
    assert msg.microvolts[1] == -200
    assert msg.volts[1] == pytest.approx(-2e-4)


def test_parsowanie_otoczenia_i_logow() -> None:
    env = parse_line("E 500 21500 60250")
    assert isinstance(env, EnvMessage)
    assert env.temperature_c == pytest.approx(21.5)
    assert env.humidity_pct == pytest.approx(60.25)
    log = parse_line("L 10 WARN cos sie stalo")
    assert isinstance(log, LogMessage)
    assert log.text == "cos sie stalo"
    assert parse_line("# komentarz") is None
    assert parse_line("   ") is None


def test_bledne_linie_daja_wyjatek() -> None:
    with pytest.raises(ProtocolError):
        parse_line("D 7")
    with pytest.raises(ProtocolError):
        parse_line("X 1 2")
    with pytest.raises(ProtocolError):
        parse_line("E 1 abc 2")


def test_formatowanie_polecen() -> None:
    assert format_configure("t1", 1.0, 5) == "C t1 1000 5"
    assert format_stimulus("t2", 3, 500, 50, 5000, 3, "x.x.x.x.") == "S t2 3 500 50 5000 3 x.x.x.x."
    with pytest.raises(ProtocolError):
        format_stimulus("t3", 0, 500, 50, 5000, 3, "abc")
    with pytest.raises(ProtocolError):
        format_configure("t4", -1, 5)


def test_kod_pga_dobiera_najwezszy_zakres() -> None:
    assert pga_for_range(0.2) == 5
    assert PGA_RANGES[pga_for_range(0.2)] == 0.256
    assert pga_for_range(1.0) == 3
    assert pga_for_range(5.0) == 0
    with pytest.raises(ValueError, match="nie miesci sie"):
        pga_for_range(10.0)


def test_rozdzielczosc_wejscia() -> None:
    assert expected_noise_floor_uv(5) == pytest.approx(7.8125, rel=1e-3)
    assert expected_noise_floor_uv(5, averages=4) == pytest.approx(3.906, rel=1e-3)


# ----------------------------------------------------------------- ESP32 ---
def _fake_esp32(config: ExperimentConfig) -> tuple[ESP32Device, LoopbackLink]:
    """Udawany uklad: na kazde polecenie odpowiada OK, na zadanie danych nadaje probki."""
    link = LoopbackLink()
    counter = {"seq": 0, "t": 0}

    def answer(lnk: LoopbackLink, line: str) -> None:
        token = line.split()[1]
        lnk.feed(f"R {token} OK")
        if line.startswith("C"):
            lnk.feed("E 0 21000 60000")
            for _ in range(40):
                values = " ".join(str(100 * (i + 1)) for i in range(8))
                lnk.feed(f"D {counter['seq']} {counter['t']} {values}")
                counter["seq"] += 1
                counter["t"] += 1000

    link.on_write = answer
    return ESP32Device(config, link, read_timeout_s=0.1), link


def test_esp32_czyta_probki_przez_udawane_lacze(short_config: ExperimentConfig) -> None:
    device, link = _fake_esp32(short_config)
    with device:
        block = device.read(10)
    assert block.samples.shape == (8, 10)
    assert block.samples[0, 0] == pytest.approx(1e-4)
    assert device.last_environment[0] == pytest.approx(21.0)
    assert any(line.startswith("C ") for line in link.sent)
    assert any(line.startswith("I ") for line in link.sent)


def test_esp32_wysyla_polecenie_bodzca(short_config: ExperimentConfig) -> None:
    device, link = _fake_esp32(short_config)
    rhythm = library(size=6, seed=1)[1]
    with device:
        event = device.stimulate(
            rhythm, short_config.stimulus, channels=(short_config.channel("live1"),)
        )
    stim_lines = [line for line in link.sent if line.startswith("S ")]
    assert len(stim_lines) == 1
    parts = stim_lines[0].split()
    assert parts[2] == "1"  # maska: samo wyjscie 0 multipleksera, czyli live1
    assert parts[3] == str(int(short_config.stimulus.amplitude_v * 1000))
    assert parts[-1] == rhythm.as_string()
    assert event.channels == ("live1",)
    assert event.meta["peak_current_ua"] == pytest.approx(50.0)


def test_esp32_odrzuca_amplitude_ponad_twardy_limit(short_config: ExperimentConfig) -> None:
    """Druga linia obrony: nawet luzna konfiguracja nie przepchnie 2 V do probki."""
    from mycelial_orchestra.config import StimulusConfig

    luzna = StimulusConfig(amplitude_v=2.0, max_amplitude_v=3.0)
    device, _ = _fake_esp32(short_config)
    with device, pytest.raises(ValueError, match="przekracza limit"):
        device.stimulate(Rhythm.from_string("g", "xxxxxxxx"), luzna)


def test_esp32_zglasza_brak_danych(short_config: ExperimentConfig) -> None:
    link = LoopbackLink()
    link.on_write = lambda lnk, line: lnk.feed(f"R {line.split()[1]} OK")
    device = ESP32Device(short_config, link, read_timeout_s=0.01)
    with device, pytest.raises(TimeoutError, match="przestal nadawac"):
        device.read(5)


def test_esp32_zglasza_blad_polecenia(short_config: ExperimentConfig) -> None:
    link = LoopbackLink()
    link.on_write = lambda lnk, line: lnk.feed(f"R {line.split()[1]} AMPLITUDE_OUT_OF_RANGE")
    device = ESP32Device(short_config, link, read_timeout_s=0.01)
    with pytest.raises(RuntimeError, match="AMPLITUDE_OUT_OF_RANGE"):
        device.open()


def test_opis_urzadzenia_zawiera_rozdzielczosc() -> None:
    cfg = default_config()
    device, _ = _fake_esp32(cfg)
    info = device.describe()
    assert info["range_v"] == 0.256
    assert info["lsb_uv"] == pytest.approx(7.8125, rel=1e-3)
    assert info["simulated"] is False


class _FirmwareFake(LoopbackLink):
    """Uklad zachowujacy sie jak `main.cpp`: nadaje sam i gra jeden rytm naraz.

    Najwazniejsze jest to, ze na drugie polecenie S w trakcie grania odpowiada
    BUSY. Udawany uklad, ktory zawsze mowi OK, nie wykrylby takiego bledu.
    """

    def __init__(self) -> None:
        super().__init__()
        self.seq = 0
        self.busy_until = -1
        self.stimuli: list[list[str]] = []
        self.missing: set[int] = set()
        self.on_write = self._answer

    def _answer(self, _link: LoopbackLink, line: str) -> None:
        parts = line.split()
        status = "OK"
        if parts[0] == "S":
            if self.seq < self.busy_until:
                status = "BUSY"
            else:
                self.stimuli.append(parts)
                self.busy_until = self.seq + int(parts[5]) * int(parts[6]) * len(parts[7]) // 1000
        self.feed(f"R {parts[1]} {status}")

    def read_line(self, timeout_s: float) -> str | None:
        if self.incoming.empty():
            values = ["nan" if i in self.missing else str(10 * i) for i in range(8)]
            self.feed(f"D {self.seq} {self.seq * 1000} {' '.join(values)}")
            self.seq += 1
        return super().read_line(timeout_s)


def test_esp32_gra_we_wszystkich_pudelkach_jednym_poleceniem() -> None:
    """Pelna tura na ukladzie, ktory odrzuca drugi bodziec w trakcie pierwszego."""
    from mycelial_orchestra.ai.selector import TurnPlan
    from mycelial_orchestra.experiment import ExperimentRunner

    link = _FirmwareFake()
    cfg = default_config()
    with ESP32Device(cfg, link, read_timeout_s=0.1) as device:
        runner = ExperimentRunner(cfg, device)
        for i in range(2):
            rhythm = Rhythm.from_string("r", "x..x..x.")
            runner.run_turn(TurnPlan(index=i, rhythm=rhythm, agent="human", kind="human"))
    assert [s[2] for s in link.stimuli] == ["255", "255"]
    assert all(o.dropped_samples == 0 for o in runner.outcomes)


@pytest.mark.parametrize(
    ("mode", "pattern", "amplitude"),
    [("electrical", "x.......", "500"), ("tap", "x.......", "0")],
)
def test_esp32_rozroznia_impuls_i_stukanie(mode: str, pattern: str, amplitude: str) -> None:
    from dataclasses import replace

    link = _FirmwareFake()
    cfg = default_config()
    with ESP32Device(cfg, link, read_timeout_s=0.1) as device:
        stimulus = replace(cfg.stimulus, mode=mode)
        device.stimulate(Rhythm.from_string("r", pattern), stimulus)
        # ani cisza, ani tryb "none" nie moga uruchomic niczego w ukladzie
        device.stimulate(Rhythm.from_string("cisza", "........"), stimulus)
        device.stimulate(Rhythm.from_string("r", pattern), replace(stimulus, mode="none"))
    assert [s[3] for s in link.stimuli] == [amplitude]


def test_esp32_luka_dluzsza_niz_blok_nie_przesuwa_zegara() -> None:
    link = _FirmwareFake()
    with ESP32Device(default_config(), link, read_timeout_s=0.1) as device:
        first = device.read(2)
        link.seq += 5  # piec probek przepadlo, a czytamy po dwie
        blocks = [device.read(2) for _ in range(4)]
    joined = np.hstack([b.samples[1] for b in [first, *blocks]])
    assert np.isnan(joined).tolist() == [False] * 2 + [True] * 5 + [False] * 3


def test_esp32_przezywa_smieci_i_restart_ukladu() -> None:
    link = _FirmwareFake()
    with ESP32Device(default_config(), link, read_timeout_s=0.1) as device:
        device.read(5)
        link.feed("\ufffd\ufffd rst:0x1 (POWERON_RESET)")
        link.feed("# mycelial-orchestra esp32")
        link.seq = 0
        block = device.read(3)
    assert np.isfinite(block.samples).all()
    assert device.bad_lines == 1


def test_brak_modulu_to_brak_danych_a_nie_zero() -> None:
    link = _FirmwareFake()
    link.missing = {2, 3}
    with ESP32Device(default_config(), link, read_timeout_s=0.1) as device:
        block = device.read(3)
        assert device.self_test()["ok"] is False
    assert np.isnan(block.samples[2:4]).all()
    assert np.isfinite(block.samples[:2]).all()


def test_kanal_czyta_wejscie_z_konfiguracji() -> None:
    """Jedno pudelko podpiete do drugiego wejscia modulu 0x49 to czwarta liczba w linii."""
    from dataclasses import replace

    from mycelial_orchestra.config import ChannelConfig

    channel = ChannelConfig(index=0, name="live1", group="live", adc_address=0x49, adc_mux=3)
    cfg = replace(default_config(), channels=(channel,))
    with ESP32Device(cfg, _FirmwareFake(), read_timeout_s=0.1) as device:
        assert device.read(1).samples[0, 0] == pytest.approx(30e-6)


def test_wifi_laczy_sie_ponownie_po_zerwaniu() -> None:
    import socket
    import threading

    from mycelial_orchestra.devices.link import TcpLink

    server = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        for seq in (0, 7):  # po pierwszej linii zrywamy polaczenie
            conn, _ = server.accept()
            conn.sendall(f"D {seq} 0 1\n".encode())
            conn.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    link = TcpLink("127.0.0.1", server.getsockname()[1], reconnect_s=5.0)
    link.open()
    lines = [link.read_line(1.0) for _ in range(3)]
    link.close()
    thread.join(timeout=5.0)
    server.close()
    assert lines == ["D 0 0 1", None, "D 7 0 1"]
    assert link.reconnects == 1
