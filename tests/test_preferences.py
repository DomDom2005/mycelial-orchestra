"""Ekran "Co polubila grzybnia": co wolno powiedziec z jakich danych."""

from __future__ import annotations

import http.client
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

from mycelial_orchestra.config import ExperimentConfig, default_config
from mycelial_orchestra.panel import PanelHub, PanelServer
from mycelial_orchestra.preferences import (
    DataSet,
    Preferences,
    SavedSession,
    analyze,
    data_sets,
    sample_trend,
    standouts,
)
from mycelial_orchestra.recording import Session, SessionWriter, TurnRecord

START = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
PATTERNS = {"a": "x.......", "b": "x.x.x.x.", "c": "xxxxxxxx", "d": "xx..xx.."}


def _turns(
    likes: dict[str, float],
    *,
    days: int = 1,
    per_day: int = 40,
    leak: dict[str, float] | None = None,
    fade: float = 0.0,
    silence: bool = True,
    seed: int = 1,
    config: ExperimentConfig | None = None,
) -> tuple[TurnRecord, ...]:
    """Tury o znanej prawdzie: `likes` dodaje sie zywym, `leak` wszystkim pudelkom."""
    rng = np.random.default_rng(seed)
    names = list(likes)
    out = []
    for i in range(days * per_day):
        day = i // per_day
        quiet = silence and i % 5 == 4
        name = "cisza" if quiet else names[int(rng.integers(len(names)))]
        responses = {}
        for c in (config or default_config()).channels:
            value = rng.normal(0.0, 1.0)
            if not quiet:
                value += (leak or {}).get(name, 0.0)
                if c.group == "live":
                    value += likes[name] - fade * day
            responses[c.name] = float(value)
        t = day * 86_400.0 + (i % per_day) * 1200.0
        out.append(
            TurnRecord(
                index=i,
                day=1,
                rhythm_name=name,
                pattern="........" if quiet else PATTERNS[name],
                agent="none" if quiet else ("thompson" if i % 2 else "random"),
                stimulus_mode="electrical",
                amplitude_v=0.5,
                t_start_s=t,
                t_end_s=t + 1200.0,
                responses=responses,
            )
        )
    return tuple(out)


def _session(
    turns: tuple[TurnRecord, ...],
    *,
    name: str = "a",
    simulated: bool = True,
    created: datetime = START,
    config: ExperimentConfig | None = None,
) -> SavedSession:
    return SavedSession(Path("/dane") / name, created, simulated, config or default_config(), turns)


def _view(turns: tuple[TurnRecord, ...], box: str = "", **kw: Any) -> dict[str, Any]:
    return analyze(DataSet("s", "s", True, [_session(turns, **kw)]), box)


# ---------------------------------------------------------------- werdykty ---
def test_ulubiona_fraza_jest_na_czele_i_nazwana() -> None:
    d = _view(_turns({"a": 1.0, "b": 4.0, "c": 1.0, "d": 1.0}))
    assert d["phrases"][0]["name"] == "b"
    assert d["phrases"][0]["stands"] == 1
    assert d["verdict"]["tone"] == "yes"
    assert "„b”" in d["verdict"]["title"]


def test_brak_danych_nie_udaje_wyniku() -> None:
    d = _view(())
    assert d["verdict"]["tone"] == "wait"
    assert d["phrases"] == [] and d["days"] == []


def test_malo_powtorek_trafia_na_osobna_liste() -> None:
    d = _view(_turns({"a": 1.0, "b": 9.0}, per_day=4))
    assert d["verdict"]["tone"] == "wait"
    assert {p["name"] for p in d["rare"]} | {p["name"] for p in d["phrases"]} == {"a", "b"}
    assert all(p["turns"] < d["need"] for p in d["rare"])


def test_bez_ciszy_nie_ma_werdyktu() -> None:
    d = _view(_turns({"a": 1.0, "b": 5.0}, silence=False))
    assert d["verdict"]["title"] == "Brakuje tur z ciszą"


def test_bez_reakcji_nie_ma_ulubionej_ani_zmian() -> None:
    d = _view(_turns(dict.fromkeys("abcd", 0.0), days=3))
    assert d["verdict"]["tone"] == "no"
    assert d["change"]["title"] == "Zmian na razie nie oceniam"


def test_slad_elektroniki_w_kontrolach_nie_jest_upodobaniem() -> None:
    turns = _turns({"a": 1.5, "b": 1.5, "c": 1.5, "d": 1.5}, per_day=80, leak={"b": 5.0})
    d = _view(turns)
    assert d["verdict"]["tone"] == "careful"
    assert "kontrole" in d["verdict"]["title"]
    assert all(p["stands"] == 0 for p in d["phrases"])


def test_bez_kontroli_nie_wiadomo_czy_to_grzybnia() -> None:
    cfg = default_config()
    cfg = replace(cfg, channels=cfg.live_channels)
    d = _view(_turns({"a": 1.0, "b": 5.0}, config=cfg), config=cfg)
    assert d["verdict"]["title"] == "Nie wiadomo, czy to grzybnia"


def test_sam_opornik_to_slabsza_kontrola() -> None:
    cfg = default_config()
    resistor = replace(cfg.channels[4], name="opornik", group="resistor")
    cfg = replace(cfg, channels=(*cfg.live_channels, resistor))
    d = _view(_turns({"a": 1.0, "b": 5.0}, config=cfg), config=cfg)
    assert any("opornik" in text for text in d["caveats"])


def test_falszywa_ulubiona_zdarza_sie_rzadko() -> None:
    """Wszystkie frazy dzialaja tak samo: wskazanie ulubionej jest wtedy bledem."""
    wrong = sum(
        _view(_turns(dict.fromkeys("abcd", 2.0), seed=s))["verdict"]["tone"] == "yes"
        for s in range(60)
    )
    assert wrong <= 7  # przy bledzie 5% szansa na wiecej to okolo 2%


def test_pudelko_z_awaria_nie_liczy_sie_do_wyniku() -> None:
    turns = _turns({"a": 1.0, "b": 1.0})
    for t in turns:
        if t.rhythm_name == "a":
            t.responses["live1"] = 500.0
            t.ignored = ["live1"]
    d = _view(turns)
    assert max(abs(p["mean"]) for p in d["phrases"]) < 5


# -------------------------------------------------------- jedno pudelko ---
def test_pudelka_o_przeciwnych_gustach_widac_dopiero_osobno() -> None:
    turns = _turns(dict.fromkeys("abcd", 2.0), per_day=80)
    for t in turns:
        shift = {"a": 3.0, "b": -3.0}.get(t.rhythm_name, 0.0)
        for name, sign in (("live1", 1), ("live2", 1), ("live3", -1), ("live4", -1)):
            t.responses[name] += sign * shift
    together = _view(turns)
    assert together["verdict"]["tone"] == "no"
    assert "wybierz jedno" in together["verdict"]["text"]
    assert _view(turns, "live1")["phrases"][0]["name"] == "a"
    assert _view(turns, "live3")["phrases"][0]["name"] == "b"


def test_nieznane_pudelko_to_srednia() -> None:
    turns = _turns({"a": 1.0, "b": 4.0})
    assert _view(turns, "killed1") == _view(turns)


# ----------------------------------------------------------------- dni ---
def test_slabnaca_reakcja_jest_widoczna_z_dnia_na_dzien() -> None:
    d = _view(_turns({"a": 5.0, "b": 5.0, "c": 5.0}, days=4, fade=1.0))
    assert d["days"] == ["Dzień 1", "Dzień 2", "Dzień 3", "Dzień 4"]
    assert d["change"]["title"] == "Z dnia na dzień reaguje coraz słabiej"
    means = [x["mean"] for x in d["phrases"][0]["days"]]
    assert means[0] > means[-1] + 1


def test_jeden_dzien_nie_ma_zmiany() -> None:
    d = _view(_turns({"a": 1.0, "b": 4.0}))
    assert d["change"]["tone"] == "wait"


def test_powolne_plywanie_sygnalu_nie_jest_zmiana_probki() -> None:
    """Sasiednie tury sa podobne; liczone osobno dawaly falszywa zmiane w co piatej probie."""
    rng = np.random.default_rng(3)
    days = np.repeat(np.arange(3), 36)
    labels = np.tile(np.arange(4), 27)
    wrong = 0
    for _ in range(200):
        x = np.zeros(days.size)
        for i in range(1, x.size):
            x[i] = 0.85 * x[i - 1] + rng.normal()
        wrong += sample_trend(x, labels, days, np.arange(days.size))[1] < 0.05
    assert wrong <= 24


def test_gorszy_dzien_nie_robi_ulubionej() -> None:
    """Fraza grana prawie tylko w slabszym dniu nie jest przez to gorsza."""
    days = np.repeat([0, 1], 40)
    wrong = 0
    for seed in range(60):
        rng = np.random.default_rng(seed)
        labels = np.concatenate([rng.integers(0, 2, 40), np.full(38, 1), [0, 0]])
        values = rng.normal(0, 1, 80) + 5.0 * (days == 0)
        wrong += bool((standouts(values, labels, days)[1] < 0.05).any())
    assert wrong <= 7


def test_prawdziwy_pomiar_ma_daty_z_kalendarza() -> None:
    session = _session(_turns({"a": 1.0, "b": 4.0}, days=2), simulated=False)
    assert analyze(DataSet("r", "r", False, [session]))["days"] == ["1 gru", "2 gru"]


# ------------------------------------------------------- laczenie sesji ---
def test_symulacje_nigdy_nie_lacza_sie_z_prawdziwymi() -> None:
    turns = _turns({"a": 1.0, "b": 4.0}, per_day=10)
    day = timedelta(days=1)
    real = [
        _session(turns, name=f"r{i}", simulated=False, created=START + i * day) for i in range(3)
    ]
    sims = [_session(turns, name=f"s{i}", created=START + i * day) for i in range(2)]
    sets = data_sets([*sims, *real], real[2].folder)
    assert [len(d.sessions) for d in sets] == [3, 1, 1, 1]
    assert [d.simulated for d in sets] == [False, False, True, True]
    assert all(len({s.simulated for s in d.sessions}) == 1 for d in sets)
    assert "nagrań: 3" in sets[0].label


def test_inny_uklad_to_osobne_dane() -> None:
    cfg = default_config()
    weaker = replace(cfg, stimulus=replace(cfg.stimulus, amplitude_v=0.2))
    turns = _turns({"a": 1.0, "b": 4.0}, per_day=10)
    a = _session(turns, name="a", simulated=False)
    b = _session(turns, name="b", simulated=False, config=weaker)
    assert [len(d.sessions) for d in data_sets([a, b], a.folder)] == [1, 1]


def test_rozne_frazy_o_tej_samej_nazwie_sa_rozdzielone() -> None:
    first = _turns({"a": 1.0, "b": 4.0}, per_day=20)
    second = _turns({"c": 1.0, "d": 4.0}, per_day=20)
    for t in (*first, *second):
        if t.rhythm_name != "cisza":
            t.rhythm_name = "fraza-01" if t.rhythm_name in "ac" else "fraza-02"
    data = DataSet("r", "r", False, [_session(first), _session(second, name="b")])
    names = {p["name"] for p in analyze(data)["phrases"]}
    assert names == {"fraza-01", "fraza-02", "fraza-01 (2)", "fraza-02 (2)"}


# --------------------------------------------------------------- z dysku ---
def test_zapisana_sesja_z_symulatora_trafia_na_ekran(session: Session) -> None:
    d = Preferences(session.path).view()
    assert d["simulated"] is True
    assert d["days"] == ["Dzień 1", "Dzień 2"]
    assert d["turns"] == sum("x" in t.pattern for t in session.turns)
    json.dumps(d, allow_nan=False)


def test_nowa_tura_odswieza_wynik(tmp_path: Path, short_config: ExperimentConfig) -> None:
    turns = _turns({"a": 1.0, "b": 4.0}, per_day=12)
    screen = Preferences(tmp_path / "teraz")
    with SessionWriter(tmp_path / "teraz", short_config, device={"simulated": False}) as writer:
        assert screen.view()["turns"] == 0
        for t in turns:
            writer.write_turn(t)
        assert screen.view()["turns"] == 10


def test_uszkodzona_sesja_obok_nie_psuje_ekranu(session: Session) -> None:
    for name, text in {"zla": "{", "obca": "[]", "pusta": "{}"}.items():
        (session.path.parent / name).mkdir()
        (session.path.parent / name / "session.json").write_text(text, encoding="utf-8")
    assert len(Preferences(session.path).view()["sets"]) == 1


def test_brak_informacji_o_ukladzie_znaczy_symulator(session: Session) -> None:
    meta_path = session.path / "session.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["device"] = {}
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    assert Preferences(session.path).view()["simulated"] is True


# --------------------------------------------------------------- serwer ---
def _get(server: PanelServer, path: str) -> tuple[int, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=30.0)
    conn.request("GET", path)
    reply = conn.getresponse()
    body = reply.read()
    conn.close()
    return reply.status, body


def test_panel_podaje_wynik_tylko_z_kluczem(session: Session) -> None:
    hub = PanelHub(session.config, simulated=True)
    with PanelServer(hub, port=0, key="klucz") as server:
        assert _get(server, "/api/likes?k=klucz")[0] == 404
        hub.preferences = Preferences(session.path)
        assert _get(server, "/api/likes")[0] == 403
        status, body = _get(server, "/api/likes?k=klucz&set=../../etc&box=live2")
        assert status == 200
        assert json.loads(body)["box"] == "live2"
        for asset in ("/likes.js", "/likes.css"):
            assert _get(server, asset)[0] == 200
