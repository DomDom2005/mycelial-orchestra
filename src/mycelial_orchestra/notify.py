"""Powiadomienia na telefon przez ntfy (https://ntfy.sh), bez zakladania konta.

Telefon subskrybuje "temat", a program wysyla na niego wiadomosci. Temat dziala
jak haslo: kto go zna, ten czyta i pisze. Dlatego jest losowy i lezy w katalogu
domowym, a nie w konfiguracji, ktora trafia do publicznego repozytorium.

Wysylka idzie w osobnym watku. Brak internetu nie zatrzymuje pomiaru, a
wiadomosci czekaja na jego powrot.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .guard import Alert

DEFAULT_SERVER = "https://ntfy.sh"
_PRIORITY = {"info": 3, "warning": 4, "critical": 5}
_TAG = {"info": "mushroom", "warning": "warning", "critical": "rotating_light"}


def settings_path() -> Path:
    """Plik z tematem powiadomien; `MYCO_HOME` zmienia katalog."""
    home = os.environ.get("MYCO_HOME")
    return (Path(home) if home else Path.home() / ".mycelial-orchestra") / "powiadomienia.json"


@dataclass(frozen=True, slots=True)
class NotifySettings:
    topic: str
    server: str = DEFAULT_SERVER

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", self.topic):
            raise ValueError("temat moze miec tylko litery, cyfry, _ i -, najwyzej 64 znaki")
        if not self.server.startswith(("https://", "http://")):
            raise ValueError("adres serwera ntfy musi zaczynac sie od https://")

    @property
    def app_link(self) -> str:
        """Odnosnik, ktory otwiera temat w aplikacji ntfy na Androidzie."""
        host = self.server.split("://", 1)[1]
        return f"ntfy://{host}/{self.topic}?display=Grzybnia"


def load_settings() -> NotifySettings | None:
    path = settings_path()
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return NotifySettings(topic=data["topic"], server=data.get("server", DEFAULT_SERVER))


def create_settings(server: str = DEFAULT_SERVER) -> NotifySettings:
    """Wylosuj temat i zapisz go na tym komputerze."""
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"  # bez znakow, ktore latwo pomylic
    topic = "grzyb-" + "".join(secrets.choice(alphabet) for _ in range(14))
    settings = NotifySettings(topic=topic, server=server.rstrip("/"))
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"topic": settings.topic, "server": settings.server}), encoding="utf-8"
    )
    return settings


def _post_json(url: str, payload: dict[str, Any]) -> None:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "mycelial-orchestra"},
    )
    with urllib.request.urlopen(request, timeout=10.0) as response:
        response.read()


class PhoneNotifier:
    """Wysyla ostrzezenia straznika na telefon."""

    RETRY_S = (5.0, 30.0, 120.0, 300.0)
    MAX_WAITING = 50

    def __init__(
        self,
        settings: NotifySettings,
        *,
        post: Callable[[str, dict[str, Any]], None] = _post_json,
        retry_s: tuple[float, ...] = RETRY_S,
    ) -> None:
        self.settings = settings
        self._post = post
        self._retry_s = retry_s
        self._waiting: deque[dict[str, Any]] = deque(maxlen=self.MAX_WAITING)
        self._wake = threading.Condition()
        self._closing = False
        self.sent = 0
        self.last_error = ""
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def __call__(self, alert: Alert) -> None:
        self.send(alert.title, alert.message, level=alert.level, resolved=alert.resolved)

    def send(
        self, title: str, message: str, *, level: str = "info", resolved: bool = False
    ) -> None:
        payload = {
            "topic": self.settings.topic,
            "title": title,
            "message": message,
            "priority": _PRIORITY[level],
            "tags": ["white_check_mark" if resolved else _TAG[level]],
        }
        with self._wake:
            self._waiting.append(payload)
            self._wake.notify_all()

    def _run(self) -> None:
        failures = 0
        while True:
            with self._wake:
                while not self._waiting:
                    if self._closing:
                        return
                    self._wake.wait()
                payload = self._waiting[0]
            try:
                self._post(self.settings.server, payload)
            except urllib.error.HTTPError as exc:
                self.last_error = f"serwer odpowiedzial {exc.code}"
                # 429 i bledy serwera mina same; inna odmowa powtorzy sie zawsze
                delivered = exc.code != 429 and exc.code < 500
            except OSError as exc:
                self.last_error = str(exc)
                delivered = False
            else:
                self.last_error = ""
                self.sent += 1
                delivered = True
            with self._wake:
                if delivered:
                    failures = 0
                    if self._waiting and self._waiting[0] is payload:
                        self._waiting.popleft()
                    self._wake.notify_all()
                    continue
                if self._closing:
                    return
                self._wake.wait(self._retry_s[min(failures, len(self._retry_s) - 1)])
                failures += 1

    def close(self, timeout_s: float = 15.0) -> bool:
        """Dokoncz wysylke. Zwraca False, jesli cos nie zdazylo wyjsc."""
        deadline = time.monotonic() + timeout_s
        with self._wake:
            self._closing = True
            self._wake.notify_all()
        self._thread.join(timeout=max(0.0, deadline - time.monotonic()))
        return not self._waiting

    def __enter__(self) -> PhoneNotifier:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
