"""Raport z sesji: cztery kryteria sukcesu z planu, policzone na danych.

Kryteria (z dokumentu projektu):

1. **Gra** - zapis jest ciagly i da sie z niego zrobic muzyke.
2. **Reaguje** - po rytmie sygnal zmienia sie bardziej niz bez rytmu, i
   wyrazniej w zywej grzybni niz w obu kontrolach.
3. **Uczy sie** - rytmy wybrane przez AI daja silniejsza odpowiedz niz losowe.
4. **Zmienia sie** - po kilku dniach odpowiedz na te same rytmy zmienia sie
   bardziej w zywej grzybni niz w kontrolach.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np

from . import analysis, drift
from .recording import Session, load_session


@dataclass(frozen=True, slots=True)
class Criterion:
    number: int
    name: str
    passed: bool | None  # None = nie da sie ocenic z tych danych
    detail: str

    @property
    def symbol(self) -> str:
        return {True: "TAK", False: "NIE", None: "brak danych"}[self.passed]


def evaluate(session: Session, *, permutations: int | None = None) -> dict[str, Any]:
    """Policz wszystko, co idzie do raportu."""
    cfg = session.config
    perms = permutations if permutations is not None else cfg.analysis.permutations
    quality = analysis.quality_report(session)
    table = analysis.response_table(session)
    groups = analysis.compare_groups(table, cfg=replace(cfg.analysis, permutations=perms))
    # Jesli agent uczyl sie pod jedno pudelko, to na nim oceniamy etap 5.
    target = cfg.ai.reward_channel or None
    learning = drift.ai_vs_random(
        table, channel=target, permutations=perms, seed=cfg.ai.random_seed
    )
    halves = drift.ai_advantage_halves(
        table, channel=target, permutations=perms, seed=cfg.ai.random_seed
    )
    memory = drift.compare_days(table, permutations=perms, seed=cfg.ai.random_seed)
    env = analysis.environment_check(table)
    ranking = analysis.summarize_by_rhythm(table)

    criteria = [
        _criterion_play(session, quality),
        _criterion_respond(groups, cfg.analysis.alpha),
        _criterion_learn(learning, cfg.analysis.alpha, halves, target),
        _criterion_change(memory, cfg.analysis.alpha),
    ]
    return {
        "sesja": session.summary(),
        "jakosc": quality,
        "grupy": groups.to_dict(),
        "ai_vs_losowo": learning.to_dict(),
        "ai_polowy": halves,
        "ai_pudelko": target or "",
        "pamiec": memory.to_dict(),
        "otoczenie": env,
        "rytmy": ranking,
        "kryteria": [
            {"numer": c.number, "nazwa": c.name, "wynik": c.symbol, "szczegoly": c.detail}
            for c in criteria
        ],
    }


def _criterion_play(session: Session, quality: dict[str, Any]) -> Criterion:
    hours = float(quality["godziny_zapisu"])
    gaps = int(session.summary()["braki_danych"])
    total = max(1, session.n_samples * len(session.channel_names))
    gap_pct = 100.0 * gaps / total
    ok = hours >= 1.0 and gap_pct < 5.0
    return Criterion(
        number=1,
        name="Gra",
        passed=ok,
        detail=(
            f"zapis {hours:.2f} h, braki danych {gap_pct:.2f}% "
            f"(kryterium: ciagly zapis, braki ponizej 5%)"
        ),
    )


def _criterion_respond(groups: analysis.GroupComparison, alpha: float) -> Criterion:
    live_tests = [t for t in groups.tests if t.name.startswith("live vs ")]
    if not live_tests:
        return Criterion(2, "Reaguje", None, "brak kontroli do porownania")
    good = [
        t
        for t in live_tests
        if groups.significant_after_correction.get(t.name, False) and t.difference > 0
    ]
    detail = "; ".join(t.describe(alpha) for t in live_tests)
    return Criterion(2, "Reaguje", len(good) == len(live_tests), detail)


def _criterion_learn(
    test: Any,
    alpha: float,
    halves: dict[str, Any] | None = None,
    channel: str | None = None,
) -> Criterion:
    if not np.isfinite(test.p_value):
        return Criterion(3, "Uczy sie", None, "za malo tur AI albo losowych")
    passed = bool(test.p_value < alpha and test.difference > 0)
    detail = test.describe(alpha)
    if channel:
        detail = f"[pudelko {channel}] " + detail
    if halves:
        first = halves.get("pierwsza_polowa", {}).get("roznica", float("nan"))
        second = halves.get("druga_polowa", {}).get("roznica", float("nan"))
        detail += f" | przewaga AI: pierwsza polowa {first:+.2f}, druga polowa {second:+.2f}"
    return Criterion(3, "Uczy sie", passed, detail)


def _criterion_change(report: drift.DriftReport, alpha: float) -> Criterion:
    if not report.tests:
        return Criterion(4, "Zmienia sie", None, "potrzebne co najmniej dwa dni pomiarow")
    channel_ok = all(t.p_value < alpha and t.difference > 0 for t in report.tests)
    direction_ok = all(t.difference > 0 for t in report.tests)
    pooled_ok = bool(report.pooled_tests) and all(
        t.p_value < alpha and t.difference > 0 for t in report.pooled_tests
    )
    detail = "; ".join(t.describe(alpha) for t in report.tests)
    if report.pooled_tests:
        detail += " | na parach (pudelko, rytm): " + "; ".join(
            t.describe(alpha) for t in report.pooled_tests
        )
    return Criterion(4, "Zmienia sie", channel_ok or (direction_ok and pooled_ok), detail)


def to_markdown(result: dict[str, Any]) -> str:
    """Zamien wynik `evaluate` na raport w Markdownie (po polsku)."""
    s = result["sesja"]
    lines: list[str] = []
    lines.append("# Raport z sesji")
    lines.append("")
    lines.append(
        f"Kanaly: {s['kanaly']}, tury: {s['tury']}, dni: {s['dni']}, czas zapisu: {s['czas_h']} h."
    )
    lines.append("")
    lines.append("## Kryteria sukcesu")
    lines.append("")
    lines.append("| # | Kryterium | Wynik | Szczegoly |")
    lines.append("|---|-----------|-------|-----------|")
    for c in result["kryteria"]:
        lines.append(f"| {c['numer']} | {c['nazwa']} | {c['wynik']} | {c['szczegoly']} |")
    lines.append("")

    lines.append("## Grupy")
    lines.append("")
    lines.append("| Grupa | n tur-kanalow | srednia z | mediana z |")
    lines.append("|-------|---------------|-----------|-----------|")
    for name, vals in result["grupy"]["grupy"].items():
        lines.append(
            f"| {name} | {int(vals['n'])} | {vals['srednia']:.3f} | {vals['mediana']:.3f} |"
        )
    lines.append("")
    lines.append(f"Werdykt etapu 4: {result['grupy']['werdykt']}")
    lines.append("")

    lines.append("## AI kontra losowanie")
    lines.append("")
    ai = result["ai_vs_losowo"]
    lines.append(
        f"Tury AI: {ai['n_a']}, tury losowe: {ai['n_b']}. "
        f"Roznica srednich {ai['roznica']:+.3f} (p={ai['p']:.4f}, "
        f"delta Cliffa {ai['delta_cliffa']:+.2f})."
    )
    if result.get("ai_polowy"):
        first = result["ai_polowy"].get("pierwsza_polowa", {})
        second = result["ai_polowy"].get("druga_polowa", {})
        lines.append(
            f"Przewaga AI w pierwszej polowie sesji: {first.get('roznica', float('nan')):+.3f}, "
            f"w drugiej: {second.get('roznica', float('nan')):+.3f}. "
            "Rosnaca przewaga znaczy, ze model sie uczy; ujemna na poczatku to koszt "
            "sprawdzania nowych rytmow."
        )
        lines.append("")
    lines.append(
        "> Uwaga: jeden agent dobiera rytm dla wszystkich pudelek z zywa grzybnia naraz, "
        "a kazde z nich moze reagowac na co innego. Agent maksymalizuje wtedy srednia, "
        "wiec jego przewaga nad losowaniem jest z zalozenia mniejsza niz przy pracy z "
        "jednym pudelkiem."
    )
    lines.append("")

    lines.append("## Test pamieci")
    lines.append("")
    pam = result["pamiec"]
    lines.append(
        f"Porownano dzien {pam['dzien_a']} z dniem {pam['dzien_b']} "
        f"na {len(pam['wspolne_rytmy'])} wspolnych rytmach."
    )
    if pam["kanaly"]:
        lines.append("")
        lines.append("| Kanal | Grupa | Odleglosc | Korelacja |")
        lines.append("|-------|-------|-----------|-----------|")
        for ch in pam["kanaly"]:
            lines.append(
                f"| {ch['kanal']} | {ch['grupa']} | {ch['odleglosc']:.3f} | {ch['korelacja']:.3f} |"
            )
    lines.append("")
    lines.append(f"Werdykt etapu 6: {pam['werdykt']}")
    lines.append("")
    lines.append(
        "> Przy 4 pudelkach z zywa grzybnia i 2 kontrolnych test na poziomie pudelek nie "
        "moze dac p ponizej 0,05 (najmniejsze mozliwe p to okolo 0,067). Dlatego obok "
        "niego liczymy test na parach (pudelko, rytm), ktory ma wiecej prob, ale te pary "
        "nie sa od siebie niezalezne."
    )
    lines.append("")

    lines.append("## Kontrola jakosci zapisu")
    lines.append("")
    lines.append("| Kanal | Szum (mV) | Zakres (mV) | Braki (%) | Skoki/h |")
    lines.append("|-------|-----------|-------------|-----------|---------|")
    for name, vals in result["jakosc"]["kanaly"].items():
        lines.append(
            f"| {name} | {vals['szum_mv']:.3f} | {vals['zakres_mv']:.3f} | "
            f"{vals['braki_pct']:.2f} | {vals['skoki_na_h']:.2f} |"
        )
    lines.append("")

    env = result["otoczenie"]
    lines.append("## Czy to nie pogoda")
    lines.append("")
    lines.append(
        f"Korelacja odpowiedzi z temperatura: {env['korelacja_temperatura']:.3f}, "
        f"z wilgotnoscia: {env['korelacja_wilgotnosc']:.3f}. "
        "Wartosci blisko zera znacza, ze odpowiedzi nie tlumaczy samo otoczenie."
    )
    lines.append("")

    lines.append("## Najlepsze rytmy (zywa grzybnia)")
    lines.append("")
    rhythms = sorted(result["rytmy"].items(), key=lambda kv: kv[1]["srednia"], reverse=True)
    lines.append("| Rytm | n | srednia z | max z |")
    lines.append("|------|---|-----------|-------|")
    for name, vals in rhythms[:10]:
        lines.append(f"| {name} | {int(vals['n'])} | {vals['srednia']:.3f} | {vals['max']:.3f} |")
    lines.append("")
    lines.append(
        "> Liczby w tym raporcie pochodza z jednej sesji i z malej liczby pudelek. "
        "Traktuj je jako wynik projektu pokazowego, nie jako dowod naukowy."
    )
    lines.append("")
    return "\n".join(lines)


def write_report(
    session_path: str | Path,
    out_path: str | Path | None = None,
    *,
    permutations: int | None = None,
) -> Path:
    """Policz i zapisz raport (Markdown + JSON obok)."""
    session = load_session(session_path)
    result = evaluate(session, permutations=permutations)
    out_path = Path(out_path) if out_path else Path(session_path) / "raport.md"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(to_markdown(result), encoding="utf-8")
    out_path.with_suffix(".json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False, default=float), encoding="utf-8"
    )
    return out_path
