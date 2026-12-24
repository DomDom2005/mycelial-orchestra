"""Urzadzenie ESP32: odczyt z ADS1115 i podawanie impulsow przez port lub Wi-Fi."""

from __future__ import annotations

import itertools
import math

import numpy as np

from ..config import ChannelConfig, ExperimentConfig, StimulusConfig
from ..rhythms import Rhythm
from .base import Block, Device, StimulusEvent
from .link import (
    CommandReply,
    EnvMessage,
    Link,
    LogMessage,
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
        self._t0_ms: int | None = None
        self._next_seq: int | None = None
        self._clock_s = 0.0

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
        self._command(format_identify(self._token()))
        self._command(
            format_configure(
                self._token(),
                self.config.turn.sample_rate_hz,
                pga_for_range(self.expected_range_v),
            )
        )

    def close(self) -> None:
        if self.is_open:
            try:
                self._command(format_stop(self._token()), wait=False)
            finally:
                self.link.close()
        super().close()

    def _token(self) -> str:
        return f"t{next(self._tokens)}"

    def _command(self, line: str, *, wait: bool = True) -> CommandReply | None:
        """Wyslij polecenie i poczekaj na potwierdzenie z pasujacym tokenem.

        Po drodze przychodza zwykle probki danych; pomijamy je, bo polecenia
        dotycza sterowania, a nie zapisu.
        """
        self.link.write_line(line)
        if not wait:
            return None
        token = line.split()[1]
        empty_reads = 0
        for _ in range(10_000):
            msg = self._read_message()
            if msg is None:
                empty_reads += 1
                if empty_reads > 3:
                    break
                continue
            empty_reads = 0
            if isinstance(msg, CommandReply) and msg.token == token:
                if msg.status != "OK":
                    raise RuntimeError(f"uklad odrzucil polecenie {line!r}: {msg.status}")
                return msg
        raise TimeoutError(f"brak odpowiedzi ukladu na {line!r}")

    def _read_message(self) -> object | None:
        raw = self.link.read_line(self.read_timeout_s)
        if raw is None:
            return None
        msg = parse_line(raw)
        if isinstance(msg, LogMessage):
            self.logs.append(msg)
            return msg
        if isinstance(msg, EnvMessage):
            self.last_environment = (msg.temperature_c, msg.humidity_pct)
            return msg
        return msg

    # -- dane --------------------------------------------------------------
    def read(self, n_samples: int) -> Block:
        if not self.is_open:
            raise RuntimeError("urzadzenie nie jest otwarte")
        if n_samples <= 0:
            raise ValueError("n_samples musi byc dodatnie")
        rate = self.config.turn.sample_rate_hz
        n_ch = len(self.channels)
        out = np.full((n_ch, n_samples), np.nan)
        t0 = self._clock_s
        got = 0
        timeouts = 0

        while got < n_samples:
            msg = self._read_message()
            if msg is None:
                timeouts += 1
                if timeouts > 3:
                    raise TimeoutError(
                        f"uklad przestal nadawac dane (odebrano {got} z {n_samples} probek)"
                    )
                continue
            if not isinstance(msg, SampleMessage):
                continue
            timeouts = 0
            if self._t0_ms is None:
                self._t0_ms = msg.t_ms
            if self._next_seq is not None and msg.seq != self._next_seq:
                missing = (msg.seq - self._next_seq) % (1 << 31)
                if 0 < missing < n_samples - got:
                    got += missing  # luka zostaje jako NaN
            self._next_seq = msg.seq + 1
            values = msg.volts
            if len(values) < n_ch:
                raise ValueError(f"uklad przyslal {len(values)} kanalow, a konfiguracja ma {n_ch}")
            if got < n_samples:
                out[:, got] = values[:n_ch]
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
        amplitude_mv = 0 if rhythm.is_silence else int(round(stimulus.amplitude_v * 1000))
        for ch in targets:
            self._command(
                format_stimulus(
                    self._token(),
                    mux=ch.mux_channel,
                    amplitude_mv=amplitude_mv,
                    pulse_ms=int(round(stimulus.pulse_ms)),
                    slot_ms=int(round(stimulus.slot_s * 1000)),
                    repeats=stimulus.repeats,
                    pattern=rhythm.as_string(),
                )
            )
        return StimulusEvent(
            rhythm_name=rhythm.name,
            pattern=rhythm.as_string(),
            mode=stimulus.mode,
            amplitude_v=amplitude_mv / 1000.0,
            t_start_s=t_start,
            t_end_s=t_start + stimulus.pattern_duration_s,
            onsets_s=rhythm.onset_times_s(stimulus.slot_s, stimulus.repeats),
            channels=tuple(c.name for c in targets),
            meta={"peak_current_ua": round(stimulus.peak_current_ua, 2)},
        )

    def panic_stop(self) -> None:
        """Przerwij bodziec natychmiast. Uzywane przez CLI po Ctrl+C."""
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
