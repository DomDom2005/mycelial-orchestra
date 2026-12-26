"""Sprawdzenie prawdziwego okna: `python tests/check_window.py` (Windows).

Otwiera `myco app` na symulatorze, pyta strone w oknie o MIDI i mikrofon, zamyka
okno i sprawdza, czy sesja jest zapisana. Po drodze odtwarza w oknie dawna sesje
z albumu i zapisuje ja do MP3 przez systemowe okienko zapisu. Mikrofon jest wlaczony na ulamek
sekundy i niczego nie nagrywa. Uruchamia to CI; pytest omija ten plik.
"""

from __future__ import annotations

import ctypes
import json
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from pathlib import Path

import webview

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


def answer_save_dialog(path: Path) -> dict[str, object]:
    """Wpisz nazwe w systemowym oknie zapisu i nacisnij Zapisz."""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.GetDlgItem.restype = wintypes.HWND
    user32.SendMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPCWSTR,
    ]
    # druga sygnatura tej samej funkcji: tu ostatni argument to bufor na odpowiedz
    read = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, ctypes.c_void_p
    )(("SendMessageW", user32))
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def class_name(hwnd: int) -> str:
        name = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, name, 64)
        return name.value

    def text_of(hwnd: int) -> str:
        text = ctypes.create_unicode_buffer(600)
        read(hwnd, 0x000D, 600, ctypes.addressof(text))  # WM_GETTEXT
        return text.value

    for _ in range(120):
        time.sleep(0.5)
        dialogs: list[int] = []
        edits: list[int] = []

        def top(hwnd: int, _: int, dialogs: list[int] = dialogs) -> bool:
            owner = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value == kernel32.GetCurrentProcessId() and class_name(hwnd) == "#32770":
                dialogs.append(hwnd)
            return True

        def child(hwnd: int, _: int, edits: list[int] = edits) -> bool:
            if class_name(hwnd) == "Edit" and user32.IsWindowVisible(hwnd):
                edits.append(hwnd)
            return True

        user32.EnumWindows(callback(top), 0)
        if not dialogs:
            continue
        time.sleep(2)  # okienko dopiero sie rysuje
        user32.EnumChildWindows(dialogs[0], callback(child), 0)
        if not edits:
            continue
        texts = [text_of(hwnd) for hwnd in edits]
        named = [h for h, text in zip(edits, texts, strict=True) if "Mycelial" in text]
        name_box = (named or edits)[0]
        user32.SendMessageW(name_box, 0x000C, 0, str(path))  # WM_SETTEXT
        typed = text_of(name_box)
        user32.PostMessageW(user32.GetDlgItem(dialogs[0], 1), 0x00F5, 0, 0)  # BM_CLICK, IDOK
        time.sleep(3)
        still_open = bool(user32.IsWindow(dialogs[0]))
        return {"pola": texts, "wpisane": typed, "otwarte": still_open}
    return {}


def try_album(window: webview.Window, found: dict[str, object], target: Path) -> None:
    window.run_js(PLAY)
    found["okienko"] = answer_save_dialog(target)
    for _ in range(40):
        time.sleep(0.5)
        if target.exists() and target.stat().st_size > 10_000:
            break
    found["mp3"] = target.stat().st_size if target.exists() else 0
    if not target.exists():
        found["pobrane"] = [p.name for p in (Path.home() / "Downloads").glob("*")]
    answer = window.run_js("window.album || ''")
    found["album"] = answer if isinstance(answer, dict) else json.loads(answer or "{}")


def ask_page(found: dict[str, object], target: Path) -> None:
    window = None
    try:
        for _ in range(300):
            window = webview.windows[0] if webview.windows else None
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
        try_album(window, found, target)
    finally:
        found["silnik"] = webview.renderer
        if window:
            window.destroy()


if __name__ == "__main__":
    found: dict[str, object] = {}
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "sesja"
        target = Path(tmp) / "z albumu.mp3"
        simulate_experiment(Path(tmp) / "dawna", turns_per_day=2, days=1)
        asker = threading.Thread(target=ask_page, args=(found, target), daemon=True)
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
            and found["album"].get("gra")
            and found.get("midi") == "tak"
            and found.get("mikrofon") in ("tak", "NotFoundError")
        )
    )
