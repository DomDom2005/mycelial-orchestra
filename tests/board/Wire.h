// Namiastka magistrali I2C z podlaczonymi ADS1115 i SHT31 (patrz board.cpp).
#pragma once

#include <cstddef>
#include <cstdint>
#include <vector>

struct TwoWire {
  void begin(int, int) {}
  void setClock(uint32_t) {}
  void beginTransmission(uint8_t address);
  void write(uint8_t value) { out_.push_back(value); }
  int endTransmission();
  int requestFrom(uint8_t address, uint8_t count);
  int read();

 private:
  uint8_t address_ = 0;
  std::vector<uint8_t> out_;
  std::vector<uint8_t> in_;
  size_t next_ = 0;
};
extern TwoWire Wire;
