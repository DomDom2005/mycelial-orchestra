"""Mycelial Orchestra: granie z zywa grzybnia.

Pakiet laczy cztery rzeczy:

* akwizycje sygnalu z grzybni (ESP32 + ADS1115) albo z symulatora,
* analize sygnalu i testy statystyczne z kontrolami,
* sonifikacje: zamiane napiecia na MIDI i dzwiek,
* modul AI, ktory uczy sie reakcji danej probki i dobiera kolejne rytmy.

Wszystko da sie uruchomic bez sprzetu: `myco demo --simulate`.
"""

from __future__ import annotations

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "analysis",
    "config",
    "experiment",
    "recording",
    "rhythms",
    "sonify",
    "stats",
]
