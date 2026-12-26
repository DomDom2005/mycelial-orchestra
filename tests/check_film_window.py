"""Film w prawdziwym oknie: `python tests/check_film_window.py [KATALOG]` (Windows).

Gra jedna ture na symulatorze, konczy granie, klika "Zrób film", odtwarza gotowy
plik w oknie i otwiera folder. Uruchamia to CI, w dodatku bez pakietu `av`, zeby
sprawdzic, ze program sam go pobierze. pytest omija ten plik.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import webview

from mycelial_orchestra.cli import main

# bez klikniecia czlowieka wolno odtwarzac tylko z wyciszonym dzwiekiem
FILM = """(async () => {
  const $ = (id) => document.getElementById(id);
  const wait = async (f, seconds) => {
    for (let i = 0; i < 5 * seconds; i++) {
      if (f()) return true;
      await new Promise((done) => setTimeout(done, 200));
    }
    return false;
  };
  const found = {};
  found.koniec = await wait(() => $("source").textContent === "Pomiar zakończony", 90);
  found.guzik = await wait(() => !$("film-make").disabled && !$("film-make").hidden, 10);
  const start = performance.now();
  $("film-make").click();
  await wait(() => !$("film-progress").hidden, 10);
  found.postep = $("film-note").textContent;
  await wait(() => $("film-progress").hidden, 300);
  found.robienie_s = Math.round((performance.now() - start) / 1000);
  found.napis = $("film-note").textContent;
  const video = $("film-video");
  video.muted = true;
  await wait(() => video.readyState >= 1, 20);
  video.play();
  found.gra = await wait(() => video.currentTime > 2, 20);
  found.klatki = video.getVideoPlaybackQuality().totalVideoFrames;
  found.dzwiek = video.webkitAudioDecodedByteCount > 0;
  found.obraz = [video.videoWidth, video.videoHeight, Math.round(video.duration)];
  video.pause();
  $("film-show").click();
  await new Promise((done) => setTimeout(done, 3000));
  found.po_folderze = $("film-note").textContent;
  window.checkedFilm = JSON.stringify(found);
})(); 0"""

OPEN_FOLDERS = "(New-Object -ComObject Shell.Application).Windows() | % { $_.LocationURL }"


def click_film(found: dict[str, object]) -> None:
    window = None
    try:
        for _ in range(300):
            window = webview.windows[0] if webview.windows else None
            if window and (window.get_current_url() or "").startswith("http://127.0.0.1"):
                break
            time.sleep(0.1)
        time.sleep(2)
        window.run_js(FILM)
        for _ in range(900):
            time.sleep(0.5)
            if answer := window.run_js("window.checkedFilm || ''"):
                found.update(answer if isinstance(answer, dict) else json.loads(answer))
                break
        folders = subprocess.run(
            ["powershell", "-NoProfile", "-Command", OPEN_FOLDERS], capture_output=True, text=True
        )
        found["foldery"] = folders.stdout.split()
    finally:
        if window:
            window.destroy()


if __name__ == "__main__":
    found: dict[str, object] = {}
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp())
    threading.Thread(target=click_film, args=(found,), daemon=True).start()
    line = f"app --simulate --local --panel-port 0 --speed 120 --turns 2 --out {folder}"
    code = main(line.split())
    films = [p.stat().st_size for p in folder.glob("koncert-*.mp4")]
    print(json.dumps(found | {"kod": code, "pliki": films}, indent=2, ensure_ascii=True))
    good = code == 0 and found.get("koniec") and found.get("gra") and found.get("dzwiek")
    sys.exit(not (good and found["obraz"][:2] == [1080, 1920] and films))
