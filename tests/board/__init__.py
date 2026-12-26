"""Udawana plytka ESP32 do testow: prawdziwy firmware na pseudoterminalu.

Dziala w Linuksie, gdy jest kompilator g++. Do recznej proby kreatora sluzy
`python tests/try_wizard.py`.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIRMWARE = HERE.parents[1] / "firmware" / "esp32" / "src"

available = sys.platform == "linux" and shutil.which("g++") is not None and FIRMWARE.exists()


def build(folder: Path, *, wifi: bool = False) -> Path:
    """Skompiluj firmware razem z namiastka Arduino; zwraca plik wykonywalny."""
    out = folder / f"board{'-wifi' if wifi else ''}"
    flags = ["-DMO_BAUDRATE=230400"]
    if wifi:
        flags += ["-DMO_USE_WIFI=1", '-DMO_WIFI_SSID="dom"', '-DMO_WIFI_PASS="haslo"']
    sources = [FIRMWARE / "main.cpp", FIRMWARE / "protocol.cpp", HERE / "board.cpp"]
    done = subprocess.run(
        ["g++", "-std=c++17", "-O1", "-Wall", *flags]
        + [f"-I{HERE}", f"-I{FIRMWARE}", *map(str, sources), "-o", str(out)],
        capture_output=True,
        text=True,
    )
    if done.returncode:
        raise RuntimeError(done.stderr)
    return out


class Board:
    """Jedna plytka: `plug()` wtyka kabel, `unplug()` go wyrywa."""

    def __init__(self, program: Path, folder: Path, **state: object) -> None:
        self.program = program
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        self.state: dict[str, object] = {"adc": "48", "sht": 1, "c0": "resistor", "c1": "resistor"}
        self.port = ""
        self._process: subprocess.Popen[bytes] | None = None
        self.set(**state)

    def set(self, **state: object) -> None:
        """Zmien elektronike w trakcie pracy, np. `set(c0="open")`."""
        self.state |= state
        fresh = self.folder / "state.new"
        fresh.write_text(" ".join(f"{k}={v}" for k, v in self.state.items()))
        fresh.replace(self.folder / "state")

    def plug(self) -> str:
        import tty  # nie ma go w Windows, a ten modul importuja tez testy bez plytki

        master, slave = os.openpty()
        tty.setraw(slave)
        self.port = os.ttyname(slave)
        os.close(slave)  # od tej chwili uklad widzi port jako zamkniety
        env = {k: v for k, v in os.environ.items() if k != "MO_OPEN"} | {
            "MO_BOARD": str(self.folder / "state"),
            "MO_PULSES": str(self.folder / "pulses"),
            "MO_TCP": str(self.folder / "tcp"),
        }
        self._process = subprocess.Popen([self.program], stdin=master, stdout=master, env=env)
        os.close(master)
        return self.port

    def unplug(self) -> None:
        if self._process is not None:
            self._process.kill()
            self._process.wait()
            self._process = None

    @property
    def tcp_port(self) -> int:
        """Port TCP plytki z Wi-Fi; czeka, az wystartuje."""
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            path = self.folder / "tcp"
            if path.exists() and (text := path.read_text().strip()):
                return int(text)
            time.sleep(0.05)
        raise TimeoutError("plytka nie otworzyla portu TCP")

    @property
    def pulses(self) -> list[str]:
        path = self.folder / "pulses"
        return path.read_text().splitlines() if path.exists() else []
