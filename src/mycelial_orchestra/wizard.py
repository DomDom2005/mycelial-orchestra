"""Kreator podlaczenia: znajdz plytke, sprawdz elektrody, przejdz na zywa grzybnie.

Kreator prowadzi osobe, ktora pierwszy raz sklada elektronike. Dlatego kazdy
problem to `Problem`: co sie dzieje, co zrobic po kolei i ktorych przewodow
dotyczy (numery z tabeli polaczen w `web/wizard.js`).

W trakcie sprawdzania kreator tylko slucha: nigdy nie wysyla polecenia bodzca.
Limity bezpieczenstwa sa tam, gdzie byly (`config`, `esp32`, firmware), a
kreator ich nie zmienia.

Progi w `judge_channel` sa szacunkiem, bo nie bylo jeszcze prawdziwego ukladu.
Popraw je po pierwszych pomiarach.
"""

from __future__ import annotations

import contextlib
import errno
import json
import math
import re
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

import numpy as np

from .config import DEFAULT_CONFIG_PATH, ExperimentConfig, default_config
from .devices.esp32 import ESP32Device, firmware_column
from .devices.link import (
    PROTOCOL_VERSION,
    CommandReply,
    Link,
    LogMessage,
    ProtocolError,
    SerialLink,
    TcpLink,
    format_identify,
    parse_line,
)
from .notify import settings_path

#: Co jest wpiete na wejsciu pierwszego pudelka: opornik na probe czy igly.
Stage = Literal["dry", "needles"]
LiveMode = Literal["listen", "play"]

FIRST_SETUP = DEFAULT_CONFIG_PATH.with_name("koszyk1.toml")
FIRMWARE_DIR = DEFAULT_CONFIG_PATH.parents[1] / "firmware" / "esp32"
TCP_PORT = 3333

#: Uklady USB na plytkach ESP32 (numer producenta) i skad wziac sterownik.
USB_CHIPS = {0x10C4: "CP210x", 0x1A86: "CH340", 0x0403: "FTDI", 0x303A: "Espressif"}
CP210X_DRIVER = "https://www.silabs.com/developers/usb-to-uart-bridge-vcp-drivers?tab=downloads"

#: Tyle czekamy na odpowiedz plytki, gdy nic nie mowi...
SILENT_S = 8.0
#: ...a tyle, gdy widac, ze nasz program wlasnie startuje i szuka Wi-Fi.
BOOTING_S = 25.0

#: Ile probek (sekund) trwa sprawdzanie elektrod.
CHECK_SAMPLES = 20
#: Pierwsze probki po otwarciu portu moga byc sprzed zmiany ustawien.
SKIP_SAMPLES = 2
#: Tyle czekamy na czujnik temperatury; firmware pyta go co 10 s.
CLIMATE_S = 12.0

# Progi w miliwoltach. Opornik nie wytwarza napiecia, wiec powinien dac zero.
RESISTOR_LEVEL_MV = 2.0
RESISTOR_NOISE_MV = 0.1  # ten sam prog, co w probie na sucho w docs/hardware.md
FLAT_LEVEL_MV = 0.1
FLAT_RANGE_MV = 0.05


@dataclass(frozen=True, slots=True)
class Problem:
    code: str
    title: str
    steps: tuple[str, ...] = ()
    #: numery przewodow z tabeli polaczen
    wires: tuple[int, ...] = ()
    #: polecenia do wklejenia w PowerShellu
    commands: tuple[str, ...] = ()
    link: tuple[str, str] | None = None


class WizardError(Exception):
    def __init__(self, problem: Problem) -> None:
        super().__init__(problem.title)
        self.problem = problem


@dataclass(frozen=True, slots=True)
class UsbPort:
    device: str
    description: str = ""
    vid: int | None = None

    @property
    def label(self) -> str:
        chip = USB_CHIPS.get(self.vid or 0)
        return f"{self.device} ({chip})" if chip else self.device


@dataclass(frozen=True, slots=True)
class Connection:
    """Jak dojsc do plytki i co z nia robic; `None` w miejscu calosci = symulacja."""

    port: str | None = None
    host: str | None = None
    tcp_port: int = TCP_PORT
    stage: Stage = "needles"
    mode: LiveMode = "listen"

    @property
    def where(self) -> str:
        return f"Wi-Fi, adres {self.host}" if self.host else f"kabel USB, port {self.port}"

    def link(self) -> Link:
        if self.host:
            return TcpLink(self.host, self.tcp_port, reconnect_s=0.0)
        return SerialLink(self.port or "")

    def configure(self, cfg: ExperimentConfig) -> ExperimentConfig:
        """Konfiguracja sesji: nasluch nie ma bodzca, a opornik nie udaje grzybni."""
        if self.mode == "listen":
            cfg = replace(cfg, stimulus=replace(cfg.stimulus, mode="none"))
        if self.stage == "dry":
            channels = tuple(
                ch
                if ch.group == "resistor"
                else replace(ch, name=f"opornik-{ch.name}", group="resistor")
                for ch in cfg.channels
            )
            cfg = replace(cfg, channels=channels)
        return cfg


# --------------------------------------------------------- szukanie plytki ---
def usb_ports() -> list[UsbPort]:
    """Porty szeregowe na USB; te z ukladem znanym z ESP32 na poczatku.

    Porty Bluetooth pomijamy: Windows potrafi otwierac je wiele sekund.
    """
    try:
        from serial.tools import list_ports
    except ImportError as exc:
        raise WizardError(
            Problem(
                "no_pyserial",
                "Brakuje małej biblioteki do rozmowy z płytką",
                (
                    "Otwórz menu Start, wpisz „PowerShell” i naciśnij Enter.",
                    "Wklej polecenie poniżej i naciśnij Enter.",
                    "Gdy skończy, zamknij ten program i otwórz go jeszcze raz.",
                ),
                commands=(_command(python_exe(), "-m", "pip", "install", "pyserial"),),
            )
        ) from exc
    found = [
        UsbPort(p.device, p.description or "", p.vid)
        for p in list_ports.comports()
        if p.vid is not None
    ]
    return sorted(found, key=lambda p: (p.vid not in USB_CHIPS, p.device))


def python_exe() -> Path:
    """Python tego programu; skrot uzywa `pythonw`, ktory nic nie wypisuje."""
    path = Path(sys.executable)
    return path.with_name("python.exe") if path.name.lower() == "pythonw.exe" else path


def _command(*words: object) -> str:
    """Polecenie, ktore przejdzie przez PowerShell takze ze spacjami w sciezce."""
    first, *rest = (f'"{w}"' if " " in str(w) else str(w) for w in words)
    return " ".join([f"& {first}" if first.startswith('"') else first, *rest])


def devices_without_driver() -> list[str]:
    """Nazwy plytek, ktore Windows widzi na USB, ale nie umie ich obsluzyc."""
    if sys.platform != "win32":
        return []
    chips = "|".join(f"{vid:04X}" for vid in USB_CHIPS)
    script = (
        "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
        "Get-CimInstance Win32_PnPEntity -Filter 'ConfigManagerErrorCode <> 0' | "
        f"Where-Object PNPDeviceID -match '^USB\\\\VID_({chips})' | "
        "ForEach-Object { $_.PNPDeviceID + ' ' + $_.Name }"
    )
    try:
        done = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15.0,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [line.strip() for line in done.stdout.splitlines() if line.strip()]


def on_mains() -> bool | None:
    """Czy komputer jest teraz zasilany z gniazdka; None = nie wiadomo."""
    if sys.platform == "win32":
        import ctypes

        status = (ctypes.c_ubyte * 12)()  # SYSTEM_POWER_STATUS, pierwszy bajt: ACLineStatus
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status)):
            return None
        return {0: False, 1: True}.get(status[0])
    with contextlib.suppress(OSError):
        for supply in Path("/sys/class/power_supply").iterdir():
            if (supply / "type").read_text().strip() == "Mains":
                return (supply / "online").read_text().strip() == "1"
    return None


def flash_problem(port: str | None, code: str, title: str) -> Problem:
    """Plytka jest, ale nie ma w niej (aktualnego) programu."""
    upload = [python_exe(), "-m", "platformio", "run", "-e", "esp32dev", "-t", "upload"]
    return Problem(
        code,
        title,
        (
            "Płytka ma być podłączona kablem USB. Otwórz menu Start, wpisz „PowerShell” "
            "i naciśnij Enter.",
            "Wklej po kolei oba polecenia. Pierwsze instaluje narzędzie, drugie wgrywa program "
            "do płytki. Za pierwszym razem trwa to kilka minut.",
            "Jeśli drugie polecenie stanie na „Connecting…”, przytrzymaj na płytce przycisk BOOT, "
            "aż ruszy.",
            "Gdy zobaczysz „SUCCESS”, wróć tutaj i kliknij „Szukaj jeszcze raz”.",
        ),
        commands=(
            _command(python_exe(), "-m", "pip", "install", "platformio"),
            _command(
                *upload, "-d", FIRMWARE_DIR, *(["--upload-port", port] if port is not None else [])
            ),
        ),
    )


def open_problem(exc: OSError, connection: Connection) -> Problem:
    """Dlaczego nie da sie otworzyc portu albo polaczenia Wi-Fi."""
    if connection.host:
        return Problem(
            "wifi_unreachable",
            f"Pod adresem {connection.host} nikt nie odpowiada",
            (
                "Sprawdź, czy na płytce świeci się dioda. Niektóre powerbanki wyłączają się "
                "same, bo płytka pobiera mało prądu.",
                "Komputer musi być w tej samej sieci Wi-Fi co płytka (sieć 2,4 GHz).",
                "Router mógł nadać płytce nowy adres: kliknij „Szukaj w sieci Wi-Fi”.",
                "Jeśli to nie pomoże, podłącz płytkę kablem USB. Kreator odczyta z niej adres.",
            ),
        )
    # pyserial wklada przyczyne do tekstu, a nie do errno
    text = str(exc)
    # przy wyrwanym kablu Windows tez mowi "PermissionError", ale nie przy otwieraniu
    refused = "could not open port" in text and "PermissionError" in text
    if exc.errno in (errno.EACCES, errno.EBUSY) or refused:
        steps = (
            "Zamknij inne programy, które rozmawiają z płytką: Arduino IDE, podgląd portu "
            "w PowerShellu, drugie okno Mycelial Orchestra.",
            "Odłącz kabel USB, policz do pięciu i podłącz go z powrotem.",
        )
        if sys.platform != "win32":
            steps += ("W Linuksie dodaj się do grupy dialout i zaloguj ponownie.",)
        return Problem("port_busy", f"Port {connection.port} jest zajęty przez inny program", steps)
    return Problem(
        "port_gone",
        f"Port {connection.port} zniknął",
        (
            "Dociśnij wtyczki kabla po obu stronach i podłącz go prosto do komputera, "
            "bez rozgałęziacza.",
            "Jeśli to się powtarza, spróbuj innego gniazda USB albo innego kabla.",
        ),
    )


@dataclass(frozen=True, slots=True)
class Board:
    """Plytka, ktora odpowiedziala i ma wlasciwy program."""

    connection: Connection
    label: str
    firmware: int
    #: adres w sieci Wi-Fi podany przez plytke w trakcie startu
    wifi_ip: str | None = None
    wifi_failed: bool = False


def probe(connection: Connection, label: str, cancelled: Callable[[], bool]) -> Board:
    """Otworz polaczenie i zapytaj, kto tam. `WizardError`, gdy to nie nasza plytka."""
    link = connection.link()
    try:
        link.open()
        try:
            return _identify(link, connection, label, cancelled)
        finally:
            link.close()
    except OSError as exc:
        raise WizardError(open_problem(exc, connection)) from exc


def _identify(
    link: Link, connection: Connection, label: str, cancelled: Callable[[], bool]
) -> Board:
    started = time.monotonic()
    asked_at = -math.inf
    asked = 0
    ours = False
    version: int | None = None
    ip: str | None = None
    wifi_failed = False
    while time.monotonic() - started < (BOOTING_S if ours else SILENT_S):
        if cancelled():
            raise WizardError(Problem("cancelled", "Przerwane"))
        # Otwarcie portu zwykle resetuje plytke, wiec pierwsze pytanie potrafi przepasc.
        if time.monotonic() - asked_at > 2.0:
            asked += 1
            link.write_line(format_identify(f"k{asked}"))
            asked_at = time.monotonic()
        raw = link.read_line(2.5 if connection.host else 0.5)
        if raw is None:
            continue
        ours = ours or raw.startswith("# mycelial-orchestra")
        try:
            message = parse_line(raw)
        except ProtocolError:
            continue  # smieci z bootloadera albo cudzy program
        if isinstance(message, LogMessage):
            if found := re.match(r"mycelial-orchestra fw=(\d+)", message.text):
                version = int(found[1])
            elif message.text.startswith("wifi_ip "):
                ip = message.text.split()[1]
            elif message.text == "wifi_failed":
                wifi_failed = True
        elif (
            isinstance(message, CommandReply)
            and re.fullmatch(r"k\d+", message.token)
            and version is not None
        ):
            if version != PROTOCOL_VERSION:
                raise WizardError(
                    flash_problem(
                        connection.port,
                        "old_firmware",
                        "Program w płytce jest w innej wersji niż aplikacja",
                    )
                )
            return Board(connection, label, version, ip, wifi_failed)
    if connection.host:
        raise WizardError(
            Problem(
                "not_ours",
                f"Pod adresem {connection.host} jest coś innego niż nasza płytka",
                ("Sprawdź adres albo kliknij „Szukaj w sieci Wi-Fi”.",),
            )
        )
    raise WizardError(
        flash_problem(
            connection.port, "no_firmware", "Widzę płytkę, ale nie ma w niej naszego programu"
        )
    )


def no_port_problem() -> Problem:
    broken = devices_without_driver()
    if broken:
        cp210x = any("VID_10C4" in name.upper() for name in broken)
        return Problem(
            "no_driver",
            "Windows widzi płytkę, ale nie ma do niej sterownika",
            (
                "Kliknij odnośnik poniżej, pobierz „CP210x Universal Windows Driver” i rozpakuj "
                "plik. Potem kliknij prawym przyciskiem plik silabser.inf i wybierz „Zainstaluj”."
                if cp210x
                else "Otwórz Ustawienia, Windows Update, Opcje zaawansowane, Aktualizacje "
                "opcjonalne i zainstaluj sterownik USB z listy.",
                "Odłącz kabel USB i podłącz go jeszcze raz.",
            ),
            link=("Sterownik CP210x (Silicon Labs)", CP210X_DRIVER) if cp210x else None,
        )
    return Problem(
        "no_port",
        "Nie widzę jeszcze płytki",
        (
            "Podłącz płytkę ESP32 kablem USB prosto do komputera. Na płytce powinna zapalić "
            "się dioda.",
            "Dioda świeci, a płytki nadal nie widać? Weź inny kabel. Wiele kabli od ładowarek "
            "tylko ładuje i nie przesyła danych.",
            "Nadal nic? Spróbuj innego gniazda USB.",
        ),
    )


# ------------------------------------------------------ sprawdzanie elektrod ---
@dataclass(frozen=True, slots=True)
class Finding:
    """Ocena jednej rzeczy: `ok`, `warn` (mozna isc dalej) albo `bad`."""

    name: str
    status: Literal["ok", "warn", "bad"]
    title: str
    steps: tuple[str, ...] = ()
    wires: tuple[int, ...] = ()
    level_mv: float | None = None
    noise_mv: float | None = None


@dataclass(slots=True)
class Readings:
    """Co przyszlo z plytki w czasie sprawdzania."""

    #: ksztalt (8 wejsc firmware, probki), miliwolty
    mv: np.ndarray = field(default_factory=lambda: np.empty((8, 0)))
    climate: tuple[float, float] | None = None
    #: firmware zglosil, ze nie odpowiada zaden ADS1115
    no_adc: bool = False


def judge(readings: Readings, cfg: ExperimentConfig, stage: Stage) -> list[Finding]:
    """Ocen caly uklad na podstawie odczytow."""
    modules = _judge_modules(readings, cfg)
    if modules:
        return [*modules, _judge_climate(readings)]
    findings = [
        judge_channel(
            readings.mv[firmware_column(ch)],
            ch.name,
            cfg,
            stage="dry" if ch.group == "resistor" else stage,
            first=firmware_column(ch) % 2 == 0,
        )
        for ch in cfg.channels
    ]
    if len(findings) > 1 and all(f.status == "bad" for f in findings):
        findings.insert(
            0,
            Finding(
                "Punkt odniesienia",
                "bad",
                "Wszystkie wejścia mają kłopot naraz, więc winna jest pewnie wspólna część",
                (
                    "Zacznij od rzędu 15 na płytce stykowej. Schodzą się w nim oba oporniki "
                    "10 kΩ, kondensator i przewody od wejść.",
                    "Oporniki 10 kΩ mają paski: brązowy, czarny, pomarańczowy.",
                ),
                wires=(10, 11, 12, 23) if stage == "needles" else (10, 11, 12, 19, 20),
            ),
        )
    return [*findings, _judge_climate(readings)]


def _judge_modules(readings: Readings, cfg: ExperimentConfig) -> list[Finding]:
    """Moduly ADS1115, ktore w ogole nie odpowiadaja."""
    heard = np.isfinite(readings.mv).any(axis=1) if readings.mv.shape[1] else np.zeros(8, bool)
    alive = {0x48 + i // 2 for i in range(8) if heard[i]}
    needed = sorted({ch.adc_address for ch in cfg.channels})
    missing = [a for a in needed if a not in alive]
    strangers = sorted(alive - set(needed))
    out = []
    for address in missing:
        name = f"Moduł ADS1115 (0x{address:02X})"
        if strangers:
            out.append(
                Finding(
                    name,
                    "bad",
                    f"Moduł działa, ale ma ustawiony adres 0x{strangers[0]:02X}",
                    (
                        f"Przestaw mały przełącznik ADDR na module na 0x{address:02X}.",
                        "Odłącz na chwilę kabel USB, podłącz go z powrotem i sprawdź jeszcze raz.",
                    ),
                )
            )
        elif readings.climate is not None:
            out.append(
                Finding(
                    name,
                    "bad",
                    "Moduł pomiarowy nie odpowiada",
                    (
                        "Czujnik temperatury działa, więc zasilanie i przewody przy płytce ESP32 "
                        "są dobre. Szukaj przy samym module ADS1115.",
                        "Odłącz kabel USB i dociśnij cztery przewody modułu: +, −, D i C.",
                        "Sprawdź, czy D idzie do rzędu 5, a C do rzędu 10. Łatwo je zamienić.",
                        f"Przełącznik ADDR na module ma stać na 0x{address:02X}.",
                    ),
                    wires=(5, 6, 7, 8),
                )
            )
        else:
            out.append(
                Finding(
                    name,
                    "bad",
                    "Milczy i moduł pomiarowy, i czujnik temperatury",
                    (
                        "Oba naraz psują się rzadko, więc szukaj w tym, co mają wspólne: cztery "
                        "przewody od płytki ESP32.",
                        "Odłącz kabel USB. Sprawdź, czy czerwona linia idzie do pinu 3V3, "
                        "a niebieska do GND.",
                        "Sprawdź, czy D21 idzie do rzędu 5, a D22 do rzędu 10. Łatwo je zamienić.",
                        "Na niektórych płytkach stykowych czerwona i niebieska linia mają przerwę "
                        "w połowie. Trzymaj wszystkie przewody w jednej połowie.",
                    ),
                    wires=(1, 2, 3, 4, 5, 6, 7, 8),
                )
            )
    return out


def judge_channel(
    mv: np.ndarray, name: str, cfg: ExperimentConfig, *, stage: Stage, first: bool = True
) -> Finding:
    """Ocen jedno wejscie roznicowe; `first` to para A0-A1, inaczej A2-A3."""
    plus, minus, row = (13, 14, "20 i 23") if first else (15, 16, "26 i 29")
    resistor, reference = (17, 19) if first else (18, 20)
    name = f"{name} (rzędy {row})"
    needles = (21, 22, 23) if first else ()
    wires = (plus, minus, resistor, reference) if stage == "dry" else (plus, minus, *needles)
    good = mv[np.isfinite(mv)]
    if good.size < 0.9 * mv.size or good.size < 3:
        return Finding(
            name,
            "bad",
            "Pomiar się rwie: część odczytów nie doszła",
            (
                "To wygląda na luźny przewód. Odłącz kabel USB i dociśnij przewody modułu ADS1115.",
                "Przewody mają wchodzić w otwory do końca. Jeśli któryś się rusza, wymień go.",
            ),
            wires=(5, 6, 7, 8),
        )
    level = float(np.median(good))
    steps_mv = np.diff(good)
    steps_mv -= np.median(steps_mv)  # rowny dryf to nie szum
    noise = float(1.4826 * np.median(np.abs(steps_mv)) / math.sqrt(2.0))
    # mediana nie widzi pojedynczych trzaskow, wiec bierzemy tez zwykle odchylenie
    noise = max(noise, 0.5 * float(np.std(steps_mv)) / math.sqrt(2.0))
    numbers = {"level_mv": round(level, 3), "noise_mv": round(noise, 4)}
    if float(np.max(np.abs(good))) >= cfg.guard.saturation_v * 1000.0:
        steps: tuple[str, ...]
        if stage == "dry":
            steps = (
                f"Sprawdź, czy opornik 100 kΩ siedzi obiema nóżkami w rzędach {row}.",
                f"Sprawdź przewód {reference}: łączy to wejście z rzędem 15.",
                "Opornik 100 kΩ ma paski: brązowy, czarny, żółty.",
            )
        else:
            steps = (
                "Któraś igła nie ma kontaktu. Sprawdź trzy krokodylki: trzymają metalowy "
                "uchwyt igły, a nie plastik ani samą grzybnię.",
                "Rząd 20 idzie do igły pomiarowej +, rząd 23 do pomiarowej −, rząd 15 do igły "
                "odniesienia.",
                "Wbij igły na 2–3 cm. Suchy blok zwilż: suche podłoże nie przewodzi.",
            )
        return Finding(name, "bad", "Napięcie poza zakresem", steps, wires, **numbers)
    if stage == "dry":
        return _judge_resistor(name, level, noise, row, wires, numbers)
    if noise >= cfg.guard.noise_floor_mv:
        return Finding(
            name,
            "bad",
            "Sygnał skacze: któryś styk jest luźny albo coś zakłóca",
            (
                "Dociśnij krokodylki i igły. Nie ruszaj ich w czasie sprawdzania.",
                "Odsuń układ od ładowarek, routera i lamp. Przewody mają być krótkie "
                "i nie mogą się poruszać.",
                "Odłącz ładowarkę laptopa.",
            ),
            wires,
            **numbers,
        )
    if abs(level) < FLAT_LEVEL_MV and float(np.ptp(good)) < FLAT_RANGE_MV:
        return Finding(
            name,
            "warn",
            "Podejrzanie płasko: tak wygląda opornik albo odłączona igła",
            (
                f"Sprawdź, czy między rzędami {row} nie został opornik z próby na sucho.",
                f"Sprawdź, czy nie został przewód {reference} do rzędu 15.",
                "Igły nie mogą się stykać. Mają być 2 cm od siebie.",
                "Upewnij się, że oba krokodylki trzymają igły.",
            ),
            wires,
            **numbers,
        )
    if abs(float(good[-1] - good[0])) >= cfg.guard.jump_mv:
        return Finding(
            name,
            "warn",
            "Napięcie jeszcze się ustala",
            (
                "To normalne tuż po wbiciu igieł. Odczekaj pół godziny i sprawdź jeszcze raz.",
                "Możesz też zacząć nasłuch, ale pierwszą godzinę potraktuj jako próbę.",
            ),
            wires,
            **numbers,
        )
    return Finding(name, "ok", "Jest sygnał z igieł", (), wires, **numbers)


def _judge_resistor(
    name: str, level: float, noise: float, row: str, wires: tuple[int, ...], numbers: dict[str, Any]
) -> Finding:
    if abs(level) >= RESISTOR_LEVEL_MV:
        return Finding(
            name,
            "bad",
            "Opornik powinien dać zero, a widać napięcie",
            (
                f"Opornik 100 kΩ ma łączyć rzędy {row} i nic więcej.",
                "Policz rzędy jeszcze raz. Pomyłka o jeden otwór to najczęstszy błąd.",
                "Czerwone i czarne piny przy wejściach A0–A3 mają być puste.",
            ),
            wires,
            **numbers,
        )
    if noise >= RESISTOR_NOISE_MV:
        return Finding(
            name,
            "bad" if noise >= 10 * RESISTOR_NOISE_MV else "warn",
            "Opornik szumi bardziej, niż powinien",
            (
                "Dociśnij przewody i opornik tego wejścia.",
                "Odsuń układ od ładowarek, routera i lamp.",
                "Jeśli laptop jest na ładowarce, odłącz ją i sprawdź jeszcze raz.",
            ),
            wires,
            **numbers,
        )
    return Finding(name, "ok", "Cisza, tak jak powinno być", (), wires, **numbers)


def _judge_climate(readings: Readings) -> Finding:
    name = "Czujnik temperatury"
    if readings.climate is None:
        return Finding(
            name,
            "warn",
            "Nie odpowiada. Pomiar działa też bez niego",
            (
                "Odłącz kabel USB i sprawdź cztery przewody czujnika SHT31.",
                "Bez czujnika program nie ostrzeże, że grzybni jest za gorąco albo za sucho.",
            ),
            wires=(9,),
        )
    temperature, humidity = readings.climate
    text = f"{temperature:.1f}°C, wilgotność {humidity:.0f}%".replace(".", ",")
    if temperature > 28.0:
        return Finding(
            name,
            "warn",
            f"{text}. Za gorąco dla grzybni",
            ("Przenieś ją w chłodniejsze miejsce.",),
        )
    return Finding(name, "ok", text)


# ---------------------------------------------------------------- kreator ---
class Wizard:
    """Stan kreatora i jego praca w tle.

    Strona pyta o `state()` kilka razy na sekunde, a polecenia wysyla przez
    `handle()`. Dluzsze rzeczy (szukanie, sprawdzanie) robi jeden watek.

    Parametry
    ---------
    config
        Uklad, ktory kreator sprawdza; po sprawdzeniu ta sama konfiguracja gra.
    connection
        Z czym program wlasnie pracuje; None = symulacja.
    """

    def __init__(self, config: ExperimentConfig, connection: Connection | None = None) -> None:
        self.config = config
        self.connection = connection
        #: konczy biezaca sesje, zeby petla w `cli` mogla zaczac nastepna
        self.on_switch: Callable[[], None] = lambda: None
        self._finished = False
        self._lock = threading.RLock()
        self._cancel = threading.Event()
        self._busy = ""
        self._problem: Problem | None = None
        self._board: Board | None = None
        self._ports: list[UsbPort] = []
        self._findings: list[Finding] | None = None
        self._stage: Stage = "dry"
        self._progress = 0
        self._live: list[dict[str, Any]] = []
        self._pending: list[Connection | None] = []
        self._arrived_at = -math.inf

    # -- dla strony --------------------------------------------------------
    def state(self) -> dict[str, Any]:
        with self._lock:
            board = self._board
            return {
                "current": None
                if self.connection is None
                else {
                    "where": self.connection.where,
                    "mode": self.connection.mode,
                    "stage": self.connection.stage,
                },
                "just_switched": time.monotonic() - self._arrived_at < 20.0,
                "busy": self._busy,
                "problem": None if self._problem is None else asdict(self._problem),
                "board": None
                if board is None
                else {
                    "label": board.label,
                    "where": board.connection.where,
                    "usb": board.connection.host is None,
                    "firmware": board.firmware,
                    "wifi_ip": board.wifi_ip,
                    "wifi_failed": board.wifi_failed,
                },
                "ports": [{"device": p.device, "label": p.label} for p in self._ports],
                "stage": self._stage,
                "progress": self._progress,
                "samples": CHECK_SAMPLES,
                "live": list(self._live),
                "findings": None if self._findings is None else [asdict(f) for f in self._findings],
                "passed": self._passed(),
                "on_mains": on_mains() if board is not None else None,
                "amplitude_v": self.config.stimulus.amplitude_v,
            }

    def _passed(self) -> bool:
        return self._findings is not None and all(f.status != "bad" for f in self._findings)

    def handle(self, path: str, data: dict[str, Any]) -> dict[str, Any]:
        """Polecenie ze strony; ValueError, gdy nie ma sensu."""
        action = path.removeprefix("/api/wizard/")
        if self._finished and action not in ("state", "cancel"):
            raise ValueError("pomiar się zakończył: zamknij program i otwórz go ponownie")
        if action == "find":
            port, host = data.get("port"), data.get("host")
            if host is not None:
                host, tcp_port = parse_host(str(host))
                self._start("find", lambda: self._find(host=host, tcp_port=tcp_port))
            else:
                self._start("find", lambda: self._find(port=None if port is None else str(port)))
        elif action == "wifi":
            self._start("find", self._find_wifi)
        elif action == "check":
            stage = data.get("stage")
            if stage not in ("dry", "needles"):
                raise ValueError("nie wiem, co jest podłączone: opornik czy igły")
            self._start("check", lambda: self._check(stage))
        elif action == "cancel":
            self._cancel.set()
        elif action == "switch":
            self._switch(data)
        elif action == "simulate":
            self._leave_for(None)
        elif action != "state":
            raise ValueError("nie ma takiego polecenia")
        return self.state()

    # -- praca w tle -------------------------------------------------------
    def _start(self, name: str, work: Callable[[], None]) -> None:
        with self._lock:
            if self._busy:
                raise ValueError("chwila, kończę poprzednią czynność")
            if self.connection is not None:
                raise ValueError("płytka właśnie nagrywa: najpierw wróć do symulacji")
            if name == "check" and self._board is None:
                raise ValueError("najpierw znajdź płytkę")
            self._busy = name
            self._problem = None
            self._findings = None
            self._cancel.clear()

        def run() -> None:
            problem = None
            try:
                work()
            except WizardError as exc:
                problem = None if exc.problem.code == "cancelled" else exc.problem
            except Exception as exc:  # watek nie ma komu tego podac, a strona czeka
                problem = Problem(
                    "unexpected",
                    f"Coś poszło nie tak: {exc}",
                    ("Spróbuj jeszcze raz. Jeśli błąd wróci, skopiuj ten tekst do rozmowy.",),
                )
            with self._lock:
                self._problem = problem
                self._busy = ""

        threading.Thread(target=run, name=f"kreator-{name}", daemon=True).start()

    def _find(
        self, port: str | None = None, host: str | None = None, tcp_port: int = TCP_PORT
    ) -> None:
        with self._lock:
            self._board = None
        if host is not None:
            address = Connection(host=host, tcp_port=tcp_port)
            self._found(probe(address, f"ESP32 w sieci Wi-Fi ({host})", self._cancel.is_set))
            return
        ports = usb_ports()
        with self._lock:
            self._ports = ports
        if port is not None:
            ports = [p for p in ports if p.device == port]
        first: WizardError | None = None
        for candidate in ports:
            try:
                board = probe(
                    Connection(port=candidate.device),
                    f"ESP32 na porcie {candidate.label}",
                    self._cancel.is_set,
                )
            except WizardError as exc:
                if exc.problem.code == "cancelled":
                    raise
                first = first or exc
            else:
                self._found(board)
                return
        if first is not None:
            raise first
        known = load_last_host()
        if port is None and known is not None:
            address = Connection(host=known[0], tcp_port=known[1])
            with contextlib.suppress(WizardError):
                self._found(
                    probe(address, f"ESP32 w sieci Wi-Fi ({known[0]})", self._cancel.is_set)
                )
                return
        raise WizardError(no_port_problem())

    def _find_wifi(self) -> None:
        with self._lock:
            self._board = None
        for host in hosts_with_board():
            try:
                board = probe(
                    Connection(host=host), f"ESP32 w sieci Wi-Fi ({host})", self._cancel.is_set
                )
            except WizardError as exc:
                if exc.problem.code == "cancelled":
                    raise
                continue
            self._found(board)
            return
        raise WizardError(
            Problem(
                "wifi_not_found",
                "Nie ma płytki w tej sieci Wi-Fi",
                (
                    "Płytka trafia do Wi-Fi dopiero po wgraniu do niej programu z nazwą i hasłem "
                    "Twojej sieci. Bez tego użyj kabla USB.",
                    "Sieć musi działać w paśmie 2,4 GHz. Płytka nie widzi sieci 5 GHz.",
                    "Sprawdź, czy na płytce świeci się dioda.",
                ),
            )
        )

    def _found(self, board: Board) -> None:
        if board.connection.host:
            save_last_host(board.connection.host, board.connection.tcp_port)
        with self._lock:
            self._board = board

    def _check(self, stage: Stage) -> None:
        with self._lock:
            assert self._board is not None
            connection = self._board.connection
            self._stage = stage
            self._progress = 0
            self._live = []
        try:
            readings = self._listen(connection)
        except TimeoutError as exc:
            raise WizardError(
                Problem(
                    "went_silent",
                    "Płytka przestała odpowiadać",
                    (
                        "Naciśnij na płytce przycisk EN i sprawdź jeszcze raz.",
                        "Jeśli to nie pomoże, odłącz ją, policz do pięciu i podłącz z powrotem.",
                    ),
                )
            ) from exc
        except OSError as exc:
            with self._lock:
                self._board = None  # po wyrwaniu kabla port moze miec inny numer
            raise WizardError(open_problem(exc, connection)) from exc
        findings = judge(readings, self.config, stage)
        with self._lock:
            self._findings = findings

    def _listen(self, connection: Connection) -> Readings:
        """Zbierz `CHECK_SAMPLES` probek ze wszystkich osmiu wejsc plytki."""
        # wszystkie wejscia, a nie tylko nasze: tak widac modul pod zlym adresem
        device = ESP32Device(default_config(), connection.link())
        out = Readings()
        rows: list[np.ndarray] = []
        try:
            device.open()
            device.read_timeout_s = 1.0 if connection.host is None else 2.5
            started = time.monotonic()
            silent = 0
            while len(rows) < CHECK_SAMPLES + SKIP_SAMPLES:
                if self._cancel.is_set():
                    raise WizardError(Problem("cancelled", "Przerwane"))
                try:
                    rows.append(device.read(1).samples[:, 0] * 1000.0)
                except TimeoutError:
                    if any(log.text == "no_adc_response" for log in device.logs):
                        out.no_adc = True
                        break
                    silent += 1
                    if silent > 1:
                        raise
                self._show_live(rows)
            while not _climate(device) and time.monotonic() - started < CLIMATE_S:
                if self._cancel.is_set():
                    raise WizardError(Problem("cancelled", "Przerwane"))
                with contextlib.suppress(TimeoutError):
                    device.read(1)
            out.climate = _climate(device)
            device.close()
        except BaseException:
            device.abandon()
            raise
        if not out.no_adc:
            out.mv = np.array(rows[SKIP_SAMPLES:]).T
        return out

    def _show_live(self, rows: Sequence[np.ndarray]) -> None:
        last = rows[-1] if rows else np.full(8, np.nan)
        live = []
        for ch in self.config.channels:
            value = float(last[firmware_column(ch)])
            live.append({"name": ch.name, "mv": round(value, 3) if math.isfinite(value) else None})
        with self._lock:
            self._progress = max(0, len(rows) - SKIP_SAMPLES)
            self._live = live

    # -- przelaczanie ------------------------------------------------------
    def _switch(self, data: dict[str, Any]) -> None:
        mode, stage = data.get("mode"), self._stage
        with self._lock:
            if self._board is None or not self._passed():
                raise ValueError("najpierw sprawdź układ")
            if mode not in ("listen", "play"):
                raise ValueError("wybierz: słuchanie albo granie")
            if stage == "dry" and mode == "play":
                raise ValueError("na opornikach nie ma komu grać: najpierw wbij igły w grzybnię")
            if stage == "needles":
                if data.get("no_mains") is not True:
                    raise ValueError("potwierdź, że nic w układzie nie jest podłączone do gniazdka")
                if self._board.connection.host is None and on_mains():
                    raise ValueError(
                        "komputer jest podłączony do ładowarki: odłącz ją i kliknij jeszcze raz"
                    )
            if mode == "play" and data.get("stimulus_ready") is not True:
                raise ValueError("potwierdź, że tor impulsów jest złożony i sprawdzony")
            target = replace(self._board.connection, stage=stage, mode=mode)
        self._leave_for(target)

    def _leave_for(self, target: Connection | None) -> None:
        with self._lock:
            if self._busy:
                raise ValueError("chwila, kończę poprzednią czynność")
            if target == self.connection:
                raise ValueError("program już tak działa")
            self._busy = "switch"
            self._problem = None
            self._pending = [target]
        self.on_switch()

    # -- dla petli sesji w `cli` -------------------------------------------
    def take_switch(self) -> list[Connection | None]:
        """Na co sie przelaczyc: jeden element albo pusta lista, gdy to zwykly koniec."""
        with self._lock:
            pending, self._pending = self._pending, []
            return pending

    def finish(self) -> None:
        """Petla sesji sie skonczyla: okno jeszcze dziala (album, film), ale nie ma co przelaczac."""
        self._finished = True

    def arrived(self, connection: Connection | None) -> None:
        """Nowa sesja juz dziala."""
        with self._lock:
            self.connection = connection
            if self._busy == "switch":
                self._busy = ""
                self._arrived_at = time.monotonic()
                if connection is not None:
                    self._findings = None

    def failed(self, exc: Exception) -> None:
        """Plytka nie odpowiedziala przy przelaczaniu; program wraca do symulacji."""
        with self._lock:
            self._board = None
            self._findings = None
            self._problem = Problem(
                "switch_failed",
                "Płytka przestała odpowiadać w chwili przełączania. Wracam do symulacji",
                (
                    "Sprawdź kabel albo zasilanie płytki i poszukaj jej jeszcze raz.",
                    f"Szczegóły: {exc}",
                ),
            )


def _climate(device: ESP32Device) -> tuple[float, float] | None:
    temperature, humidity = device.last_environment
    return (temperature, humidity) if math.isfinite(temperature) else None


# ------------------------------------------------------------------- Wi-Fi ---
def parse_host(text: str) -> tuple[str, int]:
    """`192.168.1.42` albo `192.168.1.42:3333`."""
    found = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9.-]{0,252})(?::(\d{1,5}))?", text.strip())
    if found is None or not 0 < int(found[2] or TCP_PORT) < 65536:
        raise ValueError("wpisz adres płytki, na przykład 192.168.1.42")
    return found[1], int(found[2] or TCP_PORT)


def hosts_with_board(timeout_s: float = 0.8) -> list[str]:
    """Adresy w domowej sieci, ktore przyjmuja polaczenia na porcie plytki."""
    import ipaddress

    from .panel import _lan_address

    mine = _lan_address()
    if mine is None or not ipaddress.ip_address(mine).is_private:
        return []
    network = ipaddress.ip_network(f"{mine}/24", strict=False)

    def answers(host: str) -> bool:
        try:
            socket.create_connection((host, TCP_PORT), timeout=timeout_s).close()
        except OSError:
            return False
        return True

    hosts = [str(h) for h in network.hosts() if str(h) != mine]
    with ThreadPoolExecutor(64) as pool:
        return [h for h, yes in zip(hosts, pool.map(answers, hosts), strict=True) if yes]


def _memory_path() -> Path:
    return settings_path().with_name("plytka.json")


def load_last_host() -> tuple[str, int] | None:
    try:
        data = json.loads(_memory_path().read_text(encoding="utf-8"))
        return parse_host(f"{data['host']}:{data['port']}")
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_last_host(host: str, port: int) -> None:
    path = _memory_path()
    with contextlib.suppress(OSError):  # bez zapamietania kreator tez dziala
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"host": host, "port": port}), encoding="utf-8")
