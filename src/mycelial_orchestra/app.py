"""Panel we wlasnym oknie programu, bez przegladarki i bez terminala.

Okno rysuje `pywebview`: w Windows to WebView2, czyli silnik Edge wbudowany w
system. Strona jest ta sama, co w przegladarce, wiec telefon z kodem QR dziala
bez zmian. Roznice sa cztery:

* o pianino MIDI i mikrofon nie trzeba pytac: okno pokazuje tylko nasza strone,
  wiec dostaje na nie zgode od razu (Windows nadal moze zabronic mikrofonu),
* zamkniecie okna konczy sesje i caly program,
* tryb koncertowy zajmuje caly ekran, a gdy jest drugi (telewizor, projektor),
  dostaje tam osobne okno i panel zostaje przy grajacym,
* bledy, ktorych nie ma gdzie wypisac, trafiaja do okienka i do `app.log`.
"""

from __future__ import annotations

import base64
import contextlib
import html
import os
import subprocess
import sys
import threading
import traceback
from collections.abc import Callable, Sequence
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from .notify import settings_path

if TYPE_CHECKING:
    from .panel import PanelServer

TITLE = "Mycelial Orchestra"
#: Bez tego Windows pokazuje na pasku zadan ikone Pythona.
WINDOWS_APP_ID = "MycelialOrchestra.Panel"
#: Na tyle czekamy z zamknieciem programu, az sesja dopisze sie na dysk.
CLOSE_TIMEOUT_S = 15.0
#: Nazwy zgod z WebView2, ktorych potrzebuje panel.
ALLOWED_PERMISSIONS = frozenset({"Microphone", "MidiSystemExclusiveMessages"})

_PAGE = """<!doctype html><html lang="pl"><meta charset="utf-8"><style>
body {{ margin: 0; height: 100vh; display: grid; place-content: center; gap: 12px;
  text-align: center; padding: 0 32px; box-sizing: border-box;
  background: #15141b; color: #ece8e1; font: 16px/1.5 "Segoe UI", system-ui, sans-serif; }}
h1 {{ margin: 0; font-size: 24px; }} p {{ margin: 0; max-width: 60ch; color: #a7a2b0; }}
</style><h1>{title}</h1><p>{text}</p></html>"""


def _page(title: str, text: str) -> str:
    return _PAGE.format(title=html.escape(title), text=html.escape(text))


# --------------------------------------------------------------- okno ---
class AppWindow:
    """Okno panelu i pomiar w watku pobocznym.

    Biblioteka okien musi miec glowny watek dla siebie, dlatego to pomiar
    ustepuje. `measure` dostaje funkcje, ktora ma zawolac z dzialajacym
    serwerem panelu; wraca, gdy sesja jest skonczona i zapisana.
    """

    def __init__(self, measure: Callable[[Callable[[PanelServer], None]], int]) -> None:
        self._measure = measure
        self._window: Any = None
        self._server: PanelServer | None = None
        self._lock = threading.Lock()
        self._closed = False
        self._result: int | BaseException = 0
        self._webview: Any = None
        self._stage_lock = threading.Lock()
        self._fullscreen = False
        self._concert: Any = None

    def run(self, webview: Any, *, confirm_close: bool = False) -> int:
        webview.settings["ALLOW_DOWNLOADS"] = True  # zapis MP3 z albumu: okno pyta, gdzie
        self._webview = webview
        self._window = webview.create_window(
            TITLE,
            html=_page(TITLE, "Budzę grzybnię…"),
            width=1280,
            height=860,
            min_size=(400, 600),
            background_color="#15141b",
            text_select=True,
            # ta opcja jest dla okien bez ramki; tu na pelnym ekranie zostawia jasna obwodke
            shadow=False,
            confirm_close=confirm_close,
        )
        # program konczy sie dopiero, gdy znikna wszystkie okna
        self._window.events.closed += self._main_closed
        _allow_instruments(self._is_ours)
        worker = threading.Thread(target=self._work, name="pomiar", daemon=True)
        with _icon_path() as icon:
            webview.start(
                worker.start,
                gui="edgechromium" if sys.platform == "win32" else None,
                icon=str(icon),
                localization={
                    "global.quitConfirmation": "Zakończyć sesję? Niedokończona tura przepadnie, "
                    "reszta jest zapisana.",
                    "global.cancel": "Anuluj",
                },
            )
        self.close()
        worker.join(CLOSE_TIMEOUT_S)
        if self._server is not None:
            self._server.close()
        if isinstance(self._result, BaseException):
            raise self._result
        return self._result

    def close(self) -> None:
        """Okno zniknelo: przerwij pomiar, takze ten, ktory dopiero startuje."""
        with self._lock:
            self._closed = True
            if self._server is not None:
                self._server.hub.leave()

    def _opened(self, server: PanelServer) -> None:
        with self._lock:
            known = self._server is server
            self._server = server
            server.stage = self.stage
            server.keep_open = True  # po zakonczeniu grania w oknie dalej dziala album
            if self._closed:
                server.hub.leave()
                return
            if known:  # nastepna sesja pod tym samym adresem, strona wczyta sie sama
                self._window.confirm_close = not server.hub.simulated
                return
        self._window.load_url(f"{server.url}&app=1")

    # -- tryb koncertowy ---------------------------------------------------
    def stage(self, on: bool) -> str:
        """Zacznij albo skoncz koncert.

        Zwraca `screen`, gdy koncert ma osobne okno na drugim ekranie, albo
        `window`, gdy gra w tym samym oknie co panel.
        """
        with self._stage_lock:
            if self._concert is not None:
                if not on:
                    self._concert.destroy()  # reszte zrobi `_concert_closed`
                return "screen"
            if on and not self._fullscreen and (screen := self._other_screen()) is not None:
                self._open_concert(screen)
                return "screen"
            if on != self._fullscreen:
                self._window.toggle_fullscreen()
                self._fullscreen = on
            return "window"

    def _scale(self) -> float:
        """Ile pikseli ekranu ma jednostka, w ktorej `pywebview` podaje polozenie okna."""
        return float(getattr(self._window.native, "_scale", 1.0)) or 1.0

    def _other_screen(self) -> Any:
        """Najwiekszy ekran, na ktorym nie ma panelu; None, gdy jest tylko jeden."""
        scale, window = self._scale(), self._window
        x = (window.x + window.width / 2) * scale
        y = (window.y + window.height / 2) * scale
        others = [
            s
            for s in self._webview.screens
            if not (s.x <= x < s.x + s.width and s.y <= y < s.y + s.height)
        ]
        if len(others) == len(self._webview.screens):  # okno wystaje poza ekrany: nie zgadujemy
            return None
        return max(others, key=lambda s: s.width * s.height, default=None)

    def _open_concert(self, screen: Any) -> None:
        assert self._server is not None
        scale = self._scale()
        concert = self._webview.create_window(
            f"{TITLE}: koncert",
            url=f"{self._server.url}&app=1&concert=1",
            # pelny ekran wypelnia ten monitor, na ktorym okno sie pojawi, wiec
            # male okno blisko jego rogu na pewno nie wystaje na sasiedni
            x=int((screen.x + 40) / scale) + 1,
            y=int((screen.y + 40) / scale) + 1,
            width=640,
            height=400,
            fullscreen=True,
            background_color="#0d0c12",
        )
        concert.events.closed += lambda: self._concert_closed(concert)
        self._concert = concert
        self._server.hub.set_stage(True)

    def _concert_closed(self, concert: Any) -> None:
        with self._stage_lock:
            if self._concert is not concert:
                return
            self._concert = None
        if self._server is not None:
            self._server.hub.set_stage(False)

    def _main_closed(self) -> None:
        with self._stage_lock:
            if self._concert is not None:
                self._concert.destroy()

    def _work(self) -> None:
        try:
            self._result = self._measure(self._opened)
        except Exception as exc:  # watek nie ma komu go podac, zrobi to `run`
            traceback.print_exc()
            self._result = exc
            if self._server is None and not self._closed:
                self._window.load_html(_page("Nie udało się zacząć", _explain(exc)))

    def _is_ours(self, uri: str) -> bool:
        return self._server is not None and same_origin(uri, self._server.url)


def same_origin(a: str, b: str) -> bool:
    try:
        x, y = urlsplit(a), urlsplit(b)
        return (x.scheme, x.hostname, x.port) == (y.scheme, y.hostname, y.port)
    except ValueError:
        return False


def _explain(exc: BaseException) -> str:
    # str(KeyError) dodaje cudzyslow
    return str(exc.args[0] if isinstance(exc, KeyError) and exc.args else exc)


def _allow_instruments(is_ours: Callable[[str], bool]) -> None:
    """Zgoda na mikrofon i MIDI dla naszej strony; `pywebview` nie ma na to opcji."""
    if sys.platform != "win32":
        return
    _hook_permissions(is_ours)  # pragma: no cover - tylko Windows


def _hook_permissions(is_ours: Callable[[str], bool]) -> None:  # pragma: no cover - tylko Windows
    from webview.platforms import winforms  # noqa: F401 - wczytuje biblioteki .NET

    # isort: split
    from Microsoft.Web.WebView2.Core import CoreWebView2PermissionState
    from webview.platforms.edgechromium import EdgeChrome

    def on_permission(_sender: Any, args: Any) -> None:
        kind = str(args.PermissionKind)
        allowed = kind in ALLOWED_PERMISSIONS and is_ours(str(args.Uri))
        print(f"Zgoda {kind}: {'tak' if allowed else 'nie'}", flush=True)
        args.State = (
            CoreWebView2PermissionState.Allow if allowed else CoreWebView2PermissionState.Deny
        )

    original = EdgeChrome.on_webview_ready

    def on_webview_ready(self: Any, sender: Any, args: Any) -> None:
        if args.IsSuccess:
            sender.CoreWebView2.PermissionRequested += on_permission
        original(self, sender, args)

    EdgeChrome.on_webview_ready = on_webview_ready


def load_webview() -> Any:
    try:
        import webview
    except ImportError as exc:
        raise RuntimeError(
            'okno programu wymaga pakietu pywebview: pip install -e ".[app]" '
            "(bez niego dziala `myco panel` w przegladarce)"
        ) from exc
    if sys.platform == "win32":  # pragma: no cover - tylko Windows
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(WINDOWS_APP_ID)
    return webview


def _icon_path() -> contextlib.AbstractContextManager[Path]:
    return resources.as_file(resources.files(__package__) / "web" / "panel.ico")


# -------------------------------------------------------------- skrot ---
_SHORTCUT_PS = """
$ErrorActionPreference = 'Stop'
$path = Join-Path ([Environment]::GetFolderPath('Desktop')) ($env:MYCO_NAME + '.lnk')
$link = (New-Object -ComObject WScript.Shell).CreateShortcut($path)
$link.TargetPath = $env:MYCO_TARGET
$link.Arguments = $env:MYCO_ARGS
$link.WorkingDirectory = $env:MYCO_DIR
$link.IconLocation = $env:MYCO_ICON
$link.Save()
"""


def create_shortcut(arguments: Sequence[str]) -> str:
    """Skrot na pulpicie, ktory otwiera okno z tymi samymi opcjami. Tylko Windows."""
    if sys.platform != "win32":
        raise RuntimeError("skrot na pulpicie umiem zrobic tylko w Windows")
    target = Path(sys.executable).with_name("pythonw.exe")
    icon = resources.files(__package__) / "web" / "panel.ico"
    env = os.environ | {
        "MYCO_NAME": TITLE,
        "MYCO_TARGET": str(target),
        "MYCO_ARGS": subprocess.list2cmdline(["-m", "mycelial_orchestra.app", *arguments]),
        "MYCO_DIR": str(Path.cwd()),
        "MYCO_ICON": str(icon),
    }
    script = base64.b64encode(_SHORTCUT_PS.encode("utf-16-le")).decode("ascii")
    done = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", script],
        env=env,
        capture_output=True,
        text=True,
        errors="replace",
    )
    if done.returncode:
        raise RuntimeError(f"nie udalo sie utworzyc skrotu: {done.stderr.strip()}")
    return f"{TITLE}.lnk"


# ------------------------------------------------- start bez terminala ---
def log_path() -> Path:
    return settings_path().with_name("app.log")


def main(argv: Sequence[str] | None = None) -> int:
    """Wejscie dla skrotu: `pythonw -m mycelial_orchestra.app [opcje myco app]`."""
    from .cli import main as cli_main

    arguments = ["app", *(sys.argv[1:] if argv is None else argv)]
    if sys.stderr is not None:
        return cli_main(arguments)
    # pythonw nie ma terminala: wszystko, co program wypisuje, idzie do pliku
    path = log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with (
        path.open("w", encoding="utf-8", buffering=1) as log,
        contextlib.redirect_stdout(log),
        contextlib.redirect_stderr(log),
    ):
        try:
            code = cli_main(arguments)
        except SystemExit as exc:  # argparse: zla opcja
            code = exc.code if isinstance(exc.code, int) else 1
        except Exception:
            traceback.print_exc()
            code = 1
    if code:
        lines = path.read_text(encoding="utf-8").strip().splitlines()
        _message_box(f"{lines[-1] if lines else 'Nieznany błąd'}\n\nSzczegóły: {path}")
    return code


def _message_box(text: str) -> None:
    if sys.platform == "win32":  # pragma: no cover - tylko Windows
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, TITLE, 0x10)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
