"""Analiza sygnalu: odszumianie, wykrywanie skokow i ocena odpowiedzi na rytm.

Kolejnosc jest zawsze taka sama:

1. uzupelnienie brakow (NaN) i usuniecie powolnego dryfu,
2. policzenie aktywnosci w oknie przed bodzcem i po nim,
3. odpowiedz tury = (aktywnosc po) - (aktywnosc przed), w jednostkach
   odchylenia standardowego z tur bez bodzca (czyli z "ciszy"),
4. porownanie grup: zywa grzybnia kontra zabita grzybnia i samo podloze.

Faza bodzca jest zawsze wycinana z analizy, bo impulsy zostawiaja artefakt
elektryczny widoczny takze w kontrolach.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np
from scipy import ndimage, signal

from . import stats as mstats
from .config import AnalysisConfig, Group
from .recording import Session, TurnRecord

Metric = Literal["activity", "spike_rate", "spike_amplitude", "range"]
METRICS: tuple[Metric, ...] = ("activity", "spike_rate", "spike_amplitude", "range")


# ---------------------------------------------------------------- sygnal ---
def fill_gaps(x: np.ndarray, *, max_gap: int = 30) -> np.ndarray:
    """Uzupelnij braki (NaN) liniowo; dluzsze dziury zostaw jako NaN."""
    x = np.asarray(x, dtype=float)
    out = x.copy()
    nans = np.isnan(out)
    if not nans.any() or nans.all():
        return out
    idx = np.arange(out.size)
    out[nans] = np.interp(idx[nans], idx[~nans], out[~nans])
    # przywroc dziury dluzsze niz max_gap
    labels, n = ndimage.label(nans)
    for i in range(1, n + 1):
        where = np.flatnonzero(labels == i)
        if where.size > max_gap:
            out[where] = np.nan
    return out


def detrend(x: np.ndarray, sample_rate_hz: float, window_s: float = 600.0) -> np.ndarray:
    """Usun powolny dryf: odejmij mediane ruchoma w oknie `window_s`."""
    x = fill_gaps(np.asarray(x, dtype=float))
    if x.size == 0:
        return x
    width = max(3, int(round(window_s * sample_rate_hz)) | 1)
    if width >= x.size:
        return x - np.nanmedian(x)
    baseline = ndimage.median_filter(
        np.nan_to_num(x, nan=np.nanmedian(x)), size=width, mode="nearest"
    )
    return x - baseline


def lowpass(x: np.ndarray, sample_rate_hz: float, cutoff_hz: float = 0.05) -> np.ndarray:
    """Filtr dolnoprzepustowy: zostawia powolne zmiany, tnie szum przetwornika."""
    x = fill_gaps(np.asarray(x, dtype=float))
    nyq = sample_rate_hz / 2.0
    if cutoff_hz >= nyq or x.size < 27:
        return x
    sos = signal.butter(2, cutoff_hz / nyq, btype="low", output="sos")
    clean = np.nan_to_num(x, nan=float(np.nanmedian(x)) if np.isfinite(x).any() else 0.0)
    return signal.sosfiltfilt(sos, clean)


@dataclass(frozen=True, slots=True)
class Spike:
    """Jeden skok napiecia."""

    start_idx: int
    peak_idx: int
    end_idx: int
    amplitude_v: float
    duration_s: float
    polarity: int


def find_spikes(
    x: np.ndarray,
    sample_rate_hz: float,
    *,
    threshold_sigma: float = 3.0,
    min_duration_s: float = 20.0,
    detrend_window_s: float = 600.0,
) -> list[Spike]:
    """Znajdz skoki: wychylenia ponad `threshold_sigma` trwajace dosc dlugo.

    Prog liczymy z odchylenia bezwzglednego od mediany (MAD), odpornego na
    same skoki, a nie z odchylenia standardowego calego sygnalu.
    """
    y = detrend(x, sample_rate_hz, detrend_window_s)
    y = lowpass(y, sample_rate_hz, cutoff_hz=min(0.1, sample_rate_hz / 4))
    if y.size == 0 or not np.isfinite(y).any():
        return []
    mad = float(np.nanmedian(np.abs(y - np.nanmedian(y))))
    sigma = 1.4826 * mad
    if sigma <= 0:
        return []
    threshold = threshold_sigma * sigma
    min_len = max(1, int(round(min_duration_s * sample_rate_hz)))

    spikes: list[Spike] = []
    for polarity in (1, -1):
        mask = (polarity * y) > threshold
        labels, n = ndimage.label(mask)
        for i in range(1, n + 1):
            where = np.flatnonzero(labels == i)
            if where.size < min_len:
                continue
            seg = polarity * y[where]
            peak = int(where[int(np.argmax(seg))])
            spikes.append(
                Spike(
                    start_idx=int(where[0]),
                    peak_idx=peak,
                    end_idx=int(where[-1]),
                    amplitude_v=float(polarity * y[peak]),
                    duration_s=float(where.size / sample_rate_hz),
                    polarity=polarity,
                )
            )
    spikes.sort(key=lambda s: s.start_idx)
    return spikes


def activity(x: np.ndarray, sample_rate_hz: float, detrend_window_s: float = 600.0) -> float:
    """Aktywnosc: srednia bezwzgledna zmiana napiecia, w mV na minute."""
    y = detrend(x, sample_rate_hz, detrend_window_s)
    if y.size < 2 or not np.isfinite(y).any():
        return float("nan")
    diffs = np.abs(np.diff(y))
    diffs = diffs[np.isfinite(diffs)]
    if diffs.size == 0:
        return float("nan")
    return float(np.mean(diffs) * 1000.0 * 60.0 * sample_rate_hz)


def signal_range(x: np.ndarray, sample_rate_hz: float, detrend_window_s: float = 600.0) -> float:
    """Rozpietosc sygnalu po odjeciu dryfu, w mV (percentyl 95 minus 5)."""
    y = detrend(x, sample_rate_hz, detrend_window_s)
    y = y[np.isfinite(y)]
    if y.size < 3:
        return float("nan")
    return float((np.quantile(y, 0.95) - np.quantile(y, 0.05)) * 1000.0)


def window_metric(
    x: np.ndarray,
    sample_rate_hz: float,
    metric: Metric = "activity",
    cfg: AnalysisConfig | None = None,
) -> float:
    """Policz wybrana metryke w oknie sygnalu."""
    cfg = cfg or AnalysisConfig()
    if metric == "activity":
        return activity(x, sample_rate_hz, cfg.detrend_window_s)
    if metric == "range":
        return signal_range(x, sample_rate_hz, cfg.detrend_window_s)
    spikes = find_spikes(
        x,
        sample_rate_hz,
        threshold_sigma=cfg.spike_threshold_sigma,
        min_duration_s=cfg.min_spike_duration_s,
        detrend_window_s=cfg.detrend_window_s,
    )
    minutes = x.size / sample_rate_hz / 60.0
    if metric == "spike_rate":
        return float(len(spikes) / minutes) if minutes > 0 else float("nan")
    if metric == "spike_amplitude":
        if not spikes:
            return 0.0
        return float(np.sum([abs(s.amplitude_v) for s in spikes]) * 1000.0)
    raise ValueError(f"nieznana metryka: {metric!r}")


# ------------------------------------------------------------ odpowiedzi ---
@dataclass(slots=True)
class TurnResponse:
    """Odpowiedz jednego kanalu w jednej turze."""

    turn_index: int
    day: int
    channel: str
    group: Group
    rhythm_name: str
    pattern: str
    agent: str
    before: float
    after: float
    response: float
    z_score: float = float("nan")
    temperature_c: float = float("nan")
    humidity_pct: float = float("nan")
    n_samples: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "tura": self.turn_index,
            "dzien": self.day,
            "kanal": self.channel,
            "grupa": self.group,
            "rytm": self.rhythm_name,
            "wzor": self.pattern,
            "agent": self.agent,
            "przed": self.before,
            "po": self.after,
            "odpowiedz": self.response,
            "z": self.z_score,
            "temperatura_c": self.temperature_c,
            "wilgotnosc_pct": self.humidity_pct,
        }


@dataclass(slots=True)
class ResponseTable:
    """Wszystkie odpowiedzi w sesji plus pomocnicze wybory."""

    rows: list[TurnResponse] = field(default_factory=list)
    metric: Metric = "activity"

    def __len__(self) -> int:
        return len(self.rows)

    def __iter__(self) -> Iterable[TurnResponse]:
        return iter(self.rows)

    def select(
        self,
        *,
        group: Group | None = None,
        channel: str | None = None,
        agent: str | None = None,
        day: int | None = None,
        rhythm: str | None = None,
        exclude_silence: bool = False,
    ) -> list[TurnResponse]:
        out = self.rows
        if group is not None:
            out = [r for r in out if r.group == group]
        if channel is not None:
            out = [r for r in out if r.channel == channel]
        if agent is not None:
            out = [r for r in out if r.agent == agent]
        if day is not None:
            out = [r for r in out if r.day == day]
        if rhythm is not None:
            out = [r for r in out if r.rhythm_name == rhythm]
        if exclude_silence:
            out = [r for r in out if set(r.pattern) != {"."}]
        return list(out)

    def values(self, key: str = "z_score", **filters: Any) -> np.ndarray:
        rows = self.select(**filters)
        return np.array([getattr(r, key) for r in rows], dtype=float)

    def channels(self) -> tuple[str, ...]:
        seen: list[str] = []
        for r in self.rows:
            if r.channel not in seen:
                seen.append(r.channel)
        return tuple(seen)

    def groups(self) -> tuple[Group, ...]:
        seen: list[Group] = []
        for r in self.rows:
            if r.group not in seen:
                seen.append(r.group)
        return tuple(seen)

    def to_records(self) -> list[dict[str, Any]]:
        return [r.to_dict() for r in self.rows]


def response_table(
    session: Session,
    *,
    metric: Metric | None = None,
    cfg: AnalysisConfig | None = None,
) -> ResponseTable:
    """Policz odpowiedz kazdego kanalu w kazdej turze sesji."""
    cfg = cfg or session.config.analysis
    metric = metric or cfg.metric  # type: ignore[assignment]
    rate = session.sample_rate_hz
    table = ResponseTable(metric=metric)  # type: ignore[arg-type]

    for turn in session.turns:
        for name in session.channel_names:
            before_t, before = _phase(session, turn, "baseline", name)
            after_t, after = _phase(session, turn, "listen", name, guard_s=cfg.guard_s)
            if before.size == 0 or after.size == 0:
                continue
            m_before = window_metric(before, rate, metric, cfg)  # type: ignore[arg-type]
            m_after = window_metric(after, rate, metric, cfg)  # type: ignore[arg-type]
            table.rows.append(
                TurnResponse(
                    turn_index=turn.index,
                    day=turn.day,
                    channel=name,
                    group=session.group_of(name),  # type: ignore[arg-type]
                    rhythm_name=turn.rhythm_name,
                    pattern=turn.pattern,
                    agent=turn.agent,
                    before=m_before,
                    after=m_after,
                    response=float(m_after - m_before),
                    temperature_c=turn.temperature_c,
                    humidity_pct=turn.humidity_pct,
                    n_samples=int(before.size + after.size),
                )
            )
            del before_t, after_t
    _add_z_scores(table)
    return table


def _phase(
    session: Session,
    turn: TurnRecord,
    phase: str,
    channel: str,
    *,
    guard_s: float = 0.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Wytnij faze tury dla jednego kanalu.

    `guard_s` pomija poczatek okna. Uzywamy tego dla fazy sluchania, bo zaraz
    po impulsach w sygnale siedzi jeszcze artefakt elektryczny, widoczny takze
    w kontrolach; bez tego porownanie grup mierzy elektronike, a nie grzybnie.
    """
    bounds = turn.phase_bounds_s.get(phase)
    if bounds is None:
        return np.zeros(0), np.zeros(0)
    start = float(bounds[0]) + max(0.0, guard_s)
    mask = (session.times_s >= start) & (session.times_s < float(bounds[1]))
    idx = session.channel_names.index(channel)
    return session.times_s[mask], session.signals[idx][mask]


#: Ile tur z cisza wazy tyle, co wszystkie pozostale tury razem.
SILENCE_PRIOR = 3


def _spread(values: np.ndarray) -> float:
    """Odchylenie standardowe; pojedynczy skok elektrody nie moze go rozdmuchac."""
    if values.size < 2:
        return 0.0
    if values.size >= 8:
        middle = float(np.median(values))
        mad = float(1.4826 * np.median(np.abs(values - middle)))
        if mad > 0:
            values = np.clip(values, middle - 5 * mad, middle + 5 * mad)
    return float(np.std(values, ddof=1))


def silence_reference(silence: Sequence[float], everything: Sequence[float]) -> tuple[float, float]:
    """Srodek i rozrzut, wzgledem ktorych oceniamy odpowiedzi jednego kanalu.

    Punktem odniesienia sa tury z cisza. Trzy takie tury moga jednak przypadkiem
    wypasc prawie tak samo, a wtedy zwykla odpowiedz wygladalaby na ogromna.
    Dlatego na poczatku liczy sie tez rozrzut wszystkich tur (`everything`,
    lacznie z cisza), a z kazda kolejna cisza jego waga maleje. Gdy danych jest
    za malo, srodek i rozrzut to NaN.
    """
    every = np.asarray(everything, dtype=float)
    every = every[np.isfinite(every)]
    if every.size < 2:
        return float("nan"), float("nan")
    quiet = np.asarray(silence, dtype=float)
    quiet = quiet[np.isfinite(quiet)]
    weight = quiet.size / (quiet.size + SILENCE_PRIOR)
    middle = float(np.median(every))
    spread = _spread(every)
    if quiet.size:
        middle += weight * (float(np.median(quiet)) - middle)
    if quiet.size > 1:
        spread = float(np.sqrt((1 - weight) * spread**2 + weight * _spread(quiet) ** 2))
    return middle, spread


def _add_z_scores(table: ResponseTable) -> None:
    """Standaryzuj odpowiedzi w obrebie kanalu, uzywajac tur z cisza jako odniesienia."""
    for channel in table.channels():
        rows = [r for r in table.rows if r.channel == channel]
        silence = [r.response for r in rows if set(r.pattern) == {"."}]
        middle, spread = silence_reference(silence, [r.response for r in rows])
        if not np.isfinite(middle):
            continue
        for r in rows:
            if np.isfinite(r.response):
                r.z_score = float((r.response - middle) / (spread or 1.0))
            else:
                r.z_score = float("nan")


# -------------------------------------------------------- porownania grup ---
@dataclass(slots=True)
class GroupComparison:
    """Wynik etapu 4: czy zywa grzybnia odpowiada inaczej niz kontrole."""

    metric: str
    per_group: dict[str, dict[str, float]]
    tests: list[mstats.TestResult]
    significant_after_correction: dict[str, bool]
    n_turns: int

    def verdict(self, alpha: float = 0.05) -> str:
        live_vs = [t for t in self.tests if t.name.startswith("live vs ")]
        if not live_vs:
            return "brak danych do porownania"
        wins = [
            t
            for t in live_vs
            if self.significant_after_correction.get(t.name, False) and t.difference > 0
        ]
        if len(wins) == len(live_vs) and wins:
            return "poziom 2 osiagniety: zywa grzybnia odpowiada mocniej niz kazda kontrola"
        if wins:
            names = ", ".join(t.name for t in wins)
            return f"czesciowo: roznica tylko wobec czesci kontroli ({names})"
        return "poziom 2 nieosiagniety: nie widac roznicy miedzy zywa grzybnia a kontrolami"

    def to_dict(self) -> dict[str, Any]:
        return {
            "metryka": self.metric,
            "tury": self.n_turns,
            "grupy": self.per_group,
            "testy": [t.to_dict() for t in self.tests],
            "istotne_po_poprawce": self.significant_after_correction,
            "werdykt": self.verdict(),
        }


def compare_groups(
    table: ResponseTable,
    *,
    cfg: AnalysisConfig | None = None,
    key: str = "z_score",
    exclude_silence: bool = True,
) -> GroupComparison:
    """Porownaj grupe `live` z kazda kontrola (test permutacyjny + poprawka BH)."""
    cfg = cfg or AnalysisConfig()
    per_group: dict[str, dict[str, float]] = {}
    for group in table.groups():
        vals = table.values(key, group=group, exclude_silence=exclude_silence)
        vals = vals[np.isfinite(vals)]
        per_group[group] = {
            "n": float(vals.size),
            "srednia": float(vals.mean()) if vals.size else float("nan"),
            "mediana": float(np.median(vals)) if vals.size else float("nan"),
            "odchylenie": float(vals.std(ddof=1)) if vals.size > 1 else float("nan"),
        }

    live = table.values(key, group="live", exclude_silence=exclude_silence)
    tests: list[mstats.TestResult] = []
    for group in table.groups():
        if group == "live":
            continue
        other = table.values(key, group=group, exclude_silence=exclude_silence)
        tests.append(
            mstats.compare(
                live,
                other,
                name=f"live vs {group}",
                n_permutations=cfg.permutations,
                seed=cfg.random_seed,
            )
        )

    # dodatkowo: czy w samej grupie live rytm zmienia cos wzgledem ciszy
    live_rhythm = table.values(key, group="live", exclude_silence=True)
    live_silence = np.array(
        [r.z_score for r in table.select(group="live") if set(r.pattern) == {"."}], dtype=float
    )
    if live_silence.size >= 3:
        tests.append(
            mstats.compare(
                live_rhythm,
                live_silence,
                name="live: rytm vs cisza",
                n_permutations=cfg.permutations,
                seed=cfg.random_seed,
            )
        )

    flags = mstats.benjamini_hochberg([t.p_value for t in tests], alpha=cfg.alpha)
    significant = {t.name: bool(flag) for t, flag in zip(tests, flags, strict=True)}
    return GroupComparison(
        metric=table.metric,
        per_group=per_group,
        tests=tests,
        significant_after_correction=significant,
        n_turns=len({r.turn_index for r in table.rows}),
    )


def environment_check(table: ResponseTable) -> dict[str, float]:
    """Czy odpowiedzi nie sa po prostu pogoda: korelacja z temperatura i wilgotnoscia."""
    z = table.values("z_score")
    temp = table.values("temperature_c")
    hum = table.values("humidity_pct")
    out: dict[str, float] = {}
    for label, series in (("temperatura", temp), ("wilgotnosc", hum)):
        mask = np.isfinite(z) & np.isfinite(series)
        if mask.sum() >= 5 and np.std(series[mask]) > 0:
            r = float(np.corrcoef(z[mask], series[mask])[0, 1])
        else:
            r = float("nan")
        out[f"korelacja_{label}"] = r
    return out


def quality_report(session: Session, cfg: AnalysisConfig | None = None) -> dict[str, Any]:
    """Kontrola jakosci zapisu: szum, braki, zakres, liczba skokow na kanal."""
    cfg = cfg or session.config.analysis
    rate = session.sample_rate_hz
    per_channel: dict[str, dict[str, float]] = {}
    for i, name in enumerate(session.channel_names):
        x = session.signals[i]
        y = detrend(x, rate, cfg.detrend_window_s)
        finite = y[np.isfinite(y)]
        spikes = find_spikes(
            x,
            rate,
            threshold_sigma=cfg.spike_threshold_sigma,
            min_duration_s=cfg.min_spike_duration_s,
            detrend_window_s=cfg.detrend_window_s,
        )
        hours = x.size / rate / 3600.0
        per_channel[name] = {
            "szum_mv": float(1.4826 * np.median(np.abs(finite - np.median(finite))) * 1000.0)
            if finite.size
            else float("nan"),
            "zakres_mv": signal_range(x, rate, cfg.detrend_window_s),
            "braki_pct": float(100.0 * np.isnan(x).mean()),
            "skoki_na_h": float(len(spikes) / hours) if hours > 0 else float("nan"),
            "aktywnosc_mv_min": activity(x, rate, cfg.detrend_window_s),
        }
    return {
        "godziny_zapisu": round(float(session.n_samples / rate / 3600.0), 3),
        "kanaly": per_channel,
        "temperatura_c": {
            "min": float(np.nanmin(session.temperature_c)) if session.n_samples else float("nan"),
            "max": float(np.nanmax(session.temperature_c)) if session.n_samples else float("nan"),
        },
    }


def summarize_by_rhythm(
    table: ResponseTable, *, group: Group = "live", key: str = "z_score"
) -> dict[str, dict[str, float]]:
    """Srednia odpowiedz na kazdy rytm w danej grupie: kto gra najlepiej."""
    out: dict[str, dict[str, float]] = {}
    rows = table.select(group=group)
    names = sorted({r.rhythm_name for r in rows})
    for name in names:
        vals = np.array([getattr(r, key) for r in rows if r.rhythm_name == name], dtype=float)
        vals = vals[np.isfinite(vals)]
        if vals.size == 0:
            continue
        out[name] = {
            "n": float(vals.size),
            "srednia": float(vals.mean()),
            "mediana": float(np.median(vals)),
            "max": float(vals.max()),
        }
    return out


def rank_rhythms(table: ResponseTable, *, group: Group = "live", top: int = 5) -> list[str]:
    """Najlepsze rytmy w kolejnosci malejacej sredniej odpowiedzi."""
    summary = summarize_by_rhythm(table, group=group)
    order = sorted(summary.items(), key=lambda kv: kv[1]["srednia"], reverse=True)
    return [name for name, _ in order[:top]]


def pooled_channel_means(
    table: ResponseTable, *, group: Group = "live", key: str = "z_score"
) -> dict[str, float]:
    """Srednia odpowiedz kazdego kanalu z grupy (do wykresow i raportu)."""
    out: dict[str, float] = {}
    for channel in table.channels():
        rows = [r for r in table.select(group=group) if r.channel == channel]
        vals = np.array([getattr(r, key) for r in rows], dtype=float)
        vals = vals[np.isfinite(vals)]
        if vals.size:
            out[channel] = float(vals.mean())
    return out


def sequence_for_sonification(
    session: Session, channel: str, *, detrend_window_s: float = 300.0
) -> np.ndarray:
    """Sygnal przygotowany do grania: bez dryfu, znormalizowany do -1..1."""
    x = session.channel(channel)
    y = detrend(x, session.sample_rate_hz, detrend_window_s)
    y = lowpass(y, session.sample_rate_hz, cutoff_hz=min(0.2, session.sample_rate_hz / 4))
    finite = y[np.isfinite(y)]
    if finite.size == 0:
        return np.zeros_like(y)
    scale = float(np.quantile(np.abs(finite), 0.99)) or 1.0
    return np.clip(np.nan_to_num(y) / scale, -1.0, 1.0)


def responses_matrix(
    table: ResponseTable, rhythms: Sequence[str], *, group: Group = "live", day: int | None = None
) -> np.ndarray:
    """Macierz (kanaly x rytmy) sredniej odpowiedzi; brak danych = NaN."""
    channels = [
        c for c in table.channels() if any(r.channel == c and r.group == group for r in table.rows)
    ]
    out = np.full((len(channels), len(rhythms)), np.nan)
    for i, ch in enumerate(channels):
        for j, rhythm in enumerate(rhythms):
            vals = table.values("z_score", channel=ch, rhythm=rhythm, day=day)
            vals = vals[np.isfinite(vals)]
            if vals.size:
                out[i, j] = float(vals.mean())
    return out
