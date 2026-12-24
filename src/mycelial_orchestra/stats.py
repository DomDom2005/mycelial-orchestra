"""Testy statystyczne uzywane w projekcie.

Prob jest malo (8 pudelek, kilkadziesiat tur), a rozklady odpowiedzi nie sa
normalne, wiec domyslnie uzywamy testow permutacyjnych i miar efektu
odpornych na wartosci odstajace. Nic tu nie zaklada rozkladu normalnego.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from scipy import stats as sps


@dataclass(frozen=True, slots=True)
class TestResult:
    """Wynik porownania dwoch grup."""

    name: str
    n_a: int
    n_b: int
    mean_a: float
    mean_b: float
    median_a: float
    median_b: float
    difference: float
    effect_size: float  # delta Cliffa, zakres -1..1
    p_value: float
    ci_low: float
    ci_high: float
    method: str

    @property
    def significant(self) -> bool:
        return self.p_value < 0.05

    def describe(self, alpha: float = 0.05) -> str:
        verdict = "istotne" if self.p_value < alpha else "nieistotne"
        return (
            f"{self.name}: roznica {self.difference:+.3f} "
            f"(95% CI {self.ci_low:+.3f}..{self.ci_high:+.3f}), "
            f"delta Cliffa {self.effect_size:+.2f}, p={self.p_value:.4f} -> {verdict}"
        )

    def to_dict(self) -> dict[str, float | str | int | bool]:
        return {
            "nazwa": self.name,
            "n_a": self.n_a,
            "n_b": self.n_b,
            "srednia_a": self.mean_a,
            "srednia_b": self.mean_b,
            "mediana_a": self.median_a,
            "mediana_b": self.median_b,
            "roznica": self.difference,
            "delta_cliffa": self.effect_size,
            "p": self.p_value,
            "ci_low": self.ci_low,
            "ci_high": self.ci_high,
            "metoda": self.method,
            "istotne": self.significant,
        }


def _clean(values: Sequence[float] | np.ndarray) -> np.ndarray:
    arr = np.asarray(values, dtype=float).ravel()
    return arr[np.isfinite(arr)]


def cliffs_delta(a: Sequence[float] | np.ndarray, b: Sequence[float] | np.ndarray) -> float:
    """Delta Cliffa: jak czesto wartosc z A jest wieksza niz z B, minus odwrotnie.

    +1 oznacza, ze kazda wartosc z A przewyzsza kazda z B, 0 brak roznicy.
    """
    x, y = _clean(a), _clean(b)
    if x.size == 0 or y.size == 0:
        return float("nan")
    # porownanie przez rangi: O(n log n) zamiast O(n*m)
    combined = np.concatenate([x, y])
    ranks = sps.rankdata(combined)
    rank_x = ranks[: x.size].sum()
    u = rank_x - x.size * (x.size + 1) / 2.0
    return float(2.0 * u / (x.size * y.size) - 1.0)


def permutation_test(
    a: Sequence[float] | np.ndarray,
    b: Sequence[float] | np.ndarray,
    *,
    n_permutations: int = 10_000,
    statistic: str = "mean",
    alternative: str = "two-sided",
    seed: int | None = None,
) -> tuple[float, float]:
    """Test permutacyjny roznicy miedzy grupami. Zwraca (statystyka, p)."""
    x, y = _clean(a), _clean(b)
    if x.size == 0 or y.size == 0:
        return float("nan"), float("nan")
    func = np.mean if statistic == "mean" else np.median
    observed = float(func(x) - func(y))
    pooled = np.concatenate([x, y])
    rng = np.random.default_rng(seed)
    n_a = x.size
    count = 0
    for _ in range(n_permutations):
        rng.shuffle(pooled)
        diff = float(func(pooled[:n_a]) - func(pooled[n_a:]))
        if alternative == "greater":
            count += diff >= observed
        elif alternative == "less":
            count += diff <= observed
        else:
            count += abs(diff) >= abs(observed)
    p = (count + 1) / (n_permutations + 1)
    return observed, float(p)


def bootstrap_ci(
    a: Sequence[float] | np.ndarray,
    b: Sequence[float] | np.ndarray,
    *,
    n_boot: int = 5_000,
    level: float = 0.95,
    seed: int | None = None,
) -> tuple[float, float]:
    """Przedzial ufnosci dla roznicy srednich, metoda bootstrap percentylowa."""
    x, y = _clean(a), _clean(b)
    if x.size == 0 or y.size == 0:
        return float("nan"), float("nan")
    rng = np.random.default_rng(seed)
    diffs = np.empty(n_boot)
    for i in range(n_boot):
        diffs[i] = (
            rng.choice(x, x.size, replace=True).mean() - rng.choice(y, y.size, replace=True).mean()
        )
    lo = float(np.quantile(diffs, (1 - level) / 2))
    hi = float(np.quantile(diffs, 1 - (1 - level) / 2))
    return lo, hi


def compare(
    a: Sequence[float] | np.ndarray,
    b: Sequence[float] | np.ndarray,
    *,
    name: str = "A vs B",
    n_permutations: int = 10_000,
    alternative: str = "two-sided",
    seed: int | None = None,
) -> TestResult:
    """Pelne porownanie dwoch grup: roznica, efekt, p i przedzial ufnosci."""
    x, y = _clean(a), _clean(b)
    if x.size == 0 or y.size == 0:
        return TestResult(
            name=name,
            n_a=int(x.size),
            n_b=int(y.size),
            mean_a=float("nan"),
            mean_b=float("nan"),
            median_a=float("nan"),
            median_b=float("nan"),
            difference=float("nan"),
            effect_size=float("nan"),
            p_value=float("nan"),
            ci_low=float("nan"),
            ci_high=float("nan"),
            method="brak danych",
        )
    diff, p = permutation_test(
        x, y, n_permutations=n_permutations, alternative=alternative, seed=seed
    )
    lo, hi = bootstrap_ci(x, y, seed=seed)
    return TestResult(
        name=name,
        n_a=int(x.size),
        n_b=int(y.size),
        mean_a=float(x.mean()),
        mean_b=float(y.mean()),
        median_a=float(np.median(x)),
        median_b=float(np.median(y)),
        difference=diff,
        effect_size=cliffs_delta(x, y),
        p_value=p,
        ci_low=lo,
        ci_high=hi,
        method=f"permutacyjny ({n_permutations}), {alternative}",
    )


def benjamini_hochberg(p_values: Sequence[float], alpha: float = 0.05) -> np.ndarray:
    """Poprawka na wielokrotne testowanie. Zwraca tablice prawda/falsz."""
    p = np.asarray(p_values, dtype=float)
    if p.size == 0:
        return np.zeros(0, dtype=bool)
    order = np.argsort(p)
    ranked = p[order]
    thresholds = alpha * (np.arange(1, p.size + 1) / p.size)
    passed = ranked <= thresholds
    out = np.zeros(p.size, dtype=bool)
    if passed.any():
        cutoff = np.max(np.flatnonzero(passed))
        out[order[: cutoff + 1]] = True
    return out


def adjusted_p_values(p_values: Sequence[float]) -> np.ndarray:
    """Wartosci p po poprawce Benjaminiego-Hochberga."""
    p = np.asarray(p_values, dtype=float)
    n = p.size
    if n == 0:
        return np.zeros(0)
    order = np.argsort(p)
    ranked = p[order]
    adjusted = np.minimum.accumulate((ranked * n / np.arange(n, 0, -1))[::-1])[::-1]
    out = np.empty(n)
    out[order] = np.clip(adjusted, 0.0, 1.0)
    return out


def required_turns(effect_size: float, *, power: float = 0.8, alpha: float = 0.05) -> int:
    """Ile tur na grupe potrzeba, zeby wykryc efekt tej wielkosci (test dwustronny).

    `effect_size` to d Cohena. Wzor przyblizony, do planowania, nie do publikacji.
    """
    if effect_size <= 0:
        raise ValueError("effect_size musi byc dodatni")
    z_alpha = float(sps.norm.ppf(1 - alpha / 2))
    z_beta = float(sps.norm.ppf(power))
    n = 2 * ((z_alpha + z_beta) / effect_size) ** 2
    return int(np.ceil(n))


def cohens_d(a: Sequence[float] | np.ndarray, b: Sequence[float] | np.ndarray) -> float:
    """d Cohena ze wspolna wariancja (do planowania liczby tur)."""
    x, y = _clean(a), _clean(b)
    if x.size < 2 or y.size < 2:
        return float("nan")
    pooled = np.sqrt(
        ((x.size - 1) * x.var(ddof=1) + (y.size - 1) * y.var(ddof=1)) / (x.size + y.size - 2)
    )
    if pooled == 0:
        return float("nan")
    return float((x.mean() - y.mean()) / pooled)
