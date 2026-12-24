"""Powiadomienia: nic nie ginie przy braku internetu i nic nie wstrzymuje pomiaru."""

from __future__ import annotations

import json
import threading
import urllib.error
from email.message import Message
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest

from mycelial_orchestra.guard import Alert
from mycelial_orchestra.notify import (
    NotifySettings,
    PhoneNotifier,
    create_settings,
    load_settings,
    settings_path,
)

SETTINGS = NotifySettings(topic="test", server="http://127.0.0.1:9")


def test_temat_jest_losowy_i_zostaje_na_dysku() -> None:
    assert load_settings() is None
    first = create_settings()
    assert load_settings() == first
    assert create_settings().topic != first.topic
    assert settings_path().parent.name == "myco-home"


@pytest.mark.parametrize("topic", ["", "ze spacja", "a/b", "x" * 65])
def test_zly_temat_jest_odrzucany(topic: str) -> None:
    with pytest.raises(ValueError):
        NotifySettings(topic=topic)


def test_brak_internetu_tylko_opoznia() -> None:
    sent: list[str] = []
    failures = [OSError("brak sieci"), OSError("brak sieci")]

    def post(url: str, payload: dict[str, Any]) -> None:
        if failures:
            raise failures.pop()
        sent.append(payload["title"])

    phone = PhoneNotifier(SETTINGS, post=post, retry_s=(0.01,))
    phone.send("pierwsza", "")
    phone.send("druga", "")
    for _ in range(500):
        if len(sent) == 2:
            break
        threading.Event().wait(0.01)
    assert phone.close(timeout_s=5.0)
    assert sent == ["pierwsza", "druga"]
    assert phone.sent == 2


def test_odrzucona_wiadomosc_nie_blokuje_nastepnych() -> None:
    sent: list[str] = []

    def post(url: str, payload: dict[str, Any]) -> None:
        if payload["title"] == "zla":
            raise urllib.error.HTTPError(url, 400, "Bad Request", Message(), None)
        sent.append(payload["title"])

    phone = PhoneNotifier(SETTINGS, post=post, retry_s=(0.01,))
    phone.send("zla", "")
    phone.send("dobra", "")
    assert phone.close(timeout_s=5.0)
    assert sent == ["dobra"]


def test_zamkniecie_bez_internetu_nie_wisi() -> None:
    def post(url: str, payload: dict[str, Any]) -> None:
        raise OSError("brak sieci")

    phone = PhoneNotifier(SETTINGS, post=post, retry_s=(60.0,))
    phone.send("x", "")
    assert not phone.close(timeout_s=5.0)
    assert phone.last_error == "brak sieci"


def test_prawdziwe_zadanie_http() -> None:
    received: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append(json.loads(body))
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    settings = NotifySettings(topic="abc", server=f"http://127.0.0.1:{server.server_address[1]}")
    with PhoneNotifier(settings) as phone:
        phone(Alert("electrode:live2", "critical", "live2: elektroda", "Sprawdź igły", 0.0))
        phone(Alert("electrode:live2", "info", "Minęło", "", 0.0, resolved=True))
    server.shutdown()
    server.server_close()
    assert received[0] == {
        "topic": "abc",
        "title": "live2: elektroda",
        "message": "Sprawdź igły",
        "priority": 5,
        "tags": ["rotating_light"],
    }
    assert received[1]["tags"] == ["white_check_mark"]
