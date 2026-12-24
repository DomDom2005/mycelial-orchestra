"""Grzybowe ucho: czy z samej odpowiedzi grzybni da sie odgadnac rytm?

Doswiadczenie jest proste. Gramy kilka rytmow w losowej kolejnosci, a potem
model patrzy tylko na faze sluchania i zgaduje, ktory z nich zagral. Jesli dla
zywej grzybni trafia czesciej niz dla zabitej i samego podloza, to w jej
sygnale zostal slad *ukladu* uderzen.

Trzy rzeczy pilnuja, zeby wynik cos znaczyl:

* wszystkie rytmy maja tyle samo uderzen, wiec nie wystarczy policzyc impulsow,
* tury ida rundami, a w kazdej rundzie jest kazdy rytm dokladnie raz. Starzenie
  sie probki nie zdradza wiec, co zagrano,
* model nigdy nie zgaduje tury z rundy, na ktorej sie uczyl, a istotnosc
  liczymy przez tasowanie etykiet wewnatrz rund, czyli dokladnie tak, jak
  losowalismy kolejnosc.

Model to regresja grzbietowa na kilkunastu liczbach opisujacych odpowiedz,
osobno dla kazdego pudelka. Przy stu turach wieksze modele uczylyby sie szumu.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from .ai.selector import TurnPlan
from .analysis import fill_gaps
from .config import ExperimentConfig
from .devices.base import Block
from .experiment import TurnOutcome
from .listeners import Listener
from .recording import Session
from .rhythms import Rhythm

#: Etykieta tur ucha w pliku `turns.jsonl`.
EAR_AGENT = "ucho"

#: Cztery rytmy po cztery uderzenia: ta sama dawka, inny uklad.
EAR_RHYTHMS: tuple[Rhythm, ...] = (
    Rhythm.from_string("rowny", "x.x.x.x."),
    Rhythm.from_string("blok", "xxxx...."),
    Rhythm.from_string("pary", "xx..xx.."),
    Rhythm.from_string("kulawy", "x.xx.x.."),
)

GROUP_LABELS = {
    "live": "żywa grzybnia",
    "killed": "zabita grzybnia",
    "substrate": "samo podłoże",
    "resistor": "opornik",
}

#: Sila regularyzacji. Ustalona z gory, a nie dobierana na wyniku.
RIDGE = 10.0
N_BINS = 6


# -------------------------------------------------------- przebieg pomiaru ---
def parse_ear_rhythms(text: str) -> tuple[Rhythm, ...]:
    """Rytmy z linii polecen, np. `x.x.x.x.,xxxx....`."""
    return tuple(Rhythm.from_string(p.strip(), p.strip()) for p in text.split(","))


def check_ear_rhythms(rhythms: Sequence[Rhythm]) -> None:
    """Odrzuc zestaw, na ktorym zgadywanie niczego by nie dowodzilo."""
    if len(rhythms) < 2:
        raise ValueError("ucho potrzebuje co najmniej dwoch rytmow")
    if len({r.as_string() for r in rhythms}) != len(rhythms):
        raise ValueError("rytmy dla ucha musza byc rozne")
    if len({r.n_onsets for r in rhythms}) != 1 or rhythms[0].is_silence:
        raise ValueError(
            "wszystkie rytmy dla ucha musza miec tyle samo uderzen: inaczej wystarczy "
            "policzyc impulsy, a nie rozpoznac rytm"
        )


class EarSelector:
    """Podaje rytmy rundami: w kazdej rundzie kazdy raz, w losowej kolejnosci."""

    def __init__(self, rhythms: Sequence[Rhythm] = EAR_RHYTHMS, *, seed: int = 0) -> None:
        check_ear_rhythms(rhythms)
        self.rhythms = tuple(rhythms)
        self.rng = np.random.default_rng(seed)
        self._index = 0
        self._round: list[Rhythm] = []

    def next_turn(self) -> TurnPlan:
        if not self._round:
            self._round = [self.rhythms[int(i)] for i in self.rng.permutation(len(self.rhythms))]
        plan = TurnPlan(
            index=self._index, rhythm=self._round.pop(0), agent=EAR_AGENT, kind=EAR_AGENT
        )
        self._index += 1
        return plan

    def observe(self, plan: TurnPlan, reward: float) -> None:
        """Kolejnosc jest z gory wylosowana, wiec wynik tury niczego nie zmienia."""

    def describe(self) -> dict[str, object]:
        return {"rytmy": {r.name: r.as_string() for r in self.rhythms}, "tury": self._index}


# ---------------------------------------------------------- cechy odpowiedzi ---
def response_features(
    baseline: np.ndarray, listen: np.ndarray, rate_hz: float, guard_s: float
) -> np.ndarray:
    """Opisz odpowiedz jednego kanalu: jak zmienil sie poziom i ruchliwosc.

    Pierwsze `guard_s` sekund sluchania pomijamy, bo siedzi w nich slad samych
    impulsow. Wszystko liczymy wzgledem ciszy sprzed rytmu.
    """
    before = fill_gaps(baseline) * 1000.0
    after = fill_gaps(listen[int(round(guard_s * rate_hz)) :]) * 1000.0
    if np.isnan(before).any() or np.isnan(after).any() or min(before.size, after.size) < 2 * N_BINS:
        return np.full(2 * N_BINS + 2, np.nan)
    level = np.array([part.mean() for part in np.array_split(after, N_BINS)])
    steps = [np.abs(np.diff(part)).mean() for part in np.array_split(after, N_BINS)]
    quiet = np.abs(np.diff(before)).mean() + 1e-9
    movement = np.log((np.array(steps) + 1e-9) / quiet)
    return np.concatenate(
        [
            level - before[-max(2, before.size // N_BINS) :].mean(),
            movement,
            [
                np.log((np.ptp(after) + 1e-9) / (np.ptp(before) + 1e-9)),
                after.mean() - before.mean(),
            ],
        ]
    )


@dataclass(slots=True)
class EarData:
    """Komplet tur do odgadywania."""

    #: (kanaly, tury, cechy)
    features: np.ndarray
    #: ktory rytm zagrano w kazdej turze
    labels: np.ndarray
    #: do ktorej rundy nalezy tura
    rounds: np.ndarray
    rhythms: tuple[Rhythm, ...]
    channels: tuple[str, ...]
    groups: tuple[str, ...]
    #: tury pominiete, bo ich runda byla niepelna, z dziura w danych albo z awaria
    skipped: int = 0


def ear_data(session: Session) -> EarData:
    """Zbierz pelne rundy z sesji nagranej przez `myco ear`."""
    turns = [t for t in session.turns if t.agent == EAR_AGENT]
    if not turns:
        raise ValueError(
            f"{session.path}: brak tur ucha. Nagraj je poleceniem `myco ear`; w zwyklej sesji "
            "rytmy wybiera AI, wiec ich kolejnosc sama zdradzalaby odpowiedz"
        )
    names = list(dict.fromkeys(t.rhythm_name for t in turns))
    k = len(names)
    rate, guard = session.sample_rate_hz, session.config.analysis.guard_s
    features, labels, rounds, skipped = [], [], [], 0
    for r in range(0, len(turns), k):
        group = turns[r : r + k]
        complete = sorted(t.rhythm_name for t in group) == sorted(names)
        # Kontrola z odpadla elektroda trafialaby slabiej i sztucznie robila z
        # zywej grzybni zwyciezce, wiec odpada cala runda.
        if not complete or any(t.ignored for t in group):
            skipped += len(group)
            continue
        rows = []
        for turn in group:
            _, before = session.turn_window(turn, "baseline")
            _, after = session.turn_window(turn, "listen")
            rows.append(
                [response_features(b, a, rate, guard) for b, a in zip(before, after, strict=True)]
            )
        block = np.array(rows)
        if not np.isfinite(block).all():
            skipped += len(group)
            continue
        features.append(block)
        labels += [names.index(t.rhythm_name) for t in group]
        rounds += [len(features) - 1] * k
    patterns = {t.rhythm_name: t.pattern for t in turns}
    n_ch = len(session.channel_names)
    return EarData(
        features=np.concatenate(features).transpose(1, 0, 2)
        if features
        else np.zeros((n_ch, 0, 2 * N_BINS + 2)),
        labels=np.array(labels, dtype=int),
        rounds=np.array(rounds, dtype=int),
        rhythms=tuple(Rhythm.from_string(n, patterns[n]) for n in names),
        channels=session.channel_names,
        groups=tuple(session.group_of(n) for n in session.channel_names),
        skipped=skipped,
    )


# ------------------------------------------------------------------- model ---
def _projection(train: np.ndarray, test: np.ndarray) -> np.ndarray:
    """Macierz, ktora zamienia etykiety tur uczacych na oceny tur testowych.

    Regresja grzbietowa jest liniowa w etykietach, wiec do testu z tasowaniem
    wystarczy policzyc te macierz raz.
    """
    mu, sd = train.mean(axis=0), train.std(axis=0)
    sd = np.where(sd > 0, sd, 1.0)
    a, b = (train - mu) / sd, (test - mu) / sd
    gram = a.T @ a + RIDGE * np.eye(a.shape[1])
    return b @ np.linalg.solve(gram, a.T)


def _held_out_projection(x: np.ndarray, rounds: np.ndarray) -> np.ndarray:
    """Ocena kazdej tury przez model, ktory nie widzial jej rundy."""
    out = np.zeros((x.shape[0], x.shape[0]))
    for r in np.unique(rounds):
        test = rounds == r
        out[np.ix_(test, ~test)] = _projection(x[~test], x[test])
    return out


def _one_hot(labels: np.ndarray, k: int) -> np.ndarray:
    return np.eye(k)[labels] - 1.0 / k


# ------------------------------------------------------------------- wynik ---
@dataclass(slots=True)
class GroupScore:
    """Jak dobrze da sie odgadnac rytm z jednej grupy pudelek."""

    group: str
    boxes: int
    #: srednia trafnosc pojedynczego pudelka (tym porownujemy grupy)
    accuracy: float
    #: trafnosc, gdy wszystkie pudelka grupy glosuja razem
    together: float
    p_value: float
    #: test "zywa trafia czesciej niz ta grupa"; None dla samej zywej
    p_live_better: float | None = None

    @property
    def label(self) -> str:
        return GROUP_LABELS.get(self.group, self.group)


@dataclass(slots=True)
class EarResult:
    rhythms: tuple[Rhythm, ...]
    turns: int
    skipped: int
    groups: list[GroupScore]
    #: wiersz = co zagrano, kolumna = co odgadlo ucho (zywa grzybnia, razem)
    confusion: np.ndarray
    alpha: float = 0.05
    notes: list[str] = field(default_factory=list)

    @property
    def chance(self) -> float:
        return 1.0 / len(self.rhythms)

    def verdict(self) -> str:
        live = next((g for g in self.groups if g.group == "live"), None)
        controls = [g for g in self.groups if g.group != "live"]
        if live is None:
            return "Brak żywej grzybni w tej sesji, więc nie ma czego oceniać."
        if live.p_value >= self.alpha:
            return "Ucho nie rozpoznaje rytmu: z żywej grzybni trafia tak, jak przy zgadywaniu."
        if not controls:
            return (
                "Ucho rozpoznaje rytm, ale bez pudełek kontrolnych nie wiadomo, "
                "czy to grzybnia, czy elektronika."
            )
        if all((g.p_live_better or 0.0) < self.alpha for g in controls):
            return (
                "Ucho rozpoznaje rytm z żywej grzybni częściej niż z każdej kontroli. "
                "W jej sygnale zostaje ślad układu uderzeń."
            )
        return (
            "Ucho rozpoznaje rytm z żywej grzybni, ale nie wyraźnie lepiej niż z kontroli. "
            "Może słyszeć elektronikę."
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "werdykt": self.verdict(),
            "rytmy": {r.name: r.as_string() for r in self.rhythms},
            "tury": self.turns,
            "pominiete": self.skipped,
            "los": self.chance,
            "grupy": [
                {
                    "grupa": g.group,
                    "pudelka": g.boxes,
                    "trafnosc": g.accuracy,
                    "trafnosc_razem": g.together,
                    "p": g.p_value,
                    "p_zywa_lepsza": g.p_live_better,
                }
                for g in self.groups
            ],
            "pomylki": self.confusion.tolist(),
        }

    def to_markdown(self) -> str:
        lines = [
            "# Grzybowe ucho",
            "",
            f"**{self.verdict()}**",
            "",
            f"Tury: {self.turns}, zgadywanie na ślepo daje {_pct(self.chance)}.",
            "",
            "| Pudełka | Ile | Trafia pojedyncze | Trafiają razem | p | Żywa lepsza, p |",
            "|---|---|---|---|---|---|",
        ]
        for g in self.groups:
            better = "–" if g.p_live_better is None else _p(g.p_live_better)
            lines.append(
                f"| {g.label} | {g.boxes} | {_pct(g.accuracy)} | {_pct(g.together)} "
                f"| {_p(g.p_value)} | {better} |"
            )
        lines += [
            "",
            "## Co z czym myli żywa grzybnia",
            "",
            "Wiersz to rytm zagrany, kolumna to odgadnięty.",
            "",
            "| | " + " | ".join(r.name for r in self.rhythms) + " |",
            "|---" * (len(self.rhythms) + 1) + "|",
        ]
        for r, row in zip(self.rhythms, self.confusion, strict=True):
            lines.append(f"| {r.name} `{r.as_string()}` | " + " | ".join(map(str, row)) + " |")
        lines += [
            "",
            "Wynik dotyczy tych konkretnych pudełek. Żeby mówić o boczniaku w ogóle, "
            "trzeba powtórzyć próbę na nowych.",
        ]
        if self.skipped:
            lines += ["", f"Pominięto tury z rund niepełnych albo z awarią: {self.skipped}."]
        return "\n".join(lines) + "\n"


def _pct(value: float) -> str:
    return f"{100 * value:.0f}%"


def _p(value: float) -> str:
    return "< 0,001" if value < 0.001 else f"{value:.3f}".replace(".", ",")


def evaluate_ear(
    data: EarData, *, permutations: int = 2000, alpha: float = 0.05, seed: int = 0
) -> EarResult:
    """Zgadnij kazda ture, porownaj grupy i sprawdz, czy to nie przypadek.

    Trafnosc jest w raporcie, bo latwo ja zrozumiec. Wartosci p licza sie z
    oceny, jaka model daje prawdziwemu rytmowi: niesie wiecej niz samo
    "trafil / nie trafil", wiec na symulatorze ta sama liczba tur wykrywa efekt
    wyraznie czesciej, a falszywe alarmy zostaja przy 5%.
    """
    k = len(data.rhythms)
    n_rounds = len(np.unique(data.rounds))
    if n_rounds < 3:
        raise ValueError(f"za malo danych: {n_rounds} pelnych rund, a potrzeba co najmniej 3")
    rng = np.random.default_rng(seed)
    y = data.labels
    # tasowanie etykiet wewnatrz rund; wiersz 0 to prawdziwa kolejnosc
    by_round = y.reshape(n_rounds, k)
    shuffled = np.stack([y] + [rng.permuted(by_round, axis=1).ravel() for _ in range(permutations)])
    names = [g for g in GROUP_LABELS if g in data.groups]
    certainty: dict[str, np.ndarray] = {}
    scores: list[GroupScore] = []
    confusion = np.zeros((k, k), dtype=int)
    encoded = np.eye(k)[shuffled] - 1.0 / k  # (tasowania, tury, rytmy)
    for group in names:
        members = [i for i, g in enumerate(data.groups) if g == group]
        accuracy = 0.0
        votes = np.zeros((len(y), k))
        total = np.zeros(permutations + 1)
        for i in members:
            m = _held_out_projection(data.features[i], data.rounds)
            s = np.einsum("ij,pjk->pik", m, encoded, optimize=True)
            of_truth = np.take_along_axis(s, shuffled[:, :, None], axis=2)[:, :, 0]
            total += of_truth.mean(axis=1) / len(members)
            accuracy += float((s[0].argmax(axis=1) == y).mean()) / len(members)
            votes += s[0]
        guess = votes.argmax(axis=1)
        if group == "live":
            np.add.at(confusion, (y, guess), 1)
        certainty[group] = total
        scores.append(
            GroupScore(
                group=group,
                boxes=len(members),
                accuracy=accuracy,
                together=float((guess == y).mean()),
                p_value=_rank_p(total),
            )
        )
    if "live" in certainty:
        for g in scores:
            if g.group != "live":
                g.p_live_better = _rank_p(certainty["live"] - certainty[g.group])
    return EarResult(
        rhythms=data.rhythms,
        turns=len(y),
        skipped=data.skipped,
        groups=scores,
        confusion=confusion,
        alpha=alpha,
    )


def _rank_p(statistic: np.ndarray) -> float:
    """Jak czesto tasowanie daje wynik nie gorszy od prawdziwego (element 0)."""
    return float((statistic >= statistic[0] - 1e-12).mean())


def write_ear_report(
    session: Session, *, permutations: int = 2000, out: str | Path | None = None
) -> tuple[EarResult, Path]:
    """Policz wynik i zapisz `ucho.md` oraz `ucho.json` w katalogu sesji."""
    result = evaluate_ear(ear_data(session), permutations=permutations)
    path = Path(out) if out else session.path / "ucho.md"
    path.write_text(result.to_markdown(), encoding="utf-8")
    path.with_suffix(".json").write_text(
        json.dumps(result.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return result, path


# --------------------------------------------------------------- na biezaco ---
@dataclass(slots=True)
class EarGuess:
    """Co ucho odgadlo po jednej turze, zanim poznalo odpowiedz."""

    truth: Rhythm
    #: grupa -> odgadniety rytm
    guesses: dict[str, Rhythm]
    #: grupa -> (trafienia, proby) od poczatku sesji
    score: dict[str, tuple[int, int]]


class LiveEar(Listener):
    """Zgaduje po kazdej turze, uczac sie tylko na wczesniejszych rundach.

    To licznik do ogladania w trakcie pomiaru. Wniosek daje dopiero
    `evaluate_ear`, ktore wykorzystuje wszystkie tury.
    """

    MIN_ROUNDS = 2

    def __init__(self, config: ExperimentConfig, rhythms: Sequence[Rhythm] = EAR_RHYTHMS) -> None:
        self.config = config
        self.rhythms = tuple(rhythms)
        self._groups = [g for g in GROUP_LABELS if g in config.groups_present]
        self._x: list[np.ndarray] = []
        self._y: list[int] = []
        self.score: dict[str, tuple[int, int]] = dict.fromkeys(self._groups, (0, 0))
        self.last: EarGuess | None = None

    def on_turn_end(self, outcome: TurnOutcome, baseline: Block, listen: Block) -> None:
        self.last = None
        if outcome.plan.agent != EAR_AGENT or outcome.record.ignored:
            return
        rate, guard = listen.sample_rate_hz, self.config.analysis.guard_s
        x = np.array(
            [
                response_features(b, a, rate, guard)
                for b, a in zip(baseline.samples, listen.samples, strict=True)
            ]
        )
        self.last = self.learn(x, outcome.plan.rhythm)

    def replay(self, session: Session) -> None:
        """Przejdz tury nagrane przed przerwa, zeby licznik nie ruszal od zera."""
        for turn in session.turns:
            if turn.agent != EAR_AGENT or turn.ignored:
                continue
            _, before = session.turn_window(turn, "baseline")
            _, after = session.turn_window(turn, "listen")
            rate, guard = session.sample_rate_hz, self.config.analysis.guard_s
            x = [response_features(b, a, rate, guard) for b, a in zip(before, after, strict=True)]
            self.last = self.learn(np.array(x), Rhythm.from_string(turn.rhythm_name, turn.pattern))

    def learn(self, x: np.ndarray, rhythm: Rhythm) -> EarGuess | None:
        """Zgadnij ture `x` (kanaly, cechy), a dopiero potem dolacz ja do nauki."""
        if not np.isfinite(x).all():
            return None
        k = len(self.rhythms)
        truth = self.rhythms.index(rhythm)
        guess = None
        known = len(self._y) // k * k  # tylko pelne rundy
        if known >= self.MIN_ROUNDS * k:
            y = _one_hot(np.array(self._y[:known]), k)
            past = np.array(self._x[:known])
            guesses: dict[str, Rhythm] = {}
            for group in self._groups:
                votes = np.zeros(k)
                for i, ch in enumerate(self.config.channels):
                    if ch.group == group:
                        votes += (_projection(past[:, i], x[None, i]) @ y)[0]
                best = int(votes.argmax())
                guesses[group] = self.rhythms[best]
                hits, tries = self.score[group]
                self.score[group] = (hits + (best == truth), tries + 1)
            guess = EarGuess(truth=rhythm, guesses=guesses, score=dict(self.score))
        self._x.append(x)
        self._y.append(truth)
        return guess
