// Test logiki protokolu bez sprzetu. Kompilacja i uruchomienie:
//
//   g++ -std=c++17 -I src test_native/test_protocol.cpp src/protocol.cpp -o /tmp/mo_test
//   /tmp/mo_test
//
// Bez argumentow wykonuje wbudowane testy i wypisuje "OK".
// Z argumentem `--filter` czyta polecenia ze standardowego wejscia i dla kazdej
// linii wypisuje `<rodzaj> <valid> <blad>`; tego trybu uzywa test w Pythonie,
// ktory sprawdza, czy obie strony mowia tym samym jezykiem.

#include <cassert>
#include <cstring>
#include <iostream>
#include <string>

#include "protocol.h"

namespace {

int g_checks = 0;

void check(bool condition, const char* what) {
  ++g_checks;
  if (!condition) {
    std::cerr << "BLAD: " << what << "\n";
    std::exit(1);
  }
}

const char* kindName(mo::CommandKind kind) {
  switch (kind) {
    case mo::CommandKind::kConfigure:
      return "configure";
    case mo::CommandKind::kStimulate:
      return "stimulate";
    case mo::CommandKind::kStop:
      return "stop";
    case mo::CommandKind::kIdentify:
      return "identify";
    case mo::CommandKind::kPing:
      return "ping";
    case mo::CommandKind::kNone:
      return "none";
  }
  return "none";
}

void testMusic() {
  mo::Command cmd = mo::parseCommand("S t1 255 500 50 3750 1 x..x 9004 6003");
  check(cmd.valid, "muzyka przyjeta");
  check(mo::scaledByDigit(500, cmd.levels, 0) == 500, "9 to pelna amplituda");
  check(mo::scaledByDigit(500, cmd.levels, 3) == 222, "4/9 amplitudy");
  check(mo::scaledByDigit(50, cmd.tones, 3) == 17, "3/9 dlugosci");
  check(mo::scaledByDigit(500, "", 2) == 500, "bez cyfr wszystko pelne");
  check(!mo::parseCommand("S t1 1 500 50 3750 1 x..x 9004").valid, "sama sila to za malo");
  check(!mo::parseCommand("S t1 1 500 50 3750 1 x..x 900 6003").valid, "za krotka sila");
  check(!mo::parseCommand("S t1 1 500 50 3750 1 x..x 9904 6003").valid, "sila bez uderzenia");
  check(!mo::parseCommand("S t1 1 500 50 3750 1 x..x 9000 6003").valid, "uderzenie bez sily");
  check(!mo::parseCommand("S t1 1 500 50 3750 1 x..x 9:04 6003").valid, "znak spoza cyfr");
  check(!mo::parseCommand("S t1 1 2000 50 3750 1 x..x 1001 1001").valid,
        "limit liczony dla pelnej amplitudy");
  check(!mo::parseCommand("S t1 1 500 50 3750 1 x..x 9004 6003 1").valid, "za duzo slow");
}

void testParsing() {
  mo::Command cmd = mo::parseCommand("S t1 3 500 50 5000 3 x.x.x.x.");
  check(cmd.kind == mo::CommandKind::kStimulate, "S rozpoznane");
  check(cmd.valid, "S poprawne");
  check(cmd.mask == 3, "maska pudelek");
  check(cmd.amplitude_mv == 500, "amplituda");
  check(cmd.pulse_ms == 50, "dlugosc impulsu");
  check(cmd.slot_ms == 5000, "dlugosc pola");
  check(cmd.repeats == 3, "powtorzenia");
  check(cmd.slots == 8, "liczba pol");
  check(std::strcmp(cmd.pattern, "x.x.x.x.") == 0, "wzor");
  check(std::strcmp(cmd.token, "t1") == 0, "token");

  cmd = mo::parseCommand("C t2 1000 5");
  check(cmd.kind == mo::CommandKind::kConfigure && cmd.valid, "C poprawne");
  check(cmd.rate_mhz == 1000 && cmd.pga_code == 5, "parametry C");

  check(mo::parseCommand("Z t3").valid, "Z poprawne");
  check(mo::parseCommand("P t4").valid, "P poprawne");
  check(mo::parseCommand("I t5").valid, "I poprawne");
  check(!mo::parseCommand("").valid, "pusta linia odrzucona");
  check(!mo::parseCommand("Q t1").valid, "nieznane polecenie odrzucone");
  check(!mo::parseCommand("S t1 3 500 50").valid, "za malo argumentow odrzucone");
  check(!mo::parseCommand("S t1 3 500 50 5000 3 abc").valid, "zly wzor odrzucony");
  check(!mo::parseCommand("C t2 abc 5").valid, "zla liczba odrzucona");
}

void testSafetyLimits() {
  // amplituda ponad 1,5 V
  check(!mo::parseCommand("S t1 1 2000 50 5000 3 x.......").valid, "limit amplitudy");
  // impuls dluzszy niz 200 ms
  check(!mo::parseCommand("S t1 1 500 500 5000 3 x.......").valid, "limit dlugosci impulsu");
  // pole krotsze niz 200 ms
  check(!mo::parseCommand("S t1 1 500 50 100 3 x.......").valid, "limit dlugosci pola");
  // zbyt duzy udzial czasu z napieciem: 2*150 ms na 1000 ms = 30%
  check(!mo::parseCommand("S t1 1 500 150 1000 3 x.......").valid, "limit udzialu czasu");
  // maska pudelek: pusta albo poza szesnastoma wyjsciami multipleksera
  check(!mo::parseCommand("S t1 0 500 50 5000 3 x.......").valid, "pusta maska odrzucona");
  check(!mo::parseCommand("S t1 65536 500 50 5000 3 x.......").valid, "limit maski");
  check(mo::parseCommand("S t1 255 500 50 5000 3 xxxxxxxx").valid, "osiem pudelek naraz");
  // osiem pudelek po 2*100 ms z zapasem nie miesci sie w polu 2 s
  check(!mo::parseCommand("S t1 255 500 100 2000 3 x.......").valid, "za duzo pudelek w polu");
  // amplituda zero (cisza) jest dozwolona
  check(mo::parseCommand("S t1 1 0 50 5000 3 ........").valid, "cisza dozwolona");

  check(mo::countBoxes(0xFF) == 8 && mo::countBoxes(0) == 0, "liczba pudelek");
  check(mo::nextBox(0x05, 0) == 0 && mo::nextBox(0x05, 1) == 2, "kolejne pudelko");
  check(mo::nextBox(0x05, 3) == -1, "koniec maski");

  check(mo::dutyPercent(50, 5000) == 2, "udzial czasu 2%");
  check(mo::dutyPercent(100, 1000) == 20, "udzial czasu 20%");
}

void testAdsHelpers() {
  // OS=1, MUX=0, PGA=5, MODE=1, DR=4, COMP_QUE=11 -> 0b1000 1010 1000 0011
  const uint16_t config = mo::ads1115Config(0, 5, 4);
  check((config & 0x8000) != 0, "bit startu");
  check(((config >> 12) & 0x07) == 0, "kod MUX");
  check(((config >> 9) & 0x07) == 5, "kod PGA");
  check((config & 0x0100) != 0, "tryb pojedynczy");
  check(((config >> 5) & 0x07) == 4, "kod czestotliwosci");
  check((config & 0x03) == 0x03, "komparator wylaczony");
  check(mo::ads1115Config(3, 5, 4) == (config | (3 << 12)), "MUX 3");

  // Zakres +/-0,256 V: pelna skala to 32767 -> okolo 256000 uV.
  check(mo::adsToMicrovolts(32767, 5) > 255900, "pelna skala dodatnia");
  check(mo::adsToMicrovolts(-32768, 5) == -256000, "pelna skala ujemna");
  check(mo::adsToMicrovolts(0, 5) == 0, "zero");
  // 1 LSB przy +/-0,256 V to okolo 7,8 uV.
  check(mo::adsToMicrovolts(1, 5) == 7, "jeden bit to okolo 7,8 uV");
  check(mo::adsToMicrovolts(1, 0) == 187, "jeden bit przy +/-6,144 V");
}

void testFormatting() {
  char buffer[200];
  const int32_t values[8] = {1, -2, 3, -4, 5, -6, 7, -8};
  const size_t n = mo::formatSamples(buffer, sizeof(buffer), 42, 1234, values, 8);
  check(n > 0, "dlugosc linii");
  check(std::string(buffer) == "D 42 1234 1 -2 3 -4 5 -6 7 -8", "format probek");

  const int32_t partial[2] = {5, mo::kNoReading};
  mo::formatSamples(buffer, sizeof(buffer), 1, 2, partial, 2);
  check(std::string(buffer) == "D 1 2 5 nan", "brak modulu to nan, a nie zero");

  mo::formatEnvironment(buffer, sizeof(buffer), 99, 21.5f, 60.25f);
  check(std::string(buffer) == "E 99 21500 60250", "format otoczenia");
}

int filterMode() {
  std::string line;
  while (std::getline(std::cin, line)) {
    const mo::Command cmd = mo::parseCommand(line.c_str());
    std::cout << kindName(cmd.kind) << " " << (cmd.valid ? "1" : "0") << " " << cmd.error
              << "\n";
  }
  return 0;
}

}  // namespace

int main(int argc, char** argv) {
  if (argc > 1 && std::string(argv[1]) == "--filter") {
    return filterMode();
  }
  testParsing();
  testMusic();
  testSafetyLimits();
  testAdsHelpers();
  testFormatting();
  std::cout << "OK (" << g_checks << " sprawdzen)\n";
  return 0;
}
