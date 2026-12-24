"""Linia polecen: `myco <polecenie>`.

Polecenia:

* ``myco selftest``   - sprawdza, czy wszystko dziala (bez sprzetu)
* ``myco demo``       - caly eksperyment na symulatorze: dane, raport, muzyka
* ``myco listen``     - etap 2: nasluch bez bodzcow
* ``myco play``       - jam session: ty podajesz rytm, grzybnia odpowiada na zywo
* ``myco run``        - etap 4-6: tury z rytmem, AI i kontrolami
* ``myco analyze``    - analiza zapisanej sesji
* ``myco report``     - raport z czterema kryteriami sukcesu
* ``myco sonify``     - MIDI i WAV z sesji
* ``myco plan``       - podglad kolejnych tur bez pomiaru
* ``myco power``      - ile tur potrzeba na efekt danej wielkosci
* ``myco doctor``     - sprawdzenie polaczenia z ukladem

Kazde polecenie dziala z ``--simulate`` bez jakiegokolwiek sprzetu.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np

from . import analysis, drift, report, sonify
from .ai.selector import RhythmSelector
from .config import ExperimentConfig, default_config, load_config
from .devices.base import Device
from .devices.esp32 import ESP32Device
from .devices.simulator import SimulatedMycelium
from .experiment import ExperimentRunner, iter_turn_plans
from .live import (
    KeyboardInput,
    LivePlayer,
    MidiOutput,
    ScriptedInput,
    SoundOutput,
    SpeakerOutput,
    WavOutput,
)
from .recording import SessionWriter, list_sessions, load_session
from .rhythms import library
from .stats import required_turns


# ----------------------------------------------------------- pomocnicze ---
def _config(args: argparse.Namespace) -> ExperimentConfig:
    cfg = load_config(args.config) if getattr(args, "config", None) else default_config()
    if getattr(args, "metric", None):
        cfg = replace(cfg, analysis=replace(cfg.analysis, metric=args.metric))
    if getattr(args, "amplitude", None) is not None:
        cfg = replace(cfg, stimulus=replace(cfg.stimulus, amplitude_v=args.amplitude))
    if getattr(args, "mode", None):
        cfg = replace(cfg, stimulus=replace(cfg.stimulus, mode=args.mode))
    if getattr(args, "turn_scale", None):
        cfg = cfg.scaled(float(args.turn_scale))
    if getattr(args, "agent", None):
        cfg = replace(cfg, ai=replace(cfg.ai, agent=args.agent))
    if getattr(args, "reward", None):
        cfg = replace(cfg, ai=replace(cfg.ai, reward=args.reward))
    if getattr(args, "reward_channel", None):
        channel = args.reward_channel
        cfg.channel(channel)  # rzuci bledem, jesli nie ma takiego pudelka
        cfg = replace(cfg, ai=replace(cfg.ai, reward_channel=channel))
    return cfg


def _device(args: argparse.Namespace, cfg: ExperimentConfig) -> Device:
    if (
        getattr(args, "simulate", False)
        or not getattr(args, "port", None)
        and not getattr(args, "host", None)
    ):
        if not getattr(args, "simulate", False):
            print(
                "Nie podano --port ani --host, wiec uruchamiam symulator "
                "(dodaj --simulate, zeby to bylo jawne).",
                file=sys.stderr,
            )
        return SimulatedMycelium(
            cfg,
            seed=getattr(args, "seed", 20270117),
            realtime=_wants_realtime(args),
            speed=getattr(args, "speed", 1.0),
            response_strength=getattr(args, "response_strength", 1.0),
        )
    if getattr(args, "host", None):
        return ESP32Device.over_tcp(cfg, args.host, args.tcp_port)
    return ESP32Device.over_serial(cfg, args.port, args.baudrate)


def _wants_realtime(args: argparse.Namespace) -> bool:
    """Symulator musi czekac naprawde, gdy ktos slucha albo gra z klawiatury."""
    if getattr(args, "realtime", False) or getattr(args, "sound", "none") != "none":
        return True
    return args.command == "play" and not args.rhythms


def _player(args: argparse.Namespace, cfg: ExperimentConfig) -> LivePlayer | None:
    """Dzwiek na zywo wedlug `--sound` i `--record`; None, gdy nikt nie slucha."""
    outputs: list[SoundOutput] = []
    if args.sound == "speaker":  # pragma: no cover - wymaga karty dzwiekowej
        outputs.append(SpeakerOutput(cfg.sonify))
    elif args.sound == "midi":  # pragma: no cover - wymaga portu MIDI
        outputs.append(MidiOutput(cfg.sonify, args.midi_port))
    if args.record:
        outputs.append(WavOutput(cfg.sonify, args.record))
    if not outputs and args.command != "play":
        return None
    simulated = not (args.port or args.host)
    return LivePlayer(cfg, outputs, speed=args.speed if simulated else 1.0)


def _print(data: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, indent=2, ensure_ascii=False, default=float))
    else:
        _pretty(data)


def _pretty(data: Any, indent: int = 0) -> None:
    pad = "  " * indent
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(value, dict | list):
                print(f"{pad}{key}:")
                _pretty(value, indent + 1)
            else:
                print(f"{pad}{key}: {_fmt(value)}")
    elif isinstance(data, list):
        for item in data:
            if isinstance(item, dict | list):
                _pretty(item, indent)
                print()
            else:
                print(f"{pad}- {_fmt(item)}")
    else:
        print(f"{pad}{_fmt(data)}")


def _fmt(value: Any) -> str:
    if isinstance(value, float):
        if not np.isfinite(value):
            return "brak"
        return f"{value:.4g}"
    return str(value)


def _progress(event: str, payload: dict[str, Any]) -> None:
    if event == "turn_end":
        print(
            f"  tura {payload['index']:>3}  {payload['agent']:<9} "
            f"{payload['rhythm']:<10} nagroda={payload['reward']:+.2f} "
            f"{payload['temperature_c']:.1f}°C"
        )
    elif event == "listen_progress" and payload["written"] % 3600 == 0:
        print(f"  zapisano {payload['written'] // 3600} h")


# -------------------------------------------------------------- polecenia ---
def cmd_selftest(args: argparse.Namespace) -> int:
    """Sprawdz, czy caly lancuch dziala bez sprzetu."""
    import tempfile

    cfg = default_config().scaled(0.05)  # tura 1 minuta zamiast 20 minut
    cfg = replace(cfg, stimulus=replace(cfg.stimulus, repeats=1))
    checks: dict[str, Any] = {}

    device = SimulatedMycelium(cfg, seed=1)
    with device:
        checks["symulator"] = device.self_test()

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "sesja"
        selector = RhythmSelector(library(size=6, seed=1), cfg.ai)
        with (
            SimulatedMycelium(cfg, seed=2) as dev,
            SessionWriter(path, cfg, device=dev.describe()) as writer,
        ):
            runner = ExperimentRunner(cfg, dev, writer, selector)
            runner.run_days(6, 2, gap_s=86_400)
        session = load_session(path)
        checks["sesja"] = session.summary()
        table = analysis.response_table(session)
        checks["odpowiedzi"] = {"wierszy": len(table)}
        groups = analysis.compare_groups(table, cfg=replace(cfg.analysis, permutations=200))
        checks["grupy"] = {"werdykt": groups.verdict()}
        notes = sonify.session_to_notes(session, cfg=cfg.sonify)
        checks["sonifikacja"] = {"nuty": len(notes)}
        wav = sonify.to_wav(notes, path / "test.wav", cfg=cfg.sonify)
        midi = sonify.to_midi(notes, path / "test.mid", cfg=cfg.sonify)
        checks["pliki"] = {"wav_kb": wav.stat().st_size // 1024, "midi_b": midi.stat().st_size}
        checks["raport"] = {
            "linie": len(
                report.to_markdown(report.evaluate(session, permutations=200)).splitlines()
            )
        }

    ok = bool(checks["symulator"]["ok"]) and checks["odpowiedzi"]["wierszy"] > 0
    _print({"wynik": "OK" if ok else "BLAD", **checks}, args.json)
    return 0 if ok else 1


def cmd_demo(args: argparse.Namespace) -> int:
    """Caly eksperyment na symulatorze: dane, raport i muzyka w jednym katalogu."""
    from .experiment import simulate_experiment

    out = Path(args.out)
    cfg = _config(args)
    target = cfg.ai.reward_channel or f"srednia z {len(cfg.live_channels)} pudelek"
    print(
        f"Symuluje {args.days} dni po {args.turns} tur "
        f"(po {cfg.turn.total_s / 60:.0f} min), nagroda: {target}..."
    )
    simulate_experiment(
        out,
        turns_per_day=args.turns,
        days=args.days,
        config=cfg,
        seed=args.seed,
        response_strength=args.response_strength,
        progress=_progress if args.verbose else None,
    )
    session = load_session(out)
    result = report.evaluate(session, permutations=args.permutations)
    (out / "raport.md").write_text(report.to_markdown(result), encoding="utf-8")
    (out / "raport.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False, default=float), encoding="utf-8"
    )
    notes = sonify.session_to_notes(session, cfg=cfg.sonify, only_live=args.only_live)
    sonify.to_midi(notes, out / "grzyb.mid", cfg=cfg.sonify)
    sonify.to_wav(notes, out / "grzyb.wav", cfg=cfg.sonify)
    print()
    print(f"Gotowe. Katalog: {out}")
    for line in report.to_markdown(result).splitlines():
        if line.startswith("|") or line.startswith("Werdykt"):
            print(line)
    return 0


def cmd_listen(args: argparse.Namespace) -> int:
    """Etap 2: zapis bez bodzcow przez zadana liczbe godzin."""
    cfg = _config(args)
    device = _device(args, cfg)
    out = Path(args.out)
    with (
        device,
        SessionWriter(out, cfg, device=device.describe(), compress=args.compress) as writer,
        _player(args, cfg) or contextlib.nullcontext() as player,
    ):
        runner = ExperimentRunner(cfg, device, writer, progress=_progress, player=player)
        written = runner.listen_only(args.hours * 3600.0)
        writer.note(f"nasluch bez bodzcow, {args.hours} h")
    print(f"Zapisano {written} probek do {out}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    """Etapy 4-6: tury z rytmem, AI na przemian z losowaniem."""
    cfg = _config(args)
    device = _device(args, cfg)
    lib = library(size=args.library, seed=args.seed, slots=cfg.stimulus.slots)
    selector = RhythmSelector(
        lib,
        cfg.ai,
        silence_every=args.silence_every,
        probe_every=args.probe_every,
    )
    out = Path(args.out)
    with (
        device,
        SessionWriter(out, cfg, device=device.describe(), compress=args.compress) as writer,
        _player(args, cfg) or contextlib.nullcontext() as player,
    ):
        runner = ExperimentRunner(cfg, device, writer, selector, progress=_progress, player=player)
        runner.run_days(args.turns, args.days, gap_s=args.gap_hours * 3600.0)
        summary = runner.summary()
        writer.meta["runner_summary"] = summary
    _print(summary, args.json)
    print(f"Sesja zapisana w {out}")
    return 0


def cmd_play(args: argparse.Namespace) -> int:
    """Jam session: rytm podaje czlowiek (albo AI na zyczenie), grzybnia odpowiada."""
    cfg = _config(args)
    device = _device(args, cfg)
    slots = cfg.stimulus.slots
    selector = RhythmSelector(library(size=args.library, seed=args.seed, slots=slots), cfg.ai)
    source: ScriptedInput | KeyboardInput
    if args.rhythms:
        entries = args.rhythms.split(",")
        source = ScriptedInput(entries, selector, slots=slots)
        args.turns = min(args.turns or len(entries), len(entries))
    else:
        source = KeyboardInput(selector, slots=slots)
        print(
            f"Tura trwa {cfg.turn.total_s / 60:.0f} min: cisza, rytm, sluchanie, przerwa. "
            "Rytm podajesz w fazie ciszy, Ctrl+C konczy po biezacej turze."
        )
    out = Path(args.out)
    with (
        device,
        SessionWriter(out, cfg, device=device.describe(), compress=args.compress) as writer,
        _player(args, cfg) or contextlib.nullcontext() as player,
    ):
        runner = ExperimentRunner(cfg, device, writer, selector, progress=_progress, player=player)
        runner.play(source, max_turns=args.turns)
        summary = runner.summary()
        writer.meta["runner_summary"] = summary
    _print(summary, args.json)
    print(f"Sesja zapisana w {out}")
    return 0


def cmd_analyze(args: argparse.Namespace) -> int:
    """Analiza zapisanej sesji: grupy, AI kontra losowanie, test pamieci."""
    session = load_session(args.session)
    cfg = session.config
    table = analysis.response_table(session, metric=args.metric or cfg.analysis.metric)
    groups = analysis.compare_groups(
        table, cfg=replace(cfg.analysis, permutations=args.permutations)
    )
    out: dict[str, Any] = {
        "sesja": session.summary(),
        "metryka": table.metric,
        "grupy": groups.to_dict(),
        "otoczenie": analysis.environment_check(table),
        "najlepsze_rytmy": analysis.rank_rhythms(table),
    }
    if len({r.agent for r in table.rows}) > 1:
        out["ai_vs_losowo"] = drift.ai_vs_random(table, permutations=args.permutations).to_dict()
    if len(session.days()) > 1:
        out["pamiec"] = drift.compare_days(table, permutations=args.permutations).to_dict()
    if args.quality:
        out["jakosc"] = analysis.quality_report(session)
    _print(out, args.json)
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    """Raport z czterema kryteriami sukcesu."""
    path = report.write_report(args.session, args.out, permutations=args.permutations)
    print(path.read_text(encoding="utf-8") if args.print else f"Raport zapisany w {path}")
    return 0


def cmd_sonify(args: argparse.Namespace) -> int:
    """MIDI i WAV z sesji."""
    session = load_session(args.session)
    cfg = session.config.sonify
    if args.speedup:
        cfg = replace(cfg, speedup=args.speedup)
    if args.scale:
        cfg = replace(cfg, scale=args.scale)
    channels = args.channels.split(",") if args.channels else None
    notes = sonify.session_to_notes(session, channels=channels, cfg=cfg, only_live=args.only_live)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    midi = sonify.to_midi(notes, out / "grzyb.mid", cfg=cfg)
    wav = sonify.to_wav(notes, out / "grzyb.wav", cfg=cfg)
    (out / "mapowanie.json").write_text(
        json.dumps(sonify.describe_mapping(cfg), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print(
        f"Nuty: {len(notes)}, dlugosc utworu: "
        f"{sonify.estimate_output_duration_s(session, cfg) / 60:.1f} min"
    )
    print(f"Zapisane: {midi}, {wav}")
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    """Podglad kolejnych tur: co zagra AI, a co losowanie."""
    cfg = _config(args)
    selector = RhythmSelector(
        library(size=args.library, seed=args.seed, slots=cfg.stimulus.slots), cfg.ai
    )
    rows = []
    for plan in iter_turn_plans(selector, args.turns):
        rows.append(
            {
                "tura": plan.index,
                "rodzaj": plan.kind,
                "agent": plan.agent,
                "rytm": plan.rhythm.name,
                "wzor": plan.rhythm.as_string(),
            }
        )
    if args.json:
        _print(rows, True)
    else:
        print(f"{'tura':>5} {'rodzaj':<8} {'agent':<9} {'rytm':<10} wzor")
        for r in rows:
            print(f"{r['tura']:>5} {r['rodzaj']:<8} {r['agent']:<9} {r['rytm']:<10} {r['wzor']}")
        total_h = args.turns * cfg.turn.total_s / 3600.0
        print(f"\nRazem {args.turns} tur = {total_h:.1f} h pomiarow.")
    return 0


def cmd_power(args: argparse.Namespace) -> int:
    """Ile tur na grupe potrzeba, zeby wykryc efekt danej wielkosci."""
    cfg = _config(args)
    rows = []
    for d in (0.3, 0.5, 0.8, 1.0, 1.5):
        n = required_turns(d, power=args.power)
        rows.append(
            {
                "efekt_d": d,
                "tury_na_grupe": n,
                "godziny": round(2 * n * cfg.turn.total_s / 3600.0, 1),
                "dni_przy_72_turach": round(2 * n / 72.0, 2),
            }
        )
    _print({"moc": args.power, "wyniki": rows}, args.json)
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    """Sprawdz polaczenie z ukladem i jakosc sygnalu."""
    cfg = _config(args)
    device = _device(args, cfg)
    with device:
        info = device.describe()
        test = device.self_test()
    _print({"urzadzenie": info, "test": test}, args.json)
    return 0 if test.get("ok") else 1


def cmd_sessions(args: argparse.Namespace) -> int:
    """Lista sesji w katalogu."""
    rows = []
    for path in list_sessions(args.root):
        try:
            rows.append(load_session(path).summary())
        except (OSError, ValueError) as exc:  # pragma: no cover - uszkodzona sesja
            rows.append({"sciezka": str(path), "blad": str(exc)})
    _print(rows, args.json)
    return 0


# ----------------------------------------------------------------- parser ---
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="myco",
        description="Mycelial Orchestra: jam session z grzybem (akwizycja, analiza, AI, muzyka)",
    )
    parser.add_argument("--json", action="store_true", help="wypisz wynik jako JSON")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_device_options(p: argparse.ArgumentParser) -> None:
        p.add_argument("--simulate", action="store_true", help="uzyj symulatora, bez sprzetu")
        p.add_argument("--port", help="port szeregowy ESP32, np. COM3 albo /dev/ttyUSB0")
        p.add_argument("--baudrate", type=int, default=230_400)
        p.add_argument("--host", help="adres IP ESP32 (Wi-Fi)")
        p.add_argument("--tcp-port", type=int, default=3333)
        p.add_argument(
            "--realtime", action="store_true", help="symulator czeka naprawde (do prob na zywo)"
        )
        p.add_argument(
            "--response-strength",
            type=float,
            default=1.0,
            help="sila reakcji symulowanej grzybni; 0 = nie reaguje",
        )
        p.add_argument("--seed", type=int, default=20270117)

    def add_sound_options(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--sound",
            choices=["none", "speaker", "midi"],
            default="none",
            help="dzwiek na zywo: glosnik albo port MIDI",
        )
        p.add_argument("--midi-port", help="nazwa portu MIDI (domyslnie pierwszy)")
        p.add_argument("--record", help="zapisz dzwiek na zywo do pliku WAV")
        p.add_argument(
            "--speed",
            type=float,
            default=1.0,
            help="ile razy szybciej plynie czas symulatora, np. 60 (tura w 20 s)",
        )

    def add_config_options(p: argparse.ArgumentParser) -> None:
        p.add_argument("--config", help="plik konfiguracyjny TOML")
        p.add_argument("--metric", choices=list(analysis.METRICS))
        p.add_argument("--amplitude", type=float, help="amplituda impulsu w woltach")
        p.add_argument("--mode", choices=["electrical", "tap", "none"])
        p.add_argument(
            "--turn-scale",
            type=float,
            help="skroc wszystkie fazy tury (0.1 = dziesiec razy krocej)",
        )
        p.add_argument("--agent", choices=["thompson", "ucb", "random"])
        p.add_argument(
            "--reward",
            choices=["mean", "median", "max"],
            help="jak liczyc nagrode z pudelek z zywa grzybnia",
        )
        p.add_argument(
            "--reward-channel",
            help="ucz AI pod jedno pudelko, np. live1 (zalecane na etap 5, patrz README)",
        )

    p = sub.add_parser("selftest", help="sprawdz caly lancuch bez sprzetu")
    p.set_defaults(func=cmd_selftest)

    p = sub.add_parser("demo", help="caly eksperyment na symulatorze")
    add_config_options(p)
    p.add_argument("--out", default="out/demo")
    p.add_argument("--turns", type=int, default=12, help="tury na dzien")
    p.add_argument("--days", type=int, default=2)
    p.add_argument("--seed", type=int, default=20270117)
    p.add_argument("--response-strength", type=float, default=1.0)
    p.add_argument("--permutations", type=int, default=2000)
    p.add_argument("--only-live", action="store_true", help="graj tylko zywa grzybnie")
    p.add_argument("--verbose", action="store_true")
    p.set_defaults(func=cmd_demo)

    p = sub.add_parser("listen", help="etap 2: nasluch bez bodzcow")
    add_config_options(p)
    add_device_options(p)
    add_sound_options(p)
    p.add_argument("--hours", type=float, default=48.0)
    p.add_argument("--out", default="data/nasluch")
    p.add_argument("--compress", action="store_true")
    p.set_defaults(func=cmd_listen)

    p = sub.add_parser("run", help="etapy 4-6: tury z rytmem i AI")
    add_config_options(p)
    add_device_options(p)
    add_sound_options(p)
    p.add_argument("--turns", type=int, default=36, help="tury na dzien")
    p.add_argument("--days", type=int, default=1)
    p.add_argument("--gap-hours", type=float, default=0.0, help="przerwa miedzy dniami")
    p.add_argument("--library", type=int, default=16, help="ile rytmow w bibliotece")
    p.add_argument("--silence-every", type=int, default=5)
    p.add_argument("--probe-every", type=int, default=7)
    p.add_argument("--out", default="data/sesja")
    p.add_argument("--compress", action="store_true")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("play", help="jam session: ty grasz rytm, grzybnia odpowiada")
    add_config_options(p)
    add_device_options(p)
    add_sound_options(p)
    p.add_argument("--turns", type=int, help="ile tur (domyslnie az napiszesz `koniec`)")
    p.add_argument(
        "--rhythms",
        help="rytmy z listy zamiast z klawiatury, np. x..x..x.,ai,cisza",
    )
    p.add_argument("--library", type=int, default=16, help="z ilu rytmow wybiera AI")
    p.add_argument("--out", default="data/jam")
    p.add_argument("--compress", action="store_true")
    p.set_defaults(func=cmd_play)

    p = sub.add_parser("analyze", help="analiza zapisanej sesji")
    p.add_argument("session")
    p.add_argument("--metric", choices=list(analysis.METRICS))
    p.add_argument("--permutations", type=int, default=10_000)
    p.add_argument("--quality", action="store_true", help="dolacz kontrole jakosci zapisu")
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("report", help="raport z kryteriami sukcesu")
    p.add_argument("session")
    p.add_argument("--out", help="sciezka pliku raportu (domyslnie w katalogu sesji)")
    p.add_argument("--permutations", type=int, default=10_000)
    p.add_argument("--print", action="store_true", help="wypisz raport na ekran")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("sonify", help="MIDI i WAV z sesji")
    p.add_argument("session")
    p.add_argument("--out", default="out/muzyka")
    p.add_argument("--speedup", type=float)
    p.add_argument("--scale", choices=sorted(sonify.SCALES))
    p.add_argument("--channels", help="lista kanalow po przecinku")
    p.add_argument("--only-live", action="store_true")
    p.set_defaults(func=cmd_sonify)

    p = sub.add_parser("plan", help="podglad kolejnych tur")
    add_config_options(p)
    p.add_argument("--turns", type=int, default=20)
    p.add_argument("--library", type=int, default=16)
    p.add_argument("--seed", type=int, default=20270117)
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("power", help="ile tur potrzeba na dany efekt")
    add_config_options(p)
    p.add_argument("--power", type=float, default=0.8)
    p.set_defaults(func=cmd_power)

    p = sub.add_parser("doctor", help="sprawdz polaczenie z ukladem")
    add_config_options(p)
    add_device_options(p)
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("sessions", help="lista sesji w katalogu")
    p.add_argument("root", nargs="?", default="data")
    p.set_defaults(func=cmd_sessions)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "json"):
        args.json = False
    try:
        return int(args.func(args))
    except KeyboardInterrupt:  # pragma: no cover - zalezy od uzytkownika
        print("\nPrzerwane przez uzytkownika.", file=sys.stderr)
        return 130
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"Blad: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
