"""Czy firmware i program na komputerze mowia tym samym jezykiem.

Test kompiluje logike protokolu z firmware (C++) i sprawdza, czy przyjmuje
dokladnie te polecenia, ktore generuje strona pythonowa, i odrzuca te, ktore
lamia limity bezpieczenstwa. Bez kompilatora test jest pomijany.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from mycelial_orchestra.config import StimulusConfig
from mycelial_orchestra.devices.link import (
    format_configure,
    format_identify,
    format_ping,
    format_stimulus,
    format_stop,
)
from mycelial_orchestra.phrase import Phrase, PlayedNote
from mycelial_orchestra.rhythms import library

FIRMWARE = Path(__file__).resolve().parents[1] / "firmware" / "esp32"

pytestmark = pytest.mark.skipif(
    shutil.which("g++") is None or not FIRMWARE.exists(),
    reason="potrzebny kompilator g++ i katalog firmware",
)


@pytest.fixture(scope="module")
def firmware_binary(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("fw") / "mo_test"
    result = subprocess.run(
        [
            "g++",
            "-std=c++17",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-I",
            str(FIRMWARE / "src"),
            str(FIRMWARE / "test_native" / "test_protocol.cpp"),
            str(FIRMWARE / "src" / "protocol.cpp"),
            "-o",
            str(out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return out


def _parse(binary: Path, lines: list[str]) -> list[tuple[str, bool, str]]:
    result = subprocess.run(
        [str(binary), "--filter"],
        input="\n".join(lines) + "\n",
        capture_output=True,
        text=True,
        check=True,
    )
    out = []
    for row in result.stdout.strip().splitlines():
        kind, valid, error = row.split(" ", 2)
        out.append((kind, valid == "1", error))
    return out


def test_wlasne_testy_firmware_przechodza(firmware_binary: Path) -> None:
    result = subprocess.run([str(firmware_binary)], capture_output=True, text=True, check=True)
    assert "OK" in result.stdout


def test_firmware_przyjmuje_polecenia_z_pythona(firmware_binary: Path) -> None:
    stim = StimulusConfig()
    lines = [
        format_configure("t1", 1.0, 5),
        format_identify("t2"),
        format_ping("t3"),
        format_stop("t4"),
    ]
    for i, rhythm in enumerate(library(size=8, seed=1)):
        lines.append(
            format_stimulus(
                f"s{i}",
                mask=1 << i,
                amplitude_mv=int(stim.amplitude_v * 1000),
                pulse_ms=int(stim.pulse_ms),
                slot_ms=int(stim.slot_s * 1000),
                repeats=stim.repeats,
                pattern=rhythm.as_string(),
            )
        )
    parsed = _parse(firmware_binary, lines)
    assert len(parsed) == len(lines)
    for (kind, valid, error), line in zip(parsed, lines, strict=True):
        assert valid, f"firmware odrzucil {line!r}: {error}"
        assert kind != "none"


def test_firmware_przyjmuje_fraze_z_instrumentu(firmware_binary: Path) -> None:
    """Najdluzsze mozliwe polecenie: 32 pola we wszystkich osmiu pudelkach naraz."""
    stim = StimulusConfig().for_music()
    notes = [PlayedNote(0.2 * i, 0.2, 40 + i, 30 + 3 * i) for i in range(stim.slots)]
    rhythm = Phrase.from_notes("a", notes).to_rhythm(stim.slots)
    line = format_stimulus(
        "t123456",
        mask=255,
        amplitude_mv=int(stim.amplitude_v * 1000),
        pulse_ms=int(stim.pulse_ms),
        slot_ms=int(stim.slot_s * 1000),
        repeats=stim.repeats,
        pattern=rhythm.as_string(),
        levels=rhythm.levels_text,
        tones=rhythm.tones_text,
    )
    assert len(line) < 200  # tyle miesci bufor w main.cpp
    assert _parse(firmware_binary, [line, line + "9"]) == [
        ("stimulate", True, "OK"),
        ("stimulate", False, "LEVELS"),
    ]


def test_firmware_odrzuca_bodziec_ponad_limit(firmware_binary: Path) -> None:
    """Te wartosci sa niemozliwe do wyslania przez Pythona, ale uklad i tak je blokuje."""
    lines = [
        "S t1 1 2000 50 5000 3 x.......",  # 2 V
        "S t2 1 500 400 5000 3 x.......",  # impuls 400 ms
        "S t3 1 500 50 100 3 x.......",  # pole 100 ms
        "S t4 1 500 150 1000 3 x.......",  # 30% czasu z napieciem
        "S t5 0 500 50 5000 3 x.......",  # pusta maska pudelek
        "S t6 255 500 100 2000 3 x.......",  # osiem pudelek nie miesci sie w polu
    ]
    parsed = _parse(firmware_binary, lines)
    errors = [error for _, valid, error in parsed if not valid]
    assert len(errors) == len(lines), f"firmware przepuscil cos z {parsed}"
    assert "AMPLITUDE_OUT_OF_RANGE" in errors[0]
    assert "PULSE_OUT_OF_RANGE" in errors[1]
    assert "SLOT_TOO_SHORT" in errors[2]
    assert "DUTY_TOO_HIGH" in errors[3]
    assert "MASK_OUT_OF_RANGE" in errors[4]
    assert "TOO_MANY_BOXES" in errors[5]


def test_firmware_odrzuca_smieci(firmware_binary: Path) -> None:
    parsed = _parse(firmware_binary, ["Q t1 2 3", "S t1", "C t1 abc 5", "S t1 1 500 50 5000 3 ?"])
    assert all(not valid for _, valid, _ in parsed)


def test_limit_amplitudy_jest_taki_sam_po_obu_stronach() -> None:
    """Limit z firmware (1500 mV) i z Pythona musza byc identyczne."""
    from mycelial_orchestra.devices.esp32 import ABSOLUTE_MAX_AMPLITUDE_V

    header = (FIRMWARE / "src" / "protocol.h").read_text(encoding="utf-8")
    line = next(ln for ln in header.splitlines() if "kMaxAmplitudeMv" in ln and "=" in ln)
    value_mv = int(line.split("=")[1].split(";")[0].strip())
    assert value_mv / 1000.0 == ABSOLUTE_MAX_AMPLITUDE_V
    assert StimulusConfig().max_amplitude_v == ABSOLUTE_MAX_AMPLITUDE_V
