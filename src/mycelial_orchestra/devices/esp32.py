"""Urzadzenie ESP32: odczyt z ADS1115 i podawanie impulsow przez port lub Wi-Fi."""

from __future__ import annotations

import itertools
import math
import time
from collections import deque

import numpy as np

from ..config import ChannelConfig, ExperimentConfig, StimulusConfig
from ..rhythms import Rhythm
from .base import Block, Device, StimulusEvent
from .link import (
    CommandReply,
    EnvMessage,
    Link,
    LogMessage,
    ProtocolError,
    SampleMessage,
    SerialLink,
    StimulusAck,
    TcpLink,
    format_configure,
    format_identify,
    format_stimulus,
    format_stop,
    parse_line,
)

#: Twardy limit amplitudy, taki sam jak w firmware (`kMaxAmplitudeMv`).
#: Program na komputerze nie wysle wiecej, nawet jesli konfiguracja pozwala.
ABSOLUTE_MAX_AMPLITUDE_V = 1.5

#: Kody PGA z rejestru konfiguracji ADS1115 i odpowiadajace im zakresy (wolty).
PGA_RANGES: dict[int, float] = {
    0: 6.144,
    1: 4.096,
    2: 2.048,
    3: 1.024,
    4: 0.512,
    5: 0.256,
}


def pga_for_range(expected_v: float) -> int:
    """Najmniejszy zakres, ktory jeszcze miesci spodziewane napiecie."""
    fitting = [code for code, rng in PGA_RANGES.items() if rng >= abs(expected_v)]
    if not fitting:
        raise ValueError(f"napiecie {expected_v} V nie miesci sie w zadnym zakresie ADS1115")
    return max(fitting)  # wyzszy kod = wezszy zakres = lepsza rozdzielczosc


def firmware_column(channel: ChannelConfig) -> int:
    """Ktora z osmiu liczb w linii `D` nalezy do tego kanalu.

    Uklad nadaje zawsze w tej samej kolejnosci: moduly 0x48..0x4B, w kazdym
    najpierw AIN0-AIN1, potem AIN2-AIN3.
    """
    if channel.adc_address not in range(0x48, 0x4C) or channel.adc_mux not in (0, 3):
        raise ValueError(
            f"kanal {channel.name}: uklad nie zna wejscia "
            f"adc_address=0x{channel.adc_address:02X}, adc_mux={channel.adc_mux}"
        )
    return (channel.adc_address - 0x48) * 2 + (1 if channel.adc_mux == 3 else 0)


class ESP32Device(Device):
    """Prawdziwy uklad. Dane przychodza strumieniem, bodziec wysylamy poleceniem.

    Urzadzenie samo nadaje probki z zadana czestotliwoscia. Klasa zbiera je w
    bloki, uzupelnia braki wartoscia NaN i liczy zgubione probki, zeby analiza
    wiedziala, gdzie zapis byl dziurawy.
    """

    def __init__(
        self,
        config: ExperimentConfig,
        link: Link,
        *,
        read_timeout_s: float = 5.0,
        expected_range_v: float = 0.256,
    ) -> None:
        super().__init__(config)
        self.link = link
        self.read_timeout_s = read_timeout_s
        self.expected_range_v = expected_range_v
        self.last_environment: tuple[float, float] = (float("nan"), float("nan"))
        self.logs: list[LogMessage] = []
        self.firmware: str = ""
        self._tokens = itertools.count(1)
        self._next_seq: int | None = None
        self._clock_s = 0.0
        self._columns = [firmware_column(ch) for ch in config.channels]
        if len(set(self._columns)) != len(self._columns):
            raise ValueError("dwa kanaly wskazuja to samo wejscie ADS1115")
        self._backlog: deque[SampleMessage] = deque()
        self._gap_left = 0
        self._last_sample_at = time.monotonic()
        self.bad_lines = 0

    # -- fabryki -----------------------------------------------------------
    @classmethod
    def over_serial(
        cls, config: ExperimentConfig, port: str, baudrate: int = 230_400, **kwargs: object
    ) -> ESP32Device:
        return cls(config, SerialLink(port, baudrate), **kwargs)  # type: ignore[arg-type]

    @classmethod
    def over_tcp(
        cls, config: ExperimentConfig, host: str, port: int = 3333, **kwargs: object
    ) -> ESP32Device:
        return cls(config, TcpLink(host, port), **kwargs)  # type: ignore[arg-type]

    # -- cykl zycia --------------------------------------------------------
    def open(self) -> None:
        self.link.open()
        super().open()
        # Po ponownym otwarciu numeracja probek i zaleglosci sa juz niewazne.
        self._next_seq = None
        self._gap_left = 0
        self._backlog.clear()
        self._handshake()
        self._command(
            format_configure(
                self._token(),
                self.config.turn.sample_rate_hz,
                pga_for_range(self.expected_range_v),
            )
        )

    def _handshake(self, attempts: int = 5) -> None:
        """Przedstaw sie, w razie potrzeby kilka razy.

        Otwarcie portu USB zwykle resetuje ESP32, wiec pierwsze polecenie
        potrafi przepasc w trakcie startu ukladu.
        """
        for attempt in range(1, attempts + 1):
            try:
                self._command(format_identify(self._token()), timeout_s=self.read_timeout_s)
                return
            except TimeoutError:
                if attempt == attempts:
                    raise

    def close(self) -> None:
        if self.is_open:
            try:
                self._command(format_stop(self._token()), wait=False)
            finally:
                self.link.close()
        super().close()

    def abandon(self) -> None:
        self.link.close()
        super().abandon()

    def _token(self) -> str:
        return f"t{next(self._tokens)}"

    def _command(
        self, line: str, *, wait: bool = True, timeout_s: float | None = None
    ) -> CommandReply | None:
        """Wyslij polecenie i poczekaj na potwierdzenie z pasujacym tokenem.

        Probki, ktore przyjda po drodze, czekaja w kolejce na najblizszy `read`.
        """
        self.link.write_line(line)
        if not wait:
            return None
        token = line.split()[1]
        deadline = time.monotonic() + (
            3.0 * self.read_timeout_s if timeout_s is None else timeout_s
        )
        while time.monotonic() < deadline:
            msg = self._read_message()
            if isinstance(msg, SampleMessage):
                self._backlog.append(msg)
            elif isinstance(msg, CommandReply) and msg.token == token:
                if msg.status != "OK":
                    raise RuntimeError(f"uklad odrzucil polecenie {line!r}: {msg.status}")
                return msg
        raise TimeoutError(f"brak odpowiedzi ukladu na {line!r}")

    def _read_message(self) -> object | None:
        """Jedna wiadomosc albo None (cisza, komentarz, uszkodzona linia)."""
        raw = self.link.read_line(self.read_timeout_s)
        if raw is None:
            return None
        try:
            msg = parse_line(raw)
        except ProtocolError:
            # Smieci sa normalne przy starcie ukladu. Zgubiona probke i tak
            # widac pozniej jako luke w numeracji.
            self.bad_lines += 1
            return None
        if isinstance(msg, LogMessage):
            self.logs.append(msg)
        elif isinstance(msg, EnvMessage):
            self.last_environment = (msg.temperature_c, msg.humidity_pct)
        return msg

    def _next_sample(self) -> SampleMessage | None:
        """Kolejna probka albo None, gdy uklad milczy zbyt dlugo."""
        if self._backlog:
            return self._backlog.popleft()
        deadline = time.monotonic() + 4.0 * self.read_timeout_s
        reconnects = getattr(self.link, "reconnects", 0)
        while time.monotonic() < deadline:
            msg = self._read_message()
            if isinstance(msg, SampleMessage):
                return msg
            if getattr(self.link, "reconnects", 0) != reconnects:
                # Wi-Fi wrocilo: czekanie na nie nie liczy sie jako cisza ukladu
                reconnects = getattr(self.link, "reconnects", 0)
                deadline = time.monotonic() + 4.0 * self.read_timeout_s
        return None

    # -- dane --------------------------------------------------------------
    def read(self, n_samples: int) -> Block:
        if not self.is_open:
            raise RuntimeError("urzadzenie nie jest otwarte")
        if n_samples <= 0:
            raise ValueError("n_samples musi byc dodatnie")
        rate = self.config.turn.sample_rate_hz
        n_ch = len(self.channels)
        needed = max(self._columns) + 1
        out = np.full((n_ch, n_samples), np.nan)
        t0 = self._clock_s
        got = 0

        while got < n_samples:
            if self._gap_left > 0:  # zgubione probki zostaja jako NaN
                skip = min(self._gap_left, n_samples - got)
                got += skip
                self._gap_left -= skip
                continue
            msg = self._next_sample()
            if msg is None:
                raise TimeoutError(
                    f"uklad przestal nadawac dane (odebrano {got} z {n_samples} probek)"
                )
            if self._next_seq is not None and msg.seq > self._next_seq:
                # Luka moze byc dluzsza niz ten blok: reszta przejdzie na nastepny,
                # inaczej zegar zapisu odjechalby od zegara ukladu.
                self._gap_left = msg.seq - self._next_seq
                self._next_seq = msg.seq
                self._backlog.appendleft(msg)
                continue
            if self._next_seq is not None and msg.seq < self._next_seq:
                # Numeracja sie cofnela, wiec uklad ruszyl od nowa. Nie mowi, jak
                # dlugo go nie bylo, wiec przerwe liczymy zegarem komputera.
                lost = int((time.monotonic() - self._last_sample_at) * rate) - 1
                self._next_seq = msg.seq
                if lost > 0:
                    self._gap_left = lost
                    self._last_sample_at = time.monotonic()
                    self._backlog.appendleft(msg)
                    continue
            self._next_seq = msg.seq + 1
            self._last_sample_at = time.monotonic()
            values = msg.volts
            if len(values) < needed:
                raise ValueError(f"uklad przyslal {len(values)} kanalow, a potrzeba {needed}")
            out[:, got] = [values[i] for i in self._columns]
            got += 1

        self._clock_s = t0 + n_samples / rate
        temp, hum = self.last_environment
        return Block(
            samples=out,
            t0_s=t0,
            sample_rate_hz=rate,
            temperature_c=temp,
            humidity_pct=hum,
            dropped=int(np.isnan(out).sum()),
        )

    # -- bodziec -----------------------------------------------------------
    def stimulate(
        self,
        rhythm: Rhythm,
        stimulus: StimulusConfig,
        channels: tuple[ChannelConfig, ...] | None = None,
    ) -> StimulusEvent:
        if not self.is_open:
            raise RuntimeError("urzadzenie nie jest otwarte")
        limit = min(stimulus.max_amplitude_v, ABSOLUTE_MAX_AMPLITUDE_V)
        if stimulus.amplitude_v > limit:
            raise ValueError(
                f"amplituda {stimulus.amplitude_v} V przekracza limit {limit} V "
                "(ten sam limit pilnuje firmware)"
            )
        targets = channels or self.channels
        t_start = self._clock_s
        # Amplituda 0 to w firmware stukanie. Ciszy i trybu "none" nie wysylamy
        # wcale, bo nie ma czego grac.
        plays = not rhythm.is_silence and stimulus.mode != "none"
        electrical = plays and stimulus.mode == "electrical"
        amplitude_mv = int(round(stimulus.amplitude_v * 1000)) if electrical else 0
        if plays and not (electrical and amplitude_mv == 0):
            mask = 0
            for ch in targets:
                mask |= 1 << ch.mux_channel
            self._command(
                format_stimulus(
                    self._token(),
                    mask=mask,
                    amplitude_mv=amplitude_mv,
                    pulse_ms=int(round(stimulus.pulse_ms)),
                    slot_ms=int(round(stimulus.slot_s * 1000)),
                    repeats=stimulus.repeats,
                    pattern=rhythm.as_string(),
                    levels=rhythm.levels_text if electrical else "",
                    tones=rhythm.tones_text if electrical else "",
                )
            )
        return StimulusEvent(
            rhythm_name=rhythm.name,
            pattern=rhythm.as_string(),
            levels=rhythm.levels_text if electrical else "",
            tones=rhythm.tones_text if electrical else "",
            mode=stimulus.mode,
            amplitude_v=amplitude_mv / 1000.0,
            t_start_s=t_start,
            t_end_s=t_start + stimulus.pattern_duration_s,
            onsets_s=rhythm.onset_times_s(stimulus.slot_s, stimulus.repeats),
            channels=tuple(c.name for c in targets),
            meta={"peak_current_ua": round(stimulus.peak_current_ua, 2)},
        )

    def silence(self) -> None:
        """Przerwij bodziec natychmiast."""
        if self.is_open:
            self._command(format_stop(self._token()), wait=False)

    def wait_for_ack(self, timeout_reads: int = 50) -> StimulusAck | None:
        for _ in range(timeout_reads):
            msg = self._read_message()
            if isinstance(msg, StimulusAck):
                return msg
        return None

    def describe(self) -> dict[str, object]:
        out = super().describe()
        out.update(
            {
                "simulated": False,
                "link": type(self.link).__name__,
                "pga_code": pga_for_range(self.expected_range_v),
                "range_v": PGA_RANGES[pga_for_range(self.expected_range_v)],
                "lsb_uv": round(
                    PGA_RANGES[pga_for_range(self.expected_range_v)] / 32768.0 * 1e6, 4
                ),
                "firmware": self.firmware,
            }
        )
        return out


def expected_noise_floor_uv(pga_code: int, averages: int = 1) -> float:
    """Teoretyczna rozdzielczosc wejscia przy danym zakresie (mikrowolty)."""
    if pga_code not in PGA_RANGES:
        raise ValueError(f"nieznany kod PGA: {pga_code}")
    lsb_uv = PGA_RANGES[pga_code] / 32768.0 * 1e6
    return lsb_uv / math.sqrt(max(1, averages))
