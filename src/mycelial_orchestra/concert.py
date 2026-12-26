"""Pamiec trybu koncertowego: kto i co zagral grzybni we wszystkich sesjach.

Cyfrowa grzybnia na duzym ekranie rosnie z fraz zagranych przez czlowieka.
Kazda sesja to jej osobny sznur, a kazda fraza to galaz. Ksztalt liczy
przegladarka (`web/mycelium.js`), zawsze tak samo z tych samych danych, wiec
niczego nie trzeba zapisywac: pamiecia sa same sesje, czytane tylko do odczytu.

To obraz grania, a nie pomiar. Na zywo z napiecia grzybni pochodzi tylko swiatlo.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from .album import Album, created_at, file_stamp
from .recording import read_turns

PATH = "/api/concert"
HUMAN = "human"


class ConcertMemory:
    """Frazy ze wszystkich sesji, ktore zna album."""

    def __init__(self, album: Album) -> None:
        self.album = album
        self._known: dict[Path, tuple[tuple[int, int], dict[str, Any] | None]] = {}
        self._lock = threading.Lock()

    def view(self) -> dict[str, Any]:
        """Sesje od najstarszej, kazda z frazami w kolejnosci grania.

        Sesja bez ani jednej skonczonej tury niczego nie wnosi, wiec jej nie ma,
        chyba ze to ta, ktora wlasnie trwa. Uszkodzona tez jest pomijana: ze
        stanem plikow zapoznaje album.
        """
        rows = []
        with self._lock:
            for key, path in self.album.folders().items():
                current = path == self.album.current
                row = self._read(path)
                if row is None or not (row["turns"] or current):
                    continue
                rows.append({"id": key, "current": current, **row})
        rows.sort(key=lambda r: (r["current"], r["created"], r["id"]))
        return {"sessions": rows}

    def _read(self, path: Path) -> dict[str, Any] | None:
        """Jedna sesja; wynik pamietamy, dopoki nie przybedzie w niej tur."""
        try:
            stamp = file_stamp(path / "turns.jsonl")
            known = self._known.get(path)
            if known is None or known[0] != stamp:
                known = self._known[path] = (stamp, _session(path))
            return known[1]
        except OSError:  # np. ktos wlasnie usuwa ten katalog
            return None


def _session(path: Path) -> dict[str, Any] | None:
    try:
        meta = json.loads((path / "session.json").read_text(encoding="utf-8"))
        turns = read_turns(path)
        return {
            "created": created_at(path).isoformat(),
            "simulated": bool(meta.get("device", {}).get("simulated")),
            "turns": len(turns),
            "phrases": [
                {
                    "index": int(t.index),
                    "name": str(t.rhythm_name),
                    "pattern": str(t.pattern),
                    "levels": str(t.levels),
                    "tones": str(t.tones),
                }
                for t in turns
                if t.agent == HUMAN and "x" in t.pattern
            ],
        }
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
