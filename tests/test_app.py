"""Okno programu: sprawdzane z podstawionym `pywebview`, bez ekranu."""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mycelial_orchestra import app
from mycelial_orchestra.cli import main
from mycelial_orchestra.config import default_config
from mycelial_orchestra.panel import PanelHub, PanelServer, _Server
from mycelial_orchestra.recording import load_session


class FakeEvent:
    def __init__(self) -> None:
        self.handlers: list[Any] = []

    def __iadd__(self, handler: Any) -> FakeEvent:
        self.handlers.append(handler)
        return self


class FakeWebview:
    """Okno, ktore zamyka sie, gdy `until` na to pozwoli."""

    def __init__(self, until: Any) -> None:
        self.until = until
        self.urls: list[str] = []
        self.pages: list[str] = []
        self.options: dict[str, Any] = {}
        self.loaded = threading.Event()
        self.settings: dict[str, Any] = {}
        self.events = SimpleNamespace(closed=FakeEvent())
        self.native = SimpleNamespace(_scale=1.25)
        self.x, self.y, self.width, self.height = 100, 100, 1280, 860
        self.screens = [SimpleNamespace(x=0, y=0, width=1920, height=1080)]
        self.fullscreen = False
        self.others: list[FakeWebview] = []

    def create_window(self, title: str, **options: Any) -> FakeWebview:
        window = self
        if self.options:  # nastepne okno
            window = FakeWebview(None)
            self.others.append(window)
        window.options = {"title": title, **options}
        return window

    def toggle_fullscreen(self) -> None:
        self.fullscreen = not self.fullscreen

    def destroy(self) -> None:
        # jak w pywebview: o zamknieciu mowi osobny watek
        for handler in self.events.closed.handlers:
            threading.Thread(target=handler).start()

    def load_url(self, url: str) -> None:
        self.urls.append(url)
        self.loaded.set()

    def load_html(self, page: str) -> None:
        self.pages.append(page)
        self.loaded.set()

    def start(self, func: Any, **options: Any) -> None:
        assert Path(options["icon"]).read_bytes()[:4] == b"\0\0\1\0"
        func()
        self.until(self)


def _run(monkeypatch: pytest.MonkeyPatch, until: Any, line: str) -> tuple[int, FakeWebview]:
    window = FakeWebview(until)
    monkeypatch.setattr(app, "load_webview", lambda: window)
    monkeypatch.setattr(app, "_allow_instruments", lambda is_ours: None)
    return main(line.split()), window


def test_zamkniecie_okna_w_srodku_tury_konczy_i_zapisuje_sesje(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def until(window: FakeWebview) -> None:
        assert window.loaded.wait(10)
        time.sleep(0.5)

    started = time.monotonic()
    out = tmp_path / "app"
    # tura trwa tu 20 minut, wiec bez przerwania test nigdy by sie nie skonczyl
    code, window = _run(monkeypatch, until, f"app --local --panel-port 0 --speed 1 --out {out}")
    assert code == 0
    assert time.monotonic() - started < 14
    assert window.urls[0].startswith("http://127.0.0.1:")
    assert window.urls[0].endswith("&app=1")
    assert window.options["confirm_close"] is False
    session = load_session(out)
    assert len(session.turns) == 0
    assert session.meta["runner_summary"]


def test_sesja_dograna_do_konca_zostawia_okno(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "app"

    def until(window: FakeWebview) -> None:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if any(t.name == "pomiar" for t in threading.enumerate()):
                time.sleep(0.05)
            else:
                return

    line = f"app --local --panel-port 0 --speed 6000 --turn-scale 0.05 --turns 2 --out {out}"
    code, window = _run(monkeypatch, until, line)
    assert code == 0
    assert window.pages == []
    assert len(load_session(out).turns) == 2


def test_blad_na_starcie_widac_w_oknie(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    line = f"app --amplitude 9 --out {tmp_path / 'x'}"
    code, window = _run(monkeypatch, lambda w: w.loaded.wait(10), line)
    assert code == 1
    assert "Nie udało się zacząć" in window.pages[0]
    assert "Blad:" in capsys.readouterr().err


def test_okno_zamkniete_przed_startem_serwera() -> None:
    hub = PanelHub(default_config(), mode="play")
    window = app.AppWindow(lambda on_panel: 0)
    window.close()
    with PanelServer(hub, port=0) as server:
        window._opened(server)  # nie laduje strony do zamknietego okna
    assert hub.stop_requested


def test_okno_pyta_przed_zamknieciem_po_przejsciu_na_zywa_grzybnie() -> None:
    window = app.AppWindow(lambda on_panel: 0)
    window._window = FakeWebview(None)
    with PanelServer(PanelHub(default_config(), simulated=True), port=0) as server:
        window._opened(server)
        server.show(PanelHub(default_config(), simulated=False), Path("data/nastepna"))
        window._opened(server)
        assert window._window.confirm_close is True
        assert len(window._window.urls) == 1  # strona wczytuje sie sama
        window.close()
        assert server.hub.stop_requested


# --------------------------------------------------------- tryb koncertowy ---
@pytest.fixture
def opened() -> Iterator[tuple[app.AppWindow, FakeWebview, PanelServer]]:
    window, view = app.AppWindow(lambda on_panel: 0), FakeWebview(None)
    view.options = {"title": app.TITLE}
    window._window = window._webview = view
    with PanelServer(PanelHub(default_config(), simulated=True), port=0) as server:
        window._opened(server)
        yield window, view, server


def _wait(condition: Any) -> None:
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_koncert_na_jedynym_ekranie_zajmuje_okno_panelu(opened: Any) -> None:
    window, view, server = opened
    for _ in range(2):  # drugie klikniecie nie moze cofnac pierwszego
        assert server.stage(True) == "window"
        assert view.fullscreen
    for _ in range(2):
        assert server.stage(False) == "window"
        assert not view.fullscreen
    assert view.others == []


@pytest.mark.parametrize("x", [1920, -2560])
def test_koncert_na_drugim_ekranie_ma_osobne_okno(opened: Any, x: int) -> None:
    window, view, server = opened
    tv = SimpleNamespace(x=x, y=0, width=1920, height=1080)
    view.screens.append(tv)
    assert server.stage(True) == "screen"
    assert server.stage(True) == "screen"
    (concert,) = view.others
    assert concert.options["fullscreen"] is True
    assert concert.options["url"].endswith("&app=1&concert=1")
    # pywebview mnozy polozenie przez skale: okno ma trafic do srodka tego ekranu
    left = concert.options["x"] * 1.25
    assert tv.x <= left
    assert left + concert.options["width"] * 1.25 <= tv.x + tv.width
    assert not view.fullscreen
    assert server.hub.on_stage

    server.show(PanelHub(default_config(), simulated=True), Path("data/nastepna"))
    assert server.hub.on_stage  # nowa sesja nie gubi otwartego koncertu
    assert server.stage(False) == "screen"
    _wait(lambda: not server.hub.on_stage)
    assert server.stage(True) == "screen"
    assert len(view.others) == 2


def test_zamkniecie_panelu_zamyka_tez_koncert(opened: Any) -> None:
    window, view, server = opened
    window._main_closed()  # bez koncertu nie ma czego zamykac
    view.screens.append(SimpleNamespace(x=1920, y=0, width=1920, height=1080))
    server.stage(True)
    window._main_closed()
    _wait(lambda: window._concert is None)


def test_zgoda_tylko_dla_wlasnej_strony() -> None:
    ours = "http://127.0.0.1:8765/?k=abc"
    assert app.same_origin("http://127.0.0.1:8765/", ours)
    assert not app.same_origin("http://127.0.0.1:8766/", ours)
    assert not app.same_origin("https://127.0.0.1:8765/", ours)
    assert not app.same_origin("https://example.com/", ours)
    assert not app.same_origin("http://127.0.0.1:zly/", ours)


def test_brak_pywebview_mowi_co_zainstalowac(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setitem(sys.modules, "webview", None)
    assert main(["app"]) == 1
    assert '".[app]"' in capsys.readouterr().err


def test_skrot_uruchamia_okno_z_tymi_samymi_opcjami(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: dict[str, Any] = {}

    def run(command: list[str], *, env: dict[str, str], **_: Any) -> SimpleNamespace:
        seen.update(env)
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(app.sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "run", run)
    assert main(["app", "--host", "192.168.1.42", "--shortcut", "--out", "moje dane"]) == 0
    assert seen["MYCO_ARGS"] == '-m mycelial_orchestra.app --host 192.168.1.42 --out "moje dane"'
    assert Path(seen["MYCO_TARGET"]).name == "pythonw.exe"
    assert app.TITLE in capsys.readouterr().out


def test_skrot_poza_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app.sys, "platform", "linux")
    assert main(["app", "--shortcut"]) == 1


@pytest.mark.parametrize("option", ["--amplitude=9", "--nie-ma-takiej"])
def test_bez_terminala_blad_trafia_do_okienka_i_pliku(
    option: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    boxes: list[str] = []
    monkeypatch.setenv("MYCO_HOME", str(tmp_path / "dom"))
    monkeypatch.setitem(sys.modules, "webview", None)
    monkeypatch.setattr(app, "_message_box", boxes.append)
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    assert app.main([option]) != 0
    assert str(app.log_path()) in boxes[0]
    assert app.log_path().read_text(encoding="utf-8").strip()


def test_zamknieta_karta_nie_zasmieca_terminala(capsys: pytest.CaptureFixture[str]) -> None:
    for error, silent in ((ConnectionResetError(), True), (ValueError("inny"), False)):
        try:
            raise error
        except Exception:
            _Server.handle_error(object.__new__(_Server), None, ("127.0.0.1", 1))
        assert (capsys.readouterr().err == "") is silent
