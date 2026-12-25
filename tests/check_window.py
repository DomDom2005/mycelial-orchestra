"""Sprawdzenie prawdziwego okna: `python tests/check_window.py` (Windows).

Otwiera `myco app` na symulatorze, pyta strone w oknie o MIDI i mikrofon, zamyka
okno i sprawdza, czy sesja jest zapisana. Mikrofon jest wlaczony na ulamek
sekundy i niczego nie nagrywa. Uruchamia to CI; pytest omija ten plik.
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
from pathlib import Path

import webview

from mycelial_orchestra.cli import main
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


def ask_page(found: dict[str, object]) -> None:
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
    finally:
        found["silnik"] = webview.renderer
        if window:
            window.destroy()


if __name__ == "__main__":
    found: dict[str, object] = {}
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "sesja"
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
            and found.get("midi") == "tak"
            and found.get("mikrofon") in ("tak", "NotFoundError")
        )
    )
