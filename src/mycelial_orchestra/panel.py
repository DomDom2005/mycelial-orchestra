"""Panel na zywo w przegladarce: wykresy, grzybnia, rytm z telefonu.

Serwer jest w tym samym programie co pomiar i uzywa tylko biblioteki
standardowej. Przegladarka dostaje dane strumieniem (Server-Sent Events) i
odsyla rytmy zwyklym POST.

Panel wymaga klucza z adresu. Bez niego kazdy w tej samej sieci Wi-Fi moglby
puszczac impulsy do grzybni.
"""

from __future__ import annotations

import contextlib
import hmac
import io
import json
import math
import queue
import re
import secrets
import socket
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import parse_qs, urlsplit

import numpy as np

from .ai.selector import RhythmSelector, TurnPlan
from .album import PATHS as ALBUM_PATHS
from .album import Album
from .concert import PATH as CONCERT_PATH
from .concert import ConcertMemory
from .config import TAP_SLOTS, ExperimentConfig
from .devices.base import Block
from .ear import GROUP_LABELS, LiveEar
from .experiment import TurnOutcome
from .film import FilmDesk, show_in_folder
from .guard import Alert
from .instruments import PhraseBook
from .listeners import Listener
from .live import PlayFinished, human_plan, plan_from_text
from .orchestra import INSTRUMENTS, Orchestra
from .phrase import MAX_PHRASE_S, Phrase, notes_from_rows
from .preferences import Preferences
from .rhythms import Rhythm
from .sonify import Note
from .transcribe import ANALYSIS_RATE_HZ, transcribe

if TYPE_CHECKING:
    from .wizard import Wizard

Mode = Literal["play", "run", "listen", "ear"]

DEFAULT_PORT = 8765
#: Ile rytmow moze czekac na zagranie.
MAX_QUEUE = 8
#: Ile rozpoznanych fraz czeka na decyzje "zagraj" albo "jeszcze raz".
MAX_DRAFTS = 8
#: Nagranie z przegladarki: 16 bitow, mono, `ANALYSIS_RATE_HZ`.
MAX_AUDIO_BYTES = int(2 * ANALYSIS_RATE_HZ * MAX_PHRASE_S) + 2
MAX_NOTES_BYTES = 100_000
_ASSETS = {
    "/": ("panel.html", "text/html; charset=utf-8"),
    "/panel.css": ("panel.css", "text/css; charset=utf-8"),
    "/panel.js": ("panel.js", "text/javascript; charset=utf-8"),
    "/album.js": ("album.js", "text/javascript; charset=utf-8"),
    "/album.css": ("album.css", "text/css; charset=utf-8"),
    "/colony.js": ("colony.js", "text/javascript; charset=utf-8"),
    "/film.js": ("film.js", "text/javascript; charset=utf-8"),
    "/orchestra.js": ("orchestra.js", "text/javascript; charset=utf-8"),
    "/wizard.js": ("wizard.js", "text/javascript; charset=utf-8"),
    "/wizard.css": ("wizard.css", "text/css; charset=utf-8"),
    "/likes.js": ("likes.js", "text/javascript; charset=utf-8"),
    "/likes.css": ("likes.css", "text/css; charset=utf-8"),
    "/concert.js": ("concert.js", "text/javascript; charset=utf-8"),
    "/concert.css": ("concert.css", "text/css; charset=utf-8"),
    "/mycelium.js": ("mycelium.js", "text/javascript; charset=utf-8"),
}


class PulseDetector:
    """Wylapuje skoki napiecia jednego kanalu w chwili, gdy sie zaczynaja.

    Prog jest w miliwoltach i taki sam dla kazdego pudelka, wiec zabita
    grzybnia nie rozblyska tylko dlatego, ze ma mniejszy szum.
    """

    MIN_MV = 0.3

    def __init__(self, history: int) -> None:
        self._history: deque[float] = deque(maxlen=history)
        self._above = False

    def feed(self, values_mv: np.ndarray) -> float | None:
        """Zwraca wysokosc skoku (mV), jesli wlasnie sie zaczal."""
        x = values_mv[np.isfinite(values_mv)]
        if x.size == 0:
            return None
        found = None
        if len(self._history) >= 30:
            past = np.fromiter(self._history, dtype=float)
            middle = float(np.median(past))
            spread = float(1.4826 * np.median(np.abs(past - middle)))
            threshold = max(self.MIN_MV, 3.0 * spread)
            deviation = float(np.median(x)) - middle
            if abs(deviation) >= threshold and not self._above:
                self._above = True
                found = deviation
            elif abs(deviation) < 0.5 * threshold:
                self._above = False
        self._history.extend(x.tolist())
        return found


@dataclass(slots=True)
class _Client:
    messages: queue.Queue[str]
    lost: bool = False


class PanelHub(Listener):
    """Zna stan pomiaru i rozsyla go do otwartych przegladarek.

    Parametry
    ---------
    config
        Konfiguracja eksperymentu.
    mode
        Co robi program: `play` (graja ludzie i AI), `run`, `listen` albo `ear`.
        Tylko w `play` panel przyjmuje rytmy.
    speed
        Ile razy szybciej plynie czas (symulator).
    ear
        Licznik ucha; musi byc wczesniej na liscie sluchaczy niz panel.
    orchestra
        Instrumenty i glosnosci pudelek, te same, ktorych uzywa `LivePlayer`.
    """

    #: Co ile sekund (zegarowych) panel dostaje nowe probki.
    REFRESH_S = 0.25

    def __init__(
        self,
        config: ExperimentConfig,
        *,
        mode: Mode = "play",
        speed: float = 1.0,
        simulated: bool = False,
        ear: LiveEar | None = None,
        orchestra: Orchestra | None = None,
    ) -> None:
        self.config = config
        self.mode = mode
        self.speed = speed
        self.simulated = simulated
        self.ear = ear
        self.orchestra = orchestra or Orchestra(config.channels)
        rate = config.turn.sample_rate_hz
        self.chunk_s = max(1.0 / rate, self.REFRESH_S * speed)
        keep = int(2 * config.turn.total_s * rate)
        self._t: deque[float] = deque(maxlen=keep)
        self._v: list[deque[float | None]] = [deque(maxlen=keep) for _ in config.channels]
        self._marks: deque[dict[str, Any]] = deque(maxlen=40)
        self._pulses = [PulseDetector(int(600 * rate)) for _ in config.channels]
        self._turns: deque[dict[str, Any]] = deque(maxlen=60)
        self._alerts: deque[dict[str, Any]] = deque(maxlen=30)
        self._active_alerts: dict[str, dict[str, Any]] = {}
        self._now: dict[str, Any] = {"phase": "", "offset": 0.0, "waiting": False}
        self._rhythm: dict[str, Any] | None = None
        self._clients: list[_Client] = []
        self._lock = threading.RLock()
        self.autopilot = True
        self.stop_requested = False
        self._left = False
        #: wolane przy zamknieciu okna; przerywa tez czekanie na zerwane polaczenie
        self.on_leave: Callable[[], None] | None = None
        self._queue: deque[str | Phrase] = deque()
        #: repertuar sesji; bez niego panel przyjmuje tylko rytmy
        self.book: PhraseBook | None = None
        #: ekran "Co polubila grzybnia"; bez niego strona nie pokazuje przycisku
        self.preferences: Preferences | None = None
        self._drafts: dict[str, tuple[Phrase, np.ndarray | None]] = {}
        #: robi filmy z tej sesji; bez niego panel nie pokazuje guzika
        self.film: FilmDesk | None = None
        self.finished = False
        #: koncert ma osobne okno na drugim ekranie
        self.on_stage = False
        self._turn_index = 0

    # -- rozsylanie --------------------------------------------------------
    def _send(self, kind: str, **data: Any) -> None:
        text = _json({"type": kind, **data})
        with self._lock:
            for client in self._clients:
                try:
                    client.messages.put_nowait(text)
                except queue.Full:  # uspiony telefon: polaczy sie jeszcze raz sam
                    client.lost = True
            self._clients = [c for c in self._clients if not c.lost]

    def connect(self) -> _Client:
        client = _Client(messages=queue.Queue(maxsize=400))
        with self._lock:
            client.messages.put_nowait(_json(self.snapshot()))
            self._clients.append(client)
        return client

    def disconnect(self, client: _Client) -> None:
        with self._lock:
            if client in self._clients:
                self._clients.remove(client)

    @property
    def n_clients(self) -> int:
        with self._lock:
            return len(self._clients)

    def snapshot(self) -> dict[str, Any]:
        """Wszystko, czego potrzebuje dopiero co otwarta strona."""
        cfg = self.config
        with self._lock:
            return {
                "type": "hello",
                "mode": self.mode,
                "simulated": self.simulated,
                "speed": self.speed,
                "rate": cfg.turn.sample_rate_hz,
                "channels": [
                    {
                        "name": c.name,
                        "group": c.group,
                        "label": GROUP_LABELS[c.group],
                    }
                    for c in cfg.channels
                ],
                "turn": {
                    phase: getattr(cfg.turn, f"{phase}_s")
                    for phase in ("baseline", "stimulus", "listen", "rest")
                },
                "guard_s": cfg.analysis.guard_s,
                "slots": cfg.stimulus.slots,
                "tap_slots": min(TAP_SLOTS, cfg.stimulus.slots),
                "max_phrase_s": MAX_PHRASE_S,
                "audio_rate": ANALYSIS_RATE_HZ,
                "phrases": self._repertoire(),
                "slot_s": cfg.stimulus.slot_s,
                "repeats": cfg.stimulus.repeats,
                "stimulus": cfg.stimulus.mode,
                "history": {"t": list(self._t), "v": [list(v) for v in self._v]},
                "marks": list(self._marks),
                "turns": list(self._turns),
                "alerts": list(self._alerts),
                "active": list(self._active_alerts.values()),
                "now": dict(self._now),
                "rhythm": self._rhythm,
                "autopilot": self.autopilot,
                "queue": self._queue_view(),
                "ear": self._ear_state(),
                "film": self._film_state(),
                "instruments": [i.to_dict() for i in INSTRUMENTS.values()],
                "orchestra": self.orchestra.to_list(),
                "finished": self.finished,
                "stage": self.on_stage,
            }

    # -- zdarzenia pomiaru -------------------------------------------------
    def on_turn_start(self, index: int, plan: TurnPlan | None) -> None:
        with self._lock:
            self._rhythm = None
            self._turn_index = index
        self._send("turn", index=index)

    def set_stage(self, on: bool) -> None:
        """Okno koncertu na drugim ekranie wlasnie sie otworzylo albo zniknelo."""
        with self._lock:
            self.on_stage = on
            self._send("stage", on=on)

    def stop(self) -> None:
        """Skoncz sesje od razu, w srodku tury."""
        self.stop_requested = True
        self._left = True
        if self.on_leave is not None:
            self.on_leave()

    def leave(self) -> None:
        """Grajacy zamknal okno programu: skoncz sesje i nie rob dalej filmu."""
        self.stop()
        if self.film is not None:
            self.film.cancel()

    def on_block(self, phase: str, block: Block, phase_offset_s: float) -> None:
        if self._left:
            raise PlayFinished
        mv = np.round(block.samples * 1000.0, 4)
        artifact = phase == "stimulus" or (
            phase == "listen" and phase_offset_s < self.config.analysis.guard_s
        )
        times = [round(float(t), 3) for t in block.times_s]
        rows = [[None if math.isnan(x) else x for x in row] for row in mv.tolist()]
        pulses = []
        if not artifact:
            for i, detector in enumerate(self._pulses):
                height = detector.feed(mv[i])
                if height is not None:
                    pulses.append([i, round(height, 2)])
        offset = phase_offset_s + block.n_samples / block.sample_rate_hz
        with self._lock:
            self._t.extend(times)
            for store, row in zip(self._v, rows, strict=True):
                store.extend(row)
            self._now = {
                "phase": phase,
                "offset": offset,
                "waiting": False,
                "temperature": _finite(block.temperature_c),
                "humidity": _finite(block.humidity_pct),
            }
            self._send("block", t=times, v=rows, pulses=pulses, now=self._now)

    def on_waiting(self) -> None:
        with self._lock:
            self._now["waiting"] = True
            self._send("waiting")

    def on_rhythm(self, plan: TurnPlan) -> None:
        with self._lock:
            start = self._t[-1] if self._t else 0.0
            self._rhythm = {
                "index": self._turn_index,
                "name": plan.rhythm.name,
                "pattern": plan.rhythm.as_string(),
                "levels": plan.rhythm.levels_text,
                "tones": plan.rhythm.tones_text,
                "phrase": plan.rhythm.phrase is not None,
                "agent": plan.agent,
                "t": start,
                "end": start + self.config.stimulus.pattern_duration_s,
            }
            self._marks.append(self._rhythm)
            self._send("rhythm", rhythm=self._rhythm, queue=self._queue_view())

    def on_turn_end(self, outcome: TurnOutcome, baseline: Block, listen: Block) -> None:
        cfg = self.config
        by_group: dict[str, list[float]] = {}
        for ch in cfg.channels:
            z = outcome.responses_z.get(ch.name, float("nan"))
            if math.isfinite(z):
                by_group.setdefault(ch.group, []).append(z)
        turn = {
            "index": outcome.record.index,
            "name": outcome.plan.rhythm.name,
            "pattern": outcome.plan.rhythm.as_string(),
            "levels": outcome.plan.rhythm.levels_text,
            "phrase": outcome.plan.rhythm.phrase is not None,
            "agent": outcome.plan.agent,
            "response": {g: round(float(np.mean(z)), 2) for g, z in by_group.items()},
        }
        with self._lock:
            self._turns.append(turn)
            self._send("result", turn=turn, ear=self._ear_state(), film=self._film_state())

    def on_interruption(self, gap: Block, reason: str) -> None:
        with self._lock:
            self._rhythm = None

    def on_alert(self, alert: Alert) -> None:
        """Odbiorca ostrzezen straznika."""
        data = alert.to_dict()
        with self._lock:
            self._alerts.append(data)
            if alert.resolved:
                self._active_alerts.pop(alert.key, None)
            elif alert.level != "info" and not alert.key.startswith("jump:"):
                self._active_alerts[alert.key] = data
            self._send("alert", alert=data, active=list(self._active_alerts.values()))

    def finish(self) -> None:
        """Pomiar skonczony: strona zostaje, ale przestaje czekac na dane."""
        with self._lock:
            self.finished = True
            self._send("finished")

    def drain(self, timeout_s: float = 2.0) -> None:
        """Poczekaj, az otwarte strony odbiora ostatnie wiadomosci."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            with self._lock:
                if all(c.messages.empty() for c in self._clients):
                    break
            time.sleep(0.05)
        time.sleep(0.1)

    def _ear_state(self) -> dict[str, Any] | None:
        if self.ear is None:
            return None
        last = self.ear.last
        return {
            "chance": 1.0 / len(self.ear.rhythms),
            "score": {g: list(s) for g, s in self.ear.score.items()},
            "last": None
            if last is None
            else {
                "truth": last.truth.as_string(),
                "guesses": {g: r.as_string() for g, r in last.guesses.items()},
            },
        }

    # -- film z koncertu ---------------------------------------------------
    def use_session(self, folder: Path) -> None:
        """Od teraz z tej sesji mozna robic filmy."""
        self.film = FilmDesk(folder, lambda state: self._send("film", film=self._film_state()))

    def _film_state(self) -> dict[str, Any] | None:
        if self.film is None:
            return None
        return {**self.film.state, "ready": self.mode == "listen" or self.film.ready()}

    def make_film(self) -> None:
        if self.film is None:
            raise ValueError("w tym trybie panel nie robi filmów")
        self.film.start()

    def show_film(self) -> None:
        path = self.film.path() if self.film is not None else None
        if path is None or not path.exists():
            raise ValueError("nie ma jeszcze filmu")
        show_in_folder(path)

    # -- frazy z instrumentu -----------------------------------------------
    def _queue_view(self) -> list[str]:
        """Kolejka dla strony: wzor rytmu, `ai` albo `♪` z nazwa frazy."""
        return [q if isinstance(q, str) else f"♪{q.name}" for q in self._queue]

    def _repertoire(self) -> list[dict[str, str]]:
        phrases = self.book.phrases() if self.book is not None else []
        return [{"name": p.name, "key": p.key().name} for p in phrases]

    def use_book(self, book: PhraseBook) -> None:
        """Podlacz repertuar i pokaz go stronom, ktore juz sa otwarte."""
        self.book = book
        self._send_controls()

    def _need_book(self) -> PhraseBook:
        if self.mode != "play" or self.book is None:
            raise ValueError("w tym trybie panel nie przyjmuje fraz")
        return self.book

    def hear_audio(self, pcm: bytes) -> dict[str, Any]:
        """Rozpoznaj nagranie z przegladarki; do grzybni trafi dopiero po `/api/phrase`."""
        book = self._need_book()
        audio = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2") / 32768.0
        notes = transcribe(audio, ANALYSIS_RATE_HZ)
        return self._draft(Phrase.from_notes(book.new_name(), notes), audio)

    def hear_notes(self, rows: Any) -> dict[str, Any]:
        """Nuty z pianina MIDI podlaczonego do przegladarki."""
        book = self._need_book()
        return self._draft(Phrase.from_notes(book.new_name(), notes_from_rows(rows)), None)

    def _draft(self, phrase: Phrase, audio: np.ndarray | None) -> dict[str, Any]:
        rhythm = phrase.to_rhythm(self.config.stimulus.slots)
        with self._lock:
            self._drafts[phrase.name] = (phrase, audio)
            while len(self._drafts) > MAX_DRAFTS:
                self._drafts.pop(next(iter(self._drafts)))
        return {
            **phrase.to_dict(),
            "duration": round(phrase.duration_s, 2),
            "strokes": len(phrase.strokes()),
            "pattern": rhythm.as_string(),
            "levels": rhythm.levels_text,
            "tones": rhythm.tones_text,
            "step": round(phrase.step_s(self.config.stimulus.slots), 4),
        }

    def _chosen_phrase(self, name: str) -> Phrase:
        """Fraza z repertuaru albo swiezo rozpoznana; ta druga trafia do repertuaru."""
        book = self._need_book()
        if name in self._drafts:
            phrase, audio = self._drafts.pop(name)
            book.add(phrase, audio)
        found = book.get(name)
        if found is None:
            raise ValueError("nie znam tej frazy, zagraj ja jeszcze raz")
        return found

    # -- polecenia z przegladarki ------------------------------------------
    def command(self, path: str, data: dict[str, Any]) -> None:
        """Wykonaj polecenie z panelu; ValueError, gdy nie ma sensu."""
        if path == "/api/orchestra":  # wolno w kazdym trybie: zmienia dzwiek, a nie pomiar
            self.orchestra.tune(
                str(data.get("box", "")),
                instrument=data.get("instrument"),
                volume=data.get("volume"),
            )
            self._send("orchestra", orchestra=self.orchestra.to_list())
            return
        if self.mode != "play":
            raise ValueError("w tym trybie rytmy wybiera program, a panel tylko pokazuje")
        with self._lock:
            if path == "/api/rhythm":
                text = str(data.get("pattern", ""))
                if text != "ai":
                    rhythm = Rhythm.from_string("panel", text)
                    if len(rhythm) not in (TAP_SLOTS, self.config.stimulus.slots):
                        raise ValueError(f"rytm musi miec {TAP_SLOTS} pol")
                self._enqueue(lambda: text)
            elif path == "/api/phrase":
                self._enqueue(lambda: self._chosen_phrase(str(data.get("name", ""))))
            elif path == "/api/clear":
                self._queue.clear()
            elif path == "/api/autopilot":
                self.autopilot = bool(data.get("on"))
            elif path == "/api/stop":
                self.stop_requested = True
            else:
                raise ValueError("nie ma takiego polecenia")
            self._send_controls()

    def _send_controls(self) -> None:
        with self._lock:
            self._send(
                "controls",
                queue=self._queue_view(),
                phrases=self._repertoire(),
                autopilot=self.autopilot,
                stopping=self.stop_requested,
            )

    def _enqueue(self, take: Callable[[], str | Phrase]) -> None:
        if len(self._queue) >= MAX_QUEUE:
            raise ValueError("kolejka jest pelna, poczekaj na swoja kolej")
        self._queue.append(take())

    def next_request(self) -> str | Phrase | None:
        """Nastepny rytm albo fraza z kolejki albo None."""
        with self._lock:
            return self._queue.popleft() if self._queue else None


class PanelInput:
    """Zrodlo rytmow dla `ExperimentRunner.play`: najpierw ludzie, potem autopilot."""

    def __init__(self, hub: PanelHub, selector: RhythmSelector) -> None:
        self.hub = hub
        self.selector = selector
        self._index = 0

    def __call__(self) -> TurnPlan | None:
        if self.hub.stop_requested:
            raise PlayFinished
        request = self.hub.next_request()
        slots = self.hub.config.stimulus.slots
        if isinstance(request, Phrase):
            plan = human_plan(request.to_rhythm(slots), slots=slots, index=self._index)
        elif request is not None:
            plan = plan_from_text(request, self.selector, slots=slots, index=self._index)
        elif self.hub.autopilot:
            plan = self.selector.next_turn()
        else:
            return None
        self._index += 1
        return plan


class PanelSound:
    """Wyjscie dzwieku: nuty gra przegladarka, wiec slychac je tez w telefonie."""

    def __init__(self, hub: PanelHub) -> None:
        self.hub = hub

        self._boxes = {c.name: i for i, c in enumerate(hub.config.channels)}

    def play(self, notes: Sequence[Note]) -> None:
        # Ostatnia liczba to numer pudelka albo -1. Glosnosc doklada przegladarka,
        # zeby suwak dzialal od razu, takze na nuty, ktore juz brzmia.
        self.hub._send(
            "notes",
            notes=[
                [
                    round(n.t_s, 3),
                    round(n.duration_s, 3),
                    n.midi_note,
                    n.velocity,
                    n.channel,
                    self._boxes.get(n.source, -1),
                ]
                for n in notes
            ],
        )

    def advance(self, seconds: float) -> None:
        pass

    def close(self) -> None:
        pass


# ------------------------------------------------------------------ serwer ---
class PanelServer:
    """Serwer HTTP w osobnym watku.

    Parametry
    ---------
    lan
        True: panel otworzy tez telefon w tej samej sieci Wi-Fi. False: tylko
        ten komputer.
    album
        Dawne sesje do posluchania; None: panel ich nie pokazuje.
    """

    def __init__(
        self,
        hub: PanelHub,
        *,
        port: int = DEFAULT_PORT,
        lan: bool = False,
        key: str | None = None,
        album: Album | None = None,
    ) -> None:
        self.hub = hub
        self.album = album
        self.concert = ConcertMemory(album) if album is not None else None
        #: pelny ekran dla koncertu; umie to tylko wlasne okno programu, w
        #: przegladarce robi to sama strona. Zwraca "window" albo "screen".
        self.stage: Callable[[bool], str] | None = None
        #: filmy z wczesniejszych sesji tego samego panelu, moze jeszcze nieskonczone
        self._earlier_films: list[FilmDesk] = []
        #: True: po pomiarze strona dziala dalej, az ktos zawola `close`
        self.keep_open = False
        #: kreator podlaczenia plytki; tylko w `myco panel` i `myco app`
        self.wizard: Wizard | None = None
        self.lan = lan
        self.key = key or secrets.token_urlsafe(9)
        self._httpd = self._bind(port)
        self.port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def _bind(self, port: int) -> ThreadingHTTPServer:
        address = "0.0.0.0" if self.lan else "127.0.0.1"
        handler = _handler(self)
        candidates = [0] if port == 0 else list(range(port, port + 10))
        for candidate in candidates:
            try:
                return _Server((address, candidate), handler)
            except OSError:
                if candidate == candidates[-1]:
                    raise
        raise AssertionError("nieosiagalne")

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/?k={self.key}"

    @property
    def phone_url(self) -> str | None:
        if not self.lan:
            return None
        address = _lan_address()
        return f"http://{address}:{self.port}/?k={self.key}" if address else None

    def show(self, hub: PanelHub, session: Path) -> None:
        """Pokaz nastepna sesje pod tym samym adresem; otwarte strony wczytaja sie od nowa."""
        old, self.hub = self.hub, hub
        hub.on_stage = old.on_stage
        if self.album is not None:
            self.album.current = session.resolve()
        if old.film is not None:
            self._earlier_films.append(old.film)
        old._send("reload")

    def __enter__(self) -> PanelServer:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        if not self.keep_open:  # zaczety film ma sie skonczyc, zanim zniknie program
            for film in (*self._earlier_films, self.hub.film):
                if film is not None:
                    film.wait()
        self.hub.finish()
        self.hub.drain()
        if not self.keep_open:
            self.close()

    def close(self) -> None:
        for film in self._earlier_films:
            film.cancel()
        self._httpd.shutdown()
        self._httpd.server_close()


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # W Windows SO_REUSEADDR pozwala dwom programom zajac ten sam port naraz.
    allow_reuse_address = False

    def handle_error(self, request: Any, client_address: Any) -> None:
        """Zamknieta karta albo uspiony telefon to nie blad, reszte wypisz jak zwykle."""
        if not isinstance(sys.exception(), ConnectionError):
            super().handle_error(request, client_address)


def _handler(server: PanelServer) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass  # wpisy o kazdym pobraniu zasypalyby okno terminala

        def _reply(
            self,
            status: int,
            body: bytes,
            content_type: str,
            headers: Mapping[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'",
            )
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, data: dict[str, Any]) -> None:
            self._reply(status, _json(data).encode("utf-8"), "application/json; charset=utf-8")

        def _allowed(self, key: str) -> bool:
            if hmac.compare_digest(key.encode(), server.key.encode()):
                return True
            self._json(HTTPStatus.FORBIDDEN, {"error": "zly klucz: otworz adres z terminala"})
            return False

        def _discard(self, length: int) -> None:
            """Wyrzuc tresc odrzuconego zadania i zamknij polaczenie.

            Bez tego system zrywa polaczenie w trakcie wysylania i przegladarka
            zamiast wyjasnienia widzi tylko blad sieci.
            """
            self.close_connection = True
            left = min(max(length, 0), 4 * MAX_AUDIO_BYTES)
            self.connection.settimeout(5.0)
            with contextlib.suppress(OSError):
                while left > 0 and (chunk := self.rfile.read(min(left, 65_536))):
                    left -= len(chunk)

        def do_GET(self) -> None:  # noqa: N802
            url = urlsplit(self.path)
            key = parse_qs(url.query).get("k", [""])[0]
            if url.path in _ASSETS:
                name, content_type = _ASSETS[url.path]
                body = (resources.files(__package__) / "web" / name).read_bytes()
                self._reply(HTTPStatus.OK, body, content_type)
            elif url.path == "/events":
                if self._allowed(key):
                    self._stream()
            elif url.path == "/film.mp4":
                if self._allowed(key):
                    self._film()
            elif url.path in ALBUM_PATHS and server.album is not None:
                if self._allowed(key):
                    reply = server.album.respond(
                        url.path, parse_qs(url.query), self.headers.get("Range")
                    )
                    self._reply(reply.status, reply.body, reply.content_type, reply.headers)
            elif url.path == CONCERT_PATH:
                if self._allowed(key):
                    memory = server.concert
                    self._json(HTTPStatus.OK, memory.view() if memory else {"sessions": []})
            elif url.path == "/api/likes":
                if self._allowed(key):
                    query = parse_qs(url.query)
                    self._likes(query.get("set", [""])[0], query.get("box", [""])[0])
            elif url.path == "/phone.svg":
                if self._allowed(key):
                    phone = server.phone_url
                    if phone is None:
                        self._json(HTTPStatus.NOT_FOUND, {"error": "panel tylko na tym komputerze"})
                    else:
                        self._reply(HTTPStatus.OK, qr_svg(phone), "image/svg+xml")
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "nie ma takiej strony"})

        def _likes(self, chosen: str, box: str) -> None:
            preferences = server.hub.preferences
            if preferences is None:
                self._json(HTTPStatus.NOT_FOUND, {"error": "ten pomiar nie ma zapisu sesji"})
                return
            try:
                self._json(HTTPStatus.OK, preferences.view(chosen, box))
            except ValueError as exc:
                self._json(HTTPStatus.NOT_FOUND, {"error": str(exc)})

        def do_POST(self) -> None:  # noqa: N802
            hub = server.hub  # po przelaczeniu sesji jest inny
            path = urlsplit(self.path).path
            length = int(self.headers.get("Content-Length") or 0)
            limit = {"/api/audio": MAX_AUDIO_BYTES, "/api/notes": MAX_NOTES_BYTES}.get(path, 1000)
            if not 0 <= length <= limit:
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "za duzo danych"})
                self._discard(length)
                return
            if length > 1000 and not self._allowed(self.headers.get("X-Myco-Key", "")):
                self._discard(length)
                return
            raw = self.rfile.read(length)
            if not self._allowed(self.headers.get("X-Myco-Key", "")):
                return
            reply: dict[str, Any] = {"ok": True}
            try:
                if path == "/api/audio":
                    self._json(HTTPStatus.OK, {**reply, "phrase": hub.hear_audio(raw)})
                    return
                data = json.loads(raw or b"{}")
                if not isinstance(data, dict):
                    raise ValueError("oczekiwano obiektu JSON")
                if path.startswith("/api/wizard/"):
                    if server.wizard is None:
                        raise ValueError("w tym trybie nie ma kreatora")
                    reply["wizard"] = server.wizard.handle(path, data)
                elif path == "/api/notes":
                    reply["phrase"] = hub.hear_notes(data.get("notes"))
                elif path == "/api/stage":
                    if self.client_address[0] != "127.0.0.1":
                        raise ValueError("pełny ekran włączysz tylko na komputerze z programem")
                    reply["where"] = (
                        server.stage(data.get("on") is True) if server.stage else "page"
                    )
                elif path == "/api/film":
                    hub.make_film()
                elif path == "/api/film/show":
                    if self.client_address[0] != "127.0.0.1":
                        raise ValueError("folder otworzysz tylko na komputerze z programem")
                    hub.show_film()
                else:
                    hub.command(path, data)
            except ValueError as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            else:
                self._json(HTTPStatus.OK, reply)

        def _film(self) -> None:
            """Ostatni film. Telefony prosza o plik po kawalku (naglowek Range)."""
            film = server.hub.film
            path = film.path() if film is not None else None
            if path is None or not path.exists():
                self._json(HTTPStatus.NOT_FOUND, {"error": "nie ma jeszcze filmu"})
                return
            size = path.stat().st_size
            first, last = 0, size - 1
            wanted = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
            if wanted and wanted[1]:
                first = int(wanted[1])
                last = min(last, int(wanted[2])) if wanted[2] else last
            elif wanted and wanted[2]:
                first = max(0, size - int(wanted[2]))
            if first > last:
                self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            part = first > 0 or last < size - 1
            self.send_response(HTTPStatus.PARTIAL_CONTENT if part else HTTPStatus.OK)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(last - first + 1))
            self.send_header("Accept-Ranges", "bytes")
            if part:
                self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            left = last - first + 1
            with path.open("rb") as fh:
                fh.seek(first)
                while left > 0 and (chunk := fh.read(min(left, 262_144))):
                    self.wfile.write(chunk)
                    left -= len(chunk)

        def _stream(self) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            hub = server.hub
            client = hub.connect()
            try:
                while not client.lost:
                    try:
                        text = client.messages.get(timeout=10.0)
                    except queue.Empty:
                        self.wfile.write(b": cisza\n\n")  # wykrywa zamknieta karte
                    else:
                        self.wfile.write(f"data: {text}\n\n".encode())
                    self.wfile.flush()
            except OSError:
                pass  # ktos zamknal strone
            finally:
                hub.disconnect(client)

    return Handler


def qr_svg(text: str) -> bytes:
    import segno

    out = io.BytesIO()
    segno.make(text, error="m").save(out, kind="svg", scale=6, border=2, light="#ffffff")
    return out.getvalue()


def qr_terminal(text: str) -> str:
    """Kod QR ze znakow, do okna terminala."""
    import segno

    out = io.StringIO()
    segno.make(text, error="l").terminal(out, compact=True, border=2)
    return out.getvalue()


def _lan_address() -> str | None:
    """Adres tego komputera w sieci domowej. Niczego nie wysyla."""
    with (
        contextlib.suppress(OSError),
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe,
    ):
        probe.connect(("192.0.2.1", 9))  # adres z puli do dokumentacji
        address = str(probe.getsockname()[0])
        return None if address.startswith("127.") else address
    return None


def _finite(value: float) -> float | None:
    return round(float(value), 2) if math.isfinite(value) else None


def _json(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
