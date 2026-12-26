"""Kreator podlaczenia: ocena odczytow, udawana plytka i przelaczanie w dzialajacym panelu.

Testy z plytka uruchamiaja prawdziwy firmware (`tests/board`) i lacza sie z nim
przez prawdziwy port szeregowy albo TCP. Prawdziwej plytki nie zastapia.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import socket
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest

import board
from mycelial_orchestra import cli, wizard
from mycelial_orchestra.album import Album
from mycelial_orchestra.config import ExperimentConfig, load_config
from mycelial_orchestra.devices.simulator import SimulatedMycelium
from mycelial_orchestra.experiment import ExperimentRunner
from mycelial_orchestra.panel import PanelHub, PanelServer
from mycelial_orchestra.preferences import Preferences
from mycelial_orchestra.recording import SessionWriter, load_session
from mycelial_orchestra.wizard import (
    Connection,
    Problem,
    Readings,
    UsbPort,
    Wizard,
    WizardError,
    judge,
    judge_channel,
    open_problem,
    parse_host,
    probe,
)

needs_board = pytest.mark.skipif(not board.available, reason="potrzebny Linux i kompilator g++")


@pytest.fixture
def first_setup() -> ExperimentConfig:
    return load_config(wizard.FIRST_SETUP)


# ---------------------------------------------------------- ocena odczytow ---
RNG = np.random.default_rng(1)
QUIET = RNG.normal(0.0, 0.01, 20)
ALIVE = 12.0 + np.linspace(0.0, 1.0, 20) + RNG.normal(0.0, 0.05, 20)
GONE = np.full(20, np.nan)


def _readings(*columns: np.ndarray, climate: tuple[float, float] | None = (21.0, 60.0)) -> Readings:
    return Readings(np.array([*columns, *[GONE] * (8 - len(columns))]), climate)


@pytest.mark.parametrize(
    ("mv", "stage", "status", "title"),
    [
        (QUIET, "dry", "ok", "Cisza"),
        (QUIET + 20.0, "dry", "bad", "powinien dać zero"),
        (QUIET * 30, "dry", "warn", "szumi"),
        (QUIET * 300, "dry", "bad", "szumi"),
        (np.full(20, 255.99), "dry", "bad", "poza zakresem"),
        (ALIVE, "needles", "ok", "Jest sygnał"),
        (QUIET, "needles", "warn", "płasko"),
        (np.full(20, -255.99), "needles", "bad", "poza zakresem"),
        (ALIVE + RNG.normal(0.0, 5.0, 20), "needles", "bad", "skacze"),
        (np.linspace(90.0, 40.0, 20), "needles", "warn", "ustala"),
        (np.where(np.arange(20) % 3 == 0, np.nan, ALIVE), "needles", "bad", "rwie"),
    ],
)
def test_ocena_jednego_wejscia(
    first_setup: ExperimentConfig, mv: np.ndarray, stage: Any, status: str, title: str
) -> None:
    found = judge_channel(mv, "live1", first_setup, stage=stage)
    assert (found.status, title in found.title) == (status, True), found
    assert bool(found.steps) == (status != "ok")


def test_pojedynczy_trzask_nie_ginie_w_medianie(first_setup: ExperimentConfig) -> None:
    mv = ALIVE.copy()
    mv[10] += 40.0
    assert judge_channel(mv, "live1", first_setup, stage="needles").status == "bad"


def test_modul_pod_zlym_adresem(first_setup: ExperimentConfig) -> None:
    found = judge(_readings(GONE, GONE, QUIET, QUIET), first_setup, "dry")
    assert "0x49" in found[0].title
    assert "0x48" in found[0].steps[0]


def test_czujnik_temperatury_zaweza_poszukiwania(first_setup: ExperimentConfig) -> None:
    sam_modul = judge(_readings(), first_setup, "dry")[0]
    oba = judge(_readings(climate=None), first_setup, "dry")[0]
    assert sam_modul.wires == (5, 6, 7, 8)
    assert set(oba.wires) >= {1, 2, 3, 4}


def test_klopot_na_wszystkich_wejsciach_to_punkt_odniesienia(first_setup: ExperimentConfig) -> None:
    out_of_range = np.full(20, 255.99)
    found = judge(_readings(out_of_range, out_of_range), first_setup, "dry")
    assert found[0].name == "Punkt odniesienia"
    # opornik kontrolny ocenia sie jak opornik takze wtedy, gdy w grzybni sa igly
    found = judge(_readings(ALIVE, QUIET), first_setup, "needles")
    assert [f.status for f in found] == ["ok", "ok", "ok"]


def test_brak_czujnika_temperatury_nie_blokuje(first_setup: ExperimentConfig) -> None:
    found = judge(_readings(QUIET, QUIET, climate=None), first_setup, "dry")
    assert [f.status for f in found] == ["ok", "ok", "warn"]


def test_numery_przewodow_sa_w_tabeli_na_stronie(first_setup: ExperimentConfig) -> None:
    page = (Path(wizard.__file__).parent / "web" / "wizard.js").read_text(encoding="utf-8")
    known = {int(n) for n in re.findall(r"^  (\d+): \[", page, re.MULTILINE)}
    used = {
        n
        for g in re.findall(r"wires=\(([\d, ]+)\)", Path(wizard.__file__).read_text("utf-8"))
        for n in map(int, filter(None, g.replace(" ", "").split(",")))
    }
    for stage in ("dry", "needles"):
        for bad in (np.full(20, 255.99), GONE):
            used |= {n for f in judge(_readings(bad, bad), first_setup, stage) for n in f.wires}
    assert used <= known
    assert known == set(range(1, 24))


# ------------------------------------------------------------- komunikaty ---
@pytest.mark.parametrize(
    ("error", "code"),
    [
        (OSError("could not open port 'COM3': PermissionError(13, 'Odmowa')"), "port_busy"),
        (OSError("could not open port 'COM3': FileNotFoundError(2, 'Nie ma')"), "port_gone"),
        # tak pyserial w Windows zglasza wyrwany kabel
        (OSError("ClearCommError failed (PermissionError(13, 'Odmowa', None, 5))"), "port_gone"),
    ],
)
def test_powod_bledu_portu(error: OSError, code: str) -> None:
    assert open_problem(error, Connection(port="COM3")).code == code


def test_brak_sterownika_ma_odnosnik(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        wizard, "devices_without_driver", lambda: [r"USB\VID_10C4&PID_EA60\0001 CP2102"]
    )
    problem = wizard.no_port_problem()
    assert problem.code == "no_driver"
    assert problem.link is not None and problem.link[1].startswith("https://www.silabs.com/")


def test_polecenia_dzialaja_ze_spacja_w_sciezce(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "executable", "/Python Projects/x/pythonw.exe")
    problem = wizard.flash_problem("COM7", "no_firmware", "")
    assert problem.commands[0].startswith('& "')
    assert "python.exe" in problem.commands[0]
    assert problem.commands[1].endswith("--upload-port COM7")


def test_brak_pyserial_mowi_co_zainstalowac(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "serial.tools", None)
    with pytest.raises(WizardError) as caught:
        wizard.usb_ports()
    assert caught.value.problem.commands[0].endswith("-m pip install pyserial")


def test_pytania_do_systemu_nie_wywracaja_kreatora() -> None:
    """W Windows (CI) sprawdza prawdziwe wywolania systemu, gdzie indziej ich brak."""
    assert wizard.on_mains() in (True, False, None)
    assert isinstance(wizard.devices_without_driver(), list)
    assert isinstance(wizard.usb_ports(), list)


@pytest.mark.parametrize("text", ["", "http://x", "a b", "1.2.3.4:0", "1.2.3.4:99999", "x/../y"])
def test_zly_adres_plytki(text: str) -> None:
    with pytest.raises(ValueError, match="192"):
        parse_host(text)


def test_adres_plytki() -> None:
    assert parse_host(" 192.168.1.42 ") == ("192.168.1.42", 3333)
    assert parse_host("plytka.local:4000") == ("plytka.local", 4000)


# ------------------------------------------------------------- konfiguracja ---
def test_nasluch_i_opornik_nie_udaja_grania(first_setup: ExperimentConfig) -> None:
    dry = Connection(port="COM3", stage="dry").configure(first_setup)
    assert dry.stimulus.mode == "none"
    assert not dry.live_channels
    play = Connection(port="COM3", mode="play").configure(first_setup)
    assert play == first_setup  # bodziec i jego limity bez zmian


# -------------------------------------------------------- udawana plytka ---
@pytest.fixture(scope="session")
def programs(tmp_path_factory: pytest.TempPathFactory) -> dict[bool, Path]:
    folder = tmp_path_factory.mktemp("board")
    return {wifi: board.build(folder, wifi=wifi) for wifi in (False, True)}


@pytest.fixture
def plate(programs: dict[bool, Path], tmp_path: Path) -> Iterator[board.Board]:
    made = board.Board(programs[False], tmp_path / "plytka")
    made.plug()
    yield made
    made.unplug()


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch, plate: board.Board) -> None:
    monkeypatch.setattr(wizard, "CHECK_SAMPLES", 4)
    monkeypatch.setattr(wizard, "CLIMATE_S", 1.0)
    monkeypatch.setattr(wizard, "on_mains", lambda: False)
    monkeypatch.setattr(
        wizard,
        "usb_ports",
        lambda: [UsbPort(plate.port, "", 0x10C4)] if plate._process else [],
    )


def _finish(w: Wizard, action: str, **data: Any) -> dict[str, Any]:
    w.handle(f"/api/wizard/{action}", data)
    return _until(lambda: w.state(), lambda s: not s["busy"])


def _until(
    ask: Callable[[], dict[str, Any]], ready: Callable[[dict[str, Any]], Any], limit_s: float = 45.0
) -> dict[str, Any]:
    deadline = time.monotonic() + limit_s
    while not ready(state := ask()):
        assert time.monotonic() < deadline, state
        time.sleep(0.05)
    return state


@needs_board
@pytest.mark.usefixtures("quick")
def test_kreator_znajduje_plytke_i_opisuje_awarie(
    plate: board.Board, first_setup: ExperimentConfig
) -> None:
    w = Wizard(first_setup)
    state = _finish(w, "find")
    assert state["problem"] is None
    assert state["board"]["firmware"] == 3

    assert _finish(w, "check", stage="dry")["passed"]
    plate.set(c0="mycelium")
    assert _finish(w, "check", stage="needles")["findings"][0]["status"] == "ok"
    plate.set(c0="open")
    state = _finish(w, "check", stage="needles")
    assert not state["passed"]
    assert "poza zakresem" in state["findings"][0]["title"]
    plate.set(adc="49")
    assert "0x49" in _finish(w, "check", stage="dry")["findings"][0]["title"]
    plate.set(adc="-")
    assert "nie odpowiada" in _finish(w, "check", stage="dry")["findings"][0]["title"]
    assert plate.pulses == []  # sprawdzanie nigdy nie wysyla impulsu


@needs_board
@pytest.mark.usefixtures("quick")
def test_modul_na_luznym_przewodzie(plate: board.Board, first_setup: ExperimentConfig) -> None:
    """Modul znika co druga sekunde: probki przepadaja, a zegar zapisu nie."""
    plate.set(flaky=1)
    w = Wizard(first_setup)
    _finish(w, "find")
    state = _finish(w, "check", stage="dry")
    assert "rwie" in state["findings"][0]["title"] + state["findings"][1]["title"]


@needs_board
def test_wyrwany_kabel_w_trakcie_sprawdzania(
    plate: board.Board, quick: None, first_setup: ExperimentConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(wizard, "CHECK_SAMPLES", 60)
    w = Wizard(first_setup)
    _finish(w, "find")
    w.handle("/api/wizard/check", {"stage": "dry"})
    _until(w.state, lambda s: s["progress"] >= 1)
    plate.unplug()
    state = _until(w.state, lambda s: not s["busy"])
    assert state["problem"]["code"] == "port_gone"
    assert state["board"] is None
    assert _finish(w, "find")["problem"]["code"] == "no_port"
    plate.plug()
    assert _finish(w, "find")["board"]


@needs_board
def test_przerwanie_sprawdzania(
    plate: board.Board, quick: None, first_setup: ExperimentConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(wizard, "CHECK_SAMPLES", 60)
    w = Wizard(first_setup)
    _finish(w, "find")
    w.handle("/api/wizard/check", {"stage": "dry"})
    with pytest.raises(ValueError, match="kończę"):
        w.handle("/api/wizard/find", {})
    state = _finish(w, "cancel")
    assert (state["problem"], state["findings"]) == (None, None)
    assert _finish(w, "find")["board"]  # port jest zwolniony


@needs_board
def test_plytka_bez_naszego_programu(monkeypatch: pytest.MonkeyPatch) -> None:
    import tty

    monkeypatch.setattr(wizard, "SILENT_S", 1.0)
    master, slave = os.openpty()
    tty.setraw(slave)
    os.write(master, b"\xf0\x9f\x00ets Jul 29 2019\r\nHello World\r\n")
    with pytest.raises(WizardError) as caught:
        probe(Connection(port=os.ttyname(slave)), "x", lambda: False)
    os.close(master)
    os.close(slave)
    assert caught.value.problem.code == "no_firmware"


@needs_board
def test_plytka_z_wifi(
    programs: dict[bool, Path],
    tmp_path: Path,
    first_setup: ExperimentConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wizard, "CHECK_SAMPLES", 4)
    monkeypatch.setattr(wizard, "usb_ports", lambda: [])
    plate = board.Board(programs[True], tmp_path / "wifi", c0="mycelium")
    port = plate.plug()
    try:
        host = f"127.0.0.1:{plate.tcp_port}"
        usb = probe(Connection(port=port), "x", lambda: False)
        assert usb.wifi_ip == "127.0.0.1"  # adres odczytany po kablu
        w = Wizard(first_setup)
        assert not _finish(w, "find", host=host)["board"]["usb"]
        assert _finish(w, "check", stage="needles")["passed"]
        # nastepnym razem sam pamieta adres
        assert _finish(Wizard(first_setup), "find")["board"]["where"].startswith("Wi-Fi")
    finally:
        plate.unplug()
    assert _finish(w, "find", host=host)["problem"]["code"] == "wifi_unreachable"


def test_inna_wersja_programu_w_plytce() -> None:
    server = socket.create_server(("127.0.0.1", 0))

    def answer() -> None:
        client, _ = server.accept()
        with client, client.makefile("rw") as lines:
            token = lines.readline().split()[1]
            lines.write(f"L 1 INFO mycelial-orchestra fw=2 channels=8\nR {token} OK\n")
            lines.flush()
            lines.readline()

    threading.Thread(target=answer, daemon=True).start()
    with server, pytest.raises(WizardError) as caught:
        probe(Connection(host="127.0.0.1", tcp_port=server.getsockname()[1]), "x", lambda: False)
    assert caught.value.problem.code == "old_firmware"


# ----------------------------------------------------- blokady przelaczania ---
def _ready(first_setup: ExperimentConfig, stage: Any, **connection: Any) -> Wizard:
    w = Wizard(first_setup)
    w._board = wizard.Board(Connection(**(connection or {"port": "COM3"})), "x", 3)
    w._stage = stage
    w._findings = []
    return w


@pytest.mark.parametrize(
    ("stage", "data", "why"),
    [
        ("dry", {"mode": "play", "stimulus_ready": True, "no_mains": True}, "opornikach"),
        ("needles", {"mode": "listen"}, "gniazdka"),
        ("needles", {"mode": "play", "no_mains": True}, "impuls"),
        ("needles", {"mode": "tanczymy", "no_mains": True}, "wybierz"),
    ],
)
def test_przelaczenie_wymaga_potwierdzen(
    first_setup: ExperimentConfig,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    data: dict[str, Any],
    why: str,
) -> None:
    monkeypatch.setattr(wizard, "on_mains", lambda: False)  # komputer testowy bywa na zasilaczu
    w = _ready(first_setup, stage)
    with pytest.raises(ValueError, match=why):
        w.handle("/api/wizard/switch", data)
    assert w.take_switch() == []


def test_ladowarka_blokuje_igly_na_kablu(
    first_setup: ExperimentConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(wizard, "on_mains", lambda: True)
    data = {"mode": "listen", "no_mains": True}
    with pytest.raises(ValueError, match="ładowarki"):
        _ready(first_setup, "needles").handle("/api/wizard/switch", data)
    w = _ready(first_setup, "needles", host="192.168.1.42")  # Wi-Fi: laptop nie dotyka ukladu
    w.handle("/api/wizard/switch", data)
    assert w.take_switch() == [Connection(host="192.168.1.42")]


def test_bez_udanego_sprawdzenia_nie_ma_przelaczenia(first_setup: ExperimentConfig) -> None:
    w = _ready(first_setup, "needles")
    w._findings = [wizard.Finding("live1", "bad", "")]
    with pytest.raises(ValueError, match="najpierw sprawdź"):
        w.handle("/api/wizard/switch", {"mode": "listen", "no_mains": True})


def test_kreator_jest_za_kluczem_i_tylko_w_panelu_do_grania(
    short_config: ExperimentConfig,
) -> None:
    with PanelServer(PanelHub(short_config), port=0, key="klucz") as server:
        app = _App(server.port, "klucz")
        assert app.post("state")[0] == 400
        server.wizard = Wizard(short_config)
        assert app.post("state")[0] == 200
        assert _App(server.port, "zly").post("state")[0] == 403


# ------------------------------------------------------ caly program naraz ---
class _App:
    """Dzialajacy `myco panel`, sterowany tak, jak robi to strona."""

    def __init__(self, port: int, key: str) -> None:
        self.port, self.key = port, key

    def post(self, action: str, **data: Any) -> tuple[int, dict[str, Any]]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10.0)
        headers = {"X-Myco-Key": self.key}
        conn.request("POST", f"/api/wizard/{action}", json.dumps(data), headers)
        reply = conn.getresponse()
        body = json.loads(reply.read())
        conn.close()
        return reply.status, body

    def get(self, path: str) -> dict[str, Any]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10.0)
        conn.request("GET", f"{path}?k={self.key}")
        reply = conn.getresponse()
        body = json.loads(reply.read())
        conn.close()
        assert reply.status == 200, body
        return body

    def do(self, action: str, **data: Any) -> dict[str, Any]:
        status, body = self.post(action, **data)
        assert status == 200, body
        return _until(lambda: self.post("state")[1]["wizard"], lambda s: not s["busy"])


@pytest.fixture
def running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[..., tuple[_App, PanelServer]]]:
    monkeypatch.chdir(tmp_path)
    servers: list[PanelServer] = []
    opened = threading.Event()
    threads: list[threading.Thread] = []

    def start(*options: str) -> tuple[_App, PanelServer]:
        def on_panel(server: PanelServer) -> None:
            servers.append(server)
            opened.set()

        args = cli.build_parser().parse_args(
            ["panel", "--no-browser", "--local", "--panel-port", "0", *options]
        )
        thread = threading.Thread(target=cli._play_panel, args=(args, on_panel), daemon=True)
        thread.start()
        threads.append(thread)
        assert opened.wait(10)
        return _App(servers[0].port, servers[0].key), servers[0]

    yield start
    servers[-1].hub.leave()
    threads[0].join(20)
    assert not threads[0].is_alive()


def _two_sessions(folder: Path) -> list[Any]:
    return [load_session(p) for p in sorted((folder / "data").iterdir())[:2]]


@needs_board
@pytest.mark.usefixtures("quick")
def test_z_symulacji_na_zywa_grzybnie_i_z_powrotem(
    plate: board.Board, running: Callable[..., Any], tmp_path: Path
) -> None:
    app, server = running("--simulate")
    plate.set(c0="mycelium")
    assert app.do("find")["board"]
    assert app.do("check", stage="needles")["passed"]
    state = app.do("switch", mode="listen", no_mains=True)
    assert state["current"]["mode"] == "listen"
    assert not server.hub.simulated
    _until(lambda: server.hub.snapshot(), lambda s: len(s["history"]["t"]) >= 3)
    assert app.post("find")[0] == 400  # port jest zajety przez pomiar
    assert app.do("simulate")["current"] is None
    assert server.hub.simulated

    simulated, live = _two_sessions(tmp_path)
    assert simulated.meta["device"]["simulated"] is not False
    assert live.meta["device"]["simulated"] is False
    assert [c.name for c in live.config.channels] == ["live1", "opornik"]
    assert np.nanmedian(live.signals[0]) == pytest.approx(0.0125, abs=0.003)
    assert plate.pulses == []


@needs_board
@pytest.mark.usefixtures("quick")
def test_granie_przez_kreator_trzyma_limit_napiecia(
    plate: board.Board, running: Callable[..., Any], tmp_path: Path
) -> None:
    config = tmp_path / "krotka.toml"
    config.write_text(
        wizard.FIRST_SETUP.read_text(encoding="utf-8")
        + "[turn]\nbaseline_s = 2.0\nstimulus_s = 32.0\nlisten_s = 5.0\nrest_s = 1.0\n"
        + "[stimulus]\nslot_s = 4.0\nrepeats = 1\n[analysis]\nguard_s = 1.0\n",
        encoding="utf-8",
    )
    app, server = running("--simulate", "--config", str(config))
    plate.set(c0="mycelium")
    app.do("find")
    app.do("check", stage="needles")
    assert plate.pulses == []
    assert app.do("switch", mode="play", no_mains=True, stimulus_ready=True)["current"]
    server.hub.command("/api/rhythm", {"pattern": "xxxxxxxx"})
    _until(lambda: {"n": len(plate.pulses)}, lambda s: s["n"] >= 8)
    levels = {int(line.split()[1]) for line in plate.pulses}
    # 0,5 V to po 0,25 V w kazda strone od 1,65 V, czyli 19 stopni z 255
    assert levels == {128 - 20, 128 + 19}


@needs_board
@pytest.mark.usefixtures("quick")
def test_pozostale_funkcje_ida_za_przelaczeniem(
    plate: board.Board,
    running: Callable[..., Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Album, ekran "Co polubila grzybnia", orkiestra i film po przejsciu na plytke."""
    drawing, finish = threading.Event(), threading.Event()

    def slow_film(session: Path, out: Path, *, progress: Callable[[float], None]) -> float:
        drawing.set()
        assert finish.wait(30)
        progress(1.0)  # rzuca wyjatek, jesli ktos przerwal film
        out.write_bytes(b"film")
        return 12.0

    monkeypatch.setattr("mycelial_orchestra.film.make_film", slow_film)
    monkeypatch.setattr("mycelial_orchestra.film.ensure_libraries", lambda say: None)
    app, server = running("--simulate")
    before = server.hub
    before.make_film()
    assert drawing.wait(10)
    plate.set(c0="mycelium")
    app.do("find")
    app.do("check", stage="needles")
    assert app.do("switch", mode="listen", no_mains=True)["current"]
    _until(lambda: server.hub.snapshot(), lambda s: len(s["history"]["t"]) >= 3)

    simulated, live = sorted((tmp_path / "data").iterdir())
    rows = {r["folder"]: r for r in app.get("/api/album")["sessions"]}
    assert rows[live.name]["state"] == "recording" and rows[live.name]["simulated"] is False
    assert rows[simulated.name]["state"] != "recording"
    # "Co polubila grzybnia" domyslnie pokazuje te sesje, ktora trwa
    assert app.get("/api/likes")["simulated"] is False

    assert [b["name"] for b in server.hub.snapshot()["orchestra"]] == ["live1", "opornik"]
    server.hub.command("/api/orchestra", {"box": "live1", "volume": 30})
    assert '"volume": 30' in (live / "orkiestra.json").read_text(encoding="utf-8")

    finish.set()
    before.film.wait()
    assert before.film.state["status"] == "done"
    assert list(simulated.glob("koncert-*.mp4"))
    assert server.hub.film.state["status"] == "idle"


def test_proba_na_opornikach_nie_udaje_grzybni(
    first_setup: ExperimentConfig, tmp_path: Path
) -> None:
    cfg = Connection(port="COM3", stage="dry", mode="listen").configure(first_setup)
    plate = SimulatedMycelium(cfg, seed=1)
    described = plate.describe() | {"simulated": False}
    with plate, SessionWriter(tmp_path / "proba", cfg, device=described) as writer:
        ExperimentRunner(cfg, plate, writer, None).listen_only(300.0, chunk_s=60.0)
    album = Album(None, tmp_path)
    (row,) = album.entries()
    assert (row["live"], row["state"]) == (False, "dry")
    with pytest.raises(ValueError, match="nie ma żywej grzybni"):
        album.track(row["id"])
    assert "Próba bez grzybni" in Preferences(tmp_path / "proba").view()["sets"][0]["label"]


def test_po_koncu_pomiaru_nie_ma_czego_przelaczac(first_setup: ExperimentConfig) -> None:
    w = Wizard(first_setup)
    w.finish()
    assert w.handle("/api/wizard/state", {})["current"] is None
    with pytest.raises(ValueError, match="zakończył"):
        w.handle("/api/wizard/find", {})


@needs_board
@pytest.mark.usefixtures("quick")
def test_plytka_znika_w_chwili_przelaczania(
    plate: board.Board, running: Callable[..., Any]
) -> None:
    app, server = running("--simulate")
    app.do("find")
    assert app.do("check", stage="dry")["passed"]
    plate.unplug()
    state = app.do("switch", mode="listen")
    assert state["current"] is None
    assert state["problem"]["code"] == "switch_failed"
    assert server.hub.simulated and not server.hub.finished


def test_problem_da_sie_wyslac_na_strone(first_setup: ExperimentConfig) -> None:
    w = Wizard(first_setup)
    w._problem = Problem("x", "tytuł", link=("a", "https://example.com"))
    assert json.loads(json.dumps(w.state()))["problem"]["link"][0] == "a"
    assert replace(w._problem, code="y").code == "y"
