"""Panel: prawdziwy serwer HTTP na losowym porcie, bez przegladarki."""

from __future__ import annotations

import http.client
import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from mycelial_orchestra.ai.selector import RhythmSelector
from mycelial_orchestra.config import ExperimentConfig
from mycelial_orchestra.devices.simulator import SimulatedMycelium
from mycelial_orchestra.experiment import ExperimentRunner
from mycelial_orchestra.guard import Alert
from mycelial_orchestra.instruments import PhraseBook
from mycelial_orchestra.live import PlayFinished
from mycelial_orchestra.panel import (
    MAX_AUDIO_BYTES,
    MAX_QUEUE,
    PanelHub,
    PanelInput,
    PanelServer,
    PanelSound,
    PulseDetector,
    qr_svg,
    qr_terminal,
)
from mycelial_orchestra.rhythms import library
from mycelial_orchestra.sonify import Note
from mycelial_orchestra.transcribe import ANALYSIS_RATE_HZ


@pytest.fixture
def server(short_config: ExperimentConfig) -> Iterator[PanelServer]:
    with PanelServer(PanelHub(short_config), port=0, key="klucz") as running:
        yield running


def _get(server: PanelServer, path: str) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5.0)
    conn.request("GET", path)
    response = conn.getresponse()
    body = response.read()
    conn.close()
    return response.status, body


def _post(
    server: PanelServer, path: str, body: str | bytes, *, key: str = "klucz"
) -> tuple[int, dict[str, Any]]:
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5.0)
    conn.request(
        "POST",
        path,
        body=body.encode() if isinstance(body, str) else body,
        headers={"X-Myco-Key": key},
    )
    response = conn.getresponse()
    data = json.loads(response.read())
    conn.close()
    return response.status, data


class _Events:
    """Najprostszy odbiorca strumienia zdarzen."""

    def __init__(self, server: PanelServer) -> None:
        self.conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5.0)
        self.conn.request("GET", f"/events?k={server.key}")
        self.response = self.conn.getresponse()

    def next(self) -> dict[str, Any]:
        while True:
            line = self.response.readline().decode()
            if line.startswith("data: "):
                return dict(json.loads(line[6:]))

    def until(self, kind: str) -> dict[str, Any]:
        while (message := self.next())["type"] != kind:
            pass
        return message

    def close(self) -> None:
        self.response.close()
        self.conn.close()


# ----------------------------------------------------------------- serwer ---
@pytest.mark.parametrize(
    "path", ["/", "/panel.css", "/panel.js", "/colony.js", "/album.js", "/album.css"]
)
def test_pliki_strony_sa_w_pakiecie(server: PanelServer, path: str) -> None:
    status, body = _get(server, path)
    assert status == 200
    assert len(body) > 500


def test_bez_klucza_nie_widac_danych_i_nie_da_sie_grac(server: PanelServer) -> None:
    assert _get(server, "/events")[0] == 403
    assert _get(server, "/events?k=zly")[0] == 403
    assert _get(server, "/phone.svg")[0] == 403
    status, _ = _post(server, "/api/rhythm", '{"pattern":"x.x.x.x."}', key="zly")
    assert status == 403
    assert server.hub.next_request() is None


@pytest.mark.parametrize("path", ["/panel.py", "/../panel.py", "/web/panel.js", "/api/rhythm"])
def test_nieznana_strona_to_404(server: PanelServer, path: str) -> None:
    assert _get(server, path)[0] == 404


def test_rytm_z_telefonu_trafia_do_kolejki(server: PanelServer) -> None:
    assert _post(server, "/api/rhythm", '{"pattern":"x..x..x."}')[0] == 200
    assert _post(server, "/api/rhythm", '{"pattern":"ai"}')[0] == 200
    assert [server.hub.next_request() for _ in range(3)] == ["x..x..x.", "ai", None]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/rhythm", '{"pattern":"x..x"}'),
        ("/api/rhythm", '{"pattern":"abcdefgh"}'),
        ("/api/rhythm", "{}"),
        ("/api/rhythm", "[]"),
        ("/api/rhythm", "nie json"),
        ("/api/wszystko", "{}"),
    ],
)
def test_zle_polecenie_dostaje_wyjasnienie(server: PanelServer, path: str, body: str) -> None:
    status, data = _post(server, path, body)
    assert status == 400
    assert data["error"]
    assert server.hub.next_request() is None


def test_za_duze_zadanie_jest_odrzucane(server: PanelServer) -> None:
    assert _post(server, "/api/rhythm", "x" * 2000)[0] == 413


def test_kolejka_ma_koniec(server: PanelServer) -> None:
    codes = [
        _post(server, "/api/rhythm", '{"pattern":"x.x.x.x."}')[0] for _ in range(MAX_QUEUE + 1)
    ]
    assert codes == [200] * MAX_QUEUE + [400]
    assert _post(server, "/api/clear", "{}")[0] == 200
    assert server.hub.next_request() is None


def test_panel_bez_grania_nie_przyjmuje_rytmow(short_config: ExperimentConfig) -> None:
    with PanelServer(PanelHub(short_config, mode="ear"), port=0) as server:
        status, data = _post(server, "/api/rhythm", '{"pattern":"x.x.x.x."}', key=server.key)
    assert status == 400
    assert "tylko pokazuje" in data["error"]


def test_zajety_port_nie_jest_problemem(short_config: ExperimentConfig) -> None:
    with (
        PanelServer(PanelHub(short_config), port=18765) as first,
        PanelServer(PanelHub(short_config), port=18765) as second,
    ):
        assert first.port != second.port


def test_kod_qr_tylko_gdy_telefon_moze_wejsc(server: PanelServer) -> None:
    assert server.phone_url is None
    assert _get(server, "/phone.svg?k=klucz")[0] == 404
    assert qr_svg("http://192.168.1.2:8765/?k=abc").startswith(b"<?xml")
    assert len(qr_terminal("ntfy://ntfy.sh/abc").splitlines()) > 10


# ----------------------------------------------------------------- frazy ---
NOTES = '{"notes":[[0,0.4,57,90],[0.5,0.4,60,60],[1.0,0.4,64,90]]}'


@pytest.fixture
def live_panel(short_config: ExperimentConfig, tmp_path: Path) -> Iterator[PanelServer]:
    cfg = replace(short_config, stimulus=short_config.stimulus.for_music())
    selector = RhythmSelector([r.tiled(32) for r in library(size=6, seed=3)], cfg.ai)
    hub = PanelHub(cfg)
    hub.use_book(PhraseBook(selector, slots=32, folder=tmp_path / "frazy"))
    with PanelServer(hub, port=0, key="klucz") as running:
        yield running


def test_fraza_z_pianina_czeka_na_zgode(live_panel: PanelServer, tmp_path: Path) -> None:
    status, data = _post(live_panel, "/api/notes", NOTES)
    phrase = data["phrase"]
    assert status == 200
    assert (phrase["name"], phrase["key"], phrase["strokes"]) == ("fraza-01", "a-moll", 3)
    # podglad rysuje impuls numer i w chwili i * step, czyli pod jego nuta
    hits = [i * phrase["step"] for i, c in enumerate(phrase["pattern"]) if c == "x"]
    assert hits == pytest.approx(sorted({n[0] for n in phrase["notes"]}), abs=phrase["step"] / 2)
    assert live_panel.hub.next_request() is None  # samo zagranie jeszcze nic nie wysyla
    assert not (tmp_path / "frazy").exists()

    assert _post(live_panel, "/api/phrase", '{"name":"fraza-01"}')[0] == 200
    assert _post(live_panel, "/api/phrase", '{"name":"fraza-01"}')[0] == 200  # jeszcze raz to samo
    snapshot = live_panel.hub.snapshot()
    assert snapshot["queue"] == ["♪fraza-01", "♪fraza-01"]
    assert snapshot["phrases"] == [{"name": "fraza-01", "key": "a-moll"}]
    assert (tmp_path / "frazy" / "fraza-01.json").exists()
    assert live_panel.hub.book is not None
    plan = PanelInput(live_panel.hub, live_panel.hub.book.selector)()
    assert plan is not None and plan.agent == "human"
    assert plan.rhythm.levels_text == phrase["levels"]


def test_nagranie_z_mikrofonu_przegladarki(live_panel: PanelServer, tmp_path: Path) -> None:
    t = np.arange(ANALYSIS_RATE_HZ // 2) / ANALYSIS_RATE_HZ
    tone = sum(np.sin(2 * np.pi * 220 * k * t) / k for k in (1, 2, 3, 4)) * np.exp(-6 * t) * 0.3
    audio = np.concatenate([np.zeros(4000), np.tile(tone, 3)])
    pcm = (audio * 32767).astype("<i2").tobytes()
    status, data = _post(live_panel, "/api/audio", pcm)
    assert status == 200
    assert data["phrase"]["strokes"] == 3
    assert _post(live_panel, "/api/phrase", json.dumps({"name": data["phrase"]["name"]}))[0] == 200
    assert (tmp_path / "frazy" / "fraza-01.wav").exists()


@pytest.mark.parametrize(
    ("path", "body", "status"),
    [
        ("/api/audio", b"\0" * 20_000, 400),
        ("/api/audio", b"", 400),
        ("/api/audio", b"\0" * (MAX_AUDIO_BYTES + 1), 413),
        ("/api/notes", '{"notes":[]}', 400),
        ("/api/notes", '{"notes":[[0,1,300,80]]}', 400),
        ("/api/phrase", '{"name":"../../x"}', 400),
    ],
)
def test_zla_fraza_dostaje_wyjasnienie(
    live_panel: PanelServer, path: str, body: str | bytes, status: int
) -> None:
    got, data = _post(live_panel, path, body)
    assert (got, bool(data["error"])) == (status, True)
    assert live_panel.hub.next_request() is None


def test_fraza_wymaga_klucza_i_trybu_grania(live_panel: PanelServer, server: PanelServer) -> None:
    assert _post(live_panel, "/api/notes", NOTES, key="zly")[0] == 403
    assert _post(live_panel, "/api/audio", b"\0" * 5000, key="zly")[0] == 403
    assert _post(server, "/api/notes", NOTES)[0] == 400  # bez repertuaru


def test_wystukany_rytm_wypelnia_siatke_frazy(live_panel: PanelServer) -> None:
    assert _post(live_panel, "/api/rhythm", '{"pattern":"x..x..x."}')[0] == 200
    assert live_panel.hub.book is not None
    plan = PanelInput(live_panel.hub, live_panel.hub.book.selector)()
    assert plan is not None
    assert plan.rhythm.as_string() == "x..x..x." * 4


# --------------------------------------------------------------- strumien ---
def test_strona_widzi_caly_przebieg_tury(short_config: ExperimentConfig) -> None:
    hub = PanelHub(short_config, speed=60.0, simulated=True)
    selector = RhythmSelector(library(size=6, seed=3), short_config.ai)
    device = SimulatedMycelium(short_config, seed=1)
    with PanelServer(hub, port=0) as server, device:
        page = _Events(server)
        hello = page.next()
        hub.command("/api/rhythm", {"pattern": "x..x..x."})
        runner = ExperimentRunner(short_config, device, None, selector, listeners=[hub])
        runner.play(PanelInput(hub, selector), max_turns=2)
        block = page.until("block")
        rhythm = page.until("rhythm")["rhythm"]
        turn = page.until("result")["turn"]
        hub.finish()
        page.until("finished")
        page.close()
        late = _Events(server)
        snapshot = late.next()
        late.close()
    assert hello["type"] == "hello"
    assert [c["name"] for c in hello["channels"]] == [c.name for c in short_config.channels]
    assert len(block["v"]) == len(short_config.channels)
    assert rhythm["pattern"] == "x..x..x."
    assert turn["pattern"] == "x..x..x."
    assert turn["agent"] == "human"
    # kto wejdzie pozniej, dostaje cala historie
    assert len(snapshot["turns"]) == 2
    assert len(snapshot["history"]["t"]) == 120
    assert snapshot["finished"]


def test_braki_danych_nie_psuja_json(short_config: ExperimentConfig) -> None:
    hub = PanelHub(short_config)
    device = SimulatedMycelium(short_config, seed=1)
    with device:
        block = device.read(5)
    block.samples[0] = np.nan
    client = hub.connect()
    hub.on_block("rest", block, 0.0)
    client.messages.get_nowait()
    data = json.loads(client.messages.get_nowait())
    assert data["v"][0] == [None] * 5


def test_ostrzezenie_wisi_az_minie(short_config: ExperimentConfig) -> None:
    hub = PanelHub(short_config)
    hub.on_alert(Alert("electrode:live2", "critical", "live2: elektroda", "", 60.0))
    hub.on_alert(Alert("heartbeat", "info", "Wszystko gra", "", 90.0))
    assert [a["key"] for a in hub.snapshot()["active"]] == ["electrode:live2"]
    hub.on_alert(Alert("electrode:live2", "info", "Minęło", "", 120.0, resolved=True))
    assert hub.snapshot()["active"] == []
    assert len(hub.snapshot()["alerts"]) == 3


def test_uspiony_telefon_nie_zatyka_pomiaru(short_config: ExperimentConfig) -> None:
    hub = PanelHub(short_config)
    client = hub.connect()
    for _ in range(1000):
        hub.on_waiting()
    assert client.lost
    assert hub.n_clients == 0


def test_nuty_ida_do_przegladarki(short_config: ExperimentConfig) -> None:
    hub = PanelHub(short_config)
    client = hub.connect()
    PanelSound(hub).play([Note(0.1, 0.5, 60, 80, 1, source="live1")])
    client.messages.get_nowait()
    assert json.loads(client.messages.get_nowait())["notes"] == [[0.1, 0.5, 60, 80, 1, 0]]


# ------------------------------------------------------------------ rytmy ---
def test_ludzie_maja_pierwszenstwo_przed_programem(short_config: ExperimentConfig) -> None:
    hub = PanelHub(short_config)
    source = PanelInput(hub, RhythmSelector(library(size=6, seed=3), short_config.ai))
    hub.command("/api/rhythm", {"pattern": "xx..xx.."})
    first, second = source(), source()
    assert first is not None and first.rhythm.as_string() == "xx..xx.."
    assert second is not None and second.agent != "human"
    hub.command("/api/autopilot", {"on": False})
    assert source() is None
    hub.command("/api/stop", {})
    with pytest.raises(PlayFinished):
        source()


def test_rozblysk_tylko_przy_prawdziwym_skoku() -> None:
    rng = np.random.default_rng(0)
    detector = PulseDetector(600)
    quiet = [detector.feed(rng.normal(0.0, 0.03, 5)) for _ in range(200)]
    assert quiet == [None] * 200
    spike = [detector.feed(np.full(5, height)) for height in (1.0, 3.0, 2.0, 0.5)]
    assert spike == [pytest.approx(1.0, abs=0.05), None, None, None]
    assert detector.feed(np.full(5, np.nan)) is None
