"""Orkiestra: instrument i glosnosc kazdego pudelka, na zywo i w zapisanej sesji."""

from __future__ import annotations

import http.client
import json
from pathlib import Path

import mido
import numpy as np
import pytest

from mycelial_orchestra import sonify
from mycelial_orchestra.cli import main
from mycelial_orchestra.config import ExperimentConfig, SonifyConfig
from mycelial_orchestra.notify import settings_path
from mycelial_orchestra.orchestra import (
    DEFAULT_VOLUME,
    FILE_NAME,
    INSTRUMENTS,
    OCTAVES,
    Orchestra,
    load_seats,
    tone,
)
from mycelial_orchestra.panel import PanelHub, PanelServer, PanelSound
from mycelial_orchestra.recording import Session, load_session

RATE = 22_050


def _loudness(notes: list[sonify.Note]) -> float:
    audio = sonify.render_wav(notes, cfg=SonifyConfig(sample_rate_hz=RATE))
    return float(np.sqrt(np.mean(audio**2)))


# ------------------------------------------------------------- instrumenty ---
@pytest.mark.parametrize("name", INSTRUMENTS)
def test_instrument_ma_wlasciwa_wysokosc_i_wybrzmiewa(name: str) -> None:
    instrument = INSTRUMENTS[name]
    frequency = 220.0 * 2 ** round((instrument.low - 45) / 12)
    audio = tone(instrument, frequency, 1.0, RATE)
    assert np.isfinite(audio).all()
    assert abs(audio[0]) < 0.01 and abs(audio[-1]) < 0.01  # bez trzaskow
    spectrum = np.abs(np.fft.rfft(audio))
    strongest = np.fft.rfftfreq(audio.size, 1 / RATE)[spectrum.argmax()]
    assert strongest == pytest.approx(frequency, rel=0.02)


def test_instrumenty_brzmia_roznie_i_maja_rozne_rejestry() -> None:
    cfg = SonifyConfig()
    roots = {i.id: i.tuned(cfg).root_midi for i in INSTRUMENTS.values()}
    assert {root % 12 for root in roots.values()} == {cfg.root_midi % 12}  # ta sama tonacja
    assert roots["bas"] < roots["smyczki"] < roots["flet"] < roots["dzwonki"]
    tones = [tone(i, 440.0, 0.5, RATE)[: RATE // 4] for i in INSTRUMENTS.values()]
    for a in range(len(tones)):
        for b in range(a):
            assert np.corrcoef(np.abs(tones[a]), np.abs(tones[b]))[0, 1] < 0.999


# ------------------------------------------------------------------- sklad ---
def test_domyslny_sklad(full_config: ExperimentConfig, tmp_path: Path) -> None:
    orchestra = Orchestra.open(full_config.channels, tmp_path)
    rows = orchestra.to_list()
    assert [r["name"] for r in rows] == [c.name for c in full_config.channels]
    assert len({r["instrument"] for r in rows}) == len(rows)
    assert [r["volume"] for r in rows] == [DEFAULT_VOLUME] * 4 + [0] * 4
    only_controls = Orchestra(full_config.control_channels)  # inaczej panel milczalby caly czas
    assert {r["volume"] for r in only_controls.to_list()} == {DEFAULT_VOLUME}


def test_zmiana_zostaje_w_sesji_i_na_nastepny_raz(
    full_config: ExperimentConfig, tmp_path: Path
) -> None:
    channels = full_config.channels
    first = Orchestra.open(channels, tmp_path / "a")
    first.tune("live1", instrument="harfa", volume=35)
    first.tune("live2", volume=0)

    def picked(o: Orchestra) -> list[tuple[str, int]]:
        return [(o.seat(n).instrument, o.seat(n).volume) for n in ("live1", "live2")]

    assert picked(Orchestra.open(channels, tmp_path / "nowa")) == [("harfa", 35), ("smyczki", 0)]
    # wznowiona sesja ma swoj sklad, nawet gdy inna zmienila ustawienia
    Orchestra.open(channels, tmp_path / "b").tune("live1", volume=90)
    assert picked(Orchestra.open(channels, tmp_path / "a")) == [("harfa", 35), ("smyczki", 0)]
    # mniejszy zestaw nie kasuje ustawien pozostalych pudelek
    Orchestra.open(channels[:1], tmp_path / "c").tune("live1", volume=10)
    assert picked(Orchestra.open(channels, tmp_path / "d")) == [("harfa", 10), ("smyczki", 0)]


def test_uszkodzone_ustawienia_nie_zatrzymuja_programu(
    full_config: ExperimentConfig, tmp_path: Path
) -> None:
    home = settings_path().with_name(FILE_NAME)
    home.parent.mkdir(parents=True)
    default = Orchestra(full_config.channels).to_list()
    for text in ("", "[]", '{"boxes": 3}', '{"boxes": {"live1": 3}}'):
        home.write_text(text, encoding="utf-8")
        assert Orchestra.open(full_config.channels, tmp_path).to_list() == default
    home.write_text(
        '{"boxes": {"live1": {"instrument": "tuba", "volume": 5}, '
        '"live2": {"instrument": "flet", "volume": 5}}}',
        encoding="utf-8",
    )
    seats = load_seats(home)
    assert seats is not None and set(seats) == {"live2"}


def test_blad_zapisu_nie_psuje_grania(
    full_config: ExperimentConfig, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    blocked = tmp_path / "plik"
    blocked.write_text("")  # w pliku nie da sie zalozyc katalogu
    orchestra = Orchestra(full_config.channels, session_dir=blocked)
    orchestra.tune("live1", volume=20)
    assert orchestra.seat("live1").volume == 20
    assert "orkiestry" in capsys.readouterr().err


# -------------------------------------------------------------------- nuty ---
def test_glosnosc_slychac_w_wav_i_midi(tmp_path: Path) -> None:
    def note(gain: float, t: float = 0.0) -> sonify.Note:
        return sonify.Note(t, 0.5, 60, 100, 0, "live1", instrument="flet", gain=gain)

    assert _loudness([note(1.0)]) > 3 * _loudness([note(0.25)]) > 0
    assert _loudness([note(0.0)]) == 0

    path = sonify.to_midi([note(1.0), note(0.25, 1.0), note(0.0, 2.0)], tmp_path / "a.mid")
    messages = list(mido.MidiFile(str(path)).tracks[0])
    assert [m.velocity for m in messages if m.type == "note_on"] == [100, 25]
    assert [m.program for m in messages if m.type == "program_change"] == [73]


def test_sesja_gra_instrumentami_ze_swojego_skladu(session: Session, tmp_path: Path) -> None:
    before = sonify.session_to_notes(session)
    assert {n.gain for n in before} == {1.0}  # nikt jej nie sluchal: graja wszyscy po rowno
    concert = sonify.concert_notes(session)
    assert {n.source for n in concert if n.gain > 0} == {
        c.name for c in session.config.live_channels
    }

    orchestra = Orchestra(session.config.channels, session_dir=session.path)
    orchestra.tune("live1", instrument="organy", volume=100)
    orchestra.tune("live2", volume=0)
    orchestra.tune("killed1", volume=50)
    notes = sonify.concert_notes(session)
    voices = {n.source: n for n in notes}
    assert voices["live1"].instrument == "organy"
    heard = {name for name, n in voices.items() if n.gain > 0}
    assert heard == {"live1", "live3", "live4", "killed1"}
    pool = sonify.scale_notes(
        "pentatonic_minor", INSTRUMENTS["organy"].tuned(SonifyConfig()).root_midi, OCTAVES
    )
    assert {n.midi_note for n in notes if n.source == "live1"} <= set(pool)
    # slepy test: pudelko wybrane po nazwie slychac, choc w panelu bylo wyciszone
    chosen = sonify.session_to_notes(session, channels=["killed2"])
    assert chosen and all(n.gain > 0 for n in chosen)

    assert main(["sonify", str(session.path), "--out", str(tmp_path / "out")]) == 0
    mapping = json.loads((tmp_path / "out" / "mapowanie.json").read_text(encoding="utf-8"))
    assert mapping["orkiestra"][0] == {"name": "live1", "instrument": "organy", "volume": 100}


# ------------------------------------------------------------------- panel ---
def _tune(server: PanelServer, body: str) -> int:
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5.0)
    conn.request("POST", "/api/orchestra", body=body, headers={"X-Myco-Key": server.key})
    response = conn.getresponse()
    response.read()
    conn.close()
    return response.status


def test_panel_zmienia_sklad_w_kazdym_trybie(short_config: ExperimentConfig) -> None:
    for mode in ("play", "listen"):
        hub = PanelHub(short_config, mode=mode)
        client = hub.connect()
        hello = json.loads(client.messages.get_nowait())
        assert [i["id"] for i in hello["instruments"]] == list(INSTRUMENTS)
        assert hello["orchestra"][0] == {"name": "live1", "instrument": "bas", "volume": 80}
        with PanelServer(hub, port=0) as server:
            assert _tune(server, '{"box":"live1","volume":25}') == 200
            assert _tune(server, '{"box":"live1","instrument":"marimba"}') == 200
            for bad in (
                '{"box":"live9","volume":25}',
                '{"box":"live1","volume":101}',
                '{"box":"live1","volume":NaN}',
                '{"box":"live1","volume":"glosno"}',
                '{"box":"live1","volume":true}',
                '{"box":"live1","instrument":"tuba"}',
                '{"box":"live1","instrument":["bas"]}',
            ):
                assert _tune(server, bad) == 400, bad
        # drugi telefon tez widzi zmiane
        states = [json.loads(client.messages.get_nowait())["orchestra"][0] for _ in range(2)]
        assert states[-1] == {"name": "live1", "instrument": "marimba", "volume": 25}


def test_panel_dostaje_nuty_z_numerem_pudelka(short_config: ExperimentConfig) -> None:
    hub = PanelHub(short_config)
    client = hub.connect()
    client.messages.get_nowait()
    notes = [
        sonify.Note(0.0, 1.0, 60, 80, 2, "live3", instrument="dzwonki", gain=0.0),
        sonify.Note(0.0, 1.0, 60, 80, 9, "rytm:x"),
    ]
    PanelSound(hub).play(notes)
    sent = json.loads(client.messages.get_nowait())["notes"]
    assert [row[5] for row in sent] == [2, -1]  # wyciszone tez ida: suwak moze je wlaczyc


def test_sesja_z_dzwiekiem_zapisuje_sklad(tmp_path: Path) -> None:
    quiet, loud = tmp_path / "cicha", tmp_path / "glosna"
    listen = ["listen", "--simulate", "--hours", "0.1", "--speed", "600"]
    assert main([*listen, "--out", str(quiet)]) == 0
    assert not (quiet / FILE_NAME).exists()
    assert main([*listen, "--record", str(tmp_path / "a.wav"), "--out", str(loud)]) == 0
    assert (loud / FILE_NAME).exists()
    assert Orchestra.of_session(load_session(loud)).seat("killed1").volume == 0
