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
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from . import analysis
from .ai.selector import RhythmSelector, TurnPlan
from .config import ExperimentConfig, default_config
from .devices.base import Block, Device, concat_blocks
from .devices.simulator import SimulatedMycelium
from .live import JamFinished, LivePlayer
from .recording import SessionWriter, TurnRecord
from .rhythms import Rhythm, library

ProgressHook = Callable[[str, dict[str, Any]], None]


class SafetyError(RuntimeError):
    """Przekroczony limit bezpieczenstwa: eksperyment zostaje zatrzymany."""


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
    player
        Dzwiek na zywo. Z nim sygnal jest czytany malymi kawalkami.
    """

    def __init__(
        self,
        config: ExperimentConfig,
        device: Device,
        writer: SessionWriter | None = None,
        selector: RhythmSelector | None = None,
        *,
        progress: ProgressHook | None = None,
        max_temperature_c: float = 28.0,
        player: LivePlayer | None = None,
    ) -> None:
        self.config = config
        self.device = device
        self.writer = writer
        self.selector = selector
        self.progress = progress
        self.max_temperature_c = max_temperature_c
        self.player = player
        self.standardizer = OnlineStandardizer()
        self.outcomes: list[TurnOutcome] = []
        self.turn_index = 0
        self._stop_requested = False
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
        """Przeczytaj i od razu zapisz; przy graniu na zywo malymi kawalkami."""
        if self.player is None:
            block = self.device.read(n_samples)
            self._write(block)
            return block
        chunk = self._chunk_samples()
        parts: list[Block] = []
        done = 0
        while done < n_samples:
            part = self.device.read(min(chunk, n_samples - done))
            self._write(part)
            self.player.on_block(phase, part, done / part.sample_rate_hz)
            parts.append(part)
            done += part.n_samples
        return concat_blocks(parts)

    def _chunk_samples(self) -> int:
        seconds = self.player.chunk_s if self.player is not None else 1.0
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
        if plan_source is not None:
            quiet, _ = self._read_phase("baseline")
            self._guard_environment(quiet)
            plan, baseline = self._wait_for_plan(plan_source, quiet)
        elif plan is None:
            plan = (
                self.selector.next_turn()
                if self.selector is not None
                else TurnPlan(
                    index=self.turn_index,
                    rhythm=Rhythm.from_string("cisza", "." * self.config.stimulus.slots),
                    agent="none",
                    kind="silence",
                )
            )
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
            baseline, _ = self._read_phase("baseline")
            self._guard_environment(baseline)
        b_bounds = _bounds(baseline)

        event = self.device.stimulate(plan.rhythm, cfg.stimulus)
        if self.writer is not None:
            self.writer.write_event(event)
        if self.player is not None:
            self.player.on_rhythm(plan.rhythm)

        stim_block, s_bounds = self._read_phase("stimulus")
        listen, l_bounds = self._read_phase("listen")
        self._guard_environment(listen)
        if self.player is not None:
            self.player.on_response(listen)
        rest, r_bounds = self._read_phase("rest")

        rate = cfg.turn.sample_rate_hz
        metric = cfg.analysis.metric
        guard = int(round(cfg.analysis.guard_s * rate))
        guard = min(guard, max(0, listen.n_samples - 2))
        responses: dict[str, float] = {}
        responses_z: dict[str, float] = {}
        for i, ch in enumerate(cfg.channels):
            before = analysis.window_metric(baseline.samples[i], rate, metric, cfg.analysis)
            after = analysis.window_metric(listen.samples[i][guard:], rate, metric, cfg.analysis)
            value = float(after - before)
            responses[ch.name] = value
            self.standardizer.add(ch.name, value, is_silence=plan.rhythm.is_silence)
            responses_z[ch.name] = self.standardizer.z(ch.name, value)

        reward = self._reward(responses_z)

        record = TurnRecord(
            index=self.turn_index,
            day=day,
            rhythm_name=plan.rhythm.name,
            pattern=plan.rhythm.as_string(),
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
            for _ in range(n_turns):
                if self._stop_requested:
                    break
                out.append(self.run_turn(day=day))
        return out

    def play(
        self, plan_source: Callable[[], TurnPlan | None], *, max_turns: int | None = None
    ) -> list[TurnOutcome]:
        """Jam session: rytm kazdej tury podaje grajacy, az skonczy albo minie limit."""
        out: list[TurnOutcome] = []
        with _graceful_stop(self), contextlib.suppress(JamFinished):
            while not self._stop_requested and (max_turns is None or len(out) < max_turns):
                out.append(self.run_turn(plan_source=plan_source))
        return out

    def run_days(self, turns_per_day: int, days: int, *, gap_s: float = 0.0) -> list[TurnOutcome]:
        """Kilka dni pomiarow pod rzad, z przerwa miedzy dniami."""
        out: list[TurnOutcome] = []
        for day in range(1, days + 1):
            out.extend(self.run(turns_per_day, day=day))
            if self._stop_requested:
                break
            if day < days:
                self._idle(gap_s)
        return out

    def _idle(self, seconds: float) -> None:
        if seconds <= 0:
            return
        if isinstance(self.device, SimulatedMycelium) and not self.device.realtime:
            self.device.advance(seconds)
            return
        # Prawdziwy uklad nadaje bez przerwy. Gdybysmy go nie czytali, bufor
        # portu by sie przepelnil i nastepna tura zaczelaby sie od starych danych.
        self.listen_only(seconds)

    def listen_only(self, duration_s: float, *, chunk_s: float = 60.0) -> int:
        """Etap 2: nasluch bez bodzcow. Zwraca liczbe zapisanych probek."""
        rate = self.config.turn.sample_rate_hz
        remaining = int(round(duration_s * rate))
        chunk = max(1, int(round(chunk_s * rate)))
        written = 0
        with _graceful_stop(self):
            while remaining > 0 and not self._stop_requested:
                n = min(chunk, remaining)
                block = self._read_and_write("rest", n)
                self._guard_environment(block)
                written += block.n_samples
                remaining -= n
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
    with device, SessionWriter(out_dir, cfg, device=device.describe(), compress=compress) as w:
        runner = ExperimentRunner(cfg, device, w, selector, progress=progress)
        runner.run_days(turns_per_day, days, gap_s=3600.0 * 20)
        w.meta["runner_summary"] = runner.summary()
        w.meta["hidden_tuning"] = device.tuning_table()
    return out_dir


def iter_turn_plans(selector: RhythmSelector, n: int) -> Iterator[TurnPlan]:
    """Podglad kolejnych tur bez uruchamiania pomiaru (do wydruku planu)."""
    for _ in range(n):
        yield selector.next_turn()
