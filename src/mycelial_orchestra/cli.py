"""Linia polecen: `myco <polecenie>`.

Polecenia:

* ``myco selftest``   - sprawdza, czy wszystko dziala (bez sprzetu)
* ``myco demo``       - caly eksperyment na symulatorze: dane, raport, muzyka
* ``myco listen``     - etap 2: nasluch bez bodzcow
* ``myco app``        - panel we wlasnym oknie programu, bez przegladarki
* ``myco panel``      - panel w przegladarce: wykresy, grzybnia, rytm z telefonu
* ``myco play``       - granie na zywo w terminalu: grasz na instrumencie, grzybnia odpowiada
* ``myco phrase``     - co program slyszy w nagraniu gitary albo pianina
* ``myco run``        - etap 4-6: tury z rytmem, AI i kontrolami
* ``myco ear``        - grzybowe ucho: czy z odpowiedzi da sie odgadnac rytm
* ``myco notify``     - powiadomienia straznika na telefon
* ``myco analyze``    - analiza zapisanej sesji
* ``myco report``     - raport z czterema kryteriami sukcesu
* ``myco sonify``     - MIDI i WAV z sesji
* ``myco film``       - film MP4 z sesji: swiecaca grzybnia i jej muzyka
* ``myco plan``       - podglad kolejnych tur bez pomiaru
* ``myco power``      - ile tur potrzeba na efekt danej wielkosci
* ``myco doctor``     - sprawdzenie polaczenia z ukladem

Kazde polecenie dziala z ``--simulate`` bez jakiegokolwiek sprzetu.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import json
import sys
import time
import webbrowser
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np

from . import analysis, drift, film, report, sonify
from . import app as desktop
from .ai.selector import RhythmSelector
from .album import Album
from .config import TAP_SLOTS, ExperimentConfig, default_config, load_config
from .devices.base import Device
from .devices.esp32 import ESP32Device
from .devices.resilient import ResilientDevice
from .devices.simulator import Fault, SimulatedMycelium
from .ear import EAR_RHYTHMS, EarSelector, LiveEar, parse_ear_rhythms, write_ear_report
from .experiment import ExperimentRunner, iter_turn_plans
from .guard import Alert, Guard
from .instruments import (
    PhraseBook,
    PhraseCapture,
    describe,
    hear_microphone,
    hear_midi,
    microphone_available,
    open_midi_input,
)
from .listeners import Listener
from .live import (
    KeyboardInput,
    LivePlayer,
    MidiOutput,
    PlayFinished,
    ScriptedInput,
    SoundOutput,
    SpeakerOutput,
    WavOutput,
)
from .notify import (
    DEFAULT_SERVER,
    PhoneNotifier,
    create_settings,
    load_settings,
    settings_path,
)
from .orchestra import Orchestra
from .panel import (
    DEFAULT_PORT,
    Mode,
    PanelHub,
    PanelInput,
    PanelServer,
    PanelSound,
    qr_terminal,
)
from .phrase import load_phrase, load_repertoire, repertoire_rhythms
from .preferences import Preferences
from .recording import SessionWriter, list_sessions, load_session
from .rhythms import library
from .stats import required_turns
from .wizard import FIRST_SETUP, Connection, Wizard

#: Nasluch z kreatora trwa, az ktos go zakonczy.
LISTEN_FOREVER_S = 10 * 365 * 86_400.0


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
    if not _is_simulated(args):
        if args.host:
            return ESP32Device.over_tcp(cfg, args.host, args.tcp_port)
        return ESP32Device.over_serial(cfg, args.port, args.baudrate)
    if not args.simulate:
        print(
            "Nie podano --port ani --host, wiec uruchamiam symulator "
            "(dodaj --simulate, zeby to bylo jawne).",
            file=sys.stderr,
        )
    return SimulatedMycelium(
        cfg,
        seed=args.seed,
        realtime=_wants_realtime(args),
        speed=_speed(args),
        response_strength=args.response_strength,
        faults=[Fault.parse(text) for text in args.fault],
    )


def _is_simulated(args: argparse.Namespace) -> bool:
    return args.simulate or not (args.port or args.host)


def _speed(args: argparse.Namespace) -> float:
    """Ile razy szybciej plynie czas. Prawdziwej grzybni nie da sie przyspieszyc."""
    if not _is_simulated(args):
        return 1.0
    speed = getattr(args, "speed", None)
    if speed is not None:
        return float(speed)
    return 60.0 if args.command in {"app", "panel"} else 1.0


def _wants_panel(args: argparse.Namespace) -> bool:
    return args.command in {"app", "panel"} or getattr(args, "panel", False)


def _wants_realtime(args: argparse.Namespace) -> bool:
    """Symulator musi czekac naprawde, gdy ktos slucha, patrzy albo gra z klawiatury."""
    if args.realtime or getattr(args, "sound", "none") != "none" or _wants_panel(args):
        return True
    return args.command == "play" and not args.rhythms


def _sound_outputs(args: argparse.Namespace, cfg: ExperimentConfig) -> list[SoundOutput]:
    """Dzwiek na zywo wedlug `--sound` i `--record`."""
    outputs: list[SoundOutput] = []
    if args.sound == "speaker":  # pragma: no cover - wymaga karty dzwiekowej
        outputs.append(SpeakerOutput(cfg.sonify))
    elif args.sound == "midi":  # pragma: no cover - wymaga portu MIDI
        outputs.append(MidiOutput(cfg.sonify, args.midi_port))
    if args.record:
        outputs.append(WavOutput(cfg.sonify, args.record))
    return outputs


@dataclass(slots=True)
class _Measurement:
    """Wszystko, co jest otwarte na czas jednego pomiaru."""

    cfg: ExperimentConfig
    device: ResilientDevice
    writer: SessionWriter
    guard: Guard
    listeners: Sequence[Listener]
    hub: PanelHub | None

    def runner(self, selector: RhythmSelector | EarSelector | None = None) -> ExperimentRunner:
        return ExperimentRunner(
            self.cfg,
            self.device,
            self.writer,
            selector,
            progress=_progress,
            listeners=self.listeners,
            pause_when_hot=True,
            is_broken=self.guard.is_broken,
        )


@contextlib.contextmanager
def _measurement(
    args: argparse.Namespace,
    cfg: ExperimentConfig,
    *,
    mode: Mode,
    ear: LiveEar | None = None,
    show: Callable[[PanelHub, Path], None] | None = None,
) -> Iterator[_Measurement]:
    """Otworz uklad, zapis, straznika i to, o co poproszono w opcjach."""
    out = Path(args.out or f"data/{args.command}-{time.strftime('%Y%m%d-%H%M%S')}")
    inner = _device(args, cfg)
    simulated = _is_simulated(args)
    with contextlib.ExitStack() as stack:
        # najpierw uklad: zly numer portu nie moze zostawic po sobie pustej sesji
        device = stack.enter_context(ResilientDevice(inner))
        writer = stack.enter_context(
            SessionWriter(
                out, cfg, device=inner.describe(), compress=args.compress, resume=args.resume
            )
        )
        device.clock_s = writer.next_t_s

        guard = Guard(
            cfg, [_print_alert, lambda a: writer.write_event(_alert_event(a))], out_dir=out
        )
        device.on_connection = guard.connection
        listeners: list[Listener] = [guard]
        if ear is not None:
            listeners.append(ear)

        orchestra = Orchestra.open(cfg.channels, out)
        outputs = _sound_outputs(args, cfg)
        hub = None
        if _wants_panel(args):
            hub = PanelHub(
                cfg,
                mode=mode,
                speed=_speed(args),
                simulated=simulated,
                ear=ear,
                orchestra=orchestra,
            )
            hub.use_session(out)
            hub.preferences = Preferences(out)
            guard.handlers.append(hub.on_alert)
            listeners.append(hub)
            outputs.append(PanelSound(hub))
            if show is not None:
                show(hub, out)
            else:
                _announce_panel(
                    stack.enter_context(_panel_server(args, hub, out)),
                    open_browser=not args.no_browser,
                )
        if outputs:
            orchestra.save()
            player = LivePlayer(cfg, outputs, speed=_speed(args), orchestra=orchestra)
            listeners.append(stack.enter_context(player))

        phone = load_settings()
        if phone is not None and (not simulated or args.notify):
            guard.handlers.append(stack.enter_context(PhoneNotifier(phone)))
        elif args.notify:
            raise ValueError("powiadomienia nie sa ustawione: uruchom najpierw `myco notify`")

        try:
            yield _Measurement(cfg, device, writer, guard, listeners, hub)
        except Exception as exc:
            guard.say("critical", "Pomiar się urwał", f"{exc} {guard.progress_text()}")
            raise
        guard.say("info", "Pomiar zakończony", guard.progress_text())
    print(f"Sesja zapisana w {out}")


def _panel_server(args: argparse.Namespace, hub: PanelHub, session: Path) -> PanelServer:
    return PanelServer(hub, port=args.panel_port, lan=not args.local, album=Album(session))


def _announce_panel(server: PanelServer, *, open_browser: bool) -> None:
    print(f"Panel: {server.url}")
    if server.phone_url:
        print(f"Telefon w tej samej sieci Wi-Fi: {server.phone_url}")
        print('(kod QR jest w panelu pod przyciskiem "Otwórz na telefonie")')
    if open_browser:  # pragma: no cover - otwiera okno
        webbrowser.open(server.url)


def _alert_event(alert: Alert) -> dict[str, Any]:
    return {"type": "alert", **alert.to_dict()}


def _print_alert(alert: Alert) -> None:
    mark = "ok" if alert.resolved or alert.level == "info" else "!!"
    print(f"  [{mark}] {alert.t_s / 3600:.1f} h  {alert.title}. {alert.message}", flush=True)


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
    with _measurement(args, cfg, mode="listen") as m:
        # po wznowieniu liczy sie czas od poczatku sesji, razem z przerwa
        left = args.hours * 3600.0 - m.writer.next_t_s
        written = m.runner().listen_only(max(0.0, left))
        m.writer.note(f"nasluch bez bodzcow, {args.hours} h")
        print(f"Zapisano {written} probek")
    return 0


def _for_music(cfg: ExperimentConfig) -> ExperimentConfig:
    """Siatka na tyle gesta, zeby zmiescila sie na niej fraza."""
    return replace(cfg, stimulus=cfg.stimulus.for_music())


def _play_selector(args: argparse.Namespace, cfg: ExperimentConfig) -> RhythmSelector:
    """Gotowe rytmy na poczatek; zagrane frazy dochodza w trakcie i je zastepuja."""
    ready = library(size=args.library, seed=args.seed, slots=TAP_SLOTS)
    return RhythmSelector([r.tiled(cfg.stimulus.slots) for r in ready], cfg.ai)


def _phrase_book(
    args: argparse.Namespace, cfg: ExperimentConfig, selector: RhythmSelector, session: Path
) -> PhraseBook:
    """Repertuar: frazy z `--phrases` i te, ktore zapisano juz w tej sesji."""
    book = PhraseBook(selector, slots=cfg.stimulus.slots, folder=session / "frazy")
    if args.phrases:
        for phrase in load_repertoire(args.phrases):
            book.add(phrase)
    return book


def cmd_run(args: argparse.Namespace) -> int:
    """Etapy 4-6: tury z rytmem, AI na przemian z losowaniem."""
    cfg = _config(args)
    if args.phrases:
        cfg = _for_music(cfg)
        rhythms = repertoire_rhythms(load_repertoire(args.phrases), cfg.stimulus.slots)
        if len(rhythms) < 2:
            raise ValueError("AI potrzebuje co najmniej dwoch fraz do wyboru")
        print(f"AI wybiera sposrod {len(rhythms)} fraz: {', '.join(r.name for r in rhythms)}")
    else:
        rhythms = library(size=args.library, seed=args.seed, slots=cfg.stimulus.slots)
    selector = RhythmSelector(
        rhythms,
        cfg.ai,
        silence_every=args.silence_every,
        probe_every=args.probe_every,
    )
    with _measurement(args, cfg, mode="run") as m:
        runner = m.runner(selector)
        runner.restore(m.writer.earlier_turns)
        runner.run_days(args.turns, args.days, gap_s=args.gap_hours * 3600.0)
        summary = m.writer.meta["runner_summary"] = runner.summary()
    _print(summary, args.json)
    return 0


def cmd_play(args: argparse.Namespace) -> int:
    """Granie na zywo: gra czlowiek (albo AI na zyczenie), grzybnia odpowiada."""
    cfg = _for_music(_config(args))
    slots = cfg.stimulus.slots
    selector = _play_selector(args, cfg)
    if args.rhythms:
        entries = args.rhythms.split(",")
        args.turns = min(args.turns or len(entries), len(entries))
    else:
        if args.input == "auto":
            args.input = "mic" if microphone_available() else "keys"
        if args.input == "keys":
            print("Gram bez instrumentu: rytm wystukasz klawiszem (gitara: --input mic, ")
            print("pianino: --input midi).")
        print(
            f"Tura trwa {cfg.turn.total_s / 60:.0f} min: cisza, rytm, sluchanie, przerwa. "
            "Grasz w fazie ciszy, Ctrl+C konczy po biezacej turze."
        )
    with contextlib.ExitStack() as stack:
        hear = None
        if not args.rhythms and args.input == "midi":  # pragma: no cover - wymaga pianina
            port = stack.enter_context(open_midi_input(args.midi_in))
            print(f"Pianino: {port.name}")

            def hear() -> Any:
                return hear_midi(port)

        elif not args.rhythms and args.input == "mic":  # pragma: no cover - wymaga mikrofonu
            if not microphone_available():
                raise RuntimeError(
                    'nie widze mikrofonu. Potrzebny jest pakiet: pip install -e ".[live]"'
                )
            hear = hear_microphone
        m = stack.enter_context(_measurement(args, cfg, mode="play"))
        book = _phrase_book(args, cfg, selector, m.writer.path)
        source: ScriptedInput | KeyboardInput
        if args.rhythms:
            source = ScriptedInput(entries, selector, slots=slots)
        elif hear is None:
            source = KeyboardInput(selector, slots=slots)
        else:  # pragma: no cover - wymaga instrumentu
            source = KeyboardInput(
                selector, slots=slots, capture=PhraseCapture(book, hear), enter="zagraj fraze"
            )
        runner = m.runner(selector)
        runner.restore(m.writer.earlier_turns, planned=False)
        runner.play(source, max_turns=args.turns)
        summary = m.writer.meta["runner_summary"] = runner.summary()
    _print(summary, args.json)
    return 0


def cmd_panel(args: argparse.Namespace) -> int:
    """Granie na zywo w przegladarce: frazy z instrumentu albo rytmy, reszte gra program."""
    return _play_panel(args)


def cmd_app(args: argparse.Namespace) -> int:
    """To samo co `myco panel`, ale we wlasnym oknie; jego zamkniecie konczy sesje."""
    if args.shortcut:
        name = desktop.create_shortcut([a for a in args.argv if a != "--shortcut"])
        print(f"Na pulpicie jest skrot: {name}")
        return 0
    webview = desktop.load_webview()
    window = desktop.AppWindow(lambda on_panel: _play_panel(args, on_panel))
    return window.run(webview, confirm_close=not _is_simulated(args))


def _play_panel(
    args: argparse.Namespace, on_panel: Callable[[PanelServer], None] | None = None
) -> int:
    """Sesje jedna po drugiej w tym samym panelu; o nastepnej decyduje kreator podlaczenia."""
    wizard = Wizard(_config(_session_args(args, Connection())), _connection(args))
    server: PanelServer | None = None
    with contextlib.ExitStack() as stack:

        def show(hub: PanelHub, session: Path) -> None:
            nonlocal server
            if server is None:
                server = _panel_server(args, hub, session)
                server.wizard = wizard
                stack.enter_context(server)
                _announce_panel(server, open_browser=not args.no_browser)
            else:
                server.show(hub, session)
            wizard.on_switch = hub.stop
            wizard.arrived(connection)
            if on_panel is not None:
                on_panel(server)

        stack.callback(wizard.finish)
        connection = wizard.connection
        session = args
        while True:
            earlier = server.hub if server is not None else None
            try:
                _play_session(session, connection, show)
            except (OSError, RuntimeError, ValueError) as exc:
                # przelaczenie sie nie udalo, zanim nowa sesja zdazyla ruszyc
                if connection is None or server is None or server.hub is not earlier:
                    raise
                print(f"Plytka nie odpowiada: {exc}", file=sys.stderr)
                wizard.failed(exc)
                following: list[Connection | None] = [None]
            else:
                following = wizard.take_switch()
            if not following:
                return 0
            connection = following[0]
            session = _session_args(args, connection)


def _connection(args: argparse.Namespace) -> Connection | None:
    """Z czym program startuje, tak jak widzi to kreator; None = symulacja."""
    if _is_simulated(args):
        return None
    return Connection(port=args.port, host=args.host, tcp_port=args.tcp_port, mode="play")


def _session_args(args: argparse.Namespace, connection: Connection | None) -> argparse.Namespace:
    """Opcje nastepnej sesji: zawsze nowy katalog, a uklad wedlug kreatora."""
    out = copy.copy(args)
    out.out, out.resume = None, False
    out.simulate = connection is None
    out.port = connection.port if connection else None
    out.host = connection.host if connection else None
    if connection is not None:
        out.tcp_port = connection.tcp_port
        if args.config is None and FIRST_SETUP.exists():
            # pierwszy uklad z listy zakupow ma jedno pudelko, a nie osiem z symulacji
            out.config, out.reward_channel = str(FIRST_SETUP), None
    return out


def _play_session(
    args: argparse.Namespace,
    connection: Connection | None,
    show: Callable[[PanelHub, Path], None],
) -> None:
    """Jedna sesja panelu: granie albo, po wyborze w kreatorze, sam nasluch."""
    cfg = _config(args)
    if connection is not None:
        cfg = connection.configure(cfg)
    if connection is not None and connection.mode == "listen":
        with _measurement(args, cfg, mode="listen", show=show) as m:
            assert m.hub is not None
            runner = m.runner()
            m.hub.on_leave = runner.request_stop
            with contextlib.suppress(PlayFinished):  # przelaczenie albo zamkniete okno
                runner.listen_only(LISTEN_FOREVER_S, chunk_s=1.0)
            m.writer.note("nasluch bez bodzcow, uruchomiony w kreatorze")
        return
    cfg = _for_music(cfg)
    selector = _play_selector(args, cfg)
    with _measurement(args, cfg, mode="play", show=show) as m:
        assert m.hub is not None
        m.hub.use_book(_phrase_book(args, cfg, selector, m.writer.path))
        runner = m.runner(selector)
        runner.restore(m.writer.earlier_turns, planned=False)
        m.hub.on_leave = runner.request_stop
        runner.play(PanelInput(m.hub, selector), max_turns=args.turns)
        summary = m.writer.meta["runner_summary"] = runner.summary()
    _print(summary, args.json)


def cmd_phrase(args: argparse.Namespace) -> int:
    """Pokaz, co program slyszy w nagraniu, i zapisz fraze do repertuaru."""
    cfg = _for_music(_config(args))
    rows = []
    for path in args.files:
        phrase = load_phrase(path)
        rows.append(phrase.to_dict())
        if not args.json:
            print(f"{path}\n{describe(phrase, cfg.stimulus.slots)}")
        if args.save:
            phrase.save(args.save)
        if args.listen:
            out = Path(args.listen) / f"{phrase.name}.wav"
            sonify.to_wav(sonify.phrase_to_notes(phrase), out, cfg=cfg.sonify)
            if not args.json:
                print(f"  odsluch: {out}")
    if args.json:
        _print(rows, True)
    elif args.save:
        print(f"Zapisane w {args.save}. AI wybierze z nich: myco run --phrases {args.save}")
    return 0


def cmd_ear(args: argparse.Namespace) -> int:
    """Grzybowe ucho: nagraj rundy rytmow i sprawdz, czy da sie je odgadnac z odpowiedzi."""
    if args.session:
        path = Path(args.session)
    else:
        cfg = _config(args)
        rhythms = parse_ear_rhythms(args.rhythms) if args.rhythms else EAR_RHYTHMS
        selector = EarSelector(rhythms, seed=args.seed)
        turns = args.rounds * len(rhythms)
        hours = turns * cfg.turn.total_s / 3600.0
        print(f"{args.rounds} rund po {len(rhythms)} rytmy, razem {hours:.0f} h pomiaru.")
        ear = LiveEar(cfg, rhythms)
        with _measurement(args, cfg, mode="ear", ear=ear) as m:
            runner = m.runner(selector)
            runner.restore(m.writer.earlier_turns)
            if m.writer.earlier_turns:
                ear.replay(load_session(m.writer.path))
            runner.run(max(0, turns - runner.turn_index))
            path = m.writer.path
    result, report_path = write_ear_report(load_session(path), permutations=args.permutations)
    if args.json:
        _print(result.to_dict(), True)
    else:
        print(result.to_markdown())
        print(f"Raport zapisany w {report_path}")
    return 0


def cmd_notify(args: argparse.Namespace) -> int:
    """Ustaw powiadomienia na telefon i wyslij probne."""
    if args.off:
        settings_path().unlink(missing_ok=True)
        print("Powiadomienia wylaczone na tym komputerze.")
        return 0
    settings = load_settings() or create_settings(args.server)
    print("1. Zainstaluj na telefonie aplikacje ntfy (Google Play, App Store albo F-Droid).")
    print('2. W aplikacji nacisnij "+" i wpisz dokladnie ten temat:')
    print(f"\n     {settings.topic}\n")
    print("   Na Androidzie mozesz tez zeskanowac kod:")
    print(qr_terminal(settings.app_link))
    print("Temat dziala jak haslo: kto go zna, widzi powiadomienia. Nie publikuj go.")
    with PhoneNotifier(settings) as phone:
        phone.send("Grzybnia melduje się", "Powiadomienia działają. Tu odezwie się strażnik.")
    if phone.sent:
        print("Wyslalem probne powiadomienie. Od teraz straznik pisze przy kazdym pomiarze.")
        return 0
    print(f"Nie udalo sie wyslac: {phone.last_error}. Sprawdz internet i sprobuj ponownie.")
    return 1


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
    mapping = sonify.describe_mapping(cfg) | {"orkiestra": Orchestra.of_session(session).to_list()}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    midi = sonify.to_midi(notes, out / "grzyb.mid", cfg=cfg)
    wav = sonify.to_wav(notes, out / "grzyb.wav", cfg=cfg)
    (out / "mapowanie.json").write_text(
        json.dumps(mapping, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print(
        f"Nuty: {len(notes)}, dlugosc utworu: "
        f"{sonify.estimate_output_duration_s(session, cfg) / 60:.1f} min"
    )
    print(f"Zapisane: {midi}, {wav}")
    return 0


def cmd_film(args: argparse.Namespace) -> int:
    """Film MP4 z sesji: swiecaca grzybnia i jej muzyka."""
    film.ensure_libraries()
    out = Path(args.out or Path(args.session) / "koncert.mp4")
    seconds = film.make_film(args.session, out, max_s=args.max_s)
    print(f"Film: {out} ({seconds:.0f} s)")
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
        description="Mycelial Orchestra: granie z zywa grzybnia (akwizycja, analiza, AI, muzyka)",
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
        p.add_argument(
            "--fault",
            action="append",
            default=[],
            metavar="AWARIA",
            help="awaria w symulatorze, np. electrode:live2@1.5, drying@3, heat@2+1, "
            "disconnect@2+0.5 (godzina startu + czas trwania)",
        )

    def add_session_options(p: argparse.ArgumentParser) -> None:
        p.add_argument("--out", help="katalog sesji (domyslnie data/<polecenie>-<data>)")
        p.add_argument("--compress", action="store_true")
        p.add_argument(
            "--resume", action="store_true", help="dopisz do sesji z --out, jesli juz istnieje"
        )
        p.add_argument(
            "--notify", action="store_true", help="wysylaj powiadomienia takze z symulatora"
        )

    def add_panel_options(p: argparse.ArgumentParser, *, optional: bool = True) -> None:
        if optional:
            p.add_argument("--panel", action="store_true", help="pokaz pomiar w przegladarce")
        p.add_argument("--panel-port", type=int, default=DEFAULT_PORT)
        p.add_argument("--local", action="store_true", help="panel tylko na tym komputerze")
        p.add_argument("--no-browser", action="store_true", help="nie otwieraj przegladarki")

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
            help="ile razy szybciej plynie czas symulatora, np. 60 (tura w 20 s)",
        )

    def add_phrases_option(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--phrases", metavar="KATALOG", help="Twoje frazy (.wav, .mid, .json), z nich gra AI"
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
            help="ucz AI pod jedno pudelko, np. live1 (domyslnie: srednia z zywych)",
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
    add_session_options(p)
    add_panel_options(p)
    p.add_argument("--hours", type=float, default=48.0)
    p.set_defaults(func=cmd_listen)

    p = sub.add_parser("run", help="etapy 4-6: tury z rytmem i AI")
    add_config_options(p)
    add_device_options(p)
    add_sound_options(p)
    p.add_argument("--turns", type=int, default=36, help="tury na dzien")
    p.add_argument("--days", type=int, default=1)
    p.add_argument("--gap-hours", type=float, default=0.0, help="przerwa miedzy dniami")
    p.add_argument("--library", type=int, default=16, help="ile rytmow w bibliotece")
    add_phrases_option(p)
    p.add_argument("--silence-every", type=int, default=5)
    p.add_argument("--probe-every", type=int, default=7)
    add_session_options(p)
    add_panel_options(p)
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("play", help="granie na zywo: ty grasz, grzybnia odpowiada")
    add_config_options(p)
    add_device_options(p)
    add_sound_options(p)
    p.add_argument("--turns", type=int, help="ile tur (domyslnie az napiszesz `koniec`)")
    p.add_argument(
        "--input",
        choices=["auto", "mic", "midi", "keys"],
        default="auto",
        help="na czym grasz: mikrofon (gitara), pianino MIDI albo klawisz komputera",
    )
    p.add_argument("--midi-in", help="nazwa portu pianina (domyslnie pierwszy)")
    p.add_argument(
        "--rhythms",
        help="kolejka z listy zamiast grania, np. x..x..x.,ai,cisza albo nazwy fraz",
    )
    add_phrases_option(p)
    p.add_argument("--library", type=int, default=16, help="z ilu rytmow wybiera AI")
    add_session_options(p)
    p.set_defaults(func=cmd_play)

    def add_play_options(p: argparse.ArgumentParser) -> None:
        add_config_options(p)
        add_device_options(p)
        add_sound_options(p)
        add_session_options(p)
        p.add_argument("--turns", type=int, help="ile tur (domyslnie az klikniesz koniec)")
        add_phrases_option(p)
        p.add_argument("--library", type=int, default=16, help="z ilu rytmow wybiera program")

    p = sub.add_parser("panel", help="panel w przegladarce: wykresy, grzybnia, rytm z telefonu")
    add_play_options(p)
    add_panel_options(p, optional=False)
    p.set_defaults(func=cmd_panel)

    p = sub.add_parser("app", help="panel we wlasnym oknie programu, bez przegladarki")
    add_play_options(p)
    p.add_argument("--panel-port", type=int, default=DEFAULT_PORT)
    p.add_argument("--local", action="store_true", help="panel tylko na tym komputerze")
    p.add_argument(
        "--shortcut",
        action="store_true",
        help="nie otwieraj okna, tylko zrob na pulpicie skrot z pozostalymi opcjami (Windows)",
    )
    p.set_defaults(func=cmd_app, no_browser=True)

    p = sub.add_parser("phrase", help="co program slyszy w nagraniu gitary albo pianina")
    add_config_options(p)
    p.add_argument("files", nargs="+", metavar="PLIK", help="nagranie .wav, .mid albo .json")
    p.add_argument("--save", metavar="KATALOG", help="zapisz frazy do repertuaru dla AI")
    p.add_argument("--listen", metavar="KATALOG", help="zapisz WAV z tym, co uslyszal program")
    p.set_defaults(func=cmd_phrase)

    p = sub.add_parser("ear", help="grzybowe ucho: czy z odpowiedzi da sie odgadnac rytm")
    add_config_options(p)
    add_device_options(p)
    add_sound_options(p)
    add_session_options(p)
    add_panel_options(p)
    p.add_argument("--rounds", type=int, default=36, help="ile rund; w rundzie kazdy rytm raz")
    p.add_argument("--rhythms", help="wlasny zestaw, np. x.x.x.x.,xxxx.... (tyle samo uderzen)")
    p.add_argument("--session", help="tylko policz wynik z nagranej juz sesji")
    p.add_argument("--permutations", type=int, default=2000)
    p.set_defaults(func=cmd_ear)

    p = sub.add_parser("notify", help="ustaw powiadomienia straznika na telefon")
    p.add_argument("--server", default=DEFAULT_SERVER, help="wlasny serwer ntfy")
    p.add_argument("--off", action="store_true", help="wylacz powiadomienia")
    p.set_defaults(func=cmd_notify)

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

    p = sub.add_parser("film", help="film MP4 z sesji: swiecaca grzybnia i jej muzyka")
    p.add_argument("session")
    p.add_argument("--out", help="plik MP4 (domyslnie koncert.mp4 w katalogu sesji)")
    p.add_argument("--max-s", type=float, default=film.MAX_FILM_S, help="najdluzszy film (s)")
    p.set_defaults(func=cmd_film)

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
    words = list(sys.argv[1:] if argv is None else argv)
    args.argv = words[words.index(args.command) + 1 :]
    if not hasattr(args, "json"):
        args.json = False
    for stream in (sys.stdout, sys.stderr):  # stare konsole Windows nie znaja wszystkich znakow
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    try:
        return int(args.func(args))
    except KeyboardInterrupt:  # pragma: no cover - zalezy od uzytkownika
        print("\nPrzerwane przez uzytkownika.", file=sys.stderr)
        return 130
    except KeyError as exc:  # literowka w nazwie kanalu; str(KeyError) dodaje cudzyslow
        print(f"Blad: {exc.args[0] if exc.args else exc}", file=sys.stderr)
        return 1
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"Blad: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
