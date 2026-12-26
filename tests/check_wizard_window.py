"""Kreator podlaczenia w prawdziwym oknie: `python tests/check_wizard_window.py` (Windows).

Najpierw bez plytki: kreator ma ja poszukac, powiedziec, ze jej nie widzi, i zostawic
symulacje w spokoju. Potem laczy sie "przez Wi-Fi" z udawana plytka na tym samym
komputerze, sprawdza polaczenia, przechodzi na nasluch i wraca do symulacji.
Udaje ja kilkanascie linii ponizej, a nie prawdziwy firmware: ten jest w `tests/board`,
tylko dla Linuksa. Uruchamia to CI; pytest omija ten plik.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import socketserver
import sys
import tempfile
import threading
import time
from pathlib import Path

import webview
import webview.errors

from mycelial_orchestra.cli import main
from mycelial_orchestra.devices.link import PROTOCOL_VERSION
from mycelial_orchestra.recording import load_session

# Kazdy krok to osobne polecenie, bo po przelaczeniu strona wczytuje sie od nowa.
HELPERS = """
  const $ = (id) => document.getElementById(id);
  const text = () => document.querySelector(".wizard-body").innerText;
  const source = () => $("source").textContent;
  const button = (name) => [...document.querySelectorAll("#wizard button")]
    .find((b) => b.textContent === name && !b.disabled);
  const wait = async (f, seconds) => {
    for (let i = 0; i < 5 * seconds; i++) {
      if (f()) return f();
      await new Promise((done) => setTimeout(done, 200));
    }
    throw new Error("nie doczekalem sie: " + f + " | " + source() + " | " + text());
  };
"""
STEPS = {
    "bez_plytki": """
      await wait(() => source().startsWith("Symulator") && !$("wizard-open").hidden, 30);
      $("wizard-open").click();
      await wait(() => text().includes("Nie widzę jeszcze płytki"), 60);
      const said = text();
      button("Zamknij").click();
      const before = $("remaining").textContent + $("temperature").textContent;
      await wait(() => $("remaining").textContent + $("temperature").textContent !== before, 20);
      return said.slice(0, 400) + " | potem: " + source();""",
    "znaleziona": """
      $("wizard-open").click();
      (await wait(() => $("wizard-host"), 10)).value = "127.0.0.1:PORT";
      $("wizard-host").dispatchEvent(new Event("input"));
      (await wait(() => button("Połącz"), 20)).click();
      await wait(() => text().includes("znaleziona"), 30);
      return text().slice(0, 200);""",
    "sprawdzona": """
      (await wait(() => $("wizard-needles"), 5)).click();
      (await wait(() => button("Sprawdź połączenia"), 5)).click();
      await wait(() => text().includes("Gotowe do przełączenia"), 60);
      return text().slice(0, 400);""",
    "przelaczenie": """
      $("wizard-mains").click();
      const go = await wait(() => button("Słuchaj grzybni"), 5);
      setTimeout(() => go.click(), 3000); // przeladowanie skasowaloby odpowiedz
      return "za chwile klik";""",
    "slucha": """
      await wait(() => source() === "Prawdziwy układ, na żywo", 40);
      await wait(() => $("temperature").textContent.includes("21,5"), 30);
      await wait(() => text().includes("Program słucha żywej grzybni"), 10);
      return source() + " | " + $("charts").innerText;""",
    "powrot": """
      const back = await wait(() => button("Wróć do symulacji"), 5);
      setTimeout(() => back.click(), 3000);
      return "za chwile klik";""",
    "symulacja": """
      await wait(() => source().startsWith("Symulator"), 40);
      return source();""",
}


class Plate(socketserver.StreamRequestHandler):
    """Plytka z jednym zywym pudelkiem i opornikiem; mowi protokolem z `devices/link.py`."""

    def handle(self) -> None:
        threading.Thread(target=self.measure, daemon=True).start()
        with contextlib.suppress(OSError):
            for raw in self.rfile:
                kind, token, *_ = raw.decode("ascii").split()
                if kind == "I":
                    self.say(f"L 1 INFO mycelial-orchestra fw={PROTOCOL_VERSION} channels=8")
                if kind == "S":
                    pulses.append(raw)
                self.say(f"R {token} OK")

    def measure(self) -> None:
        start = time.monotonic()
        with contextlib.suppress(OSError, ValueError):
            for seq in range(100_000):
                now = time.monotonic() - start
                live = int(12_000 + 900 * math.sin(now / 7) + 40 * math.sin(now * 5))
                self.say(f"D {seq} {int(1000 * now)} {live}" + " 3" * 7)
                self.say(f"E {int(1000 * now)} 21500 62000")
                time.sleep(1.0)

    def say(self, line: str) -> None:
        self.wfile.write((line + "\n").encode("ascii"))


pulses: list[bytes] = []


def click_through(found: dict[str, object], port: int) -> None:
    window = None
    try:
        for _ in range(600):
            window = webview.windows[0] if webview.windows else None
            with contextlib.suppress(webview.errors.WebViewException):
                if window and (window.get_current_url() or "").startswith("http://127.0.0.1"):
                    break
            time.sleep(0.1)
        time.sleep(3)
        for name, body in STEPS.items():
            window.run_js(script(name, body, port))
            for _ in range(260):
                time.sleep(0.5)
                # miedzy krokami strona sie przeladowuje i przez chwile nie odpowiada
                with contextlib.suppress(webview.errors.WebViewException):
                    if answer := window.run_js("window.step || ''"):
                        got = answer if isinstance(answer, dict) else json.loads(answer)
                        if got["name"] == name:
                            found[name] = got
                            break
            if not found.get(name, {}).get("ok"):
                break
            if name in ("przelaczenie", "powrot"):
                time.sleep(15)  # strona wczytuje sie od nowa
    finally:
        if window:
            window.destroy()


def script(name: str, body: str, port: int) -> str:
    done = f"window.step = JSON.stringify({{ name: {name!r}, ok, said }});"
    return (
        f"(async () => {{ let ok = true, said; {HELPERS} try {{ said = await (async () => {{"
        f"{body.replace('PORT', str(port))} }})(); }}"
        f" catch (e) {{ ok = false; said = e.message; }} {done} }})(); 0"
    )


if __name__ == "__main__":
    found: dict[str, object] = {}
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Plate)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    home = Path.cwd()
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["MYCO_HOME"] = str(Path(tmp) / "home")
        os.chdir(tmp)
        args = (found, server.server_address[1])
        threading.Thread(target=click_through, args=args, daemon=True).start()
        code = main(["app", "--simulate", "--local", "--panel-port", "0"])
        sessions = [load_session(p).meta for p in sorted(Path("data").iterdir())]
        os.chdir(home)
    kinds = [m["device"]["simulated"] for m in sessions]
    closed = [bool(m.get("closed_utc")) for m in sessions]
    result = found | {"kod": code, "sesje_z_symulatora": kinds, "zamkniete": closed}
    print(json.dumps(result | {"impulsy": len(pulses)}, indent=2, ensure_ascii=True))
    steps = all(found.get(name, {}).get("ok") for name in STEPS)
    good = steps and code == 0 and kinds == [True, False, True] and all(closed) and not pulses
    sys.exit(not good)
