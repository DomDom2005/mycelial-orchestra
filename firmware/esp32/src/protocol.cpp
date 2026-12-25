#include "protocol.h"

#include <cstdio>
#include <cstdlib>
#include <cstring>

namespace mo {
namespace {

// Zakresy PGA w mikrowoltach pelnej skali, w kolejnosci kodow 0..7.
constexpr int32_t kPgaFullScaleUv[8] = {
    6144000, 4096000, 2048000, 1024000, 512000, 256000, 256000, 256000,
};

void setError(char* dst, size_t len, const char* msg) {
  if (dst == nullptr || len == 0) {
    return;
  }
  std::snprintf(dst, len, "%s", msg);
}

// Prosty podzial linii na slowa rozdzielone spacjami.
int splitWords(const char* line, char buffer[][40], int max_words) {
  int count = 0;
  const char* p = line;
  while (*p != '\0' && count < max_words) {
    while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') {
      ++p;
    }
    if (*p == '\0') {
      break;
    }
    size_t k = 0;
    while (*p != '\0' && *p != ' ' && *p != '\t' && *p != '\r' && *p != '\n') {
      if (k + 1 < 40) {
        buffer[count][k++] = *p;
      }
      ++p;
    }
    buffer[count][k] = '\0';
    ++count;
  }
  return count;
}

bool parseInt(const char* text, int32_t* out) {
  char* end = nullptr;
  long value = std::strtol(text, &end, 10);
  if (end == text || (end != nullptr && *end != '\0')) {
    return false;
  }
  *out = static_cast<int32_t>(value);
  return true;
}

// Przepisz cyfry sily albo dlugosci; musza pasowac do uderzen we wzorze.
bool copyDigits(const char* text, const char* pattern, char* out) {
  const size_t len = std::strlen(pattern);
  if (std::strlen(text) != len) {
    return false;
  }
  for (size_t i = 0; i < len; ++i) {
    const char ch = text[i];
    if (ch < '0' || ch > '9' || (ch != '0') != (pattern[i] == 'x')) {
      return false;
    }
    out[i] = ch;
  }
  out[len] = '\0';
  return true;
}

}  // namespace

int scaledByDigit(int full, const char* digits, int slot) {
  if (digits == nullptr || digits[0] == '\0') {
    return full;
  }
  const int digit = digits[slot] - '0';
  if (digit <= 0 || digit > kMaxLevel) {
    return 0;
  }
  return (full * digit + kMaxLevel / 2) / kMaxLevel;
}

int dutyPercent(int pulse_ms, int slot_ms) {
  if (slot_ms <= 0) {
    return 100;
  }
  // impuls jest dwufazowy, wiec napiecie jest wlaczone przez 2 * pulse_ms
  const long on_ms = 2L * pulse_ms;
  return static_cast<int>((on_ms * 100L) / slot_ms);
}

int countBoxes(int32_t mask) {
  int count = 0;
  for (int box = nextBox(mask, 0); box >= 0; box = nextBox(mask, box + 1)) {
    ++count;
  }
  return count;
}

int nextBox(int32_t mask, int from) {
  for (int box = from < 0 ? 0 : from; box < 16; ++box) {
    if ((mask & (1 << box)) != 0) {
      return box;
    }
  }
  return -1;
}

bool checkStimulusLimits(const Command& cmd, char* error, size_t error_len) {
  if (cmd.amplitude_mv < 0 || cmd.amplitude_mv > kMaxAmplitudeMv) {
    setError(error, error_len, "AMPLITUDE_OUT_OF_RANGE");
    return false;
  }
  if (cmd.pulse_ms <= 0 || cmd.pulse_ms > kMaxPulseMs) {
    setError(error, error_len, "PULSE_OUT_OF_RANGE");
    return false;
  }
  if (cmd.slot_ms < kMinSlotMs) {
    setError(error, error_len, "SLOT_TOO_SHORT");
    return false;
  }
  if (cmd.repeats < 1 || cmd.repeats > kMaxRepeats) {
    setError(error, error_len, "REPEATS_OUT_OF_RANGE");
    return false;
  }
  if (cmd.slots < 1 || cmd.slots > kMaxSlots) {
    setError(error, error_len, "PATTERN_LENGTH");
    return false;
  }
  if (cmd.mask < 1 || cmd.mask > 0xFFFF) {
    setError(error, error_len, "MASK_OUT_OF_RANGE");
    return false;
  }
  if (dutyPercent(cmd.pulse_ms, cmd.slot_ms) > kMaxDutyPercent) {
    setError(error, error_len, "DUTY_TOO_HIGH");
    return false;
  }
  // Pudelka dostaja impuls po kolei, wiec wszystkie musza zmiescic sie w jednym
  // polu, i to z zapasem na pomiary robione pomiedzy nimi.
  if (2L * countBoxes(cmd.mask) * 2L * cmd.pulse_ms > cmd.slot_ms) {
    setError(error, error_len, "TOO_MANY_BOXES");
    return false;
  }
  setError(error, error_len, "OK");
  return true;
}

Command parseCommand(const char* line) {
  Command cmd;
  if (line == nullptr) {
    setError(cmd.error, sizeof(cmd.error), "EMPTY");
    return cmd;
  }
  char words[11][40];
  const int n = splitWords(line, words, 11);
  if (n == 0) {
    setError(cmd.error, sizeof(cmd.error), "EMPTY");
    return cmd;
  }
  if (std::strlen(words[0]) != 1) {
    setError(cmd.error, sizeof(cmd.error), "UNKNOWN_COMMAND");
    return cmd;
  }
  if (n < 2) {
    setError(cmd.error, sizeof(cmd.error), "MISSING_TOKEN");
    return cmd;
  }
  // token przycinamy do rozmiaru pola, zeby nie bylo przepelnienia
  std::snprintf(cmd.token, sizeof(cmd.token), "%.15s", words[1]);

  switch (words[0][0]) {
    case 'C': {
      cmd.kind = CommandKind::kConfigure;
      if (n != 4) {
        setError(cmd.error, sizeof(cmd.error), "BAD_ARGC");
        return cmd;
      }
      if (!parseInt(words[2], &cmd.rate_mhz) || !parseInt(words[3], &cmd.pga_code)) {
        setError(cmd.error, sizeof(cmd.error), "BAD_NUMBER");
        return cmd;
      }
      if (cmd.rate_mhz <= 0 || cmd.rate_mhz > 100000) {
        setError(cmd.error, sizeof(cmd.error), "RATE_OUT_OF_RANGE");
        return cmd;
      }
      if (cmd.pga_code < 0 || cmd.pga_code > 7) {
        setError(cmd.error, sizeof(cmd.error), "PGA_OUT_OF_RANGE");
        return cmd;
      }
      cmd.valid = true;
      setError(cmd.error, sizeof(cmd.error), "OK");
      return cmd;
    }
    case 'S': {
      cmd.kind = CommandKind::kStimulate;
      if (n != 8 && n != 10) {
        setError(cmd.error, sizeof(cmd.error), "BAD_ARGC");
        return cmd;
      }
      const bool numbers_ok = parseInt(words[2], &cmd.mask) &&
                              parseInt(words[3], &cmd.amplitude_mv) &&
                              parseInt(words[4], &cmd.pulse_ms) &&
                              parseInt(words[5], &cmd.slot_ms) &&
                              parseInt(words[6], &cmd.repeats);
      if (!numbers_ok) {
        setError(cmd.error, sizeof(cmd.error), "BAD_NUMBER");
        return cmd;
      }
      const size_t len = std::strlen(words[7]);
      if (len == 0 || len > static_cast<size_t>(kMaxSlots)) {
        setError(cmd.error, sizeof(cmd.error), "PATTERN_LENGTH");
        return cmd;
      }
      for (size_t i = 0; i < len; ++i) {
        const char ch = words[7][i];
        if (ch != 'x' && ch != '.') {
          setError(cmd.error, sizeof(cmd.error), "PATTERN_CHARS");
          return cmd;
        }
        cmd.pattern[i] = ch;
      }
      cmd.pattern[len] = '\0';
      cmd.slots = static_cast<int32_t>(len);
      if (n == 10 && (!copyDigits(words[8], cmd.pattern, cmd.levels) ||
                      !copyDigits(words[9], cmd.pattern, cmd.tones))) {
        setError(cmd.error, sizeof(cmd.error), "LEVELS");
        return cmd;
      }
      cmd.valid = checkStimulusLimits(cmd, cmd.error, sizeof(cmd.error));
      return cmd;
    }
    case 'Z':
      cmd.kind = CommandKind::kStop;
      cmd.valid = true;
      setError(cmd.error, sizeof(cmd.error), "OK");
      return cmd;
    case 'I':
      cmd.kind = CommandKind::kIdentify;
      cmd.valid = true;
      setError(cmd.error, sizeof(cmd.error), "OK");
      return cmd;
    case 'P':
      cmd.kind = CommandKind::kPing;
      cmd.valid = true;
      setError(cmd.error, sizeof(cmd.error), "OK");
      return cmd;
    default:
      setError(cmd.error, sizeof(cmd.error), "UNKNOWN_COMMAND");
      return cmd;
  }
}

uint16_t ads1115Config(int mux_code, int pga_code, int data_rate_code) {
  // Bit 15 OS = 1 (start pojedynczego pomiaru), bity 14:12 MUX, 11:9 PGA,
  // bit 8 MODE = 1 (tryb pojedynczy), 7:5 DR, 4:0 komparator wylaczony (0b00011).
  uint16_t value = 0x8000;
  value |= static_cast<uint16_t>((mux_code & 0x07) << 12);
  value |= static_cast<uint16_t>((pga_code & 0x07) << 9);
  value |= 0x0100;
  value |= static_cast<uint16_t>((data_rate_code & 0x07) << 5);
  value |= 0x0003;
  return value;
}

int32_t adsToMicrovolts(int16_t raw, int pga_code) {
  if (pga_code < 0 || pga_code > 7) {
    pga_code = 5;
  }
  const int64_t full_scale = kPgaFullScaleUv[pga_code];
  return static_cast<int32_t>((static_cast<int64_t>(raw) * full_scale) / 32768);
}

size_t formatSamples(char* out, size_t out_len, uint32_t seq, uint32_t t_ms,
                     const int32_t* microvolts, int n_channels) {
  if (out == nullptr || out_len == 0) {
    return 0;
  }
  int written = std::snprintf(out, out_len, "D %u %u", static_cast<unsigned>(seq),
                              static_cast<unsigned>(t_ms));
  if (written < 0) {
    return 0;
  }
  size_t pos = static_cast<size_t>(written);
  for (int i = 0; i < n_channels && pos < out_len; ++i) {
    written = microvolts[i] == kNoReading
                  ? std::snprintf(out + pos, out_len - pos, " nan")
                  : std::snprintf(out + pos, out_len - pos, " %ld",
                                  static_cast<long>(microvolts[i]));
    if (written < 0) {
      break;
    }
    pos += static_cast<size_t>(written);
  }
  return pos;
}

size_t formatEnvironment(char* out, size_t out_len, uint32_t t_ms, float temperature_c,
                         float humidity_pct) {
  if (out == nullptr || out_len == 0) {
    return 0;
  }
  const long mdeg = static_cast<long>(temperature_c * 1000.0f);
  const long mpct = static_cast<long>(humidity_pct * 1000.0f);
  const int written = std::snprintf(out, out_len, "E %u %ld %ld",
                                    static_cast<unsigned>(t_ms), mdeg, mpct);
  return written < 0 ? 0 : static_cast<size_t>(written);
}

}  // namespace mo
