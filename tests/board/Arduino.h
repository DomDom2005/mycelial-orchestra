// Namiastka Arduino: tyle, ile uzywa firmware/esp32/src/main.cpp.
//
// Dzieki niej testy uruchamiaja na komputerze PRAWDZIWY program plytki, a nie
// jego opis w Pythonie. Udawane sa tylko nozki, czas i uklady na I2C (board.cpp).
#pragma once

#include <cmath>
#include <cstdint>
#include <string>

constexpr int LOW = 0;
constexpr int HIGH = 1;
constexpr int OUTPUT = 1;

uint32_t millis();
void delay(uint32_t ms);
inline void pinMode(int, int) {}
void digitalWrite(int pin, int value);
void dacWrite(int pin, uint8_t value);

struct SerialPort {
  void begin(unsigned long baudrate);
  int available();
  int read();
  void println(const char* line);
};
extern SerialPort Serial;
