"""Co polubila grzybnia: na ktore frazy probka reaguje najmocniej i jak to sie zmienia.

Dane pochodza z `turns.jsonl` zapisanych sesji, tych samych odpowiedzi, na
ktorych uczy sie AI. Zeby ekran nie obiecywal za duzo:

* fraza trafia do porownania dopiero od `MIN_TURNS` tur,
* o "ulubionej" mowimy dopiero, gdy zywa grzybnia reaguje mocniej niz KAZDA
  kontrola osobno, a fraza odstaje od pozostalych w tescie permutacyjnym z
  poprawka Holma. Ten sam test na kontrolach wykrywa slad elektroniki,
* sesje z symulatora nigdy nie lacza sie z prawdziwymi ani ze soba nawzajem,
  bo kazde uruchomienie symulatora to nowa, inna grzybnia.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
from scipy import stats as sps

from .analysis import silence_reference
from .config import ExperimentConfig, config_from_dict
from .ear import GROUP_LABELS
from .recording import TurnRecord, read_turns

#: Od tylu tur fraza bierze udzial w porownaniu.
MIN_TURNS = 3
#: Bez tylu tur z cisza nie wiadomo, jak wyglada brak reakcji.
MIN_SILENCE = 3
#: Od tylu tur (w co najmniej dwoch dniach) szukamy zmiany z dnia na dzien.
MIN_TREND_TURNS = 6
#: Tyle tur pod rzad (4 godziny) liczy sie jako jeden pomiar stanu calej probki.
BLOCK_TURNS = 12
PERMUTATIONS = 2000
ALPHA = 0.05
#: Grupy, z ktorymi porownujemy zywa grzybnie.
CONTROLS = ("killed", "substrate", "resistor")
AI_AGENTS = frozenset({"thompson", "ucb"})
MONTHS = ("sty", "lut", "mar", "kwi", "maj", "cze", "lip", "sie", "wrz", "paź", "lis", "gru")


# ------------------------------------------------------------- statystyka ---
def _shuffled(values: np.ndarray, blocks: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """`PERMUTATIONS` kopii wartosci, potasowanych tylko w obrebie bloku."""
    order = np.argsort(blocks, kind="stable")
    _, block = np.unique(blocks[order], return_inverse=True)
    keys = rng.random((PERMUTATIONS, values.size)) + block
    out = np.empty((PERMUTATIONS, values.size))
    out[:, order] = values[order][np.argsort(keys, axis=1)]
    return out


def _holm(p: np.ndarray) -> np.ndarray:
    """Poprawka Holma: przy wielu frazach jakas zawsze odstaje przypadkiem."""
    order = np.argsort(p)
    raised = np.maximum.accumulate(p[order] * np.arange(p.size, 0, -1))
    out = np.empty(p.size)
    out[order] = np.minimum(1.0, raised)
    return out


def _p_value(observed: np.ndarray, shuffled: np.ndarray) -> np.ndarray:
    """Dwustronne p; margines chroni przed bledem zaokraglen przy remisach."""
    hits = (np.abs(shuffled) >= np.abs(observed) - 1e-9).sum(axis=0)
    return (hits + 1) / (shuffled.shape[0] + 1)


def standouts(
    values: np.ndarray, labels: np.ndarray, days: np.ndarray, *, seed: int = 0
) -> tuple[np.ndarray, np.ndarray]:
    """O ile kazda fraza (0..K-1) odstaje od pozostalych i p po poprawce Holma.

    Tasujemy w obrebie dnia, zeby gorszy dzien calej probki nie udawal
    upodobania do frazy, ktora akurat wtedy grala.
    """
    x = values - _group_means(values, days)[days]
    member = labels[:, None] == np.arange(labels.max() + 1)
    n = member.sum(axis=0)

    def difference(v: np.ndarray) -> np.ndarray:
        inside = v @ member
        return inside / n - (v.sum(axis=-1, keepdims=True) - inside) / (x.size - n)

    observed = difference(x)
    rng = np.random.default_rng(seed)
    return observed, _holm(_p_value(observed, difference(_shuffled(x, days, rng))))


def trend(values: np.ndarray, days: np.ndarray, *, seed: int = 0) -> tuple[float, float]:
    """Zmiana na dzien i p, ze taka dalby sam przypadek."""
    d = days - days.mean()
    spread = float(d @ d)
    if spread <= 0:
        return 0.0, 1.0
    slope = np.array([values @ d / spread])
    rng = np.random.default_rng(seed)
    shuffled = _shuffled(values, np.zeros(values.size, dtype=int), rng) @ d / spread
    return float(slope[0]), float(_p_value(slope, shuffled[:, None])[0])


def sample_trend(
    values: np.ndarray, labels: np.ndarray, days: np.ndarray, order: np.ndarray
) -> tuple[float, float]:
    """Zmiana calej probki z dnia na dzien i jej p.

    Od kazdej tury odejmujemy srednia jej frazy, wiec inny dobor fraz w
    kolejnych dniach nie udaje zmiany grzybni. Sasiednie tury sa do siebie
    podobne, bo sygnal powoli plywa, wiec jednostka jest blok `BLOCK_TURNS` tur
    pod rzad, a nie pojedyncza tura: liczenie tur osobno dawalo na symulowanym
    szumie falszywa zmiane mniej wiecej w co piatej probie.
    """
    sort = np.argsort(order)
    x = (values - _group_means(values, labels)[labels])[sort]
    blocks: list[float] = []
    block_days: list[int] = []
    for day in np.unique(days):
        mine = x[days[sort] == day]
        for part in np.array_split(mine, max(1, round(mine.size / BLOCK_TURNS))):
            blocks.append(float(part.mean()))
            block_days.append(int(day))
    return trend(np.array(blocks), np.array(block_days))


def reacts(live: np.ndarray, control: np.ndarray, silent: np.ndarray, *, seed: int = 0) -> float:
    """p, ze rytm nie podnosi zywej grzybni ponad kontrole bardziej niz cisza."""
    gap = live - control
    ok = np.isfinite(gap)
    gap, quiet = gap[ok], silent[ok]
    if quiet.sum() < MIN_SILENCE or (~quiet).sum() < MIN_TURNS:
        return 1.0
    weights = np.where(quiet, -1.0 / quiet.sum(), 1.0 / (~quiet).sum())
    rng = np.random.default_rng(seed)
    shuffled = _shuffled(gap, np.zeros(gap.size, dtype=int), rng) @ weights
    return float(((shuffled >= gap @ weights - 1e-9).sum() + 1) / (shuffled.size + 1))


def _group_means(values: np.ndarray, labels: np.ndarray) -> np.ndarray:
    n = np.bincount(labels)
    return np.bincount(labels, weights=values) / np.maximum(n, 1)


def _clip(values: np.ndarray) -> np.ndarray:
    """Pojedynczy skok elektrody nie moze zrobic z frazy ulubionej."""
    ok = np.isfinite(values)
    if ok.sum() < 8:
        return values
    middle = float(np.median(values[ok]))
    reach = 4 * 1.4826 * float(np.median(np.abs(values[ok] - middle)))
    return np.clip(values, middle - reach, middle + reach) if reach > 0 else values


# -------------------------------------------------------------------- dane ---
@dataclass(slots=True)
class SavedSession:
    """Naglowek sesji i jej tury, bez wczytywania calego sygnalu."""

    folder: Path
    created: datetime
    simulated: bool
    config: ExperimentConfig
    turns: tuple[TurnRecord, ...]

    @classmethod
    def load(cls, folder: Path) -> SavedSession:
        meta = json.loads((folder / "session.json").read_text(encoding="utf-8"))
        return cls(
            folder=folder,
            created=datetime.fromisoformat(meta["created_utc"]).astimezone(),
            # bez wyraznego "to prawdziwy uklad" nie udajemy, ze dane sa prawdziwe
            simulated=meta.get("device", {}).get("simulated") is not False,
            config=config_from_dict(meta["config"]),
            turns=read_turns(folder),
        )

    @property
    def setup(self) -> str:
        """Tylko sesje z tym samym ukladem i bodzcem da sie porownac liczbami."""
        cfg = self.config
        analysis = asdict(cfg.analysis)
        for unrelated in ("permutations", "alpha", "random_seed"):
            analysis.pop(unrelated, None)
        parts = [
            [[c.name, c.group] for c in cfg.channels],
            asdict(cfg.turn),
            asdict(cfg.stimulus),
            analysis,
        ]
        return json.dumps(parts, sort_keys=True)

    @property
    def has_phrases(self) -> bool:
        return any("x" in t.pattern for t in self.turns)

    def day_of(self, turn: TurnRecord) -> int:
        """Prawdziwy pomiar: data z kalendarza. Symulator: doba jego wlasnego zegara."""
        if not self.simulated:
            return (self.created + timedelta(seconds=turn.t_start_s)).date().toordinal()
        if len({t.day for t in self.turns}) > 1:
            return turn.day
        return int(turn.t_start_s // 86_400) + 1


@dataclass(slots=True)
class DataSet:
    """Tury, ktore wolno porownywac: jedna symulacja albo pomiary tego samego ukladu."""

    id: str
    label: str
    simulated: bool
    sessions: list[SavedSession] = field(default_factory=list)


def _when(moment: datetime) -> str:
    return f"{moment.day} {MONTHS[moment.month - 1]}, {moment:%H:%M}"


def _kind(session: SavedSession) -> str:
    return "Prawdziwa grzybnia" if session.config.live_channels else "Próba bez grzybni"


def data_sets(sessions: Sequence[SavedSession], current: Path) -> list[DataSet]:
    """Zestawy do wyboru; pierwszy to ten, ktory dotyczy trwajacego pomiaru."""
    sims: list[DataSet] = []
    real: dict[str, list[SavedSession]] = {}
    alone: list[DataSet] = []
    for s in sorted(sessions, key=lambda s: s.created, reverse=True):
        now = s.folder == current
        if not (now or s.has_phrases):
            continue
        if s.simulated:
            label = "Symulator: ta sesja" if now else f"Symulator: {_when(s.created)}"
            sims.append(DataSet(f"s-{s.folder.name}", label, True, [s]))
        else:
            real.setdefault(s.setup, []).append(s)
            if now:
                alone.append(
                    DataSet(f"s-{s.folder.name}", f"{_kind(s)}: tylko ta sesja", False, [s])
                )
    merged = []
    for group in real.values():
        first, last = group[-1], group[0]
        label = f"{_kind(last)}: od {_when(first.created)}, nagrań: {len(group)}"
        merged.append(DataSet(f"r-{first.folder.name}", label, False, group[::-1]))
        if last.folder == current and len(group) == 1:
            alone.clear()
    out = [*merged, *alone, *sims]
    # sort jest stabilny: najpierw zestawy z trwajaca sesja, razem przed sama
    return sorted(out, key=lambda d: all(s.folder != current for s in d.sessions))


# ----------------------------------------------------------------- analiza ---
@dataclass(slots=True)
class _Turns:
    """Tury zestawu jako kolumny: fraza, dzien i sila odpowiedzi kazdej grupy."""

    records: list[TurnRecord]
    days: np.ndarray
    silent: np.ndarray
    groups: dict[str, np.ndarray]


def _collect(sessions: Sequence[SavedSession], box: str = "") -> _Turns:
    pairs = [(s, t) for s in sessions for t in s.turns]
    records = [t for _, t in pairs]
    silent = np.array(["x" not in t.pattern for t in records], dtype=bool)
    by_group: dict[str, list[np.ndarray]] = {}
    for channel in sessions[0].config.channels:
        if box and channel.group == "live" and channel.name != box:
            continue
        raw = np.array(
            [
                np.nan if channel.name in t.ignored else _number(t.responses.get(channel.name))
                for t in records
            ],
            dtype=float,
        )
        middle, spread = silence_reference(raw[silent], raw)
        z = (raw - middle) / spread if spread > 0 else np.full(raw.size, np.nan)
        by_group.setdefault(channel.group, []).append(z)
    return _Turns(
        records=records,
        days=np.array([s.day_of(t) for s, t in pairs], dtype=int),
        silent=silent,
        groups={g: _clip(_nanmean(np.array(rows))) for g, rows in by_group.items()},
    )


def _number(value: float | None) -> float:
    return float("nan") if value is None else float(value)


def _nanmean(rows: np.ndarray) -> np.ndarray:
    """Srednia z pudelek, ktore w danej turze dzialaly; NaN, gdy zadne."""
    ok = np.isfinite(rows)
    n = ok.sum(axis=0)
    total = np.where(ok, rows, 0.0).sum(axis=0)
    return np.where(n > 0, total / np.maximum(n, 1), np.nan)


def _mean(values: np.ndarray) -> float | None:
    values = values[np.isfinite(values)]
    return round(float(values.mean()), 2) if values.size else None


def _interval(values: np.ndarray) -> tuple[float, float]:
    """95% przedzial dla sredniej: przy trzech turach szeroki i taki ma byc."""
    reach = float(sps.t.ppf(0.975, values.size - 1) * values.std(ddof=1) / np.sqrt(values.size))
    return round(float(values.mean()) - reach, 2), round(float(values.mean()) + reach, 2)


def analyze(data: DataSet, box: str = "") -> dict[str, Any]:
    """Wszystko, co pokazuje ekran, gotowe do wyslania jako JSON.

    `box` ogranicza zywa grzybnie do jednego pudelka: kazde moze lubic co
    innego, a wtedy srednia z kilku pudelek zadnej ulubionej nie pokaze.
    """
    boxes = [c.name for c in data.sessions[0].config.live_channels]
    box = box if box in boxes and len(boxes) > 1 else ""
    turns = _collect(data.sessions, box)
    live = turns.groups.get("live", np.full(len(turns.records), np.nan))
    controls = [g for g in CONTROLS if g in turns.groups]
    usable = ~turns.silent & np.isfinite(live)

    # ta sama fraza = te same impulsy; nazwa moze sie powtorzyc w innej sesji
    keys = [(t.pattern, t.levels, t.tones) for t in turns.records]
    where: dict[tuple[str, str, str], list[int]] = {}
    for i in np.flatnonzero(usable):
        where.setdefault(keys[i], []).append(int(i))
    enough = sorted(
        (k for k, rows in where.items() if len(rows) >= MIN_TURNS),
        key=lambda k: -float(live[where[k]].mean()),
    )
    names = _names({k: turns.records[rows[0]].rhythm_name for k, rows in where.items()})
    # osie dni: bez tur bez danych, zeby kolumny nie byly puste
    day_axis = sorted(set(turns.days[usable].tolist()))

    rows = np.array([i for k in enough for i in where[k]], dtype=int)
    labels = np.repeat(np.arange(len(enough)), [len(where[k]) for k in enough])
    day_index = np.searchsorted(day_axis, turns.days)
    control = _nanmean(np.array([turns.groups[g] for g in controls])) if controls else None

    silences = int((turns.silent & np.isfinite(live)).sum())
    weaker_than = [g for g in controls if reacts(live, turns.groups[g], turns.silent) >= ALPHA]
    difference, p = np.zeros(len(enough)), np.ones(len(enough))
    if len(enough) >= 2:
        difference, p = standouts(live[rows], labels, day_index[rows])
    changes = _changes(live, where, enough, turns.days)

    phrases = []
    for j, k in enumerate(enough):
        mine = np.array(where[k])
        low, high = _interval(live[mine])
        slope, slope_p = changes[j]
        phrases.append(
            {
                **_describe(names[k], k, turns, mine),
                "mean": _mean(live[mine]),
                "low": low,
                "high": high,
                "controls": {g: _mean(turns.groups[g][mine]) for g in controls},
                "stands": int(np.sign(difference[j])) if p[j] < ALPHA else 0,
                "days": _per_day(live[mine], turns.days[mine], day_axis),
                "trend": None if slope_p is None else int(np.sign(slope)) * (slope_p < ALPHA),
            }
        )
    state = _State(
        who="Symulowana grzybnia" if data.simulated else "Grzybnia",
        phrases=phrases,
        turns=int(usable.sum()),
        silences=silences,
        controls=controls,
        weaker_than=weaker_than,
        controls_differ=_controls_differ(control, rows, labels, day_index),
        n_days=len(day_axis),
        several_boxes=len(boxes) > 1 and not box,
        overall=_overall(live, rows, labels, turns.days),
        controls_overall=_overall(control, rows, labels, turns.days),
    )
    verdict, change = _verdict(state), _change_verdict(state)
    for phrase in phrases:  # wiersz nie moze twierdzic wiecej niz werdykt nad nim
        if verdict["tone"] != "yes":
            phrase["stands"] = 0
        if change["tone"] != "yes" and phrase["trend"]:
            phrase["trend"] = 0
    return {
        "set": data.id,
        "simulated": data.simulated,
        "boxes": boxes if len(boxes) > 1 else [],
        "box": box,
        "sessions": len(data.sessions),
        "turns": int(usable.sum()),
        "silences": silences,
        "need": MIN_TURNS,
        "groups": [{"group": g, "label": GROUP_LABELS[g]} for g in controls],
        "days": [_day_label(d, data.simulated) for d in day_axis],
        "phrases": phrases,
        "rare": [
            _describe(names[k], k, turns, np.array(rows))
            for k, rows in sorted(where.items(), key=lambda kv: -len(kv[1]))
            if len(rows) < MIN_TURNS
        ],
        "control_days": None
        if control is None
        else _per_day(control[usable], turns.days[usable], day_axis),
        "verdict": verdict,
        "change": change,
        "caveats": _caveats(state, data),
    }


def _describe(
    name: str, key: tuple[str, str, str], turns: _Turns, rows: np.ndarray
) -> dict[str, Any]:
    agents = [turns.records[i].agent for i in rows]
    return {
        "name": name,
        "pattern": key[0],
        "levels": key[1],
        "turns": len(agents),
        "ai": sum(a in AI_AGENTS for a in agents),
    }


def _names(names: Mapping[tuple[str, str, str], str]) -> dict[tuple[str, str, str], str]:
    """Kazda sesja liczy frazy od `fraza-01`, wiec rozne frazy moga sie tak samo nazywac."""
    seen: dict[str, int] = {}
    out = {}
    for key, name in names.items():
        # nazwa `wlasny-x..x..` powtarza wzor, ktory i tak jest narysowany obok
        name = "własny rytm" if name.startswith("wlasny-") else name
        seen[name] = seen.get(name, 0) + 1
        out[key] = name if seen[name] == 1 else f"{name} ({seen[name]})"
    return out


def _day_label(day: int, simulated: bool) -> str:
    if simulated:
        return f"Dzień {day}"
    date = datetime.fromordinal(day)
    return f"{date.day} {MONTHS[date.month - 1]}"


def _per_day(
    values: np.ndarray, days: np.ndarray, axis: Sequence[int]
) -> list[dict[str, Any] | None]:
    out: list[dict[str, Any] | None] = []
    for day in axis:
        mine = values[(days == day) & np.isfinite(values)]
        out.append({"mean": _mean(mine), "n": int(mine.size)} if mine.size else None)
    return out


def _changes(
    live: np.ndarray,
    where: Mapping[tuple[str, str, str], list[int]],
    enough: Sequence[tuple[str, str, str]],
    days: np.ndarray,
) -> list[tuple[float, float | None]]:
    """Zmiana na dzien kazdej frazy i p po poprawce; None = za malo danych."""
    found: dict[int, tuple[float, float]] = {}
    for j, k in enumerate(enough):
        mine = np.array(where[k])
        if mine.size >= MIN_TREND_TURNS and np.unique(days[mine]).size >= 2:
            found[j] = trend(live[mine], days[mine])
    p = dict(zip(found, _holm(np.array([v[1] for v in found.values()])), strict=True))
    return [(found[j][0], float(p[j])) if j in found else (0.0, None) for j in range(len(enough))]


def _controls_differ(
    control: np.ndarray | None, rows: np.ndarray, labels: np.ndarray, days: np.ndarray
) -> bool:
    if control is None:
        return False
    ok = np.isfinite(control[rows])
    rows, labels = rows[ok], np.unique(labels[ok], return_inverse=True)[1]
    if rows.size == 0 or labels.max() < 1:
        return False
    return bool((standouts(control[rows], labels, days[rows])[1] < ALPHA).any())


def _overall(
    values: np.ndarray | None, rows: np.ndarray, labels: np.ndarray, days: np.ndarray
) -> int:
    """Czy cala probka z dnia na dzien reaguje mocniej (1), slabiej (-1), czy nie widac (0)."""
    if values is None:
        return 0
    ok = np.isfinite(values[rows])
    if ok.sum() < MIN_TREND_TURNS:
        return 0
    rows, labels = rows[ok], np.unique(labels[ok], return_inverse=True)[1]
    slope, p = sample_trend(values[rows], labels, days[rows], rows)
    return int(np.sign(slope)) if p < ALPHA else 0


# ----------------------------------------------------------------- slowami ---
@dataclass(slots=True)
class _State:
    who: str
    phrases: list[dict[str, Any]]
    turns: int
    silences: int
    controls: list[str]
    #: kontrole, od ktorych zywa grzybnia nie reaguje wyraznie mocniej
    weaker_than: list[str]
    controls_differ: bool
    n_days: int
    #: wynik jest srednia z kilku pudelek z zywa grzybnia
    several_boxes: bool
    overall: int
    controls_overall: int

    @property
    def shows_reaction(self) -> bool:
        return bool(self.controls) and not self.weaker_than


def _say(tone: str, title: str, text: str) -> dict[str, str]:
    return {"tone": tone, "title": title, "text": text}


def _quoted(phrases: Sequence[Mapping[str, Any]]) -> str:
    names = [f"„{p['name']}”" for p in phrases]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} i {names[-1]}"


def _verdict(s: _State) -> dict[str, str]:
    """Najwazniejsze zdanie ekranu. `tone`: wait (za malo danych), no, careful, yes."""
    if len(s.phrases) < 2:
        return _say(
            "wait",
            "Jeszcze za wcześnie",
            f"Żeby porównać frazy, co najmniej dwie muszą zagrać po {MIN_TURNS} razy. "
            f"Na razie tyle powtórek ma: {len(s.phrases)}.",
        )
    if s.silences < MIN_SILENCE:
        return _say(
            "wait",
            "Brakuje tur z ciszą",
            "Bez nich nie wiem, jak sygnał wygląda, gdy nic nie gra. Zostaw włączone "
            f"„Gdy nikt nie gra, rytm wybiera program”: co piąta tura jest wtedy cicha. "
            f"Potrzeba {MIN_SILENCE}, a są {s.silences}.",
        )
    if not s.controls:
        return _say(
            "careful",
            "Nie wiadomo, czy to grzybnia",
            "Nie ma pudełka kontrolnego, więc taki sam wynik mogłaby dać sama elektronika.",
        )
    if s.weaker_than:
        against = " i ".join(GROUP_LABELS[g] for g in s.weaker_than)
        return _say(
            "no",
            "Nie widać reakcji na frazy",
            f"{s.who} nie reaguje wyraźnie mocniej niż kontrola ({against}). Kolejność poniżej "
            "może być przypadkowa. Więcej tur może to zmienić.",
        )
    if s.controls_differ:
        return _say(
            "careful",
            "Ostrożnie: kontrole też rozróżniają frazy",
            "W pudełkach bez żywej grzybni jedne frazy też wypadają inaczej niż inne. "
            "To może być ślad impulsów w elektronice, a nie upodobanie.",
        )
    best = [p for p in s.phrases if p["stands"] > 0]
    worst = [p for p in s.phrases if p["stands"] < 0]
    if best:
        verb, them = ("działa", "nią") if len(best) == 1 else ("działają", "nie")
        return _say(
            "yes",
            f"Najmocniej {verb} {_quoted(best)}",
            f"{s.who} reaguje na {them} wyraźnie mocniej niż na pozostałe frazy, "
            "a kontrole tego nie pokazują.",
        )
    if worst:
        verb = "działa" if len(worst) == 1 else "działają"
        return _say(
            "yes",
            f"Najsłabiej {verb} {_quoted(worst)}",
            f"{s.who} reaguje na frazy, ale jednej ulubionej nie widać: "
            "pozostałe wypadają podobnie.",
        )
    return _say(
        "no",
        "Reaguje, ale ulubionej frazy nie widać",
        f"{s.who} reaguje mocniej niż kontrole, lecz różnice między frazami są tak małe, "
        "że mógł je dać przypadek."
        + (
            " Każde pudełko może lubić co innego: wybierz jedno u góry i sprawdź osobno."
            if s.several_boxes
            else ""
        ),
    )


def _change_verdict(s: _State) -> dict[str, str]:
    if s.n_days < 2:
        return _say(
            "wait", "Na razie jeden dzień", "Porównanie dni pojawi się, gdy zagra drugi dzień."
        )
    if not any(p["trend"] is not None for p in s.phrases):
        return _say(
            "wait",
            "Za mało powtórek, żeby porównać dni",
            f"Ta sama fraza musi zagrać co najmniej {MIN_TREND_TURNS} razy, w różne dni.",
        )
    if not s.shows_reaction:
        return _say(
            "no",
            "Zmian na razie nie oceniam",
            "Dopóki nie widać reakcji mocniejszej niż w kontrolach, "
            "różnice między dniami to najpewniej przypadek.",
        )
    if s.controls_overall:
        return _say(
            "careful",
            "Ostrożnie: kontrole też się zmieniają",
            "Z dnia na dzień zmienia się także sygnał bez żywej grzybni, "
            "więc przyczyną może być pokój, elektrody albo wysychanie.",
        )
    up = [p for p in s.phrases if (p["trend"] or 0) > 0]
    down = [p for p in s.phrases if (p["trend"] or 0) < 0]
    parts = []
    if up:
        parts.append(f"Coraz mocniej: {_quoted(up)}.")
    if down:
        parts.append(f"Coraz słabiej: {_quoted(down)}.")
    if s.overall:
        word = "mocniej" if s.overall > 0 else "słabiej"
        parts.append("Kontrole się nie zmieniają. Przyczyny z tych danych nie widać.")
        return _say("yes", f"Z dnia na dzień reaguje coraz {word}", " ".join(parts))
    if parts:
        return _say("yes", "Upodobania się zmieniają", " ".join(parts))
    return _say(
        "no",
        "Nie widać pewnej zmiany",
        "Liczby w kolejnych dniach się różnią, ale nie bardziej, niż zrobiłby to przypadek.",
    )


def _caveats(s: _State, data: DataSet) -> list[str]:
    out = []
    if s.controls == ["resistor"]:
        out.append(
            "Jedyną kontrolą jest opornik. Wyklucza elektronikę, ale nie samo podłoże: "
            "do tego trzeba pudełka z zabitą grzybnią."
        )
    if len(data.sessions) > 1:
        out.append(
            f"Połączone nagrania: {len(data.sessions)}. Zakładam, że w pudełkach była "
            "cały czas ta sama grzybnia i te same elektrody."
        )
    return out


# ---------------------------------------------------------------- dla panelu ---
class Preferences:
    """Czyta sesje z katalogu obok trwajacej i odpowiada panelowi.

    Panel pyta co kilkanascie sekund z kazdego otwartego okna, wiec wynik
    liczymy od nowa dopiero, gdy ktoras sesja dostala nowa ture.
    """

    def __init__(self, current: str | Path) -> None:
        self.current = Path(current).resolve()
        self._lock = threading.Lock()
        self._sessions: dict[Path, tuple[tuple[int, int], SavedSession]] = {}
        self._results: dict[tuple[str, str], tuple[Any, dict[str, Any]]] = {}

    def view(self, chosen: str = "", box: str = "") -> dict[str, Any]:
        with self._lock:
            sets = data_sets(self._read(), self.current)
            if not sets:
                raise ValueError("nie ma jeszcze zadnej zapisanej sesji")
            data = next((d for d in sets if d.id == chosen), sets[0])
            if box not in {c.name for c in data.sessions[0].config.live_channels}:
                box = ""
            state = [(s.folder, len(s.turns)) for s in data.sessions]
            known = self._results.get((data.id, box))
            if known is None or known[0] != state:
                known = (state, analyze(data, box))
                self._results[data.id, box] = known
            return {
                "sets": [{"id": d.id, "label": d.label, "simulated": d.simulated} for d in sets],
                **known[1],
            }

    def _read(self) -> list[SavedSession]:
        out = []
        for meta in self.current.parent.glob("*/session.json"):
            folder = meta.parent
            turns = folder / "turns.jsonl"
            try:
                stamp = (meta.stat().st_mtime_ns, turns.stat().st_size if turns.exists() else 0)
                known = self._sessions.get(folder)
                if known is None or known[0] != stamp:
                    known = (stamp, SavedSession.load(folder))
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                # uszkodzona albo obca sesja nie moze zepsuc ekranu
                continue
            self._sessions[folder] = known
            out.append(known[1])
        return out
