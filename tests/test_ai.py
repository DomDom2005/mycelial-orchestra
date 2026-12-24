"""Testy modulu AI: model, agenci, plan tur i to, czy uczenie naprawde dziala."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from mycelial_orchestra.ai.agents import (
    ALL_FEATURE_NAMES,
    BayesianLinearModel,
    RandomAgent,
    ThompsonAgent,
    UCBAgent,
    make_agent,
)
from mycelial_orchestra.ai.selector import RhythmSelector
from mycelial_orchestra.config import AIConfig, default_config
from mycelial_orchestra.devices.simulator import SimulatedMycelium
from mycelial_orchestra.experiment import ExperimentRunner
from mycelial_orchestra.rhythms import Rhythm, library


# ------------------------------------------------------------------ model ---
def test_model_uczy_sie_prostej_zaleznosci() -> None:
    rng = np.random.default_rng(1)
    true_w = np.zeros(len(ALL_FEATURE_NAMES))
    true_w[1] = 2.0  # nagroda zalezy tylko od gestosci rytmu
    model = BayesianLinearModel(forget=1.0, noise_variance=0.1)
    lib = library(size=16, seed=2)
    for _ in range(200):
        r = lib[int(rng.integers(len(lib)))]
        x = np.concatenate([r.features(), [0.0, 0.0]])
        model.update(x, float(x @ true_w + rng.normal(0, 0.05)))
    assert model.mean[1] == pytest.approx(2.0, abs=0.5)
    assert model.n_updates == 200


def test_niepewnosc_maleje_z_liczba_obserwacji() -> None:
    model = BayesianLinearModel(forget=1.0)
    r = Rhythm.from_string("t", "x.x.x.x.")
    x = np.concatenate([r.features(), [0.0, 0.0]])
    _, sd_before = model.predict(x)
    for _ in range(50):
        model.update(x, 1.0)
    _, sd_after = model.predict(x)
    assert sd_after < sd_before


def test_zapominanie_pozwala_nadazyc_za_zmiana() -> None:
    """Gdy grzybnia zmieni upodobania, model z zapominaniem szybciej je dogoni."""
    r_a = Rhythm.from_string("a", "x.x.x.x.")
    r_b = Rhythm.from_string("b", "xx....xx")
    x_a = np.concatenate([r_a.features(), [0.0, 0.0]])
    x_b = np.concatenate([r_b.features(), [0.0, 0.0]])

    def final_gap(forget: float) -> float:
        model = BayesianLinearModel(forget=forget, noise_variance=0.5)
        for _ in range(100):  # najpierw dziala rytm A
            model.update(x_a, 3.0)
            model.update(x_b, 0.0)
        for _ in range(30):  # potem swiat sie odwraca
            model.update(x_a, 0.0)
            model.update(x_b, 3.0)
        return float(model.predict(x_b)[0] - model.predict(x_a)[0])

    assert final_gap(0.95) > final_gap(1.0)


def test_zle_parametry_modelu_sa_odrzucane() -> None:
    with pytest.raises(ValueError, match="wariancje"):
        BayesianLinearModel(prior_variance=0.0)
    with pytest.raises(ValueError, match="forget"):
        BayesianLinearModel(forget=1.5)
    with pytest.raises(ValueError, match="cech"):
        BayesianLinearModel().update(np.zeros(3), 1.0)


# ----------------------------------------------------------------- agenci ---
def test_agent_losowy_siega_po_rozne_rytmy() -> None:
    agent = RandomAgent(library(size=10, seed=1), seed=1)
    picks = {agent.propose().name for _ in range(60)}
    assert len(picks) >= 5


def test_agent_wybiera_rytm_ktory_dziala() -> None:
    lib = library(size=10, seed=4)
    best = lib[3]
    agent = ThompsonAgent(lib, seed=1, noise_variance=0.2)
    for _ in range(60):
        for r in lib:
            agent.update(r, 5.0 if r.as_string() == best.as_string() else 0.0)
    top = [name for name, _, _ in agent.ranking()[:3]]
    assert best.name in top


def test_agent_zna_pojecie_swiezosci_i_zmeczenia() -> None:
    lib = library(size=6, seed=5)
    agent = ThompsonAgent(lib, seed=1)
    r = lib[1]
    assert agent.recency(r) == 0.0
    assert agent.fatigue(r) == 0.0
    agent.update(r, 1.0)
    assert agent.recency(r) == pytest.approx(1.0)
    assert agent.fatigue(r) > 0.0
    for _ in range(5):
        agent.update(lib[2], 1.0)
    assert agent.recency(r) < 0.5  # dawno nie grany


def test_skalowanie_nagrody_tnie_wartosci_odstajace() -> None:
    agent = ThompsonAgent(library(size=6, seed=5), seed=1)
    for value in (1.0, 1.2, 0.9, 1.1, 1.0, 0.95):
        agent.update(agent.library[0], value)
    assert abs(agent.scaled_reward(500.0)) <= 4.0
    assert np.isnan(agent.scaled_reward(float("nan")))


def test_ucb_jest_deterministyczny_dla_tego_samego_stanu() -> None:
    lib = library(size=8, seed=6)
    agent = UCBAgent(lib, seed=1)
    assert agent.propose().name == UCBAgent(lib, seed=2).propose().name


def test_make_agent_zna_trzy_rodzaje() -> None:
    lib = library(size=5, seed=1)
    assert make_agent("thompson", lib).name == "thompson"
    assert make_agent("ucb", lib).name == "ucb"
    assert make_agent("random", lib).name == "random"
    with pytest.raises(ValueError, match="nieznany agent"):
        make_agent("siec-neuronowa", lib)


def test_pusta_biblioteka_jest_odrzucana() -> None:
    with pytest.raises(ValueError, match="nie moze byc pusta"):
        RandomAgent([])


# ------------------------------------------------------------- plan tur ---
def test_plan_przeplata_ai_z_losowaniem() -> None:
    selector = RhythmSelector(library(size=8, seed=1), AIConfig(), silence_every=5, probe_every=7)
    plans = [selector.next_turn() for _ in range(70)]
    kinds = [p.kind for p in plans]
    assert kinds.count("silence") == 14
    assert kinds.count("probe") > 0
    assert kinds.count("ai") > 10
    assert kinds.count("random") > 10
    # AI i losowanie maja podobna liczbe tur, wiec porownanie jest uczciwe
    assert abs(kinds.count("ai") - kinds.count("random")) <= 3


def test_tury_z_cisza_maja_pusty_rytm() -> None:
    selector = RhythmSelector(library(size=8, seed=1), AIConfig(), silence_every=2)
    plans = [selector.next_turn() for _ in range(10)]
    for plan in plans:
        if plan.kind == "silence":
            assert plan.rhythm.is_silence
            assert plan.is_catch_trial


def test_zestaw_probny_wraca_w_kolko() -> None:
    selector = RhythmSelector(
        library(size=10, seed=2), AIConfig(), silence_every=0, probe_every=3, probe_size=3
    )
    probes = [p.rhythm.name for p in (selector.next_turn() for _ in range(30)) if p.kind == "probe"]
    assert len(set(probes)) == 3


def test_cisza_nie_uczy_agenta() -> None:
    selector = RhythmSelector(library(size=6, seed=1), AIConfig(), silence_every=1)
    plan = selector.next_turn()
    assert plan.kind == "silence"
    selector.observe(plan, 10.0)
    assert selector.agent.history == []
    assert selector.rewards["silence"] == [10.0]


# ----------------------------------------------- czy uczenie naprawde dziala ---
def _second_half_advantage(seed: int, n_turns: int = 150, **ai_kwargs: object) -> float:
    """Przewaga AI nad losowaniem w drugiej polowie sesji, na symulatorze."""
    base = default_config()
    cfg = replace(base, ai=replace(base.ai, **ai_kwargs))  # type: ignore[arg-type]
    device = SimulatedMycelium(cfg, seed=seed)
    selector = RhythmSelector(library(size=12, seed=7), cfg.ai)
    with device:
        runner = ExperimentRunner(cfg, device, None, selector)
        runner.run(n_turns, day=1)
    ai = np.array([o.reward for o in runner.outcomes if o.plan.kind == "ai"])
    rnd = np.array([o.reward for o in runner.outcomes if o.plan.kind == "random"])
    half = min(len(ai), len(rnd)) // 2
    return float(ai[half:].mean() - rnd[half:].mean())


@pytest.mark.slow
def test_ai_wygrywa_z_losowaniem_gdy_uczy_sie_jednego_pudelka() -> None:
    """Najwazniejszy test modulu AI.

    Agent ma w drugiej polowie sesji wybierac lepsze rytmy niz losowanie.
    W pierwszej polowie moze byc gorszy, bo sprawdza rytmy, ktorych jeszcze nie
    zna. Nagroda jest liczona z jednego pudelka (`reward_channel`), bo to jest
    tryb zalecany na etap 5: kazde pudelko reaguje na co innego.

    Pojedyncze ziarno moze wyjsc na minus, bo pomiar jest szumny, wiec
    sprawdzamy srednia z kilku przebiegow i ile z nich wyszlo dodatnio.
    """
    advantages = [_second_half_advantage(seed, reward_channel="live1") for seed in range(1, 7)]
    assert float(np.mean(advantages)) > 0.5, f"przewaga AI: {advantages}"
    assert sum(a > 0 for a in advantages) >= 5, f"przewaga AI: {advantages}"


@pytest.mark.slow
def test_srednia_z_czterech_pudelek_oslabia_przewage_ai() -> None:
    """Udokumentowane ograniczenie: jeden agent na cztery rozne pudelka.

    Kazde pudelko reaguje na inne cechy rytmu, wiec agent maksymalizujacy
    srednia ma mniejsze pole do popisu niz agent uczacy sie jednego pudelka.
    Ten test pilnuje, zeby ten wniosek z README zostal prawda po zmianach w
    kodzie, bo od niego zalezy zalecenie dla etapu 5.
    """
    seeds = range(1, 7)
    one_box = float(np.mean([_second_half_advantage(s, reward_channel="live1") for s in seeds]))
    pooled = float(np.mean([_second_half_advantage(s) for s in seeds]))
    assert one_box > pooled


@pytest.mark.slow
def test_agent_losowy_nie_ma_przewagi_nad_soba() -> None:
    """Kontrola testu wyzej: z agentem losowym obie polowki wychodza na zero."""
    cfg = replace(default_config(), ai=replace(default_config().ai, agent="random"))
    device = SimulatedMycelium(cfg, seed=5)
    selector = RhythmSelector(library(size=12, seed=7), cfg.ai)
    with device:
        runner = ExperimentRunner(cfg, device, None, selector)
        runner.run(80, day=1)
    ai = np.array([o.reward for o in runner.outcomes if o.plan.kind == "ai"])
    rnd = np.array([o.reward for o in runner.outcomes if o.plan.kind == "random"])
    pooled = np.concatenate([ai, rnd])
    assert abs(ai.mean() - rnd.mean()) < 2.0 * pooled.std() / np.sqrt(len(ai))
