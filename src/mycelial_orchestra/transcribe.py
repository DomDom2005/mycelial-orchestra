"""Zamiana nagrania gitary albo pianina na nuty.

Dwa kroki, oba tylko na `numpy` i `scipy`:

1. poczatki dzwiekow - chwile, w ktorych w widmie nagle przybywa energii,
2. wysokosci - w kazdym odcinku szukamy podstaw, ktorych szereg harmoniczny
   najlepiej tlumaczy widmo; po znalezieniu jednej odejmujemy ja i szukamy
   nastepnej, wiec dzialaja tez akordy.

To rozpoznawanie jest przyblizone. Rytm wychodzi pewniej niz wysokosci, a w
gestych akordach zdarza sie zgubiony albo dodany dzwiek. Z pianina po MIDI
nuty przychodza wprost i ten plik nie jest potrzebny.
"""

from __future__ import annotations

import numpy as np
from scipy import signal

from .phrase import PlayedNote

#: Do tej czestotliwosci sprowadzamy kazde nagranie.
ANALYSIS_RATE_HZ = 22_050
#: Zakres rozpoznawanych nut: od E1 (nizej niz gitara) do C7.
LOWEST_MIDI, HIGHEST_MIDI = 36, 96

_HOP_S = 0.01
_ONSET_WINDOW = 1024
_PITCH_WINDOW = 4096
_PITCH_FFT = 16_384
_HARMONICS = 10
#: Najwiecej dzwiekow w jednym akordzie (gitara ma szesc strun).
_MAX_CHORD = 6
#: Dzwieki blizej siebie niz tyle sekund to jedno uderzenie (akord, bicie po strunach).
MIN_ONSET_GAP_S = 0.07
#: Ile wczesniejszego dzwieku odejmujemy, zanim szukamy nowych nut.
RINGING = 0.5
#: Jak silne musza byc nieparzyste harmoniczne, zeby wybrac nizsza oktawe.
OCTAVE = 0.4
#: Kolejny dzwiek akordu musi miec co najmniej taka czesc sily pierwszego.
NEXT_NOTE = 0.5


def resample(audio: np.ndarray, rate_hz: int) -> np.ndarray:
    """Mono, bez skladowej stalej, w `ANALYSIS_RATE_HZ`."""
    x = np.asarray(audio, dtype=float)
    if x.ndim == 2:
        x = x.mean(axis=1)
    if rate_hz != ANALYSIS_RATE_HZ:
        common = int(np.gcd(int(rate_hz), ANALYSIS_RATE_HZ))
        x = signal.resample_poly(x, ANALYSIS_RATE_HZ // common, int(rate_hz) // common)
    return x - float(x.mean()) if x.size else x


def find_onsets(x: np.ndarray) -> np.ndarray:
    """Poczatki dzwiekow w sekundach. `x` musi byc w `ANALYSIS_RATE_HZ`."""
    rate = ANALYSIS_RATE_HZ
    hop = int(_HOP_S * rate)
    padded = np.concatenate([np.zeros(_ONSET_WINDOW), x, np.zeros(_ONSET_WINDOW)])
    frames = np.lib.stride_tricks.sliding_window_view(padded, _ONSET_WINDOW)[::hop]
    spectrum = np.abs(np.fft.rfft(frames * np.hanning(_ONSET_WINDOW), axis=1))
    peak = float(spectrum.max()) if spectrum.size else 0.0
    if peak <= 0:
        return np.zeros(0)
    # Logarytm wyrownuje ciche i glosne uderzenia, a podloga -60 dB tnie szum tla.
    log = np.log10(np.maximum(spectrum / peak, 1e-3))
    # Porownujemy z maksimum sasiednich prazkow, zeby vibrato nie udawalo uderzen.
    before = np.maximum.reduce([np.roll(log, shift, axis=1) for shift in (-1, 0, 1)])
    flux = np.zeros(log.shape[0])
    lag = 3
    flux[lag:] = np.maximum(0.0, log[lag:] - before[:-lag]).mean(axis=1)

    local = signal.medfilt(flux, 31)
    threshold = local + max(0.02, 0.12 * float(np.quantile(flux, 0.995)))
    distance = max(1, int(MIN_ONSET_GAP_S / _HOP_S))
    peaks, _ = signal.find_peaks(np.append(flux, 0.0), distance=distance)
    peaks = peaks[flux[peaks] > threshold[peaks]]
    # Srodek okna, w ktorym przybylo energii.
    times = (peaks * hop - _ONSET_WINDOW / 2) / rate
    return np.clip(times, 0.0, None)


def _harmonic_bank() -> tuple[np.ndarray, np.ndarray]:
    """Dla kazdej nuty: indeksy prazkow kolejnych harmonicznych i ich wagi."""
    midi = np.arange(LOWEST_MIDI, HIGHEST_MIDI + 1)
    f0 = 440.0 * 2.0 ** ((midi - 69) / 12.0)
    order = np.arange(1, _HARMONICS + 1)
    # struny sa troche sztywne, wiec wyzsze harmoniczne leza odrobine za wysoko
    freqs = f0[:, None] * order * np.sqrt(1.0 + 3e-4 * order**2)
    bins = np.round(freqs * _PITCH_FFT / ANALYSIS_RATE_HZ).astype(int)
    weights = np.where(freqs < 0.45 * ANALYSIS_RATE_HZ, 0.84 ** (order - 1), 0.0)
    return np.minimum(bins, _PITCH_FFT // 2 - 1), weights


_BINS, _WEIGHTS = _harmonic_bank()


def _spectrum(segment: np.ndarray) -> np.ndarray:
    n = min(segment.size, _PITCH_WINDOW)
    return np.abs(np.fft.rfft(segment[:n] * np.hanning(n), _PITCH_FFT))[: _PITCH_FFT // 2]


def _whitened(spectrum: np.ndarray) -> np.ndarray:
    """Widmo z wyrownana barwa: liczy sie uklad prazkow, a nie to, ze bas jest glosny."""
    wide = signal.fftconvolve(spectrum**2, np.ones(301) / 301, mode="same")
    level = np.sqrt(np.maximum(wide, 0.0)) + 0.01 * float(spectrum.max()) + 1e-12
    return spectrum / level**0.7


def _pick_pitches(segment: np.ndarray, before: np.ndarray) -> list[tuple[int, float]]:
    """Nuty zaczynajace sie w odcinku: (numer MIDI, sila wzgledem najsilniejszej).

    `before` to dzwiek tuz przed uderzeniem. Odejmujemy go, zeby struna, ktora
    jeszcze brzmi, nie liczyla sie jako zagrana drugi raz.
    """
    if segment.size < 512 or not np.any(segment):
        return []
    spectrum = _spectrum(segment)
    if before.size >= 512:
        # ta sama dlugosc okna, bo inaczej prazki maja rozna wysokosc
        n = min(segment.size, before.size, _PITCH_WINDOW)
        old = _spectrum(before[-n:]) * (min(segment.size, _PITCH_WINDOW) / n)
        spectrum = np.maximum(spectrum - RINGING * old, 0.0)
    residual = _whitened(spectrum)
    found: list[tuple[int, float]] = []
    first = 0.0
    norm = np.sqrt((_WEIGHTS**2).sum(axis=1))
    for _ in range(_MAX_CHORD):
        # najwyzszy prazek w okolicy: pol tonu to przy basie ledwie kilka prazkow
        near = np.maximum.reduce([np.roll(residual, s) for s in (-2, -1, 0, 1, 2)])
        partials = near[_BINS]
        salience = (partials * _WEIGHTS).sum(axis=1) / norm
        best = int(np.argmax(salience))
        # Oktawa nizej ma te same parzyste harmoniczne. Jesli slychac tez jej
        # nieparzyste, to ona jest zagranym dzwiekiem.
        if best >= 12:
            odd = float(partials[best - 12][[0, 2, 4]].mean())
            even = float(partials[best - 12][[1, 3, 5]].mean())
            if odd > OCTAVE * even:
                best -= 12
        strength = float(salience[best])
        if first == 0.0:
            first = strength
        if strength < NEXT_NOTE * first:
            break
        midi = LOWEST_MIDI + best
        if midi not in [m for m, _ in found]:
            found.append((midi, min(1.0, strength / first)))
        for b, w in zip(_BINS[best], _WEIGHTS[best], strict=True):
            if w > 0:
                residual[max(0, b - 9) : b + 10] *= 0.1
    return found


def transcribe(audio: np.ndarray, rate_hz: int) -> list[PlayedNote]:
    """Nuty z nagrania, w kolejnosci grania. Pusta lista, gdy nic nie slychac."""
    x = resample(audio, rate_hz)
    if x.size < ANALYSIS_RATE_HZ // 10 or float(np.abs(x).max()) < 1e-3:
        return []
    onsets = find_onsets(x)
    if onsets.size == 0:
        return []
    rate = ANALYSIS_RATE_HZ
    starts = (onsets * rate).astype(int)
    ends = np.append(starts[1:], x.size)
    loudness = [
        float(np.sqrt(np.mean(x[s : max(s + 1, min(e, s + rate // 8))] ** 2)))
        for s, e in zip(starts, ends, strict=True)
    ]
    top = max(loudness) or 1.0
    out: list[PlayedNote] = []
    for t, s, e, loud in zip(onsets, starts, ends, loudness, strict=True):
        if loud < 0.03 * top:
            continue
        # pierwsze milisekundy to szum kostki albo mloteczka, bez wysokosci
        body = x[min(s + int(0.03 * rate), e - 1) : e]
        before = x[max(0, s - _PITCH_WINDOW - rate // 50) : max(0, s - rate // 50)]
        velocity = int(np.clip(round(127 * (loud / top) ** 0.5), 1, 127))
        duration = max(0.08, _ringing_s(x[s:e], rate))
        for midi, strength in _pick_pitches(body, before):
            out.append(
                PlayedNote(
                    t_s=float(t),
                    duration_s=duration,
                    midi_note=midi,
                    velocity=int(np.clip(round(velocity * strength**0.5), 1, 127)),
                )
            )
    return out


def _ringing_s(segment: np.ndarray, rate: int) -> float:
    """Jak dlugo dzwiek brzmi, zanim opadnie o 26 dB albo zacznie sie nastepny."""
    step = max(1, rate // 50)
    n = segment.size // step
    if n < 2:
        return segment.size / rate
    level = np.sqrt((segment[: n * step].reshape(n, step) ** 2).mean(axis=1))
    loud = np.flatnonzero(level > 0.05 * level.max())
    return float((loud[-1] + 1) * step / rate)
