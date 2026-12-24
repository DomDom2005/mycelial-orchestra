"""Testy linii polecen. Kazde polecenie musi dzialac bez sprzetu."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mycelial_orchestra.cli import build_parser, main
from mycelial_orchestra.recording import Session, load_session


def test_pomoc_wymienia_wszystkie_polecenia() -> None:
    parser = build_parser()
    actions = [a for a in parser._actions if a.dest == "command"]
    commands = set(actions[0].choices or {})
    assert commands == {
        "selftest",
        "demo",
        "listen",
        "play",
        "run",
        "analyze",
        "report",
        "sonify",
        "plan",
        "power",
        "doctor",
        "sessions",
    }


def test_brak_polecenia_konczy_sie_bledem() -> None:
    with pytest.raises(SystemExit):
        main([])


def test_selftest_przechodzi(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["selftest"]) == 0
    assert "OK" in capsys.readouterr().out


def test_doctor_na_symulatorze(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--json", "doctor", "--simulate"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["test"]["ok"] is True
    assert data["urzadzenie"]["simulated"] is True


def test_plan_pokazuje_tury(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--json", "plan", "--turns", "10"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 10
    assert {r["rodzaj"] for r in rows} <= {"ai", "random", "silence", "probe"}


def test_power_liczy_potrzebne_tury(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--json", "power"]) == 0
    data = json.loads(capsys.readouterr().out)
    sizes = [row["tury_na_grupe"] for row in data["wyniki"]]
    assert sizes == sorted(sizes, reverse=True)


def test_listen_zapisuje_sesje(tmp_path: Path) -> None:
    out = tmp_path / "nasluch"
    assert main(["listen", "--simulate", "--hours", "0.05", "--out", str(out)]) == 0
    session = load_session(out)
    assert session.n_samples == 180
    assert session.events[0]["type"] == "note"


def test_run_zapisuje_tury_i_podsumowanie(tmp_path: Path) -> None:
    out = tmp_path / "sesja"
    code = main(
        [
            "run",
            "--simulate",
            "--turn-scale",
            "0.05",  # tura trwa minute zamiast 20 minut
            "--turns",
            "4",
            "--days",
            "2",
            "--library",
            "6",
            "--out",
            str(out),
        ]
    )
    assert code == 0
    session = load_session(out)
    assert len(session.turns) == 8
    assert session.days() == (1, 2)
    assert session.meta["runner_summary"]["tury"] == 8


def test_analyze_wypisuje_wyniki(session: Session, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["--json", "analyze", str(session.path), "--permutations", "100", "--quality"])
    assert code == 0
    data = json.loads(capsys.readouterr().out)
    assert "grupy" in data
    assert "jakosc" in data
    assert "pamiec" in data
    assert data["grupy"]["grupy"]["live"]["n"] > 0


def test_report_zapisuje_plik(session: Session, tmp_path: Path) -> None:
    out = tmp_path / "raport.md"
    assert main(["report", str(session.path), "--out", str(out), "--permutations", "100"]) == 0
    assert "Kryteria sukcesu" in out.read_text(encoding="utf-8")


def test_sonify_tworzy_midi_i_wav(session: Session, tmp_path: Path) -> None:
    out = tmp_path / "muzyka"
    assert main(["sonify", str(session.path), "--out", str(out), "--speedup", "60"]) == 0
    assert (out / "grzyb.mid").exists()
    assert (out / "grzyb.wav").exists()
    mapping = json.loads((out / "mapowanie.json").read_text(encoding="utf-8"))
    assert mapping["przyspieszenie"] == 60.0


def test_sessions_wypisuje_liste(session: Session, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--json", "sessions", str(session.path.parent)]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert any(row["kanaly"] == 8 for row in rows)


def test_demo_robi_wszystko_naraz(tmp_path: Path) -> None:
    out = tmp_path / "demo"
    code = main(
        [
            "demo",
            "--out",
            str(out),
            "--turns",
            "4",
            "--days",
            "2",
            "--turn-scale",
            "0.05",
            "--permutations",
            "100",
        ]
    )
    assert code == 0
    for name in ("session.json", "raport.md", "raport.json", "grzyb.mid", "grzyb.wav"):
        assert (out / name).exists(), f"brakuje pliku {name}"


def test_bledna_sciezka_daje_komunikat(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["analyze", "/nie/ma/takiej/sesji"]) == 1
    assert "Blad:" in capsys.readouterr().err


def test_zla_amplituda_jest_odrzucana(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["doctor", "--simulate", "--amplitude", "5.0"]) == 1
    assert "max_amplitude_v" in capsys.readouterr().err


def test_pierwszy_uklad_z_koszyka_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Droga z instrukcji montazu: podsluch jednego pudelka, jakosc i muzyka."""
    config = str(Path(__file__).resolve().parents[1] / "configs" / "koszyk1.toml")
    out = tmp_path / "nasluch"
    assert (
        main(["listen", "--simulate", "--config", config, "--hours", "1", "--out", str(out)]) == 0
    )
    assert load_session(out).channel_names == ("live1", "opornik")
    capsys.readouterr()
    assert main(["analyze", str(out), "--quality", "--permutations", "50"]) == 0
    assert "opornik" in capsys.readouterr().out
    assert main(["sonify", str(out), "--only-live", "--out", str(tmp_path / "muzyka")]) == 0
