"""Agenci dobierajacy rytmy.

Zadanie jest trudne nie dlatego, ze dane sa duze, tylko dlatego, ze jest ich
malo: jedna tura trwa 20 minut, wiec na dobe wypada okolo 72 prob na pudelko,
a odpowiedz grzybni dryfuje w czasie. Dlatego zamiast sieci neuronowej uzywamy
regresji liniowej bayesowskiej na cechach rytmu, z czynnikiem zapominania, i
wybieramy rytmy metoda probkowania Thompsona albo gornej granicy ufnosci
(UCB). Modele licza sie w milisekundach i dzialaja od pierwszej tury.

Nagroda to z-score odpowiedzi usredniony po kanalach zywej grzybni.

Do cech rytmu dochodzi jedna cecha kontekstowa: **swiezosc**, czyli jak
niedawno ten sam rytm byl grany. Bez niej agent wpada w pulapke - znajduje
najlepszy rytm, gra go w kolko, a grzybnia sie do niego przyzwyczaja i
przestaje odpowiadac. Z nia agent uczy sie, ze powtarzanie szkodzi, i sam
zaczyna mieszac rytmy.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np

from ..config import AIConfig
from ..rhythms import FEATURE_NAMES, Rhythm

#: Cechy kontekstowe dokladane do cech rytmu.
#: `recency`  - czy ten rytm byl grany przed chwila (krotka pamiec),
#: `fatigue`  - ile razy grano go ostatnio (dluga pamiec, przyzwyczajenie).
CONTEXT_FEATURES: tuple[str, ...] = ("recency", "fatigue")
ALL_FEATURE_NAMES: tuple[str, ...] = FEATURE_NAMES + CONTEXT_FEATURES


@dataclass(slots=True)
class BayesianLinearModel:
    """Regresja liniowa z rozkladem a posteriori na wagach.

    Model: nagroda = w . cechy + szum, z priorem w ~ N(0, prior_variance * I).
    Aktualizacja jest dokladna i rekurencyjna, wiec po kazdej turze model jest
    gotowy od razu. `forget` < 1 powoduje, ze stare tury znacza mniej, bo
    sygnal grzybni zmienia sie z dnia na dzien.
    """

    n_features: int = len(ALL_FEATURE_NAMES)
    prior_variance: float = 1.0
    noise_variance: float = 1.0
    forget: float = 0.995
    precision: np.ndarray = field(init=False)
    xty: np.ndarray = field(init=False)
    n_updates: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        if self.prior_variance <= 0 or self.noise_variance <= 0:
            raise ValueError("wariancje musza byc dodatnie")
        if not 0 < self.forget <= 1:
            raise ValueError("forget musi byc w zakresie (0, 1]")
        self.precision = np.eye(self.n_features) / self.prior_variance
        self.xty = np.zeros(self.n_features)

    # -- uczenie -----------------------------------------------------------
    def update(self, features: np.ndarray, reward: float) -> None:
        x = np.asarray(features, dtype=float).ravel()
        if x.size != self.n_features:
            raise ValueError(f"oczekiwano {self.n_features} cech, dostalem {x.size}")
        if not np.isfinite(reward):
            return
        self.precision = self.forget * self.precision + np.outer(x, x) / self.noise_variance
        self.xty = self.forget * self.xty + x * float(reward) / self.noise_variance
        self.n_updates += 1

    # -- rozklad a posteriori ----------------------------------------------
    @property
    def covariance(self) -> np.ndarray:
        return np.linalg.inv(self.precision)

    @property
    def mean(self) -> np.ndarray:
        return self.covariance @ self.xty

    def predict(self, features: np.ndarray) -> tuple[float, float]:
        """Zwroc (spodziewana nagroda, niepewnosc) dla jednego rytmu."""
        x = np.asarray(features, dtype=float).ravel()
        cov = self.covariance
        mu = float(x @ (cov @ self.xty))
        var = float(x @ cov @ x)
        return mu, float(np.sqrt(max(var, 0.0)))

    def sample_weights(self, rng: np.random.Generator) -> np.ndarray:
        """Losuj wagi z rozkladu a posteriori (probkowanie Thompsona).

        Uzywamy rozkladu Cholesky'ego, bo jest jednoznaczny. Wektory wlasne
        (`eigh`) maja dowolny znak, wiec to samo ziarno dawaloby inne rytmy na
        roznych procesorach i sesji nie daloby sie odtworzyc.
        """
        lower = np.linalg.cholesky(self.precision)  # precyzja = L L^T
        z = rng.standard_normal(self.n_features)
        # L^-T z ma kowariancje (L L^T)^-1, czyli kowariancje a posteriori
        return self.mean + np.linalg.solve(lower.T, z)

    def weights_table(self) -> dict[str, float]:
        names = ALL_FEATURE_NAMES[: self.n_features]
        return dict(zip(names, self.mean.tolist(), strict=True))


class Agent(ABC):
    """Wspolny interfejs: zaproponuj rytm, potem przyjmij nagrode."""

    name: str = "agent"

    def __init__(self, library: Sequence[Rhythm], *, seed: int = 0) -> None:
        if not library:
            raise ValueError("biblioteka rytmow nie moze byc pusta")
        self.library = tuple(library)
        self.rng = np.random.default_rng(seed)
        self.history: list[tuple[str, float]] = []
        self.turn_counter = 0
        self.last_played: dict[str, int] = {}
        self.recency_tau: float = 4.0
        self.fatigue_decay: float = 0.9
        self.fatigue_scale: float = 5.0
        self._fatigue: dict[str, float] = {}
        self._rewards: list[float] = []

    @abstractmethod
    def propose(self, available: Sequence[Rhythm] | None = None) -> Rhythm: ...

    def update(self, rhythm: Rhythm, reward: float) -> None:
        self.history.append((rhythm.name, float(reward)))
        self.turn_counter += 1
        key = rhythm.as_string()
        self.last_played[key] = self.turn_counter
        self._fatigue = {k: v * self.fatigue_decay for k, v in self._fatigue.items()}
        self._fatigue[key] = self._fatigue.get(key, 0.0) + 1.0
        if np.isfinite(reward):
            self._rewards.append(float(reward))

    def recency(self, rhythm: Rhythm) -> float:
        """1.0 = zagrany przed chwila, 0.0 = nigdy albo bardzo dawno."""
        last = self.last_played.get(rhythm.as_string())
        if last is None:
            return 0.0
        return float(np.exp(-(self.turn_counter - last) / self.recency_tau))

    def fatigue(self, rhythm: Rhythm) -> float:
        """Jak mocno grzybnia moze byc juz zmeczona tym rytmem (0 = wcale)."""
        value = self._fatigue.get(rhythm.as_string(), 0.0)
        return float(min(value, self.fatigue_scale) / self.fatigue_scale)

    def augmented_features(self, rhythm: Rhythm) -> np.ndarray:
        """Cechy rytmu plus cechy kontekstowe (swiezosc i zmeczenie)."""
        return np.concatenate([rhythm.features(), [self.recency(rhythm), self.fatigue(rhythm)]])

    def scaled_reward(self, reward: float) -> float:
        """Odporna standaryzacja nagrody.

        Rozklad odpowiedzi grzybni ma ciezki ogon: pojedyncza tura potrafi dac
        z-score rzedu kilkudziesieciu. Bez tego kroku model uczy sie glownie na
        wartosciach odstajacych. Skalujemy mediana i MAD z dotychczasowych tur i
        przycinamy do +/-4.
        """
        if not np.isfinite(reward):
            return float("nan")
        arr = np.asarray(self._rewards, dtype=float)
        if arr.size < 5:
            return float(np.clip(reward, -4.0, 4.0))
        med = float(np.median(arr))
        mad = float(1.4826 * np.median(np.abs(arr - med)))
        if mad <= 0:
            mad = float(np.std(arr)) or 1.0
        return float(np.clip((reward - med) / mad, -4.0, 4.0))

    def _choices(self, available: Sequence[Rhythm] | None) -> tuple[Rhythm, ...]:
        pool = tuple(available) if available else self.library
        if not pool:
            raise ValueError("brak rytmow do wyboru")
        return pool

    def ranking(self) -> list[tuple[str, float, float]]:
        """Lista (nazwa, spodziewana nagroda, niepewnosc), najlepsze na gorze."""
        return []

    def describe(self) -> dict[str, object]:
        return {"agent": self.name, "tury": len(self.history)}


class RandomAgent(Agent):
    """Baseline: rytm losowy z rozkladu jednostajnego. To jest grupa kontrolna AI."""

    name = "random"

    def propose(self, available: Sequence[Rhythm] | None = None) -> Rhythm:
        pool = self._choices(available)
        return pool[int(self.rng.integers(len(pool)))]


class ThompsonAgent(Agent):
    """Probkowanie Thompsona na regresji bayesowskiej po cechach rytmu."""

    name = "thompson"

    def __init__(
        self,
        library: Sequence[Rhythm],
        *,
        seed: int = 0,
        prior_variance: float = 1.0,
        noise_variance: float = 1.0,
        forget: float = 0.995,
        exploration: float = 1.0,
    ) -> None:
        super().__init__(library, seed=seed)
        self.model = BayesianLinearModel(
            prior_variance=prior_variance, noise_variance=noise_variance, forget=forget
        )
        self.exploration = float(exploration)

    def propose(self, available: Sequence[Rhythm] | None = None) -> Rhythm:
        pool = self._choices(available)
        feats = np.vstack([self.augmented_features(r) for r in pool])
        weights = self.model.sample_weights(self.rng)
        if self.exploration != 1.0:
            mean = self.model.mean
            weights = mean + self.exploration * (weights - mean)
        scores = feats @ weights
        return pool[int(np.argmax(scores))]

    def update(self, rhythm: Rhythm, reward: float) -> None:
        features = self.augmented_features(rhythm)  # kontekst sprzed zagrania
        super().update(rhythm, reward)
        self.model.update(features, self.scaled_reward(reward))

    def ranking(self) -> list[tuple[str, float, float]]:
        out = []
        for r in self.library:
            mu, sd = self.model.predict(self.augmented_features(r))
            out.append((r.name, mu, sd))
        out.sort(key=lambda t: t[1], reverse=True)
        return out

    def describe(self) -> dict[str, object]:
        out = super().describe()
        out.update({"wagi": self.model.weights_table(), "aktualizacje": self.model.n_updates})
        return out


class UCBAgent(ThompsonAgent):
    """Gorna granica ufnosci: wybiera rytm o najwyzszym `mu + beta * sigma`."""

    name = "ucb"

    def propose(self, available: Sequence[Rhythm] | None = None) -> Rhythm:
        pool = self._choices(available)
        scores = []
        for r in pool:
            mu, sd = self.model.predict(self.augmented_features(r))
            scores.append(mu + self.exploration * sd)
        return pool[int(np.argmax(scores))]


def make_agent(kind: str, library: Sequence[Rhythm], cfg: AIConfig | None = None) -> Agent:
    """Zbuduj agenta po nazwie: 'thompson', 'ucb' albo 'random'."""
    cfg = cfg or AIConfig()
    kind = kind.lower()
    if kind == "random":
        return RandomAgent(library, seed=cfg.random_seed)
    if kind == "thompson":
        return ThompsonAgent(
            library,
            seed=cfg.random_seed,
            prior_variance=cfg.prior_variance,
            noise_variance=cfg.noise_variance,
            forget=cfg.forget,
            exploration=cfg.exploration,
        )
    if kind == "ucb":
        return UCBAgent(
            library,
            seed=cfg.random_seed,
            prior_variance=cfg.prior_variance,
            noise_variance=cfg.noise_variance,
            forget=cfg.forget,
            exploration=cfg.exploration,
        )
    raise ValueError(f"nieznany agent: {kind!r} (dostepne: thompson, ucb, random)")
