"""Protokol tekstowy miedzy ESP32 a komputerem oraz kanaly transportu.

Jedna linia = jedna wiadomosc, kodowanie ASCII, znak konca linii `\\n`.
Ten sam opis jest zaimplementowany w `firmware/esp32/src/main.cpp`.

Od ukladu do komputera::

    D <seq> <t_ms> <uv0> <uv1> ... <uvN>   probka: napiecia w mikrowoltach
                                           (`nan` = kanal nie odpowiedzial)
    E <t_ms> <mdeg_c> <mpct_rh>            temperatura (m°C) i wilgotnosc (m%)
    S <t_ms> <maska> <mv> <pattern>         potwierdzenie zagranego rytmu
    L <t_ms> <poziom> <tekst>              komunikat diagnostyczny
    R <token> <status>                     odpowiedz na polecenie
    # <tekst>                              komentarz, pomijany

Od komputera do ukladu::

    C <token> <rate_mhz> <pga_code>        ustaw probkowanie i zakres
    S <token> <maska> <mv> <pulse_ms> <slot_ms> <repeats> <pattern> [<sila> <dlugosc>]
    Z <token>                              natychmiast przerwij bodziec
    I <token>                              przedstaw sie
    P <token>                              ping

Maska wskazuje pudelka: bit n to wyjscie n multipleksera, wiec 255 = pudelka
0-7. Jedno polecenie gra ten sam rytm we wszystkich wskazanych pudelkach.
Amplituda 0 oznacza stukanie silniczkiem zamiast impulsow elektrycznych.
Sila i dlugosc to po jednej cyfrze na pole (9 = pelna wartosc, 0 = brak
uderzenia); graja glosnosc i wysokosc dzwiekow frazy.

Napiecia ida jako liczby calkowite w mikrowoltach, zeby uniknac bledow
parsowania liczb zmiennoprzecinkowych po obu stronach.
"""

from __future__ import annotations

import queue
import socket
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

PROTOCOL_VERSION = 3


class ProtocolError(ValueError):
    """Niepoprawna linia protokolu."""


@dataclass(frozen=True, slots=True)
class SampleMessage:
    seq: int
    t_ms: int
    microvolts: tuple[float, ...]

    @property
    def volts(self) -> tuple[float, ...]:
        return tuple(uv * 1e-6 for uv in self.microvolts)


@dataclass(frozen=True, slots=True)
class EnvMessage:
    t_ms: int
    temperature_c: float
    humidity_pct: float


@dataclass(frozen=True, slots=True)
class StimulusAck:
    t_ms: int
    mask: int
    amplitude_mv: int
    pattern: str


@dataclass(frozen=True, slots=True)
class LogMessage:
    t_ms: int
    level: str
    text: str


@dataclass(frozen=True, slots=True)
class CommandReply:
    token: str
    status: str


Message = SampleMessage | EnvMessage | StimulusAck | LogMessage | CommandReply


def parse_line(line: str) -> Message | None:
    """Zamien linie z ukladu na wiadomosc. Zwraca None dla komentarzy i pustych."""
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    parts = line.split()
    tag = parts[0]
    try:
        if tag == "D":
            if len(parts) < 4:
                raise ProtocolError(f"za krotka linia danych: {line!r}")
            seq = int(parts[1])
            t_ms = int(parts[2])
            uv = tuple(float("nan") if p == "nan" else int(p) for p in parts[3:])
            return SampleMessage(seq=seq, t_ms=t_ms, microvolts=uv)
        if tag == "E":
            if len(parts) != 4:
                raise ProtocolError(f"zla linia otoczenia: {line!r}")
            return EnvMessage(
                t_ms=int(parts[1]),
                temperature_c=int(parts[2]) / 1000.0,
                humidity_pct=int(parts[3]) / 1000.0,
            )
        if tag == "S":
            if len(parts) != 5:
                raise ProtocolError(f"zla linia potwierdzenia bodzca: {line!r}")
            return StimulusAck(
                t_ms=int(parts[1]),
                mask=int(parts[2]),
                amplitude_mv=int(parts[3]),
                pattern=parts[4],
            )
        if tag == "L":
            if len(parts) < 3:
                raise ProtocolError(f"zla linia logu: {line!r}")
            return LogMessage(t_ms=int(parts[1]), level=parts[2], text=" ".join(parts[3:]))
        if tag == "R":
            if len(parts) != 3:
                raise ProtocolError(f"zla odpowiedz na polecenie: {line!r}")
            return CommandReply(token=parts[1], status=parts[2])
    except ValueError as exc:
        if isinstance(exc, ProtocolError):
            raise
        raise ProtocolError(f"nie umiem sparsowac linii: {line!r}") from exc
    raise ProtocolError(f"nieznany typ wiadomosci: {tag!r}")


def format_configure(token: str, rate_hz: float, pga_code: int) -> str:
    if rate_hz <= 0:
        raise ProtocolError("rate_hz musi byc dodatnie")
    if not 0 <= pga_code <= 7:
        raise ProtocolError("pga_code musi byc w zakresie 0..7")
    return f"C {token} {int(round(rate_hz * 1000))} {pga_code}"


def format_stimulus(
    token: str,
    mask: int,
    amplitude_mv: int,
    pulse_ms: int,
    slot_ms: int,
    repeats: int,
    pattern: str,
    levels: str = "",
    tones: str = "",
) -> str:
    if any(ch not in "x." for ch in pattern) or not pattern:
        raise ProtocolError("wzor rytmu moze zawierac tylko znaki 'x' i '.'")
    if not 1 <= mask <= 0xFFFF:
        raise ProtocolError("maska musi wskazywac co najmniej jedno pudelko (bity 0..15)")
    if amplitude_mv < 0:
        raise ProtocolError("amplituda nie moze byc ujemna")
    if repeats < 1:
        raise ProtocolError("repeats musi byc co najmniej 1")
    line = f"S {token} {mask} {amplitude_mv} {pulse_ms} {slot_ms} {repeats} {pattern}"
    if not levels and not tones:
        return line
    full = "".join("9" if ch == "x" else "0" for ch in pattern)
    levels, tones = levels or full, tones or full
    for digits in (levels, tones):
        if len(digits) != len(pattern) or any(
            not ("0" <= d <= "9") or (d != "0") != (ch == "x")
            for d, ch in zip(digits, pattern, strict=True)
        ):
            raise ProtocolError("sila i dlugosc musza miec cyfre 1-9 w kazdym polu z uderzeniem")
    return f"{line} {levels} {tones}"


def format_stop(token: str) -> str:
    return f"Z {token}"


def format_identify(token: str) -> str:
    return f"I {token}"


def format_ping(token: str) -> str:
    return f"P {token}"


class Link(ABC):
    """Kanal transportu: port szeregowy, TCP albo petla zwrotna do testow."""

    @abstractmethod
    def open(self) -> None: ...

    @abstractmethod
    def close(self) -> None: ...

    @abstractmethod
    def write_line(self, line: str) -> None: ...

    @abstractmethod
    def read_line(self, timeout_s: float) -> str | None:
        """Zwroc kolejna linie albo None, jesli uplynal czas."""


class SerialLink(Link):
    """Port szeregowy (USB). Wymaga pakietu `pyserial`."""

    def __init__(self, port: str, baudrate: int = 230_400) -> None:
        self.port = port
        self.baudrate = baudrate
        self._serial: Any = None

    def open(self) -> None:
        try:
            import serial  # type: ignore[import-untyped]
        except ImportError as exc:  # pragma: no cover - zalezy od srodowiska
            raise RuntimeError(
                "brakuje pakietu pyserial: zainstaluj `pip install mycelial-orchestra[serial]`"
            ) from exc
        self._serial = serial.Serial(self.port, self.baudrate, timeout=1.0)

    def close(self) -> None:
        if self._serial is not None:
            self._serial.close()
            self._serial = None

    def write_line(self, line: str) -> None:
        if self._serial is None:
            raise RuntimeError("port nie jest otwarty")
        self._serial.write((line + "\n").encode("ascii"))
        self._serial.flush()

    def read_line(self, timeout_s: float) -> str | None:
        if self._serial is None:
            raise RuntimeError("port nie jest otwarty")
        self._serial.timeout = timeout_s
        raw = self._serial.readline()
        if not raw:
            return None
        return raw.decode("ascii", errors="replace")


class TcpLink(Link):
    """ESP32 przez Wi-Fi: zwykle gniazdo TCP, linie tekstowe.

    Zapis trwa dniami, a Wi-Fi czasem znika. Po zerwaniu polaczenia (albo po
    ciszy dluzszej niz czas oczekiwania) lacze samo laczy sie ponownie przez
    najwyzej `reconnect_s` sekund. Probki z przerwy przepadaja, ale widac je
    jako luke w numeracji, wiec w zapisie sa brakiem danych. Dluzsza awaria
    konczy sie bledem, a zajmuje sie nia `ResilientDevice`: ostrzega i probuje
    dalej, az do skutku.
    """

    def __init__(self, host: str, port: int = 3333, *, reconnect_s: float = 20.0) -> None:
        self.host = host
        self.port = port
        self.reconnect_s = reconnect_s
        self.reconnects = 0
        self._sock: socket.socket | None = None
        self._buffer = b""

    def open(self) -> None:
        self._sock = socket.create_connection((self.host, self.port), timeout=5.0)

    def close(self) -> None:
        if self._sock is not None:
            self._sock.close()
            self._sock = None

    def _reconnect(self) -> None:
        self.close()
        self._buffer = b""
        deadline = time.monotonic() + self.reconnect_s
        while True:
            try:
                self.open()
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise ConnectionError(
                        f"stracono polaczenie z {self.host}:{self.port} "
                        f"i nie wrocilo przez {self.reconnect_s:.0f} s"
                    ) from exc
                time.sleep(min(2.0, self.reconnect_s))
            else:
                self.reconnects += 1
                return

    def write_line(self, line: str) -> None:
        if self._sock is None:
            raise RuntimeError("gniazdo nie jest otwarte")
        data = (line + "\n").encode("ascii")
        try:
            self._sock.sendall(data)
        except OSError:
            self._reconnect()
            self._sock.sendall(data)

    def read_line(self, timeout_s: float) -> str | None:
        if self._sock is None:
            raise RuntimeError("gniazdo nie jest otwarte")
        self._sock.settimeout(timeout_s)
        while b"\n" not in self._buffer:
            try:
                chunk = self._sock.recv(4096)
            except OSError:  # takze TimeoutError: uklad nadaje co sekunde, wiec cisza = zerwane
                chunk = b""
            if not chunk:
                self._reconnect()
                return None
            self._buffer += chunk
        line, _, rest = self._buffer.partition(b"\n")
        self._buffer = rest
        return line.decode("ascii", errors="replace")


class LoopbackLink(Link):
    """Kanal do testow: linie wkladane recznie, zapis trafia do listy."""

    def __init__(self) -> None:
        self.incoming: queue.Queue[str] = queue.Queue()
        self.sent: list[str] = []
        self._open = False
        self._lock = threading.Lock()
        self.on_write: Any = None

    def open(self) -> None:
        self._open = True

    def close(self) -> None:
        self._open = False

    def feed(self, line: str) -> None:
        self.incoming.put(line)

    def write_line(self, line: str) -> None:
        if not self._open:
            raise RuntimeError("kanal nie jest otwarty")
        with self._lock:
            self.sent.append(line)
        if self.on_write is not None:
            self.on_write(self, line)

    def read_line(self, timeout_s: float) -> str | None:
        try:
            return self.incoming.get(timeout=max(0.0, timeout_s))
        except queue.Empty:
            return None
