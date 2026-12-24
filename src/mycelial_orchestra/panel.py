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
import secrets
import socket
import threading
import time
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Any, Literal
from urllib.parse import parse_qs, urlsplit

import numpy as np

from .ai.selector import RhythmSelector, TurnPlan
from .config import ExperimentConfig
from .devices.base import Block
from .ear import GROUP_LABELS, LiveEar
from .experiment import TurnOutcome
from .guard import Alert
from .listeners import Listener
from .live import JamFinished, plan_from_text
from .rhythms import Rhythm
from .sonify import Note

Mode = Literal["play", "run", "listen", "ear"]

DEFAULT_PORT = 8765
#: Ile rytmow moze czekac na zagranie.
MAX_QUEUE = 8
_ASSETS = {
    "/": ("panel.html", "text/html; charset=utf-8"),
    "/panel.css": ("panel.css", "text/css; charset=utf-8"),
    "/panel.js": ("panel.js", "text/javascript; charset=utf-8"),
    "/colony.js": ("colony.js", "text/javascript; charset=utf-8"),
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
    ) -> None:
        self.config = config
        self.mode = mode
        self.speed = speed
        self.simulated = simulated
        self.ear = ear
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
        self._queue: deque[str] = deque()
        self.finished = False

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
                "queue": list(self._queue),
                "ear": self._ear_state(),
                "finished": self.finished,
            }

    # -- zdarzenia pomiaru -------------------------------------------------
    def on_turn_start(self, index: int, plan: TurnPlan | None) -> None:
        with self._lock:
            self._rhythm = None
        self._send("turn", index=index)

    def on_block(self, phase: str, block: Block, phase_offset_s: float) -> None:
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
                "name": plan.rhythm.name,
                "pattern": plan.rhythm.as_string(),
                "agent": plan.agent,
                "t": start,
                "end": start + self.config.stimulus.pattern_duration_s,
            }
            self._marks.append(self._rhythm)
            self._send("rhythm", rhythm=self._rhythm, queue=list(self._queue))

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
            "agent": outcome.plan.agent,
            "response": {g: round(float(np.mean(z)), 2) for g, z in by_group.items()},
        }
        with self._lock:
            self._turns.append(turn)
            self._send("result", turn=turn, ear=self._ear_state())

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

    # -- polecenia z przegladarki ------------------------------------------
    def command(self, path: str, data: dict[str, Any]) -> None:
        """Wykonaj polecenie z panelu; ValueError, gdy nie ma sensu."""
        if self.mode != "play":
            raise ValueError("w tym trybie rytmy wybiera program, a panel tylko pokazuje")
        with self._lock:
            if path == "/api/rhythm":
                text = str(data.get("pattern", ""))
                if text != "ai":
                    rhythm = Rhythm.from_string("panel", text)
                    if len(rhythm) != self.config.stimulus.slots:
                        raise ValueError(f"rytm musi miec {self.config.stimulus.slots} pol")
                if len(self._queue) >= MAX_QUEUE:
                    raise ValueError("kolejka jest pelna, poczekaj na swoja kolej")
                self._queue.append(text)
            elif path == "/api/clear":
                self._queue.clear()
            elif path == "/api/autopilot":
                self.autopilot = bool(data.get("on"))
            elif path == "/api/stop":
                self.stop_requested = True
            else:
                raise ValueError("nie ma takiego polecenia")
            self._send(
                "controls",
                queue=list(self._queue),
                autopilot=self.autopilot,
                stopping=self.stop_requested,
            )

    def next_request(self) -> str | None:
        """Nastepny rytm z kolejki albo None."""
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
            raise JamFinished
        text = self.hub.next_request()
        if text is not None:
            plan = plan_from_text(
                text, self.selector, slots=self.hub.config.stimulus.slots, index=self._index
            )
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

    def play(self, notes: Sequence[Note]) -> None:
        self.hub._send(
            "notes",
            notes=[
                [round(n.t_s, 3), round(n.duration_s, 3), n.midi_note, n.velocity, n.channel]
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
    """

    def __init__(
        self, hub: PanelHub, *, port: int = DEFAULT_PORT, lan: bool = False, key: str | None = None
    ) -> None:
        self.hub = hub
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

    def __enter__(self) -> PanelServer:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.hub.finish()
        self.hub.drain()
        self._httpd.shutdown()
        self._httpd.server_close()


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # W Windows SO_REUSEADDR pozwala dwom programom zajac ten sam port naraz.
    allow_reuse_address = False


def _handler(server: PanelServer) -> type[BaseHTTPRequestHandler]:
    hub = server.hub

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass  # wpisy o kazdym pobraniu zasypalyby okno terminala

        def _reply(self, status: int, body: bytes, content_type: str) -> None:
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
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, data: dict[str, Any]) -> None:
            self._reply(status, _json(data).encode("utf-8"), "application/json; charset=utf-8")

        def _allowed(self, key: str) -> bool:
            if hmac.compare_digest(key.encode(), server.key.encode()):
                return True
            self._json(HTTPStatus.FORBIDDEN, {"error": "zly klucz: otworz adres z terminala"})
            return False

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
            elif url.path == "/phone.svg":
                if self._allowed(key):
                    phone = server.phone_url
                    if phone is None:
                        self._json(HTTPStatus.NOT_FOUND, {"error": "panel tylko na tym komputerze"})
                    else:
                        self._reply(HTTPStatus.OK, qr_svg(phone), "image/svg+xml")
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "nie ma takiej strony"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            if length > 1000:
                self.close_connection = True
                self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "za duzo danych"})
                return
            raw = self.rfile.read(length)
            if not self._allowed(self.headers.get("X-Myco-Key", "")):
                return
            try:
                data = json.loads(raw or b"{}")
                if not isinstance(data, dict):
                    raise ValueError("oczekiwano obiektu JSON")
                hub.command(urlsplit(self.path).path, data)
            except ValueError as exc:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            else:
                self._json(HTTPStatus.OK, {"ok": True})

        def _stream(self) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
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
