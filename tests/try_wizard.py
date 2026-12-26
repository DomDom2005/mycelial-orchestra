"""Reczna proba kreatora: panel z udawana plytka na porcie szeregowym (Linux).

    python tests/try_wizard.py [opcje myco panel]

W plytce chodzi prawdziwy firmware (patrz `tests/board`). W tym terminalu mozna
zmieniac jej stan: `c0=open`, `adc=49`, `sht=0`, `unplug`, `plug`.
"""

from __future__ import annotations

import sys
import tempfile
import threading
from pathlib import Path

import board
from mycelial_orchestra import wizard
from mycelial_orchestra.cli import main


def follow(plate: board.Board) -> None:
    for line in sys.stdin:
        for word in line.split():
            if word == "unplug":
                plate.unplug()
            elif word == "plug":
                plate.unplug()
                plate.plug()
            else:
                name, _, value = word.partition("=")
                plate.set(**{name: value})


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        plate = board.Board(board.build(folder), folder / "plytka")
        wizard.usb_ports = lambda: (
            [wizard.UsbPort(plate.port, "udawana", 0x10C4)] if plate._process else []
        )
        threading.Thread(target=follow, args=(plate,), daemon=True).start()
        try:
            sys.exit(main(["panel", "--simulate", "--no-browser", *sys.argv[1:]]))
        finally:
            plate.unplug()
