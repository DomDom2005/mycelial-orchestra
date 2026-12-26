"""Film z koncertu: swiecaca grzybnia i jej muzyka w jednym pliku MP4.

Film powstaje z zapisanej sesji, a nie z nagrywania ekranu, wiec nie zalezy od
tego, co akurat bylo widac. Obraz i dzwiek biora sie z tej samej listy nut:
blysk pudelka i dzwiek maja ten sam czas, wiec nie moga sie rozjechac.

Jedna tura to jedna scena: najpierw fraza albo rytm, potem odpowiedz grzybni,
dokladnie taka, jaka gra panel (`LivePlayer.on_response`). Do filmu wchodza
najmocniejsze odpowiedzi, a najpierw te na granie czlowieka.

Plik to H.264 i AAC w pionie, czyli to, co odtwarza kazdy telefon. Koduje go
PyAV, ktory ma w sobie ffmpeg, wiec niczego nie trzeba instalowac osobno.
"""

from __future__ import annotations

import contextlib
import importlib
import math
import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import numpy as np
from scipy import ndimage

from .devices.base import Block
from .live import LivePlayer
from .orchestra import INSTRUMENTS, Orchestra
from .phrase import load_repertoire
from .recording import Session, TurnRecord, load_session
from .rhythms import Rhythm
from .sonify import Note, concert_notes, render_wav

WIDTH, HEIGHT, FPS = 1080, 1920, 30
#: Dluzszego filmu nikt nie obejrzy do konca; jedna tura miesci sie zawsze.
MAX_FILM_S = 75.0
#: Tyle sygnalu trzeba na film z samego nasluchu, bez tur.
MIN_LISTEN_S = 300.0
#: Wybrzmienie po ostatniej nucie sceny.
TAIL_S = 1.0
#: Pakiety, bez ktorych filmu nie bedzie; te same co w pyproject.toml.
REQUIREMENTS = ("av>=16", "pillow>=11")

NOT_YET = "film da się zrobić dopiero wtedy, gdy grzybnia odpowie na pierwszy rytm"
ALL_MUTED = "wszystkie pudełka są wyciszone: podgłośnij któreś w części Orkiestra"
NO_SIGNAL = "w tej sesji nie ma sygnału żywej grzybni, więc nie ma kto zagrać"

GROUND = (21, 20, 27)
TEXT = (236, 232, 225)
MUTED = (167, 162, 176)
INK = (233, 225, 210)
GLOW = (255, 184, 84)
PLAYER = (91, 141, 239)

Progress = Callable[[float], None]


class FilmCancelled(Exception):
    """Ktos zamknal program w trakcie robienia filmu."""


# ----------------------------------------------------------------- scenariusz ---
@dataclass(frozen=True, slots=True)
class Scene:
    """Fragment filmu; czasy nut licza sie od poczatku filmu."""

    start_s: float
    end_s: float
    #: od tej chwili odpowiada grzybnia
    answer_s: float
    who: str
    lead: tuple[Note, ...]
    answer: tuple[Note, ...]

    @property
    def notes(self) -> tuple[Note, ...]:
        return self.lead + self.answer


class _Capture:
    """Wyjscie dzwieku, ktore tylko zapamietuje nuty."""

    def __init__(self) -> None:
        self.notes: list[Note] = []

    def play(self, notes: Sequence[Note]) -> None:
        self.notes.extend(notes)

    def advance(self, seconds: float) -> None:
        pass

    def close(self) -> None:
        pass


def _turn_notes(session: Session, turn: TurnRecord, rhythm: Rhythm) -> list[Note]:
    """Nuty tury dokladnie takie, jakie slychac w panelu po fazie sluchania."""
    times, samples = session.turn_window(turn, "listen")
    if times.size < 2:
        return []
    out = _Capture()
    block = Block(samples=samples, t0_s=float(times[0]), sample_rate_hz=session.sample_rate_hz)
    orchestra = Orchestra.as_heard(session)
    LivePlayer(session.config, [out], orchestra=orchestra).on_response(block, rhythm)
    return [n for n in out.notes if n.gain > 0]


def _rhythm_of(turn: TurnRecord, phrases: dict[str, Rhythm]) -> Rhythm:
    phrase = phrases.get(turn.rhythm_name)
    if phrase is not None and phrase.as_string() == turn.pattern:
        return phrase
    return Rhythm.from_string(turn.rhythm_name, turn.pattern, turn.levels, turn.tones)


def _who(turn: TurnRecord, rhythm: Rhythm) -> str:
    if turn.agent == "human":
        return "Gra muzyk" if rhythm.phrase is not None else "Gra człowiek"
    if turn.agent in ("thompson", "ucb"):
        return "Rytm od AI"
    return "Gra rytm"


def _strength(session: Session, turn: TurnRecord) -> float:
    live = [
        value
        for name, value in turn.responses.items()
        if session.group_of(name) == "live" and name not in turn.ignored and math.isfinite(value)
    ]
    return float(np.mean(live)) if live else -math.inf


def plan_film(session: Session, *, max_s: float = MAX_FILM_S) -> tuple[Scene, ...]:
    """Wybierz tury i uloz je w kolejnosci, w jakiej sie zdarzyly."""
    folder = session.path / "frazy"
    slots = session.config.stimulus.slots
    phrases = {
        p.name: p.to_rhythm(slots) for p in (load_repertoire(folder) if folder.is_dir() else ())
    }
    played = [t for t in session.turns if "x" in t.pattern]
    if not played:
        return _listening_film(session, max_s)

    ranked = sorted(played, key=lambda t: (t.agent == "human", _strength(session, t)), reverse=True)
    names = set(session.channel_names)
    chosen: list[tuple[int, Scene]] = []
    total = 0.0
    for turn in ranked:
        rhythm = _rhythm_of(turn, phrases)
        notes = _turn_notes(session, turn, rhythm)
        answer = tuple(n for n in notes if n.source in names)
        lead = tuple(n for n in notes if n.source not in names)
        if not answer:
            continue
        length = max(n.t_s + n.duration_s for n in notes) + TAIL_S
        if chosen and total + length > max_s:
            continue
        total += length
        first = min(n.t_s for n in answer)
        chosen.append((turn.index, Scene(0.0, length, first, _who(turn, rhythm), lead, answer)))
        if max_s - total < 15.0:  # krotsza tura sie nie trafi
            break
    if not chosen:
        orchestra = Orchestra.as_heard(session)
        silent = all(orchestra.seat(name).gain == 0 for name in session.channel_names)
        raise ValueError(ALL_MUTED if silent else NO_SIGNAL)
    scenes = []
    at = 0.4  # chwila na zobaczenie tytulu
    for _, scene in sorted(chosen, key=lambda c: c[0]):
        scenes.append(_moved(scene, at))
        at = scenes[-1].end_s
    return tuple(scenes)


def _moved(scene: Scene, by: float) -> Scene:
    def move(notes: Sequence[Note]) -> tuple[Note, ...]:
        return tuple(replace(n, t_s=n.t_s + by) for n in notes)

    return Scene(
        0.0 if by < 1.0 else by,
        scene.end_s + by,
        scene.answer_s + by,
        scene.who,
        move(scene.lead),
        move(scene.answer),
    )


def _listening_film(session: Session, max_s: float) -> tuple[Scene, ...]:
    """Sesja bez rytmow: najzywszy fragment tego, co grzybnia grala sama."""
    if session.turns:
        raise ValueError(NOT_YET)
    if session.n_samples < MIN_LISTEN_S * session.sample_rate_hz:
        raise ValueError(f"za mało nagrania: film wymaga {MIN_LISTEN_S / 60:g} minut sygnału")
    alive = [
        name
        for name in session.channel_names
        if session.group_of(name) == "live" and np.isfinite(session.channel(name)).any()
    ]
    if not alive:
        raise ValueError(NO_SIGNAL)
    notes = [n for n in concert_notes(session) if n.gain > 0]
    if not notes:
        raise ValueError(ALL_MUTED)
    last = max(n.t_s for n in notes)
    starts = np.arange(0.0, max(last - max_s, 0.0) + 1.0, 5.0)
    times = np.array([n.t_s for n in notes])
    loud = np.array([max(0, n.velocity - 45) for n in notes], dtype=float)
    scores = [float(loud[(times >= s) & (times < s + max_s)].sum()) for s in starts]
    start = float(starts[int(np.argmax(scores))])
    part = tuple(
        replace(n, t_s=n.t_s - start, duration_s=min(n.duration_s, start + max_s - n.t_s))
        for n in notes
        if start <= n.t_s < start + max_s
    )
    end = max(n.t_s + n.duration_s for n in part) + TAIL_S
    return (Scene(0.0, end, 0.0, "", (), part),)


# ------------------------------------------------------------------ grzybnia ---
def _random(seed: int) -> Callable[[], float]:
    """Ten sam generator co w `web/colony.js`: te same pudelka co w panelu."""
    state = seed & 0xFFFFFFFF

    def imul(x: int, y: int) -> int:
        return (x * y) & 0xFFFFFFFF

    def rand() -> float:
        nonlocal state
        state = (state + 0x6D2B79F5) & 0xFFFFFFFF
        t = imul(state ^ (state >> 15), 1 | state)
        t = ((t + imul(t ^ (t >> 7), 61 | t)) & 0xFFFFFFFF) ^ t
        return (t ^ (t >> 14)) / 4294967296

    return rand


def grow(rand: Callable[[], float]) -> list[tuple[float, float, float, float, float, float]]:
    """Strzepki w kole o promieniu 1: x0, y0, x1, y1, droga od srodka 0..1, grubosc.

    Przepisane z `grow` w `web/colony.js`; `test_film.py` pilnuje zgodnosci.
    """
    step, cell = 0.026, 0.022
    taken: dict[tuple[int, int], int] = {}
    rim = [0.84 + 0.16 * rand() for _ in range(9)]

    def edge(angle: float) -> float:
        p = ((angle / (2 * math.pi) + 1) % 1) * len(rim)
        i = int(p)
        f = p - i
        return rim[i] * (1 - f) + rim[(i + 1) % len(rim)] * f

    n = 15
    tips = [(0.0, 0.0, (i / n) * 2 * math.pi + 0.4 * rand(), 0.0, 1.0, i) for i in range(n)]
    ids = n
    out = []
    while tips and len(out) < 3200:
        following = []
        for x0, y0, h, d, w, owner in tips:
            h += (rand() - 0.5) * 0.5
            if d > 0.1:
                h += 0.1 * math.sin(math.atan2(y0, x0) - h)
            x = x0 + step * math.cos(h)
            y = y0 + step * math.sin(h)
            out.append((x0, y0, x, y, d, w))
            place = (math.floor(x / cell + 0.5), math.floor(y / cell + 0.5))
            met = taken.get(place, owner) != owner and d > 0.12
            if met or math.hypot(x, y) > edge(math.atan2(y, x)):
                continue
            taken[place] = owner
            thin = max(0.26, w * 0.985)
            following.append((x, y, h, d + step, thin, owner))
            if rand() < 0.17:
                side = -1 if rand() < 0.5 else 1
                following.append(
                    (x, y, h + side * (0.45 + 0.5 * rand()), d + step, thin * 0.62, ids)
                )
                ids += 1
        tips = following
    far = max(s[4] for s in out)
    return sorted(((*s[:4], s[4] / far, s[5]) for s in out), key=lambda s: s[4])


class _Box:
    """Jedno pudelko: nieruchomy rysunek i mapa, po ktorej biegnie swiatlo."""

    #: tyle poziomow maja mapy jasnosci i drogi od srodka
    LEVELS = 64
    #: w tyle sekund swiatlo dobiega do brzegu
    TRAVEL_S = 0.9

    def __init__(self, seed: int, radius: int, notes: Sequence[Note]) -> None:
        from PIL import Image, ImageDraw

        self.notes = sorted(notes, key=lambda n: n.t_s)
        self._longest = max((n.duration_s for n in notes), default=0.0)
        self._times = np.array([n.t_s for n in self.notes])
        self.size = size = int(2.3 * radius)
        lines = grow(_random(seed * 7919 + 17))
        fine = 3  # rysujemy trzy razy wieksze i zmniejszamy: gladkie linie

        def paint(value: Callable[[float], float], width: float, scale: int) -> np.ndarray:
            image = Image.new("L", (size * scale, size * scale))
            pen = ImageDraw.Draw(image)
            middle, r = size * scale / 2, radius * scale
            unit = scale * radius / 190  # grubosci sa z panelu, gdzie promien to 190
            for x0, y0, x1, y1, d, w in reversed(lines):
                pen.line(
                    (middle + x0 * r, middle + y0 * r, middle + x1 * r, middle + y1 * r),
                    fill=int(255 * value(d)),
                    width=max(1, round(max(0.7, width * w) * unit)),
                )
            if scale > 1:
                image = image.resize((size, size), Image.Resampling.BOX)
            return np.asarray(image, dtype=np.float32) / 255

        ink = paint(lambda d: 0.66 - 0.36 * d, 1.8, fine)[..., None]
        self.base = (np.array(GROUND) * (1 - ink) + np.array(INK) * ink).astype(np.uint8)
        self.room = 255 - self.base

        sharp = paint(lambda d: 1.0 - 0.45 * d, 2.6, fine)
        halo = ndimage.gaussian_filter(sharp, radius / 22)
        mask = np.clip(sharp + 1.7 * halo, 0, 1)
        # kazdy piksel swieci razem z najblizsza strzepka
        way = paint(lambda d: (1 + 254 * d) / 255, 2.0, 1)
        nearest = ndimage.distance_transform_edt(
            way == 0, return_distances=False, return_indices=True
        )
        way = way[tuple(nearest)]
        top = self.LEVELS - 1
        place = np.round(mask * top) * self.LEVELS + np.round(way * top)
        self._place = place.astype(np.intp)

        y, x = np.mgrid[:size, :size] - size / 2
        needle = np.minimum(np.hypot(x - 0.3 * radius, y), np.hypot(x + 0.3 * radius, y))
        self._reach = 0.5 * radius
        self._ring = np.minimum(needle * 2, 1023).astype(np.intp)
        dot = np.clip(6.0 - needle, 0, 1)[..., None]
        self.base = (self.base * (1 - dot) + np.array((201, 197, 209)) * dot).astype(np.uint8)
        self.room = 255 - self.base

    def light(self, t: float) -> np.ndarray:
        """Jasnosc wzdluz strzepek, od srodka do brzegu, w chwili `t`."""
        d = np.linspace(0.0, 1.0, self.LEVELS)
        out = np.zeros(self.LEVELS)
        first = int(np.searchsorted(self._times, t - max(self._longest, 3.0)))
        for note in self.notes[first : int(np.searchsorted(self._times, t, side="right"))]:
            age = t - note.t_s
            power = min(1.0, 1.1 * (note.velocity / 127) ** 1.3)
            behind = age / self.TRAVEL_S - d
            wave = np.where(behind >= 0, np.exp(-np.maximum(behind, 0) / 0.2), 0.0)
            core = np.exp(-d / 0.15) * math.exp(-age / 0.3)
            held = 0.3 * max(0.0, 1 - age / note.duration_s) if note.duration_s > 0 else 0.0
            out += power * (wave + core + held)
        return np.minimum(out, 1.4)

    def draw(self, t: float, flash: float) -> np.ndarray:
        """Pudelko w chwili `t`; `flash` 0..1 to blysk igiel przy uderzeniu."""
        light = self.light(t)
        picture = self.base
        if light.max() > 0.01:
            amount = np.linspace(0, 1, self.LEVELS)[:, None] * light[None, :]
            color = amount[..., None] * np.array(GLOW)
            color += np.maximum(amount - 0.75, 0)[..., None] * np.array((60, 160, 230))
            table = np.minimum(color, 255).astype(np.uint8).reshape(-1, 3)
            picture = self.base + np.minimum(np.take(table, self._place, axis=0), self.room)
        if flash > 0.03:
            r = np.arange(1024) / 2
            ring = np.exp(-(((r - 6 - (1 - flash) * self._reach) / 3.0) ** 2)) * flash
            ring += np.exp(-((r / 10) ** 2)) * flash
            table = (np.minimum(ring, 1)[:, None] * np.array(PLAYER)).astype(np.uint8)
            picture = picture + np.minimum(np.take(table, self._ring, axis=0), 255 - picture)
        return picture


# -------------------------------------------------------------------- obraz ---
_FONTS = {
    False: ("segoeui.ttf", "DejaVuSans.ttf", "Arial.ttf", "LiberationSans-Regular.ttf"),
    True: ("seguisb.ttf", "DejaVuSans-Bold.ttf", "Arial Bold.ttf", "LiberationSans-Bold.ttf"),
}


def _font(size: int, bold: bool = False) -> Any:
    from PIL import ImageFont

    for name in _FONTS[bold]:
        with contextlib.suppress(OSError):
            return ImageFont.truetype(name, size)
    return ImageFont.load_default(size)


class _Painter:
    """Sklada klatki. Wszystko, co sie nie rusza, jest narysowane raz."""

    ROLL = (60, 1500, 1020, 1730)  # nuty sceny: lewo, gora, prawo, dol

    def __init__(self, session: Session, scenes: Sequence[Scene]) -> None:
        self.scenes = scenes
        channels = list(session.config.channels)
        playing = {n.source for s in scenes for n in s.answer}
        shown = [(i, c) for i, c in enumerate(channels) if c.group == "live" or c.name in playing]
        columns = {1: 1, 2: 1, 3: 2, 4: 2, 5: 2, 6: 2}.get(len(shown), 3)
        rows = math.ceil(len(shown) / columns)
        top, bottom = 270, 1390
        tile_w, tile_h = 1040 / columns, (bottom - top) / rows
        radius = int(min(tile_w * 0.47, (tile_h - 50) / 2, 470))
        self._lead_times = np.array([n.t_s for s in scenes for n in s.lead])

        image, pen = self._canvas(WIDTH, HEIGHT)
        self._write(pen, (WIDTH / 2, 120), "Mycelial Orchestra", _font(76, True), TEXT)
        simulated = bool(session.meta.get("device", {}).get("simulated"))
        day = str(session.meta.get("created_utc", ""))[:10]
        date = ".".join(reversed(day.split("-"))) if day else ""
        kind = "symulowana grzybnia" if simulated else "żywa grzybnia boczniaka"
        self._write(pen, (WIDTH / 2, 200), f"{kind}, {date}", _font(38), MUTED)
        speed = f"{session.config.sonify.speedup:g}"
        foot = f"Odpowiedź grzybni przyspieszona {speed} razy"
        self._write(pen, (WIDTH / 2, 1800), foot, _font(34), MUTED)

        self.boxes: list[tuple[int, int, _Box]] = []
        for k, (i, channel) in enumerate(shown):
            row = k // columns
            in_row = min(columns, len(shown) - row * columns)
            x = WIDTH / 2 + (k % columns - (in_row - 1) / 2) * tile_w
            y = top + row * tile_h + radius
            notes = [n for s in scenes for n in s.answer if n.source == channel.name]
            box = _Box(i + 1, radius, notes)
            self.boxes.append((int(x - box.size / 2), int(y - box.size / 2), box))
            sound = INSTRUMENTS.get(notes[0].instrument) if notes else None
            label = f"{channel.name}: {sound.label}" if sound else channel.name
            self._write(pen, (x, y + radius + 24), label, _font(32), MUTED)
        self.still = np.asarray(image).copy()
        self._scene: Scene | None = None

    @staticmethod
    def _canvas(width: int, height: int) -> tuple[Any, Any]:
        from PIL import Image, ImageDraw

        image = Image.new("RGB", (width, height), GROUND)
        return image, ImageDraw.Draw(image)

    @staticmethod
    def _write(pen: Any, at: tuple[float, float], text: str, font: Any, color: Any) -> None:
        pen.text(at, text, font=font, fill=color, anchor="mm")

    def _open(self, scene: Scene) -> None:
        """Podpisy i nuty sceny: wersja przygaszona i ta, ktora juz zabrzmiala."""
        self._scene = scene
        self._captions = []
        for text, color in ((scene.who, PLAYER), ("Odpowiada grzybnia", GLOW)):
            image, pen = self._canvas(WIDTH, 80)
            self._write(pen, (WIDTH / 2, 40), text, _font(52, True), color)
            self._captions.append(np.asarray(image))

        left, top, right, bottom = self.ROLL
        width, height = right - left, bottom - top
        drums = [n for n in scene.lead if n.channel == 9]
        pitches = [n.midi_note for n in scene.notes if n.channel != 9]
        low, high = min(pitches), max(pitches)
        floor = height - (34 if drums else 8)
        row = min(16.0, (floor - 8) / (high - low + 1))
        self._rolls = []
        for strength in (0.3, 1.0):
            image, pen = self._canvas(width, height)
            for note in sorted(scene.notes, key=lambda n: n.velocity):
                color = GLOW if note in scene.answer else PLAYER
                part = strength * (0.35 + 0.65 * min(1.0, note.velocity / 110))
                fill = tuple(round(g + (c - g) * part) for g, c in zip(GROUND, color, strict=True))
                x0 = self._x(note.t_s) - left
                if note.channel == 9:
                    y0, y1, x1 = height - 24, height - 4, x0 + 8
                else:
                    y0 = 8 + (high - note.midi_note) / (high - low + 1) * (floor - 8)
                    y1 = y0 + row
                    x1 = max(x0 + 5, self._x(note.t_s + note.duration_s) - left - 3)
                pen.rounded_rectangle((x0, y0, x1, y1), 3, fill=fill)
            self._rolls.append(np.asarray(image))

    def _x(self, t: float) -> float:
        assert self._scene is not None
        left, _, right, _ = self.ROLL
        scene = self._scene
        return left + (t - scene.start_s) / (scene.end_s - scene.start_s) * (right - left)

    def frame(self, t: float) -> np.ndarray:
        scene = next((s for s in self.scenes if t < s.end_s), self.scenes[-1])
        if scene is not self._scene:
            self._open(scene)
        picture = self.still.copy()
        k = int(np.searchsorted(self._lead_times, t, side="right"))
        flash = math.exp(-(t - self._lead_times[k - 1]) / 0.14) if k else 0.0
        for x, y, box in self.boxes:
            # rogi kwadratow moga na siebie zachodzic: bierzemy jasniejszy piksel
            place = picture[y : y + box.size, max(x, 0) : x + box.size]
            drawn = box.draw(t, flash)[: place.shape[0], max(-x, 0) :][:, : place.shape[1]]
            np.maximum(place, drawn, out=place)
        picture[1410:1490] = self._captions[int(t >= scene.answer_s)]
        left, top, right, bottom = self.ROLL
        dim, lit = self._rolls
        now = int(np.clip(self._x(t), left, right - 3))
        picture[top:bottom, left:now] = lit[:, : now - left]
        picture[top:bottom, now:right] = dim[:, now - left :]
        picture[top:bottom, now : now + 3] = TEXT
        return picture


# ---------------------------------------------------------------- kodowanie ---
def make_film(
    session_dir: str | Path,
    out: str | Path,
    *,
    progress: Progress = lambda part: None,
    max_s: float = MAX_FILM_S,
) -> float:
    """Zrob film z zapisanej (albo wlasnie trwajacej) sesji. Zwraca dlugosc w sekundach.

    `progress` dostaje liczbe od 0 do 1 i moze przerwac prace wyjatkiem; niedokonczony
    plik wtedy znika.
    """
    import av

    session = load_session(session_dir)
    scenes = plan_film(session, max_s=max_s)
    painter = _Painter(session, scenes)
    frames = math.ceil(scenes[-1].end_s * FPS)
    length = frames / FPS
    cfg = session.config.sonify
    sound = render_wav([n for s in scenes for n in s.notes], cfg=cfg, duration_s=length)
    pcm = _stereo(sound, cfg.sample_rate_hz)

    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(out.name + ".part")
    try:
        with (
            av.open(str(part), "w", format="mp4", options={"movflags": "+faststart"}) as film,
            # nastepna klatka maluje sie, gdy biezaca idzie do pliku: dwa razy krocej
            ThreadPoolExecutor(1, "malarz") as brush,
        ):
            video = film.add_stream("libx264", rate=FPS)
            context = video.codec_context
            context.width, context.height, context.pix_fmt = WIDTH, HEIGHT, "yuv420p"
            context.options = {"preset": "veryfast", "crf": "20", "profile": "high"}
            # bez tych oznaczen telefon zgaduje kolory; 1 to BT.709, jak w telewizji HD
            context.color_primaries = context.color_trc = context.colorspace = 1
            context.color_range = 1
            audio = film.add_stream("aac", rate=cfg.sample_rate_hz, layout="stereo")
            audio.codec_context.bit_rate = 160_000
            sent = 0
            following = brush.submit(painter.frame, 0.0)
            for i in range(frames):
                drawn = following.result()
                following = brush.submit(painter.frame, (i + 1) / FPS)
                picture = av.VideoFrame.from_ndarray(drawn, format="rgb24")
                picture = picture.reformat(
                    format="yuv420p", dst_colorspace="ITU709", dst_color_range="MPEG"
                )
                picture.pts = i
                film.mux(video.encode(picture))
                # dzwiek idzie rowno z obrazem, zeby film ruszal bez czekania
                until = pcm.shape[1] * (i + 1) // frames
                block = av.AudioFrame.from_ndarray(
                    pcm[:, sent:until], format="fltp", layout="stereo"
                )
                block.sample_rate, block.pts = cfg.sample_rate_hz, sent
                film.mux(audio.encode(block))
                sent = until
                if i % 10 == 0:
                    progress(i / frames)
            film.mux(video.encode(None))
            film.mux(audio.encode(None))
        part.replace(out)
    finally:
        part.unlink(missing_ok=True)
    progress(1.0)
    return length


def _stereo(sound: np.ndarray, rate: int) -> np.ndarray:
    """Dwa kanaly (2, n) z lagodnym koncem; przyjmuje tez mono."""
    x = np.atleast_2d(np.asarray(sound, dtype=np.float32))
    if x.shape[0] > x.shape[1]:
        x = x.T
    x = np.ascontiguousarray(np.broadcast_to(x, (2, x.shape[1])))
    n = min(rate // 2, x.shape[1])
    x[:, x.shape[1] - n :] *= np.linspace(1, 0, n, dtype=np.float32)
    return x


# ------------------------------------------------------------------- pakiety ---
def ensure_libraries(say: Callable[[str], None] = print) -> None:
    """Dociagnij pakiety do filmu, jesli kopia programu jest z czasow bez nich."""
    try:
        import av  # noqa: F401
        import PIL.Image  # noqa: F401
    except ImportError:
        say("Pierwszy film: pobieram moduł wideo, około 40 MB…")
    else:
        return
    # skrot na pulpicie dziala na pythonw.exe, a pip potrzebuje zwyklego Pythona
    python = Path(sys.executable)
    if python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")
    done = subprocess.run(
        [str(python), "-m", "pip", "install", "--disable-pip-version-check", *REQUIREMENTS],
        capture_output=True,
        text=True,
        errors="replace",
        stdin=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    print(done.stdout, done.stderr, flush=True)
    if done.returncode:
        raise ValueError("nie udało się pobrać modułu wideo: sprawdź internet i spróbuj ponownie")
    importlib.invalidate_caches()


# --------------------------------------------------------------------- panel ---
class FilmDesk:
    """Robi filmy w tle dla panelu, po jednym naraz.

    Parametry
    ---------
    session_dir
        Katalog sesji; tu trafiaja tez filmy.
    announce
        Dostaje nowy stan po kazdej zmianie, zeby panel mogl go pokazac.
    """

    def __init__(self, session_dir: Path, announce: Callable[[dict[str, Any]], None]) -> None:
        self.session_dir = session_dir
        self.announce = announce
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._cancelled = False
        self.state: dict[str, Any] = {"status": "idle"}

    def _say(self, status: str, **data: Any) -> None:
        self.state = {"status": status, **data}
        self.announce(self.state)

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise ValueError("poprzedni film jeszcze się robi")
            self._say("working", part=0.0, text="Wybieram najlepsze fragmenty…")
            self._thread = threading.Thread(target=self._work, name="film", daemon=True)
            self._thread.start()

    def _work(self) -> None:
        shown = -1

        def progress(part: float) -> None:
            nonlocal shown
            if self._cancelled:
                raise FilmCancelled
            if int(100 * part) != shown:
                shown = int(100 * part)
                self._say("working", part=round(part, 2), text=f"Maluję film: {shown}%")

        try:
            ensure_libraries(lambda text: self._say("working", part=None, text=text))
            name = f"koncert-{time.strftime('%Y%m%d-%H%M%S')}.mp4"
            seconds = make_film(self.session_dir, self.session_dir / name, progress=progress)
        except FilmCancelled:
            self._say("idle")
        except ValueError as exc:
            self._say("error", text=str(exc))
        except Exception as exc:  # watek nie ma komu podac bledu, wiec pokaze go panel
            traceback.print_exc()
            self._say("error", text=f"film się nie udał: {exc}")
        else:
            print(f"Film zapisany w {self.session_dir / name}", flush=True)
            self._say("done", name=name, seconds=round(seconds))

    def ready(self) -> bool:
        """Czy jest juz choc jedna zapisana tura."""
        turns = self.session_dir / "turns.jsonl"
        return turns.exists() and turns.stat().st_size > 0

    def path(self) -> Path | None:
        """Ostatni gotowy film."""
        name = self.state.get("name")
        return self.session_dir / name if name else None

    def wait(self) -> None:
        if self._thread is not None:
            self._thread.join()

    def cancel(self) -> None:
        """Przerwij i posprzataj; okno programu wlasnie sie zamyka."""
        self._cancelled = True
        if self._thread is not None:
            self._thread.join(5.0)


def show_in_folder(path: Path) -> None:
    """Otworz folder z zaznaczonym plikiem."""
    path = path.resolve()
    if sys.platform == "win32":  # pragma: no cover - tylko Windows
        # explorer sam rozbiera wiersz polecen, wiec cudzyslow musi stac po przecinku
        subprocess.Popen(f'explorer /select,"{path}"')
    elif sys.platform == "darwin":  # pragma: no cover - tylko macOS
        subprocess.Popen(["open", "-R", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path.parent)])
