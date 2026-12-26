"""Tryb koncertowy: pamiec sesji, adresy panelu i ksztalt cyfrowej grzybni."""

from __future__ import annotations

import hashlib
import http.client
import json
import shutil
import subprocess
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

from mycelial_orchestra.ai.selector import TurnPlan
from mycelial_orchestra.album import Album
from mycelial_orchestra.concert import ConcertMemory
from mycelial_orchestra.config import ExperimentConfig
from mycelial_orchestra.panel import PanelHub, PanelServer
from mycelial_orchestra.recording import Session
from mycelial_orchestra.rhythms import Rhythm


@pytest.fixture
def data(tmp_path: Path) -> Path:
    return tmp_path / "data"  # w `tmp_path` lezy juz sesja z symulatora


def _session(root: Path, source: Session, name: str, created: str, agents: list[str]) -> Path:
    """Kopia sesji z symulatora, w ktorej kolejne tury gral ktos z `agents`."""
    path = root / name
    shutil.copytree(source.path, path)
    meta = json.loads((path / "session.json").read_text(encoding="utf-8"))
    meta["created_utc"] = created
    (path / "session.json").write_text(json.dumps(meta), encoding="utf-8")
    turn = source.turns[0].to_json()
    rows = [
        turn
        | {"index": i, "agent": who, "rhythm_name": f"fraza-{i:02d}", "pattern": "x..x" * 8}
        | {"levels": "9003" * 8, "tones": "5007" * 8}
        for i, who in enumerate(agents)
    ]
    text = "".join(json.dumps(r) + "\n" for r in rows)
    (path / "turns.jsonl").write_text(text, encoding="utf-8")
    return path


def _files(root: Path) -> dict[str, tuple[str, int]]:
    return {
        str(p.relative_to(root)): (hashlib.sha1(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
        for p in root.rglob("*")
        if p.is_file()
    }


# ------------------------------------------------------------------ pamiec ---
def test_pamieta_frazy_czlowieka_od_najstarszej_sesji(data: Path, session: Session) -> None:
    _session(data, session, "b", "2026-12-26T10:00:00+00:00", ["human", "thompson", "human"])
    _session(data, session, "a", "2026-12-27T10:00:00+00:00", ["random", "human"])
    before = _files(data)
    rows = ConcertMemory(Album(root=data)).view()["sessions"]
    assert [r["created"][:10] for r in rows] == ["2026-12-26", "2026-12-27"]
    assert [[p["index"] for p in r["phrases"]] for r in rows] == [[0, 2], [1]]
    assert rows[0]["phrases"][0]["levels"] == "9003" * 8
    assert rows[0]["simulated"] is True
    assert _files(data) == before  # sesje to dane pomiarowe


def test_trwajaca_sesja_jest_ostatnia_i_przybywa_jej_fraz(data: Path, session: Session) -> None:
    _session(data, session, "stara", "2026-12-26T10:00:00+00:00", ["human"])
    now = _session(data, session, "nowa", "2020-01-01T10:00:00+00:00", [])
    memory = ConcertMemory(Album(now, root=data))
    rows = memory.view()["sessions"]
    assert [(r["current"], len(r["phrases"])) for r in rows] == [(False, 1), (True, 0)]

    line = (data / "stara" / "turns.jsonl").read_text(encoding="utf-8")
    # druga tura jest w polowie zapisu, wiec jeszcze sie nie liczy
    (now / "turns.jsonl").write_text(line + line[:40], encoding="utf-8")
    assert len(memory.view()["sessions"][1]["phrases"]) == 1


def test_puste_i_uszkodzone_sesje_nie_psuja_koncertu(data: Path, session: Session) -> None:
    _session(data, session, "dobra", "2026-12-26T10:00:00+00:00", ["human"])
    _session(data, session, "pusta", "2026-12-26T11:00:00+00:00", [])
    broken = _session(data, session, "zla", "2026-12-26T12:00:00+00:00", ["human"])
    (broken / "session.json").write_text("{", encoding="utf-8")
    zeros = _session(data, session, "zera", "2026-12-26T13:00:00+00:00", ["human"])
    (zeros / "turns.jsonl").write_bytes(b"\0" * 64 + b"\n")
    assert len(ConcertMemory(Album(root=data)).view()["sessions"]) == 1


# ------------------------------------------------------------------- panel ---
def _ask(server: PanelServer, method: str, path: str, body: str | None = None) -> tuple[int, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5.0)
    conn.request(method, path, body=body, headers={"X-Myco-Key": "klucz"})
    reply = conn.getresponse()
    data = reply.read()
    conn.close()
    return reply.status, json.loads(data) if data[:1] == b"{" else data


def test_panel_podaje_pamiec_tylko_z_kluczem(
    data: Path, session: Session, short_config: ExperimentConfig
) -> None:
    _session(data, session, "a", "2026-12-26T10:00:00+00:00", ["human"])
    album = Album(root=data)
    with PanelServer(PanelHub(short_config), port=0, key="klucz", album=album) as server:
        assert _ask(server, "GET", "/api/concert")[0] == 403
        status, reply = _ask(server, "GET", "/api/concert?k=klucz")
        assert status == 200
        assert len(reply["sessions"][0]["phrases"]) == 1
        for name in ("concert.js", "concert.css", "mycelium.js"):
            assert _ask(server, "GET", f"/{name}")[0] == 200


def test_pelny_ekran_w_przegladarce_zostaje_stronie_a_w_oknie_programowi(
    short_config: ExperimentConfig,
) -> None:
    with PanelServer(PanelHub(short_config), port=0, key="klucz") as server:
        assert _ask(server, "GET", "/api/concert?k=klucz")[1] == {"sessions": []}
        assert _ask(server, "POST", "/api/stage", '{"on":true}')[1]["where"] == "page"
        asked: list[bool] = []
        server.stage = lambda on: asked.append(on) or "screen"  # type: ignore[func-returns-value]
        assert _ask(server, "POST", "/api/stage", '{"on":true}')[1]["where"] == "screen"
        assert _ask(server, "POST", "/api/stage", '{"on":false}')[0] == 200
        assert asked == [True, False]


def test_rytm_niesie_numer_tury_zeby_galaz_nie_urosla_dwa_razy(
    short_config: ExperimentConfig,
) -> None:
    hub = PanelHub(short_config)
    hub.on_turn_start(7, None)
    slots = short_config.stimulus.slots
    rhythm = Rhythm("r", (1,) + (0,) * (slots - 1))
    hub.on_rhythm(TurnPlan(index=0, rhythm=rhythm, agent="human", kind="human"))
    assert hub.snapshot()["rhythm"]["index"] == 7


# ----------------------------------------------------------------- ksztalt ---
SHAPE = """
import { Mycelium } from "./mycelium.mjs";
const pattern = "x..xx.x.x...x.x.x..x............";
function make(sessions, phrases) {
  const shape = new Mycelium();
  for (let s = 0; s < sessions; s++) {
    shape.session(`sesja-${s}`);
    for (let i = 0; i < phrases; i++) shape.phrase(`sesja-${s}`, { index: i, name: "f", pattern });
  }
  return shape;
}
const look = (shape) => shape.branches.map((b) => b.segments);
const small = make(3, 4);
const before = JSON.stringify(look(small));
const grown = small.phrase("sesja-2", { index: 4, name: "f", pattern });
const crowd = make(40, 10);
const { box } = crowd;
console.log(JSON.stringify({
  same: before === JSON.stringify(look(make(3, 4))),
  kept: JSON.stringify(look(small).slice(0, -1)) === before,
  later: JSON.stringify(look(small)) === JSON.stringify(look((() => {
    const again = make(3, 4);
    again.phrase("sesja-2", { index: 4, name: "f", pattern });
    return again;
  })())),
  beads: grown.beads.length,
  known: [small.has("sesja-2", 4), small.has("sesja-2", 5), small.has("obca", 0)],
  finite: look(crowd).flat(2).every(Number.isFinite),
  orders: look(crowd).flat().every((s) => s[6] >= 0 && s[6] <= 1),
  wide: (box.right - box.left) / (box.bottom - box.top),
  // najgesciej zabudowany kwadrat 10 na 10; w przepelnionym srodku byly tysiace
  dense: Math.max(...Object.values(Object.groupBy(look(crowd).flat(),
    (s) => `${Math.floor(s[0] / 10)},${Math.floor(s[1] / 10)}`)).map((g) => g.length)),
}));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="wymaga node")
def test_grzybnia_odrasta_zawsze_tak_samo(tmp_path: Path) -> None:
    web = resources.files("mycelial_orchestra") / "web"
    for name in ("mycelium", "colony"):
        text = (web / f"{name}.js").read_text(encoding="utf-8")
        text = text.replace('"/colony.js"', '"./colony.mjs"')
        (tmp_path / f"{name}.mjs").write_text(text, encoding="utf-8")
    script = tmp_path / "proba.mjs"
    script.write_text(SHAPE, encoding="utf-8")
    done = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    found = json.loads(done.stdout)
    assert found["same"] and found["kept"] and found["later"]
    assert found["beads"] == 9  # tyle uderzen ma fraza
    assert found["known"] == [True, False, False]
    assert found["finite"] and found["orders"]
    assert found["wide"] > 1.1
    assert found["dense"] < 600
