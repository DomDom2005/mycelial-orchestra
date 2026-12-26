"""Album: lista sesji, takze uszkodzonych, i nagrania MP3."""

from __future__ import annotations

import gzip
import hashlib
import http.client
import json
import os
import shutil
import sys
import time
import wave
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import quote

import numpy as np
import pytest

from mycelial_orchestra import album as album_module
from mycelial_orchestra.album import Album, album_notes, render_mp3
from mycelial_orchestra.config import ExperimentConfig
from mycelial_orchestra.orchestra import Orchestra
from mycelial_orchestra.panel import PanelHub, PanelServer
from mycelial_orchestra.recording import Session, SessionWriter, load_session

LONG_AGO = time.time() - 86_400


@pytest.fixture
def data(tmp_path: Path, session: Session) -> Path:
    """Katalog `data` z jedna gotowa sesja, skopiowana z symulatora."""
    root = tmp_path / "data"
    shutil.copytree(session.path, root / "gotowa")
    return root


def _copy(data: Path, name: str, **meta: Any) -> Path:
    path = data / name
    shutil.copytree(data / "gotowa", path)
    meta_path = path / "session.json"
    saved = json.loads(meta_path.read_text(encoding="utf-8")) | meta
    saved = {k: v for k, v in saved.items() if v is not None}
    meta_path.write_text(json.dumps(saved), encoding="utf-8")
    os.utime(path / "signal.csv", (LONG_AGO, LONG_AGO))
    return path


def _by_folder(album: Album) -> dict[str, dict[str, Any]]:
    return {row["folder"]: row for row in album.entries()}


def _fingerprint(root: Path) -> dict[str, tuple[str, int]]:
    return {
        str(p): (hashlib.sha1(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


# ------------------------------------------------------------------- lista ---
def test_lista_opisuje_sesje_i_zaczyna_od_najnowszej(data: Path, session: Session) -> None:
    _copy(data, "stara", created_utc="2020-01-01T10:00:00+00:00")
    rows = Album(root=data).entries()
    assert [r["folder"] for r in rows] == ["gotowa", "stara"]
    assert rows[0]["state"] == "done"
    assert rows[0]["simulated"] is True
    assert rows[0]["turns"] == 16
    assert rows[0]["recorded_s"] == session.n_samples / session.sample_rate_hz
    assert rows[0]["music_s"] == pytest.approx(rows[0]["recorded_s"] / 30)


def test_brak_katalogu_to_pusty_album(tmp_path: Path) -> None:
    assert Album(root=tmp_path / "nie-ma").entries() == []


def test_sesja_przerwana_jest_na_liscie_i_da_sie_jej_posluchac(data: Path) -> None:
    path = _copy(data, "urwana", closed_utc=None, n_samples=None)
    text = (path / "signal.csv").read_text()
    (path / "signal.csv").write_text(text[: len(text) // 2 - 3])  # koniec w srodku wiersza
    os.utime(path / "signal.csv", (LONG_AGO, LONG_AGO))
    album = Album(root=data)
    row = _by_folder(album)["urwana"]
    assert row["state"] == "cut"
    assert 0 < row["recorded_s"] < _by_folder(album)["gotowa"]["recorded_s"]
    assert len(album.track(row["id"])[0]) > 1000


def test_zera_na_koncu_po_zaniku_zasilania(data: Path) -> None:
    path = _copy(data, "zera", closed_utc=None)
    with (path / "signal.csv").open("ab") as fh:
        fh.write(b"9999.000,20.0,60.0" + b",0.001" * 8 + b"\0" * 500)
    os.utime(path / "signal.csv", (LONG_AGO, LONG_AGO))
    album = Album(root=data)
    assert album.track(_by_folder(album)["zera"]["id"])[0]


def test_wznowiona_i_znowu_urwana_nie_udaje_skonczonej(data: Path) -> None:
    _copy(data, "wznowiona", resumed_utc=["2999-01-01T00:00:00+00:00"])
    assert _by_folder(Album(root=data))["wznowiona"]["state"] == "cut"


def test_skompresowana_takze_niedomknieta(data: Path) -> None:
    path = _copy(data, "gz")
    packed = gzip.compress((path / "signal.csv").read_bytes())
    (path / "signal.csv").unlink()
    (path / "signal.csv.gz").write_bytes(packed)
    album = Album(root=data)
    assert _by_folder(album)["gz"]["recorded_s"] == _by_folder(album)["gotowa"]["recorded_s"]
    (path / "signal.csv.gz").write_bytes(packed[: len(packed) // 2])
    row = _by_folder(album)["gz"]
    assert 0 < row["recorded_s"] < _by_folder(album)["gotowa"]["recorded_s"]
    assert album.track(row["id"])[0]


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("session.json", b""),
        ("session.json", b"\0" * 400),
        ("session.json", b"[]"),
        ("session.json", b'{"sample_rate_hz": 1.0}'),
        ("signal.csv", None),
    ],
)
def test_uszkodzona_sesja_nie_psuje_listy(data: Path, name: str, content: bytes | None) -> None:
    path = _copy(data, "zla")
    if content is None:
        (path / name).unlink()
    else:
        (path / name).write_bytes(content)
    album = Album(root=data)
    rows = _by_folder(album)
    assert rows["gotowa"]["state"] == "done"
    assert rows["zla"]["state"] == "broken"
    assert rows["zla"]["created"]
    with pytest.raises(ValueError, match="uszkodzone"):
        album.track(rows["zla"]["id"])


def test_pusty_plik_z_sygnalem_to_za_krotka_sesja(data: Path) -> None:
    path = _copy(data, "pusta")
    (path / "signal.csv").write_bytes(b"")
    os.utime(path / "signal.csv", (LONG_AGO, LONG_AGO))
    album = Album(root=data)
    row = _by_folder(album)["pusta"]
    assert row["state"] == "short"
    with pytest.raises(ValueError, match="za krótka"):
        album.track(row["id"])


def test_trwajaca_sesja_czeka_na_koniec(data: Path, short_config: ExperimentConfig) -> None:
    with SessionWriter(data / "teraz", short_config) as writer:
        album = Album(writer.path, root=data)
        row = _by_folder(album)["teraz"]
        assert row["state"] == "recording"
        with pytest.raises(ValueError, match="nagrywa"):
            album.track(row["id"])
    assert _by_folder(album)["teraz"]["state"] == "short"  # skonczona, ale pusta


def test_sesja_poza_katalogiem_danych_i_jej_sasiedzi(data: Path, tmp_path: Path) -> None:
    album = Album(data / "gotowa", root=tmp_path / "gdzie-indziej")
    assert [r["folder"] for r in album.entries()] == ["gotowa"]
    # ten sam katalog znaleziony dwa razy to nadal jedna sesja
    assert len(Album(data / "gotowa", root=data).entries()) == 1


# ------------------------------------------------------------------ muzyka ---
def test_album_niczego_nie_zmienia_w_danych(data: Path) -> None:
    _copy(data, "urwana", closed_utc=None)
    before = _fingerprint(data)
    album = Album(root=data)
    for row in album.entries():
        album.track(row["id"])
    assert _fingerprint(data) == before


def test_mp3_trwa_tyle_co_na_liscie(data: Path, tmp_path: Path) -> None:
    album = Album(root=data)
    row = album.entries()[0]
    mp3, name = album.track(row["id"])
    assert mp3[0] == 0xFF and mp3[1] & 0xE0 == 0xE0  # poczatek ramki MPEG
    assert len(mp3) * 8 / 128_000 == pytest.approx(row["music_s"], abs=2.0)
    assert name.startswith("Mycelial Orchestra 20") and name.endswith(".mp3")


def test_drugi_odsluch_bierze_gotowe_nagranie(data: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    made = []
    monkeypatch.setattr(album_module, "render_mp3", lambda s: made.append(s.path) or b"mp3")
    album = Album(root=data)
    key = album.entries()[0]["id"]
    album.track(key)
    album.track(key)
    assert len(made) == 1
    (data / "gotowa" / "orkiestra.json").write_text("{}")
    album.track(key)
    assert len(made) == 2


def test_w_czasie_impulsow_slychac_rytm_a_nie_elektronike(session: Session) -> None:
    notes, cfg = album_notes(session)
    rate = session.sample_rate_hz
    guard = session.config.analysis.guard_s
    hits = [n for n in notes if n.source == "rytm"]
    fungus = [n for n in notes if n.source != "rytm"]
    assert hits and fungus
    # stara sesja, bez zapisanej orkiestry: slychac sama zywa grzybnie, na instrumentach
    heard = [n for n in fungus if n.loudness]
    assert {session.group_of(n.source) for n in heard} == {"live"}
    assert all(n.instrument for n in heard)
    for event in (e for e in session.events if "onsets_s" in e):
        first = np.searchsorted(session.times_s, event["t_start_s"]) / rate / cfg.speedup
        last = np.searchsorted(session.times_s, event["t_end_s"] + guard) / rate / cfg.speedup
        assert not [n for n in fungus if first + 0.05 < n.t_s < last - 0.05]


def test_album_gra_zapisany_sklad_orkiestry(session: Session) -> None:
    orchestra = Orchestra.open(session.config.channels, session.path)
    for name in session.channel_names:
        orchestra.tune(name, volume=0)
    orchestra.tune("killed1", instrument="organy", volume=50)
    heard = {
        (n.source, n.instrument)
        for n in album_notes(session)[0]
        if n.loudness and n.source != "rytm"
    }
    assert heard == {("killed1", "organy")}


def test_dluga_sesja_gra_szybciej_a_przerwy_sa_wyciete(session: Session) -> None:
    n = 40_000
    rng = np.random.default_rng(1)
    signals = rng.normal(0, 1e-3, (len(session.channel_names), n))
    signals[:, 10_000:20_000] = np.nan
    signals[0, 30_000:30_005] = np.nan
    long = replace(
        session, signals=signals, times_s=np.arange(n) / session.sample_rate_hz, events=()
    )
    notes, cfg = album_notes(long)
    assert cfg.speedup == pytest.approx(max(30.0, 30_000 / session.sample_rate_hz / 600))
    assert max(x.t_s for x in notes) <= 30_000 / session.sample_rate_hz / cfg.speedup


def test_kanal_bez_danych_milczy(session: Session) -> None:
    signals = session.signals.copy()
    signals[0] = np.nan
    notes, _ = album_notes(replace(session, signals=signals))
    assert session.channel_names[0] not in {n.source for n in notes}


def test_stereo_z_syntezatora_tez_przejdzie(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    def stereo(notes: Any, path: Path, *, cfg: Any) -> Path:
        with wave.open(str(path), "wb") as fh:
            fh.setnchannels(2)
            fh.setsampwidth(2)
            fh.setframerate(48_000)
            fh.writeframes(np.zeros(2 * 48_000, dtype="<i2").tobytes())
        return path

    monkeypatch.setattr(album_module, "to_wav", stereo)
    assert len(render_mp3(session)) * 8 / 192_000 == pytest.approx(1.0, abs=0.2)


# -------------------------------------------------------------------- HTTP ---
@pytest.fixture
def server(data: Path, short_config: ExperimentConfig) -> Iterator[PanelServer]:
    hub = PanelHub(short_config)
    with PanelServer(hub, port=0, key="klucz", album=Album(root=data)) as running:
        yield running


def _get(server: PanelServer, path: str, **headers: str) -> tuple[Any, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=30.0)
    conn.request("GET", path, headers=headers)
    response = conn.getresponse()
    body = response.read()
    conn.close()
    return response, body


def test_strona_dostaje_liste_i_nagranie_po_kawalku(server: PanelServer) -> None:
    response, body = _get(server, "/api/album?k=klucz")
    assert response.status == 200
    key = json.loads(body)["sessions"][0]["id"]
    whole, mp3 = _get(server, f"/album.mp3?k=klucz&id={key}")
    assert (whole.status, whole.getheader("Content-Type")) == (200, "audio/mpeg")
    assert whole.getheader("Content-Disposition") is None
    for text, start, stop in [("0-0", 0, 1), ("100-", 100, len(mp3)), ("-50", -50, len(mp3))]:
        part, body = _get(server, f"/album.mp3?k=klucz&id={key}", Range=f"bytes={text}")
        assert part.status == 206
        assert body == mp3[start:stop]
    assert part.getheader("Content-Range") == f"bytes {len(mp3) - 50}-{len(mp3) - 1}/{len(mp3)}"
    beyond, _ = _get(server, f"/album.mp3?k=klucz&id={key}", Range=f"bytes={len(mp3)}-")
    assert beyond.status == 416
    saved, _ = _get(server, f"/album.mp3?k=klucz&id={key}&save=1")
    assert 'filename="Mycelial Orchestra ' in saved.getheader("Content-Disposition")


def test_album_wymaga_klucza_i_nie_przyjmuje_sciezek(server: PanelServer, data: Path) -> None:
    assert _get(server, "/api/album")[0].status == 403
    assert _get(server, "/album.mp3?id=x&k=zly")[0].status == 403
    for name in ("", "gotowa", "../gotowa", str(data / "gotowa")):
        response, body = _get(server, f"/album.mp3?k=klucz&id={quote(name)}")
        assert response.status == 404
        assert json.loads(body)["error"]


def test_blad_nagrania_dociera_do_strony(
    server: PanelServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "lameenc", None)
    key = json.loads(_get(server, "/api/album?k=klucz")[1])["sessions"][0]["id"]
    response, body = _get(server, f"/album.mp3?k=klucz&id={key}")
    assert response.status == 409
    assert "pip install lameenc" in json.loads(body)["error"]


def test_panel_bez_albumu(short_config: ExperimentConfig) -> None:
    with PanelServer(PanelHub(short_config), port=0, key="klucz") as running:
        assert _get(running, "/api/album?k=klucz")[0].status == 404


def test_w_oknie_album_dziala_po_zakonczeniu_grania(
    data: Path, short_config: ExperimentConfig
) -> None:
    server = PanelServer(PanelHub(short_config), port=0, key="klucz", album=Album(root=data))
    with server:
        server.keep_open = True
    assert server.hub.finished
    assert _get(server, "/api/album?k=klucz")[0].status == 200
    server.close()
    with pytest.raises(OSError):
        _get(server, "/api/album?k=klucz")


def test_stare_nagranie_wczytuje_tez_reszta_programu(data: Path) -> None:
    """Zera na koncu pliku nie moga wywrocic takze `myco report`."""
    path = _copy(data, "zera")
    whole = load_session(path).n_samples
    with (path / "signal.csv").open("ab") as fh:
        fh.write(b"9999.000,20.0,60.0" + b",0.001" * 8 + b"\0" * 500)
    assert load_session(path).n_samples == whole
