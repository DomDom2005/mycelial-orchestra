// Mycelial Orchestra - firmware ESP32.
//
// Co robi:
//  * co sekunde czyta 8 wejsc roznicowych z czterech modulow ADS1115
//    (po dwa na modul: AIN0-AIN1 i AIN2-AIN3), usredniajac po kilka pomiarow,
//  * co 10 sekund czyta temperature i wilgotnosc z SHT31,
//  * na polecenie z komputera gra rytm: dwufazowe impulsy przez multiplekser
//    CD74HC4067 do wybranego pudelka,
//  * wysyla wszystko liniami tekstu przez USB, a opcjonalnie przez Wi-Fi.
//
// Bezpieczenstwo jest pilnowane tutaj, a nie tylko w programie na komputerze:
// amplituda ponad 1,5 V, zbyt dlugi impuls albo zbyt duzy udzial czasu z
// napieciem sa odrzucane (patrz protocol.cpp). Dodatkowo kazdy impuls konczy
// sie zwarciem obu wyjsc do tego samego potencjalu, zeby nie zostawial
// napiecia stalego na elektrodach.
//
// Schemat polaczen: docs/hardware.md w katalogu glownym repozytorium.

#include <Arduino.h>
#include <Wire.h>

#include <cmath>
#include <cstdio>

#include "protocol.h"

#if MO_USE_WIFI
#include <WiFi.h>
#endif

namespace {

// -- piny --------------------------------------------------------------------
constexpr int kPinSda = 21;
constexpr int kPinScl = 22;
constexpr int kPinDacA = 25;  // DAC1: dodatnia polowka impulsu
constexpr int kPinDacB = 26;  // DAC2: ujemna polowka impulsu
constexpr int kPinMuxS0 = 18;
constexpr int kPinMuxS1 = 19;
constexpr int kPinMuxS2 = 23;
constexpr int kPinMuxS3 = 5;
constexpr int kPinMuxEnable = 4;  // stan niski wlacza multiplekser
constexpr int kPinTapMotor = 13;  // tranzystor silniczka wibracyjnego (tryb "tap")
constexpr int kPinLed = 2;

// -- adresy i kanaly ---------------------------------------------------------
constexpr uint8_t kAdsAddresses[4] = {0x48, 0x49, 0x4A, 0x4B};
constexpr int kMuxPerAddress[2] = {0, 3};  // kody MUX: AIN0-AIN1 oraz AIN2-AIN3
// Moduly z SHT31 i SHT35 maja fabrycznie jeden albo drugi adres.
constexpr uint8_t kSht31Addresses[2] = {0x44, 0x45};

constexpr int kAdsRegConversion = 0x00;
constexpr int kAdsRegConfig = 0x01;
constexpr int kAdsDataRateCode = 4;    // 128 SPS -> okolo 8 ms na pomiar
constexpr int kAverages = 8;           // 8 pomiarow na kanal, czyli ~64 ms
constexpr float kDacVoltage = 3.3f;    // napiecie zasilania wyjsc analogowych

// -- stan --------------------------------------------------------------------
uint32_t g_sample_interval_ms = 1000;
int g_pga_code = 5;  // +/-0,256 V
uint32_t g_next_sample_ms = 0;
uint32_t g_next_env_ms = 0;
uint32_t g_seq = 0;
float g_temperature_c = NAN;
float g_humidity_pct = NAN;

struct StimulusState {
  bool active = false;
  char pattern[mo::kMaxSlots + 1] = {0};
  char levels[mo::kMaxSlots + 1] = {0};
  char tones[mo::kMaxSlots + 1] = {0};
  int slots = 0;
  int repeats = 0;
  int slot_index = 0;
  int repeat_index = 0;
  int32_t mask = 0;
  int box = -1;  // pudelko, ktore czeka na impuls w tym polu; -1 = pole skonczone
  int amplitude_mv = 0;
  int pulse_ms = 0;
  int hit_mv = 0;  // uderzenie w biezacym polu, po uwzglednieniu sily i dlugosci
  int hit_ms = 0;
  uint32_t slot_ms = 0;
  uint32_t next_slot_ms = 0;
  uint32_t started_ms = 0;
};

StimulusState g_stim;

#if MO_USE_WIFI
WiFiServer g_server(3333);
WiFiClient g_client;
#endif

// -- wyjscie -----------------------------------------------------------------
void emit(const char* line) {
  Serial.println(line);
#if MO_USE_WIFI
  if (g_client && g_client.connected()) {
    g_client.println(line);
  }
#endif
}

void reply(const char* token, const char* status) {
  char buffer[80];
  std::snprintf(buffer, sizeof(buffer), "R %s %s", token, status);
  emit(buffer);
}

void logLine(const char* level, const char* text) {
  char buffer[160];
  std::snprintf(buffer, sizeof(buffer), "L %lu %s %s",
                static_cast<unsigned long>(millis()), level, text);
  emit(buffer);
}

// -- I2C ---------------------------------------------------------------------
bool writeRegister16(uint8_t address, uint8_t reg, uint16_t value) {
  Wire.beginTransmission(address);
  Wire.write(reg);
  Wire.write(static_cast<uint8_t>(value >> 8));
  Wire.write(static_cast<uint8_t>(value & 0xFF));
  return Wire.endTransmission() == 0;
}

bool readRegister16(uint8_t address, uint8_t reg, uint16_t* out) {
  Wire.beginTransmission(address);
  Wire.write(reg);
  if (Wire.endTransmission() != 0) {
    return false;
  }
  if (Wire.requestFrom(address, static_cast<uint8_t>(2)) != 2) {
    return false;
  }
  const uint8_t hi = Wire.read();
  const uint8_t lo = Wire.read();
  *out = static_cast<uint16_t>((hi << 8) | lo);
  return true;
}

// Jeden pomiar roznicowy; zwraca false, gdy modul nie odpowiada.
bool readAdsOnce(uint8_t address, int mux_code, int16_t* raw) {
  const uint16_t config = mo::ads1115Config(mux_code, g_pga_code, kAdsDataRateCode);
  if (!writeRegister16(address, kAdsRegConfig, config)) {
    return false;
  }
  // 128 SPS to okolo 8 ms; dajemy zapas i sprawdzamy bit gotowosci.
  const uint32_t deadline = millis() + 50;
  uint16_t status = 0;
  while (millis() < deadline) {
    delay(2);
    if (!readRegister16(address, kAdsRegConfig, &status)) {
      return false;
    }
    if ((status & 0x8000) != 0) {
      break;
    }
  }
  uint16_t value = 0;
  if (!readRegister16(address, kAdsRegConversion, &value)) {
    return false;
  }
  *raw = static_cast<int16_t>(value);
  return true;
}

bool readChannelMicrovolts(int channel, int32_t* microvolts) {
  const uint8_t address = kAdsAddresses[channel / 2];
  const int mux_code = kMuxPerAddress[channel % 2];
  int64_t total = 0;
  int good = 0;
  for (int i = 0; i < kAverages; ++i) {
    int16_t raw = 0;
    if (readAdsOnce(address, mux_code, &raw)) {
      total += mo::adsToMicrovolts(raw, g_pga_code);
      ++good;
    }
  }
  if (good == 0) {
    return false;
  }
  *microvolts = static_cast<int32_t>(total / good);
  return true;
}

// -- SHT31 -------------------------------------------------------------------
uint8_t crc8(const uint8_t* data, int len) {
  uint8_t crc = 0xFF;
  for (int i = 0; i < len; ++i) {
    crc ^= data[i];
    for (int bit = 0; bit < 8; ++bit) {
      crc = (crc & 0x80) ? static_cast<uint8_t>((crc << 1) ^ 0x31)
                         : static_cast<uint8_t>(crc << 1);
    }
  }
  return crc;
}

bool readSht31At(uint8_t address, float* temperature_c, float* humidity_pct) {
  Wire.beginTransmission(address);
  Wire.write(0x2C);
  Wire.write(0x06);
  if (Wire.endTransmission() != 0) {
    return false;
  }
  delay(20);
  if (Wire.requestFrom(address, static_cast<uint8_t>(6)) != 6) {
    return false;
  }
  uint8_t buffer[6];
  for (uint8_t& value : buffer) {
    value = Wire.read();
  }
  if (crc8(buffer, 2) != buffer[2] || crc8(buffer + 3, 2) != buffer[5]) {
    return false;
  }
  const uint16_t raw_t = static_cast<uint16_t>((buffer[0] << 8) | buffer[1]);
  const uint16_t raw_h = static_cast<uint16_t>((buffer[3] << 8) | buffer[4]);
  *temperature_c = -45.0f + 175.0f * static_cast<float>(raw_t) / 65535.0f;
  *humidity_pct = 100.0f * static_cast<float>(raw_h) / 65535.0f;
  return true;
}

bool readSht31(float* temperature_c, float* humidity_pct) {
  for (const uint8_t address : kSht31Addresses) {
    if (readSht31At(address, temperature_c, humidity_pct)) {
      return true;
    }
  }
  return false;
}

// -- multiplekser i impulsy --------------------------------------------------
void selectMux(int channel) {
  digitalWrite(kPinMuxS0, (channel & 0x01) ? HIGH : LOW);
  digitalWrite(kPinMuxS1, (channel & 0x02) ? HIGH : LOW);
  digitalWrite(kPinMuxS2, (channel & 0x04) ? HIGH : LOW);
  digitalWrite(kPinMuxS3, (channel & 0x08) ? HIGH : LOW);
}

void muxEnable(bool on) { digitalWrite(kPinMuxEnable, on ? LOW : HIGH); }

uint8_t voltageToDac(float volts) {
  const float clamped = volts < 0.0f ? 0.0f : (volts > kDacVoltage ? kDacVoltage : volts);
  return static_cast<uint8_t>(clamped / kDacVoltage * 255.0f + 0.5f);
}

// Stan spoczynkowy: oba wyjscia na tym samym potencjale, czyli 0 V roznicy.
void restOutputs() {
  const uint8_t mid = voltageToDac(kDacVoltage / 2.0f);
  dacWrite(kPinDacA, mid);
  dacWrite(kPinDacB, mid);
  digitalWrite(kPinTapMotor, LOW);
}

// Jedno uderzenie: polowka dodatnia, potem ujemna, potem powrot do spoczynku.
// Ladunek obu polowek jest taki sam, wiec impuls nie zostawia napiecia stalego.
void biphasicPulse(int amplitude_mv, int pulse_ms) {
  if (amplitude_mv <= 0 || pulse_ms <= 0) {
    return;
  }
  const float amp_v = static_cast<float>(amplitude_mv) / 1000.0f;
  const float mid = kDacVoltage / 2.0f;
  const uint8_t high = voltageToDac(mid + amp_v / 2.0f);
  const uint8_t low = voltageToDac(mid - amp_v / 2.0f);
  const uint8_t middle = voltageToDac(mid);

  dacWrite(kPinDacA, high);
  dacWrite(kPinDacB, low);
  delay(static_cast<uint32_t>(pulse_ms));
  dacWrite(kPinDacA, low);
  dacWrite(kPinDacB, high);
  delay(static_cast<uint32_t>(pulse_ms));
  dacWrite(kPinDacA, middle);
  dacWrite(kPinDacB, middle);
}

void tapPulse(int pulse_ms) {
  digitalWrite(kPinTapMotor, HIGH);
  delay(static_cast<uint32_t>(pulse_ms));
  digitalWrite(kPinTapMotor, LOW);
}

void stopStimulus(const char* reason) {
  if (g_stim.active) {
    char text[80];
    std::snprintf(text, sizeof(text), "stimulus_stopped %s", reason);
    logLine("INFO", text);
  }
  g_stim.active = false;
  muxEnable(false);
  restOutputs();
  digitalWrite(kPinLed, LOW);
}

void startStimulus(const mo::Command& cmd) {
  g_stim.active = true;
  std::snprintf(g_stim.pattern, sizeof(g_stim.pattern), "%s", cmd.pattern);
  std::snprintf(g_stim.levels, sizeof(g_stim.levels), "%s", cmd.levels);
  std::snprintf(g_stim.tones, sizeof(g_stim.tones), "%s", cmd.tones);
  g_stim.slots = cmd.slots;
  g_stim.repeats = cmd.repeats;
  g_stim.slot_index = 0;
  g_stim.repeat_index = 0;
  g_stim.mask = cmd.mask;
  g_stim.box = -1;
  g_stim.amplitude_mv = cmd.amplitude_mv;
  g_stim.pulse_ms = cmd.pulse_ms;
  g_stim.slot_ms = static_cast<uint32_t>(cmd.slot_ms);
  g_stim.started_ms = millis();
  g_stim.next_slot_ms = millis();
  digitalWrite(kPinLed, HIGH);
}

// Odtwarzanie rytmu bez blokowania petli: jeden impuls na wywolanie. Wszystkie
// pudelka z maski dostaja ten sam rytm, jedno po drugim w obrebie pola.
void serviceStimulus() {
  if (!g_stim.active) {
    return;
  }
  if (g_stim.box >= 0) {
    selectMux(g_stim.box);
    muxEnable(true);
    biphasicPulse(g_stim.hit_mv, g_stim.hit_ms);
    muxEnable(false);
    g_stim.box = mo::nextBox(g_stim.mask, g_stim.box + 1);
    return;
  }
  if (g_stim.repeat_index >= g_stim.repeats) {
    char ack[80];
    std::snprintf(ack, sizeof(ack), "S %lu %d %d %s",
                  static_cast<unsigned long>(millis()), static_cast<int>(g_stim.mask),
                  g_stim.amplitude_mv, g_stim.pattern);
    emit(ack);
    stopStimulus("finished");
    return;
  }
  const uint32_t now = millis();
  if (now < g_stim.next_slot_ms) {
    return;
  }
  const char slot = g_stim.pattern[g_stim.slot_index];
  if (slot == 'x' && g_stim.amplitude_mv > 0) {
    g_stim.hit_mv = mo::scaledByDigit(g_stim.amplitude_mv, g_stim.levels, g_stim.slot_index);
    g_stim.hit_ms = mo::scaledByDigit(g_stim.pulse_ms, g_stim.tones, g_stim.slot_index);
    g_stim.box = mo::nextBox(g_stim.mask, 0);
  } else if (slot == 'x') {
    // amplituda 0 = stukanie: jeden silniczek, wspolny dla wszystkich pudelek.
    // Krotszego impulsu silniczek by nie poczul, wiec tu kazde uderzenie jest pelne.
    tapPulse(g_stim.pulse_ms);
  }
  g_stim.next_slot_ms = now + g_stim.slot_ms;
  ++g_stim.slot_index;
  if (g_stim.slot_index >= g_stim.slots) {
    g_stim.slot_index = 0;
    ++g_stim.repeat_index;
  }
}

// -- polecenia ---------------------------------------------------------------
void handleCommand(const char* line) {
  const mo::Command cmd = mo::parseCommand(line);
  if (cmd.kind == mo::CommandKind::kNone) {
    return;  // komentarz albo smiec: nie odpowiadamy
  }
  if (!cmd.valid) {
    reply(cmd.token, cmd.error);
    return;
  }
  switch (cmd.kind) {
    case mo::CommandKind::kConfigure:
      g_sample_interval_ms = static_cast<uint32_t>(1000000L / cmd.rate_mhz);
      g_pga_code = cmd.pga_code;
      reply(cmd.token, "OK");
      break;
    case mo::CommandKind::kStimulate:
      if (g_stim.active) {
        reply(cmd.token, "BUSY");
        break;
      }
      startStimulus(cmd);
      reply(cmd.token, "OK");
      break;
    case mo::CommandKind::kStop:
      stopStimulus("command");
      reply(cmd.token, "OK");
      break;
    case mo::CommandKind::kIdentify: {
      char text[120];
      std::snprintf(text, sizeof(text),
                    "mycelial-orchestra fw=%d channels=%d pga=%d interval_ms=%lu",
                    mo::kProtocolVersion, mo::kMaxChannels, g_pga_code,
                    static_cast<unsigned long>(g_sample_interval_ms));
      logLine("INFO", text);
      reply(cmd.token, "OK");
      break;
    }
    case mo::CommandKind::kPing:
      reply(cmd.token, "OK");
      break;
    case mo::CommandKind::kNone:
      break;
  }
}

void serviceInput() {
  static char buffer[200];  // najdluzsze polecenie: trzy razy po 32 pola
  static size_t length = 0;

  auto feed = [](int value) {
    const char ch = static_cast<char>(value);
    if (ch == '\n' || ch == '\r') {
      if (length > 0) {
        buffer[length] = '\0';
        handleCommand(buffer);
        length = 0;
      }
      return;
    }
    if (length + 1 < sizeof(buffer)) {
      buffer[length++] = ch;
    }
  };

  while (Serial.available() > 0) {
    feed(Serial.read());
  }
#if MO_USE_WIFI
  // Nowe polaczenie zastepuje stare: po zerwaniu Wi-Fi uklad moze jeszcze
  // dlugo uwazac martwe gniazdo za zywe.
  if (g_server.hasClient()) {
    if (g_client) {
      g_client.stop();
    }
    g_client = g_server.accept();
  }
  while (g_client && g_client.available() > 0) {
    feed(g_client.read());
  }
#endif
}

void sendSamples() {
  int32_t microvolts[mo::kMaxChannels];
  int failures = 0;
  for (int ch = 0; ch < mo::kMaxChannels; ++ch) {
    if (!readChannelMicrovolts(ch, &microvolts[ch])) {
      microvolts[ch] = mo::kNoReading;
      ++failures;
    }
  }
  if (failures == mo::kMaxChannels) {
    logLine("WARN", "no_adc_response");
    ++g_seq;
    return;  // host zobaczy luke w numeracji i wpisze brak danych
  }
  char line[220];
  mo::formatSamples(line, sizeof(line), g_seq, millis(), microvolts, mo::kMaxChannels);
  emit(line);
  ++g_seq;
}

void sendEnvironment() {
  if (readSht31(&g_temperature_c, &g_humidity_pct)) {
    char line[80];
    mo::formatEnvironment(line, sizeof(line), millis(), g_temperature_c, g_humidity_pct);
    emit(line);
    if (g_temperature_c > 28.0f) {
      logLine("WARN", "temperature_above_28C");
    }
  }
}

}  // namespace

void setup() {
  Serial.begin(MO_BAUDRATE);
  delay(200);
  Wire.begin(kPinSda, kPinScl);
  Wire.setClock(400000);

  for (const int pin : {kPinMuxS0, kPinMuxS1, kPinMuxS2, kPinMuxS3, kPinMuxEnable,
                        kPinTapMotor, kPinLed}) {
    pinMode(pin, OUTPUT);
    digitalWrite(pin, LOW);
  }
  muxEnable(false);
  restOutputs();

  emit("# mycelial-orchestra esp32");
  logLine("INFO", "boot");

#if MO_USE_WIFI
  WiFi.mode(WIFI_STA);
  WiFi.begin(MO_WIFI_SSID, MO_WIFI_PASS);
  const uint32_t deadline = millis() + 15000;
  while (WiFi.status() != WL_CONNECTED && millis() < deadline) {
    delay(250);
  }
  if (WiFi.status() == WL_CONNECTED) {
    char text[80];
    std::snprintf(text, sizeof(text), "wifi_ip %s", WiFi.localIP().toString().c_str());
    logLine("INFO", text);
    g_server.begin();
  } else {
    logLine("WARN", "wifi_failed");
  }
#endif

  g_next_sample_ms = millis();
  g_next_env_ms = millis();
}

void loop() {
  serviceInput();
  serviceStimulus();

  const uint32_t now = millis();
  if (static_cast<int32_t>(now - g_next_sample_ms) >= 0) {
    g_next_sample_ms += g_sample_interval_ms;
    if (static_cast<int32_t>(now - g_next_sample_ms) >= 0) {
      g_next_sample_ms = now + g_sample_interval_ms;  // nadrabianie po zacieciu
    }
    sendSamples();
  }
  if (static_cast<int32_t>(now - g_next_env_ms) >= 0) {
    g_next_env_ms = now + 10000;
    sendEnvironment();
  }
}
