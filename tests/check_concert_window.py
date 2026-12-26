"""Tryb koncertowy w prawdziwym oknie: `python tests/check_concert_window.py` (Windows).

Wchodzi w koncert na jedynym ekranie i wychodzi prawdziwym klawiszem Esc, potem
udaje, ze jest drugi ekran, i sprawdza osobne okno koncertu. Na koniec zamyka
panel, a program ma sie wtedy skonczyc razem z oknem koncertu. Uruchamia to CI;
pytest omija ten plik. Podany katalog dostaje zdjecia ekranu.
"""

from __future__ import annotations

import contextlib
import ctypes
import json
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import webview
import webview.errors
from PIL import ImageGrab

from mycelial_orchestra.app import AppWindow
from mycelial_orchestra.cli import main

STATE = """JSON.stringify({
  koncert: !document.querySelector(".concert").hidden,
  caly: innerWidth === screen.width && innerHeight === screen.height,
  okno: [innerWidth, innerHeight, screen.width, screen.height],
  guzik: document.getElementById("concert-open").textContent,
  napis: document.querySelector(".concert .now").textContent,
  licznik: document.querySelector(".concert .count").textContent,
})"""
CLICK = """document.getElementById("concert-open").click(); 0"""
PRESS_ESC = """document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" })); 0"""


def look(window: webview.Window) -> dict[str, Any]:
    answer = window.run_js(STATE)
    return answer if isinstance(answer, dict) else json.loads(answer or "{}")


def wait(condition: Callable[[], Any], seconds: float = 30) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        with contextlib.suppress(webview.errors.WebViewException, TypeError, ValueError):
            if condition():
                return True
        time.sleep(0.3)
    return False


def real_escape() -> None:
    for flags in (0, 2):
        ctypes.windll.user32.keybd_event(0x1B, 0, flags, 0)


def picture(path: Path) -> bool:
    """Zapisz zdjecie ekranu; True, gdy koncert siega samych brzegow, bez jasnej ramki."""
    image = ImageGrab.grab()
    image.save(path)
    image = image.convert("L")
    w, h = image.size
    edges = ((0, 0, w, 1), (0, h - 1, w, h), (0, 0, 1, h), (w - 1, 0, w, h))
    return all(image.crop(edge).getextrema()[1] < 60 for edge in edges)


def check(found: dict[str, Any], pictures: Path) -> None:
    panel = None
    try:
        ours = "http://127.0.0.1"
        wait(lambda: webview.windows and webview.windows[0].get_current_url().startswith(ours), 60)
        panel = webview.windows[0]
        wait(lambda: look(panel)["guzik"] == "Tryb koncertowy")
        time.sleep(3)
        size = look(panel)["okno"][:2]

        panel.run_js(CLICK)
        found["pelny_ekran"] = wait(lambda: look(panel)["caly"] and look(panel)["koncert"])
        time.sleep(5)
        found["w_koncercie"] = look(panel)
        found["bez_ramki"] = picture(pictures / "jeden-ekran.png")
        real_escape()
        found["esc_konczy"] = wait(lambda: not look(panel)["koncert"])
        found["okno_wraca"] = wait(lambda: look(panel)["okno"][:2] == size)

        # maszyna w chmurze ma jeden ekran, wiec udajemy, ze to on jest tym drugim
        AppWindow._other_screen = lambda self: webview.screens[0]  # type: ignore[method-assign]
        for step in ("drugi_ekran", "drugi_raz"):
            panel.run_js(CLICK)
            opened = wait(lambda: len(webview.windows) == 2 and look(webview.windows[1])["caly"])
            concert = webview.windows[-1]
            found[step] = (
                opened
                and wait(lambda c=concert: look(c)["koncert"] and look(c)["napis"])
                and wait(lambda: look(panel)["guzik"] == "Zakończ koncert")
                and not look(panel)["koncert"]
            )
            if step == "drugi_ekran":
                time.sleep(4)
                found["drugi_bez_ramki"] = picture(pictures / "drugi-ekran.png")
                concert.run_js(PRESS_ESC)
                found["koncert_znika"] = wait(lambda: len(webview.windows) == 1) and wait(
                    lambda: look(panel)["guzik"] == "Tryb koncertowy"
                )
    except Exception as exc:
        found["wyjatek"] = repr(exc)
    finally:
        if panel is not None:
            panel.destroy()  # okno koncertu jest jeszcze otwarte


if __name__ == "__main__":
    pictures = Path(sys.argv[1] if len(sys.argv) > 1 else "koncert-z-okna")
    pictures.mkdir(parents=True, exist_ok=True)
    found: dict[str, Any] = {}
    with tempfile.TemporaryDirectory() as tmp:
        threading.Thread(target=check, args=(found, pictures), daemon=True).start()
        out = str(Path(tmp) / "sesja")
        code = main(["app", "--simulate", "--local", "--panel-port", "0", "--out", out])
    found["okna_na_koncu"] = len(webview.windows)
    print(json.dumps(found | {"kod": code}, indent=2, ensure_ascii=True))
    steps = ("pelny_ekran", "bez_ramki", "esc_konczy", "okno_wraca")
    steps += ("drugi_ekran", "drugi_bez_ramki", "koncert_znika", "drugi_raz")
    sys.exit(not (code == 0 and not webview.windows and all(found.get(s) for s in steps)))
