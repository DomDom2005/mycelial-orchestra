"""Przebieg eksperymentu: tury, bodzce, zapis i nauka w jednej petli.

Jedna tura wyglada tak::

    [cisza 5 min] [rytm 2 min] [sluchanie 10 min] [przerwa 3 min]
     ^ odniesienie  ^ wycinane   ^ stad liczymy      ^ zapis trwa
                      z analizy    odpowiedz

Po kazdej turze program liczy odpowiedz kazdego kanalu, przekazuje nagrode
agentowi AI i zapisuje wszystko na dysk. Dzieki temu przerwanie pomiaru w
dowolnym momencie nie niszczy zebranych danych.
"""

from __future__ import annotations

import contextlib
import signal as signal_module
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from . import analysis
from .ai.selector import RhythmSelector, TurnPlan
from .config import ExperimentConfig, default_config
from .devices.base import Block, Device, concat_blocks
from .devices.resilient import RecordingInterrupted, ResilientDevice
from .devices.simulator import SimulatedMycelium
from .listeners import Listener, Listeners
from .live import JamFinished
from .recording import SessionWriter, TurnRecord
from .rhythms import Rhythm, library

ProgressHook = Callable[[str, dict[str, Any]], None]


class SafetyError(RuntimeError):
    """Przekroczony limit bezpieczenstwa: eksperyment zostaje zatrzymany."""


class TurnSource(Protocol):
    """Kto wybiera rytmy kolejnych tur: `RhythmSelector` albo `EarSelector`."""

    def next_turn(self) -> TurnPlan: ...

    def observe(self, plan: TurnPlan, reward: float) -> None: ...

    def describe(self) -> dict[str, object]: ...


@dataclass(slots=True)
class OnlineStandardizer:
    """Standaryzacja odpowiedzi w locie, zanim zbierzemy cala sesje.

    Odniesieniem sa tury z cisza. Zanim bedzie ich dosc, uzywamy wszystkich
    dotad zmierzonych odpowiedzi tego kanalu.
    """

    min_reference: int = 3
    silence: dict[str, list[float]] = field(default_factory=dict)
    all_values: dict[str, list[float]] = field(default_factory=dict)

    def add(self, channel: str, value: float, *, is_silence: bool) -> None:
        if not np.isfinite(value):
            return
        self.all_values.setdefault(channel, []).append(float(value))
        if is_silence:
            self.silence.setdefault(channel, []).append(float(value))

    def z(self, channel: str, value: float) -> float:
        if not np.isfinite(value):
            return float("nan")
        ref = self.silence.get(channel, [])
        if len(ref) < self.min_reference:
            ref = self.all_values.get(channel, [])
        arr = np.asarray(ref, dtype=float)
        if arr.size < 2:
            return float("nan")
        mu = float(np.median(arr))
        sd = float(1.4826 * np.median(np.abs(arr - mu)))
        if sd <= 0:
            sd = float(np.std(arr))
        if sd <= 0:
            return 0.0
        return float((value - mu) / sd)


@dataclass(slots=True)
class TurnOutcome:
    """Wynik jednej tury, zwracany od razu po jej zakonczeniu."""

    plan: TurnPlan
    record: TurnRecord
    reward: float
    responses_z: dict[str, float]
    temperature_c: float
    humidity_pct: float
    dropped_samples: int


class ExperimentRunner:
    """Prowadzi eksperyment od pierwszej tury do ostatniej.

    Parametry
    ---------
    config
        Konfiguracja (kanaly, czasy, bodziec, AI).
    device
        Urzadzenie: symulator albo ESP32.
    writer
        Zapis sesji. Bez niego dane nie trafiaja na dysk.
    selector
        Wybor rytmow. Bez niego tury graja cisze (etap 2: samo sluchanie).
    listeners
        Dzwiek, panel, straznik i ucho. Jesli ktorys chce malych kawalkow
        sygnalu, faza jest czytana po kawalku.
    pause_when_hot
        Co robic po przekroczeniu temperatury. False: zakoncz eksperyment.
        True: przestan grac, zapisuj dalej i wroc do tur, gdy ostygnie.
    is_broken
        Mowi, czy kanal ma teraz awarie (np. odpadla elektroda). Takiego
        kanalu nie liczymy do nagrody, bo AI uczyloby sie szumu.
    """

    def __init__(
        self,
        config: ExperimentConfig,
        device: Device,
        writer: SessionWriter | None = None,
        selector: TurnSource | None = None,
        *,
        progress: ProgressHook | None = None,
        max_temperature_c: float = 28.0,
        listeners: Sequence[Listener] = (),
        pause_when_hot: bool = False,
        is_broken: Callable[[str], bool] = lambda channel: False,
    ) -> None:
        self.config = config
        self.device = device
        self.writer = writer
        self.selector = selector
        self.progress = progress
        self.max_temperature_c = max_temperature_c
        self.listeners = Listeners(listeners)
        self.pause_when_hot = pause_when_hot
        self.is_broken = is_broken
        if isinstance(device, ResilientDevice):
            device.should_stop = lambda: self._stop_requested
        self.standardizer = OnlineStandardizer()
        self.outcomes: list[TurnOutcome] = []
        self.turn_index = 0
        self._stop_requested = False
        self._restored: list[TurnRecord] = []
        #: rytm tury w toku; po przerwie w zapisie gramy go jeszcze raz
        self._plan_in_progress: TurnPlan | None = None
        self._check_timing()

    # -- kontrola spojnosci ------------------------------------------------
    def _check_timing(self) -> None:
        stim = self.config.stimulus
        pattern_s = stim.pattern_duration_s
        if pattern_s > self.config.turn.stimulus_s + 1e-6:
            raise ValueError(
                f"rytm trwa {pattern_s:.0f} s, a faza bodzca tylko "
                f"{self.config.turn.stimulus_s:.0f} s: skroc rytm albo wydluz faze"
            )

    def _emit(self, event: str, payload: dict[str, Any]) -> None:
        if self.progress is not None:
            self.progress(event, payload)

    # -- pomocnicze --------------------------------------------------------
    def _read_phase(self, phase: str) -> tuple[Block, tuple[float, float]]:
        start, stop = self.config.turn.window(phase)
        block = self._read_and_write(phase, max(1, stop - start))
        return block, _bounds(block)

    def _read_and_write(self, phase: str, n_samples: int) -> Block:
        """Przeczytaj i od razu zapisz; po kawalku, jesli ktos slucha na biezaco."""
        chunk = self._chunk_samples() if self.listeners.chunk_s is not None else n_samples
        parts: list[Block] = []
        done = 0
        while done < n_samples:
            with self._gap_goes_to_disk():
                part = self.device.read(min(chunk, n_samples - done))
            self._write(part)
            self.listeners.on_block(phase, part, done / part.sample_rate_hz)
            parts.append(part)
            done += part.n_samples
        return concat_blocks(parts)

    @contextlib.contextmanager
    def _gap_goes_to_disk(self) -> Iterator[None]:
        """Przerwa w lacznosci ma zostac w zapisie jako braki, zanim zajmie sie nia petla."""
        try:
            yield
        except RecordingInterrupted as stop:
            if stop.gap.n_samples:
                self._write(stop.gap)
            if self.writer is not None:
                self.writer.write_event(
                    {
                        "type": "interruption",
                        "t_s": stop.gap.t0_s,
                        "duration_s": stop.gap.n_samples / stop.gap.sample_rate_hz,
                        "reason": stop.reason,
                    }
                )
            self.listeners.on_interruption(stop.gap, stop.reason)
            raise

    def _chunk_samples(self) -> int:
        seconds = self.listeners.chunk_s if self.listeners.chunk_s is not None else 1.0
        return max(1, int(round(seconds * self.config.turn.sample_rate_hz)))

    def _wait_for_plan(
        self, source: Callable[[], TurnPlan | None], baseline: Block
    ) -> tuple[TurnPlan, Block]:
        """Czekaj na rytm od grajacego, nie przerywajac zapisu.

        Zwraca plan i odniesienie: ostatnie probki ciszy tuz przed rytmem, tyle
        samo co w zwyklej turze.
        """
        keep = baseline.n_samples
        while (plan := source()) is None:
            if self._stop_requested:
                raise JamFinished
            self.listeners.on_waiting()
            extra = self._read_and_write("baseline", self._chunk_samples())
            self._guard_environment(extra)
            baseline = concat_blocks([baseline, extra]).tail(keep)
        return plan, baseline

    def _guard_environment(self, block: Block) -> None:
        temp = block.temperature_c
        if np.isfinite(temp) and temp > self.max_temperature_c:
            raise SafetyError(
                f"temperatura podloza {temp:.1f}°C przekroczyla limit "
                f"{self.max_temperature_c:.1f}°C: przerywam, zeby nie uszkodzic grzybni"
            )

    def _next_plan(self) -> TurnPlan:
        if self.selector is not None:
            return self.selector.next_turn()
        return TurnPlan(
            index=self.turn_index,
            rhythm=Rhythm.from_string("cisza", "." * self.config.stimulus.slots),
            agent="none",
            kind="silence",
        )

    # -- jedna tura --------------------------------------------------------
    def run_turn(
        self,
        plan: TurnPlan | None = None,
        *,
        day: int = 1,
        plan_source: Callable[[], TurnPlan | None] | None = None,
    ) -> TurnOutcome:
        """Przeprowadz jedna ture i zwroc jej wynik.

        `plan_source` sluzy do grania na zywo: pytamy go w fazie ciszy, az poda
        rytm. `None` znaczy, ze grajacy jeszcze sie zastanawia.
        """
        cfg = self.config
        self._plan_in_progress = plan
        if plan_source is not None:
            self.listeners.on_turn_start(self.turn_index, None)
            quiet, _ = self._read_phase("baseline")
            self._guard_environment(quiet)
            plan, baseline = self._wait_for_plan(plan_source, quiet)
        elif plan is None:
            plan = self._next_plan()
        self._plan_in_progress = plan
        self._emit(
            "turn_start",
            {
                "index": self.turn_index,
                "rhythm": plan.rhythm.name,
                "agent": plan.agent,
                "kind": plan.kind,
            },
        )

        if plan_source is None:
            self.listeners.on_turn_start(self.turn_index, plan)
            baseline, _ = self._read_phase("baseline")
            self._guard_environment(baseline)
        b_bounds = _bounds(baseline)

        with self._gap_goes_to_disk():
            event = self.device.stimulate(plan.rhythm, cfg.stimulus)
        if self.writer is not None:
            self.writer.write_event(event)
        self.listeners.on_rhythm(plan)

        stim_block, s_bounds = self._read_phase("stimulus")
        listen, l_bounds = self._read_phase("listen")
        self._guard_environment(listen)
        self.listeners.on_response(listen, plan.rhythm)
        rest, r_bounds = self._read_phase("rest")

        rate = cfg.turn.sample_rate_hz
        metric = cfg.analysis.metric
        guard = int(round(cfg.analysis.guard_s * rate))
        guard = min(guard, max(0, listen.n_samples - 2))
        responses: dict[str, float] = {}
        for i, ch in enumerate(cfg.channels):
            before = analysis.window_metric(baseline.samples[i], rate, metric, cfg.analysis)
            after = analysis.window_metric(listen.samples[i][guard:], rate, metric, cfg.analysis)
            value = float(after - before)
            responses[ch.name] = value
        ignored = [ch.name for ch in cfg.channels if self.is_broken(ch.name)]
        responses_z = self._standardize(responses, ignored, plan)
        reward = self._reward(responses_z)

        record = TurnRecord(
            index=self.turn_index,
            day=day,
            rhythm_name=plan.rhythm.name,
            pattern=plan.rhythm.as_string(),
            levels=event.levels,
            tones=event.tones,
            agent=plan.agent,
            stimulus_mode=cfg.stimulus.mode,
            amplitude_v=event.amplitude_v,
            t_start_s=b_bounds[0],
            t_end_s=r_bounds[1],
            phase_bounds_s={
                "baseline": [b_bounds[0], b_bounds[1]],
                "stimulus": [s_bounds[0], s_bounds[1]],
                "listen": [l_bounds[0], l_bounds[1]],
                "rest": [r_bounds[0], r_bounds[1]],
            },
            responses=responses,
            ignored=ignored,
            temperature_c=float(listen.temperature_c),
            humidity_pct=float(listen.humidity_pct),
        )
        if self.writer is not None:
            self.writer.write_turn(record)
        if self.selector is not None:
            self.selector.observe(plan, reward)

        outcome = TurnOutcome(
            plan=plan,
            record=record,
            reward=reward,
            responses_z=responses_z,
            temperature_c=float(listen.temperature_c),
            humidity_pct=float(listen.humidity_pct),
            dropped_samples=sum(b.dropped for b in (baseline, stim_block, listen, rest)),
        )
        self.outcomes.append(outcome)
        self.turn_index += 1
        self._plan_in_progress = None
        self.listeners.on_turn_end(outcome, baseline, listen)
        self._emit(
            "turn_end",
            {
                "index": record.index,
                "rhythm": plan.rhythm.name,
                "agent": plan.agent,
                "reward": reward,
                "temperature_c": outcome.temperature_c,
            },
        )
        return outcome

    def _standardize(
        self, responses: Mapping[str, float], ignored: Sequence[str], plan: TurnPlan
    ) -> dict[str, float]:
        """Odpowiedzi w odchyleniach od ciszy; kanaly z awaria daja NaN."""
        out = dict.fromkeys(responses, float("nan"))
        for name, value in responses.items():
            if name not in ignored:
                self.standardizer.add(name, value, is_silence=plan.rhythm.is_silence)
                out[name] = self.standardizer.z(name, value)
        return out

    def _reward(self, responses_z: dict[str, float]) -> float:
        """Nagroda dla agenta: z-score jednego pudelka albo zbiorczo z grupy."""
        cfg = self.config
        if cfg.ai.reward_channel:
            value = responses_z.get(cfg.ai.reward_channel)
            if value is None:
                raise ValueError(
                    f"ai.reward_channel wskazuje kanal {cfg.ai.reward_channel!r}, "
                    "ktorego nie ma w konfiguracji"
                )
            return float(value) if np.isfinite(value) else 0.0
        values = [
            responses_z[c.name]
            for c in cfg.live_channels
            if np.isfinite(responses_z.get(c.name, float("nan")))
        ]
        if not values:
            return 0.0
        if cfg.ai.reward == "median":
            return float(np.median(values))
        if cfg.ai.reward == "max":
            return float(np.max(values))
        return float(np.mean(values))

    def _write(self, block: Block) -> None:
        if self.writer is not None:
            self.writer.write_block(block)

    # -- wiele tur ---------------------------------------------------------
    def run(self, n_turns: int, *, day: int = 1) -> list[TurnOutcome]:
        """Przeprowadz `n_turns` tur. Ctrl+C konczy biezaca ture i zatrzymuje reszte."""
        if n_turns < 0:
            raise ValueError("liczba tur nie moze byc ujemna")
        out: list[TurnOutcome] = []
        with _graceful_stop(self):
            while len(out) < n_turns and not self._stop_requested:
                outcome = self._attempt_turn(day=day)
                if outcome is not None:
                    out.append(outcome)
        return out

    def play(
        self,
        plan_source: Callable[[], TurnPlan | None],
        *,
        day: int = 1,
        max_turns: int | None = None,
    ) -> list[TurnOutcome]:
        """Jam session: rytm kazdej tury podaje grajacy, az skonczy albo minie limit."""
        out: list[TurnOutcome] = []
        with _graceful_stop(self), contextlib.suppress(JamFinished):
            while not self._stop_requested and (max_turns is None or len(out) < max_turns):
                outcome = self._attempt_turn(day=day, plan_source=plan_source)
                if outcome is not None:
                    out.append(outcome)
        return out

    def _attempt_turn(
        self, *, day: int, plan_source: Callable[[], TurnPlan | None] | None = None
    ) -> TurnOutcome | None:
        """Jedna proba tury. None = tura przepadla i trzeba ja powtorzyc.

        Tura z dziura w srodku nie nadaje sie do porownan, wiec po przerwie w
        zapisie gramy ten sam rytm od poczatku.
        """
        plan = self._plan_in_progress
        try:
            if plan is not None:
                return self.run_turn(plan, day=day)
            return self.run_turn(day=day, plan_source=plan_source)
        except RecordingInterrupted:
            return None
        except SafetyError:
            if not self.pause_when_hot:
                raise
            self._cool_down()
            return None

    def _cool_down(self) -> None:
        """Zapisuj bez bodzcow, az podloze ostygnie o stopien ponizej limitu."""
        with contextlib.suppress(RecordingInterrupted), self._gap_goes_to_disk():
            self.device.silence()
        while not self._stop_requested:
            try:
                block = self._read_and_write("rest", self._chunk_samples())
            except RecordingInterrupted:
                continue
            if not block.temperature_c > self.max_temperature_c - 1.0:
                return

    def run_days(self, turns_per_day: int, days: int, *, gap_s: float = 0.0) -> list[TurnOutcome]:
        """Kilka dni pomiarow pod rzad, z przerwa miedzy dniami.

        Po `restore` zaczyna tam, gdzie poprzedni zapis sie urwal.
        """
        out: list[TurnOutcome] = []
        done = Counter(t.day for t in self._restored)
        waited_s = 0.0
        if self._restored and isinstance(self.device, ResilientDevice):
            waited_s = max(0.0, self.device.clock_s - self._restored[-1].t_end_s)
        for day in range(1, days + 1):
            left = turns_per_day - done[day]
            if left > 0:
                out.extend(self.run(left, day=day))
                waited_s = 0.0
            if self._stop_requested:
                break
            if day < days and done[day + 1] == 0:
                self._idle(gap_s - waited_s)
        return out

    def restore(self, turns: Sequence[TurnRecord], *, planned: bool = True) -> None:
        """Odtworz stan po wczesniejszych turach tej samej sesji.

        Wybor rytmow jest powtarzalny, wiec wystarczy przejsc te same tury
        jeszcze raz: AI i losowanie trafia dokladnie w miejsce, w ktorym byly.
        Przy jam session (`planned=False`) rytmy podawal czlowiek, wiec
        bierzemy je z zapisu.
        """
        for turn in turns:
            if planned:
                plan = self._next_plan()
            else:
                rhythm = Rhythm.from_string(turn.rhythm_name, turn.pattern, turn.levels, turn.tones)
                kind = "silence" if rhythm.is_silence else "human"
                plan = TurnPlan(index=turn.index, rhythm=rhythm, agent=turn.agent, kind=kind)
            if plan.rhythm.as_string() != turn.pattern:
                raise ValueError(
                    f"tura {turn.index} grala {turn.pattern}, a z tymi ustawieniami wypada "
                    f"{plan.rhythm.as_string()}: wznow sesje z tymi samymi opcjami co poprzednio"
                )
            responses_z = self._standardize(turn.responses, turn.ignored, plan)
            if self.selector is not None:
                self.selector.observe(plan, self._reward(responses_z))
            self.turn_index = turn.index + 1
        self._restored = list(turns)

    def _idle(self, seconds: float) -> None:
        # Prawdziwy uklad nadaje bez przerwy. Gdybysmy go nie czytali, bufor
        # portu by sie przepelnil i nastepna tura zaczelaby sie od starych danych.
        if seconds > 0 and not self.device.fast_forward(seconds):
            self.listen_only(seconds)

    def listen_only(self, duration_s: float, *, chunk_s: float = 60.0) -> int:
        """Etap 2: nasluch bez bodzcow. Zwraca liczbe zapisanych probek.

        Przerwa w lacznosci liczy sie do czasu nasluchu, ale nie do probek.
        """
        rate = self.config.turn.sample_rate_hz
        remaining = int(round(duration_s * rate))
        chunk = max(1, int(round(chunk_s * rate)))
        written = 0
        with _graceful_stop(self):
            while remaining > 0 and not self._stop_requested:
                try:
                    block = self._read_and_write("rest", min(chunk, remaining))
                except RecordingInterrupted as stop:
                    remaining -= stop.gap.n_samples
                    continue
                if not self.pause_when_hot:
                    self._guard_environment(block)
                written += block.n_samples
                remaining -= block.n_samples
                self._emit("listen_progress", {"written": written, "remaining": remaining})
        return written

    def request_stop(self) -> None:
        self._stop_requested = True

    # -- podsumowanie ------------------------------------------------------
    def summary(self) -> dict[str, Any]:
        rewards = np.array([o.reward for o in self.outcomes], dtype=float)
        by_kind: dict[str, list[float]] = {}
        for o in self.outcomes:
            by_kind.setdefault(o.plan.kind, []).append(o.reward)
        out: dict[str, Any] = {
            "tury": len(self.outcomes),
            "srednia_nagroda": float(np.nanmean(rewards)) if rewards.size else float("nan"),
            "nagroda_wg_rodzaju": {k: float(np.nanmean(v)) for k, v in by_kind.items() if v},
            "zgubione_probki": int(sum(o.dropped_samples for o in self.outcomes)),
        }
        if self.selector is not None:
            out["selektor"] = self.selector.describe()
        return out


def _bounds(block: Block) -> tuple[float, float]:
    return block.t0_s, block.t0_s + block.n_samples / block.sample_rate_hz


class _graceful_stop:
    """Ctrl+C konczy biezaca ture zamiast przerywac zapis w polowie."""

    def __init__(self, runner: ExperimentRunner) -> None:
        self.runner = runner
        self._previous: Any = None

    def __enter__(self) -> _graceful_stop:
        try:
            self._previous = signal_module.signal(signal_module.SIGINT, self._handle)
        except ValueError:  # pragma: no cover - np. w watku pobocznym
            self._previous = None
        return self

    def _handle(self, *_: object) -> None:  # pragma: no cover - zalezy od uzytkownika
        self.runner.request_stop()

    def __exit__(self, *exc: object) -> None:
        if self._previous is not None:
            with contextlib.suppress(ValueError):  # poza watkiem glownym sie nie da
                signal_module.signal(signal_module.SIGINT, self._previous)


# ------------------------------------------------------------- skroty -----
def simulate_experiment(
    out_dir: str | Path,
    *,
    turns_per_day: int = 12,
    days: int = 2,
    config: ExperimentConfig | None = None,
    seed: int = 20270117,
    response_strength: float = 1.0,
    library_size: int = 12,
    progress: ProgressHook | None = None,
    compress: bool = False,
) -> Path:
    """Przeprowadz caly eksperyment na symulatorze i zapisz sesje.

    To jest sciezka, ktora musi dzialac bez zadnego sprzetu: uzywaja jej
    testy, CI i polecenie `myco demo`.
    """
    cfg = config or default_config()
    out_dir = Path(out_dir)
    device = SimulatedMycelium(cfg, seed=seed, response_strength=response_strength)
    selector = RhythmSelector(
        library(size=library_size, seed=seed, slots=cfg.stimulus.slots), cfg.ai
    )
    with (
        device,
        SessionWriter(
            out_dir, cfg, device=device.describe(), compress=compress, overwrite=True
        ) as w,
    ):
        runner = ExperimentRunner(cfg, device, w, selector, progress=progress)
        runner.run_days(turns_per_day, days, gap_s=3600.0 * 20)
        w.meta["runner_summary"] = runner.summary()
        w.meta["hidden_tuning"] = device.tuning_table()
    return out_dir


def iter_turn_plans(selector: RhythmSelector, n: int) -> Iterator[TurnPlan]:
    """Podglad kolejnych tur bez uruchamiania pomiaru (do wydruku planu)."""
    for _ in range(n):
        yield selector.next_turn()
