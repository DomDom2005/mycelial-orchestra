// Protokol tekstowy miedzy ESP32 a komputerem.
//
// Ten plik nie zalezy od Arduino ani od sprzetu, zeby dalo sie go skompilowac i
// przetestowac na komputerze (patrz test_native/test_protocol.cpp). Opis
// wiadomosci jest w src/mycelial_orchestra/devices/link.py po stronie hosta.
#pragma once

#include <cstddef>
#include <cstdint>

namespace mo {

constexpr int kProtocolVersion = 3;
constexpr int kMaxChannels = 8;
constexpr int kMaxSlots = 32;
constexpr int kMaxLevel = 9;  // cyfra 9 = pelna amplituda i pelna dlugosc impulsu

// Wartosc oznaczajaca "ten kanal nie odpowiedzial": w linii D idzie jako `nan`,
// zeby komputer zapisal brak danych, a nie zmyslone zero.
constexpr int32_t kNoReading = INT32_MIN;

// -- twarde limity bezpieczenstwa -------------------------------------------
// Uklad odrzuca polecenia, ktore je przekraczaja, niezaleznie od tego, co
// wysle komputer. Limity sa tu, a nie tylko w Pythonie, bo to uklad podaje
// prad do zywej probki.
constexpr int kMaxAmplitudeMv = 1500;   // +/-1,5 V
constexpr int kMaxPulseMs = 200;        // jedna polowka impulsu
constexpr int kMinSlotMs = 200;         // najkrotsze pole rytmu
constexpr int kMaxRepeats = 20;
constexpr int kMaxDutyPercent = 10;     // udzial czasu z wlaczonym napieciem

enum class CommandKind : uint8_t {
  kNone = 0,
  kConfigure,   // C <token> <rate_mhz> <pga_code>
  kStimulate,   // S <token> <maska> <mv> <pulse_ms> <slot_ms> <repeats> <pattern> [<sila> <dlugosc>]
  kStop,        // Z <token>
  kIdentify,    // I <token>
  kPing,        // P <token>
};

struct Command {
  CommandKind kind = CommandKind::kNone;
  char token[16] = {0};
  // kConfigure
  int32_t rate_mhz = 0;   // czestotliwosc probkowania w miliherzach
  int32_t pga_code = 5;
  // kStimulate
  int32_t mask = 0;       // bit n = pudelko na wyjsciu n multipleksera
  int32_t amplitude_mv = 0;
  int32_t pulse_ms = 0;
  int32_t slot_ms = 0;
  int32_t repeats = 0;
  char pattern[kMaxSlots + 1] = {0};
  int32_t slots = 0;
  // Cyfry 0-9 dla kazdego pola: jaka czesc amplitudy i dlugosci impulsu zagrac.
  // Moga tylko zmniejszyc bodziec, wiec limity liczone dla pelnego zawsze
  // wystarczaja. Pusty tekst = wszystkie uderzenia pelne.
  char levels[kMaxSlots + 1] = {0};
  char tones[kMaxSlots + 1] = {0};
  // wynik walidacji
  bool valid = false;
  char error[48] = {0};
};

// Rozbierz jedna linie polecenia. Zawsze ustawia `valid` i `error`.
Command parseCommand(const char* line);

// Czy parametry bodzca mieszcza sie w limitach bezpieczenstwa.
bool checkStimulusLimits(const Command& cmd, char* error, size_t error_len);

// Czesc wartosci `full` wskazana cyfra z pola `slot`; nigdy wiecej niz `full`.
int scaledByDigit(int full, const char* digits, int slot);

// Udzial czasu z wlaczonym napieciem, w procentach (do kontroli limitu).
int dutyPercent(int pulse_ms, int slot_ms);

// Ile pudelek wskazuje maska.
int countBoxes(int32_t mask);

// Numer pierwszego pudelka z maski, nie mniejszy niz `from`; -1, gdy juz nie ma.
int nextBox(int32_t mask, int from);

// Rejestr konfiguracji ADS1115 dla jednego pomiaru roznicowego.
uint16_t ads1115Config(int mux_code, int pga_code, int data_rate_code);

// Przelicz surowy odczyt ADS1115 na mikrowolty dla danego zakresu.
int32_t adsToMicrovolts(int16_t raw, int pga_code);

// Sformatuj linie z probkami: "D <seq> <t_ms> <uv0> ... <uvN>".
// Zwraca liczbe zapisanych znakow (bez znaku konca tekstu).
size_t formatSamples(char* out, size_t out_len, uint32_t seq, uint32_t t_ms,
                     const int32_t* microvolts, int n_channels);

// Sformatuj linie z warunkami otoczenia: "E <t_ms> <mdeg_c> <mpct_rh>".
size_t formatEnvironment(char* out, size_t out_len, uint32_t t_ms, float temperature_c,
                         float humidity_pct);

}  // namespace mo
