"""Sprawdzenie prawdziwego okna: `python tests/check_window.py` (Windows).

Otwiera `myco app` na symulatorze, pyta strone w oknie o MIDI i mikrofon, zamyka
okno i sprawdza, czy sesja jest zapisana. Po drodze odtwarza w oknie dawna sesje
z albumu i zapisuje ja do MP3 przez systemowe okienko zapisu. Mikrofon jest wlaczony na ulamek
sekundy i niczego nie nagrywa. Uruchamia to CI; pytest omija ten plik.
"""

from __future__ import annotations

import contextlib
import ctypes
import json
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from pathlib import Path

import webview
import webview.errors

from mycelial_orchestra.cli import main
from mycelial_orchestra.experiment import simulate_experiment
from mycelial_orchestra.recording import load_session

# strona zabrania eval(), wiec zamiast evaluate_js: polecenie i osobno odczyt
ASK = """(async () => {
  const ask = (f) => Promise.race([
    f().catch((e) => e.name),
    new Promise((done) => setTimeout(() => done("brak odpowiedzi"), 15000)),
  ]);
  window.checked = JSON.stringify({
    adres: location.pathname + (location.search.includes("app=1") ? " app" : ""),
    tytul: document.title,
    wykresy: document.querySelectorAll("canvas").length,
    zrodlo: document.getElementById("source").textContent,
    midi: await ask(async () => { await navigator.requestMIDIAccess(); return "tak"; }),
    mikrofon: await ask(async () => {
      const s = await navigator.mediaDevices.getUserMedia({ audio: true });
      s.getTracks().forEach((t) => t.stop());
      return "tak";
    }),
  });
})(); 0"""


# w chmurze nikt nie klika, a bez klikniecia wolno grac tylko z wyciszonym dzwiekiem
PLAY = """(async () => {
  const wait = async (f) => {
    for (let i = 0; i < 150; i++) {
      if (f()) return true;
      await new Promise((done) => setTimeout(done, 200));
    }
    return false;
  };
  const button = (text) => [...document.querySelectorAll(".album-actions button")]
    .find((b) => b.textContent === text && !b.disabled);
  const audio = document.querySelector("#album audio");
  audio.muted = true;
  document.getElementById("album-open").click();
  await wait(() => button("Posłuchaj"));
  button("Posłuchaj").click();
  const played = await wait(() => audio.currentTime > 1);
  const seconds = audio.duration;
  audio.pause();
  await wait(() => button("Zapisz MP3"));
  button("Zapisz MP3").click();
  window.album = JSON.stringify({ gra: played, sekundy: seconds });
})(); 0"""


def accept_save_dialog() -> bool:
    """Nacisnij Zapisz w systemowym okienku zapisu, z nazwa podana przez program."""
    user32 = ctypes.windll.user32
    user32.GetDlgItem.restype = wintypes.HWND
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    ours = ctypes.windll.kernel32.GetCurrentProcessId()
    dialogs: list[int] = []

    def visit(hwnd: int, _: int) -> bool:
        owner = wintypes.DWORD()
        name = ctypes.create_unicode_buffer(64)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        user32.GetClassNameW(hwnd, name, 64)
        if owner.value == ours and name.value == "#32770":
            dialogs.append(hwnd)
        return True

    for _ in range(120):
        time.sleep(0.5)
        user32.EnumWindows(callback(visit), 0)
        if dialogs:
            time.sleep(2)  # okienko dopiero sie rysuje
            user32.PostMessageW(user32.GetDlgItem(dialogs[0], 1), 0x00F5, 0, 0)  # BM_CLICK
            return True
    return False


def saved_tracks() -> set[Path]:
    return set((Path.home() / "Downloads").glob("Mycelial Orchestra *.mp3"))


def try_album(window: webview.Window, found: dict[str, object]) -> None:
    before = saved_tracks()
    window.run_js(PLAY)
    found["okienko"] = accept_save_dialog()
    for _ in range(40):
        time.sleep(0.5)
        # okienko proponuje katalog pobranych; probny plik po sprawdzeniu znika
        new = [p for p in saved_tracks() - before if p.stat().st_size > 10_000]
        if new:
            head = new[0].read_bytes()[:2]
            found["mp3"] = head[0] == 0xFF and head[1] & 0xE0 == 0xE0
            found["plik"] = new[0].name
            new[0].unlink()
            break
    answer = window.run_js("window.album || ''")
    found["album"] = answer if isinstance(answer, dict) else json.loads(answer or "{}")


def ask_page(found: dict[str, object]) -> None:
    window = None
    try:
        for _ in range(300):
            window = webview.windows[0] if webview.windows else None
            # pierwszy start WebView2 w chmurze trwa czasem ponad 20 s i konczy sie wyjatkiem
            with contextlib.suppress(webview.errors.WebViewException):
                if window and (window.get_current_url() or "").startswith("http://127.0.0.1"):
                    break
            time.sleep(0.1)
        time.sleep(3)
        window.run_js(ASK)
        for _ in range(80):
            time.sleep(0.5)
            if answer := window.run_js("window.checked || ''"):
                found.update(answer if isinstance(answer, dict) else json.loads(answer))
                break
        try_album(window, found)
    finally:
        found["silnik"] = webview.renderer
        if window:
            window.destroy()


if __name__ == "__main__":
    found: dict[str, object] = {}
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "sesja"
        simulate_experiment(Path(tmp) / "dawna", turns_per_day=2, days=1)
        asker = threading.Thread(target=ask_page, args=(found,), daemon=True)
        asker.start()
        code = main(["app", "--simulate", "--local", "--panel-port", "0", "--out", str(out)])
        saved = "runner_summary" in load_session(out).meta
    print(json.dumps(found | {"kod": code, "zapisane": saved}, indent=2, ensure_ascii=True))
    # w chmurze nie ma mikrofonu: NotFoundError znaczy, ze zgoda byla, a urzadzenia brak
    sys.exit(
        not (
            code == 0
            and saved
            and found.get("mp3")
            and found.get("album", {}).get("gra")
            and found.get("midi") == "tak"
            and found.get("mikrofon") in ("tak", "NotFoundError")
        )
    )
