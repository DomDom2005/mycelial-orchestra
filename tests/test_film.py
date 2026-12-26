"""Film z koncertu: gotowy plik jest rozkodowany z powrotem i sprawdzony."""

from __future__ import annotations

import http.client
import json
import shutil
import subprocess
import sys
import time
import tomllib
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import av
import numpy as np
import pytest

from mycelial_orchestra import film
from mycelial_orchestra.ai.selector import RhythmSelector
from mycelial_orchestra.cli import main
from mycelial_orchestra.config import ExperimentConfig
from mycelial_orchestra.devices.base import Block
from mycelial_orchestra.devices.simulator import SimulatedMycelium
from mycelial_orchestra.experiment import ExperimentRunner
from mycelial_orchestra.live import human_plan
from mycelial_orchestra.orchestra import Orchestra
from mycelial_orchestra.panel import PanelHub, PanelServer
from mycelial_orchestra.phrase import Phrase, PlayedNote
from mycelial_orchestra.recording import Session, SessionWriter, load_session
from mycelial_orchestra.rhythms import Rhythm, library
from mycelial_orchestra.sonify import PLAYER_CHANNEL, Note

#: numer pudelka, liczba odcinkow, suma wszystkich liczb i odcinek numer 1000
GROWN = (
    (
        1,
        1911,
        2058.669371336519,
        (
            -0.1740566217838037,
            -0.5843455041931911,
            -0.18464532648075077,
            -0.6080916477293709,
            0.5853658536585366,
            0.43138120717709993,
        ),
    ),
    (
        4,
        2014,
        1818.5754810927197,
        (
            -0.5327272720999926,
            0.3418109273497735,
            -0.5426082858268313,
            0.3658601595148557,
            0.47169811320754707,
            0.4249104890694434,
        ),
    ),
)


@pytest.fixture(scope="module")
def concert(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Cztery pelne tury z symulatora; w trzeciej czlowiek gra fraze."""
    from mycelial_orchestra.config import default_config

    cfg = default_config()
    cfg = replace(cfg, stimulus=cfg.stimulus.for_music())
    path = tmp_path_factory.mktemp("film") / "sesja"
    phrase = Phrase.from_notes(
        "fraza-01", [PlayedNote(0.5 * i, 0.4, 60 + 2 * i, 90) for i in range(6)]
    )
    device = SimulatedMycelium(cfg, seed=5)
    slots = cfg.stimulus.slots
    with device, SessionWriter(path, cfg, device=device.describe()) as writer:
        phrase.save(path / "frazy")
        selector = RhythmSelector(library(size=6, seed=3, slots=slots), cfg.ai)
        runner = ExperimentRunner(cfg, device, writer, selector)
        for i in range(4):
            human = human_plan(phrase.to_rhythm(slots), slots=slots, index=i)
            runner.run_turn(human if i == 2 else None)
    return path


def test_strzepki_takie_same_jak_w_panelu() -> None:
    # wartosci policzone przez `grow` z web/colony.js
    for seed, count, total, line in GROWN:
        lines = film.grow(film._random(seed * 7919 + 17))
        assert len(lines) == count
        assert sum(map(sum, lines)) == pytest.approx(total, abs=1e-6)
        assert lines[1000] == pytest.approx(line, abs=1e-9)


def test_fraza_czlowieka_zawsze_w_filmie_i_w_swoim_tempie(concert: Path) -> None:
    session = load_session(concert)
    (scene,) = film.plan_film(session, max_s=1.0)
    assert scene.who == "Gra muzyk"
    starts = [n.t_s for n in scene.lead]
    assert np.diff(starts) == pytest.approx([0.5] * 5)
    assert min(n.t_s for n in scene.answer) >= starts[-1]


def test_sceny_ida_po_kolei_i_mieszcza_sie_w_limicie(concert: Path) -> None:
    scenes = film.plan_film(load_session(concert))
    assert len(scenes) > 1
    assert scenes[0].start_s == 0
    for before, after in zip(scenes, scenes[1:], strict=False):
        assert after.start_s == before.end_s
    for s in scenes:
        assert all(s.start_s <= n.t_s and n.t_s + n.duration_s <= s.end_s for n in s.notes)
        assert {n.source for n in s.answer} <= {"live1", "live2", "live3", "live4"}
    assert scenes[-1].end_s <= film.MAX_FILM_S + 1


def test_pudelko_rozblyska_dokladnie_z_nuta() -> None:
    box = film._Box(1, 60, [Note(1.0, 0.5, 60, 110, 0, "live1")])
    dark = box.draw(0.99, 0.0).astype(int).sum()
    assert np.array_equal(box.draw(0.99, 0.0), box.base)
    assert box.draw(1.0, 0.0).astype(int).sum() > 1.02 * dark
    assert np.array_equal(box.draw(9.0, 0.0), box.base)
    quiet = film._Box(1, 60, [Note(1.0, 0.5, 60, 38, 0, "live1")])
    assert quiet.light(1.1).max() < 0.4 * box.light(1.1).max()


def test_plik_dla_telefonu_obraz_i_dzwiek_razem(
    concert: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prawdziwy film z jednym uderzeniem: blysk i dzwiek w tej samej chwili."""
    beat = 1.5
    note = Note(beat, 0.6, 72, 120, PLAYER_CHANNEL, "live1")  # ten glos zaczyna od razu
    scene = film.Scene(0.0, 3.0, 0.0, "", (), (note,))
    monkeypatch.setattr(film, "plan_film", lambda session, max_s: (scene,))
    parts: list[float] = []
    out = tmp_path / "x" / "film.mp4"
    assert film.make_film(concert, out, progress=parts.append) == pytest.approx(3.0)
    assert parts[-1] == 1.0 and parts == sorted(parts)
    assert [p.name for p in out.parent.iterdir()] == ["film.mp4"]

    data = out.read_bytes()
    assert data.index(b"moov") < data.index(b"mdat")  # rusza bez pobrania calosci
    with av.open(str(out)) as movie:
        video, audio = movie.streams.video[0], movie.streams.audio[0]
        assert (video.codec_context.name, video.codec_context.pix_fmt) == ("h264", "yuv420p")
        assert (video.codec_context.width, video.codec_context.height, video.average_rate) == (
            1080,
            1920,
            30,
        )
        assert (audio.codec_context.name, audio.codec_context.layout.name) == ("aac", "stereo")
        light = [(f.time, float(f.to_ndarray()[:1920].mean())) for f in movie.decode(video)]
        movie.seek(0)
        blocks = [(f.time, np.abs(f.to_ndarray()[0]), f.sample_rate) for f in movie.decode(audio)]
    assert len(light) == 90
    dark = light[30][1]
    seen = next(t for t, x in light if t > 0.5 and x > dark + 0.3)
    heard = next(
        t + int(np.argmax(x > 0.02)) / rate for t, x, rate in blocks if t > 0.5 and x.max() > 0.02
    )
    assert seen == pytest.approx(beat, abs=0.04)
    assert heard == pytest.approx(beat, abs=0.04)


def test_przerwany_film_nie_zostawia_pliku(concert: Path, tmp_path: Path) -> None:
    def stop(part: float) -> None:
        raise film.FilmCancelled

    with pytest.raises(film.FilmCancelled):
        film.make_film(concert, tmp_path / "film.mp4", progress=stop)
    assert list(tmp_path.iterdir()) == []


def test_sam_nasluch(tmp_path: Path, full_config: ExperimentConfig) -> None:
    def record(name: str, seconds: int) -> Session:
        device = SimulatedMycelium(full_config, seed=2)
        with device, SessionWriter(tmp_path / name, full_config) as writer:
            writer.write_block(device.read(seconds))
        return load_session(tmp_path / name)

    (scene,) = film.plan_film(record("dlugi", 7200))
    assert 60 < scene.end_s <= film.MAX_FILM_S + film.TAIL_S
    assert not scene.lead
    with pytest.raises(ValueError, match="za mało nagrania"):
        film.plan_film(record("krotki", 100))


def test_sesja_bez_zywej_odpowiedzi(tmp_path: Path, full_config: ExperimentConfig) -> None:
    with SessionWriter(tmp_path / "s", full_config) as writer:
        silent = np.full((len(full_config.channels), 400), np.nan)
        writer.write_block(Block(samples=silent, t0_s=0.0, sample_rate_hz=1.0))
    with pytest.raises(ValueError, match="nie ma kto zagrać"):
        film.plan_film(load_session(tmp_path / "s"))


def test_wyciszona_orkiestra_mowi_co_zrobic(concert: Path, tmp_path: Path) -> None:
    folder = tmp_path / "sesja"
    shutil.copytree(concert, folder)
    session = load_session(folder)
    orchestra = Orchestra(session.config.channels, session_dir=folder)
    for name in session.channel_names:
        orchestra.tune(name, volume=0)
    with pytest.raises(ValueError, match="wyciszone"):
        film.plan_film(session)
    orchestra.tune("live2", volume=50)
    assert {n.source for s in film.plan_film(session) for n in s.answer} == {"live2"}
    session.signals[:] = np.nan
    with pytest.raises(ValueError, match="nie ma sygnału"):
        film.plan_film(session)


def test_urwany_wiersz_nie_udaje_skoku_napiecia(session: Session) -> None:
    path = session.path / "signal.csv"
    whole = path.read_bytes().splitlines(keepends=True)
    # "1.23e-05" zapisane do polowy to 1.23, czyli ponad wolt
    torn = whole[-1].rsplit(b",", 1)[0] + b",1.23"
    path.write_bytes(b"".join(whole[:-1]) + torn)
    assert load_session(session.path).n_samples == session.n_samples - 1


def test_polecenie_film(concert: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "f.mp4"
    assert main(["film", str(concert), "--out", str(out), "--max-s", "1"]) == 0
    assert out.stat().st_size > 100_000
    assert "Film:" in capsys.readouterr().out


# --------------------------------------------------------------- pakiety ---
def test_pakiety_te_same_co_w_projekcie() -> None:
    project = tomllib.loads(
        (Path(__file__).parent.parent / "pyproject.toml").read_text(encoding="utf-8")
    )
    assert set(film.REQUIREMENTS) <= set(project["project"]["dependencies"])


def test_brakujace_pakiety_dociagaja_sie_same(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[list[str]] = []
    code = 0

    def run(command: list[str], **_: Any) -> SimpleNamespace:
        ran.append(command)
        return SimpleNamespace(returncode=code, stdout="", stderr="")

    said: list[str] = []
    monkeypatch.setattr(subprocess, "run", run)
    film.ensure_libraries(said.append)
    assert not ran and not said

    monkeypatch.setitem(sys.modules, "av", None)
    monkeypatch.setattr(sys, "executable", str(Path("x") / "pythonw.exe"))
    film.ensure_libraries(said.append)
    assert Path(ran[0][0]).name == "python.exe"
    assert ran[0][-2:] == list(film.REQUIREMENTS)
    assert "pobieram" in said[0]
    code = 1
    with pytest.raises(ValueError, match="internet"):
        film.ensure_libraries(said.append)


# ----------------------------------------------------------------- panel ---
@pytest.fixture
def server(concert: Path, tmp_path: Path, short_config: ExperimentConfig) -> Iterator[PanelServer]:
    folder = tmp_path / "sesja"
    folder.mkdir()
    for name in ("session.json", "signal.csv", "turns.jsonl", "events.jsonl"):
        (folder / name).write_bytes((concert / name).read_bytes())
    hub = PanelHub(short_config)
    hub.use_session(folder)
    with PanelServer(hub, port=0, key="klucz") as running:
        yield running


def _ask(
    server: PanelServer, method: str, path: str, headers: dict[str, str] | None = None
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10.0)
    conn.request(method, path, headers=headers or {"X-Myco-Key": "klucz"})
    reply = conn.getresponse()
    body = reply.read()
    conn.close()
    return reply.status, dict(reply.getheaders()), body


def test_panel_robi_film_i_oddaje_go_po_kawalku(
    server: PanelServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake(session: Path, out: Path, *, progress: Any) -> float:
        progress(0.5)
        time.sleep(0.3)
        out.write_bytes(bytes(range(200)))
        return 42.0

    monkeypatch.setattr(film, "make_film", fake)
    hub = server.hub
    assert hub.film is not None
    assert hub.snapshot()["film"] == {"status": "idle", "ready": True}
    address = "/film.mp4?k=klucz"
    assert _ask(server, "GET", address)[0] == 404
    assert _ask(server, "POST", "/api/film/show")[0] == 400
    assert _ask(server, "POST", "/api/film", {"X-Myco-Key": "zly"})[0] == 403

    assert _ask(server, "POST", "/api/film")[0] == 200
    status, _, body = _ask(server, "POST", "/api/film")
    assert status == 400 and "jeszcze się robi" in json.loads(body)["error"]
    hub.film.wait()
    state = hub.snapshot()["film"]
    assert (state["status"], state["seconds"]) == ("done", 42)

    assert _ask(server, "GET", "/film.mp4?k=zly")[0] == 403
    status, headers, body = _ask(server, "GET", address)
    assert (status, len(body), headers["Content-Type"]) == (200, 200, "video/mp4")
    for asked, code, expected, shown in (
        ("bytes=0-1", 206, bytes([0, 1]), "bytes 0-1/200"),
        ("bytes=190-", 206, bytes(range(190, 200)), "bytes 190-199/200"),
        ("bytes=-3", 206, bytes([197, 198, 199]), "bytes 197-199/200"),
        ("bytes=150-9999", 206, bytes(range(150, 200)), "bytes 150-199/200"),
        ("bytes=500-", 416, b"", "bytes */200"),
    ):
        status, headers, body = _ask(server, "GET", address, {"Range": asked})
        assert (status, body, headers["Content-Range"]) == (code, expected, shown)

    opened: list[Path] = []
    monkeypatch.setattr("mycelial_orchestra.panel.show_in_folder", opened.append)
    assert _ask(server, "POST", "/api/film/show")[0] == 200
    assert opened == [hub.film.path()]


def test_blad_filmu_widac_w_panelu(server: PanelServer, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: Any, **__: Any) -> float:
        raise OSError("dysk pełny")

    monkeypatch.setattr(film, "make_film", broken)
    assert server.hub.film is not None
    server.hub.make_film()
    server.hub.film.wait()
    state = server.hub.snapshot()["film"]
    assert state["status"] == "error" and "dysk pełny" in state["text"]


def test_zamkniecie_okna_przerywa_film(server: PanelServer) -> None:
    hub = server.hub
    assert hub.film is not None
    hub.make_film()
    time.sleep(0.5)
    hub.leave()
    assert hub.film.state["status"] == "idle"
    assert not list(hub.film.session_dir.glob("koncert*"))


def test_przed_pierwsza_odpowiedzia_guzik_czeka(
    tmp_path: Path, short_config: ExperimentConfig
) -> None:
    hub = PanelHub(short_config)
    assert hub.snapshot()["film"] is None
    hub.use_session(tmp_path)
    assert hub.snapshot()["film"]["ready"] is False
    with pytest.raises(ValueError, match="nie ma jeszcze filmu"):
        hub.show_film()


def test_rytm_bez_zapisanej_frazy() -> None:
    turn = SimpleNamespace(
        rhythm_name="fraza-09", pattern="x..x", levels="9004", tones="9009", agent="human"
    )
    rhythm = film._rhythm_of(turn, {})  # type: ignore[arg-type]
    assert isinstance(rhythm, Rhythm)
    assert film._who(turn, rhythm) == "Gra człowiek"  # type: ignore[arg-type]
