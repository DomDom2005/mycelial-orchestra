// Udawana plytka: prawdziwy firmware (main.cpp + protocol.cpp) na komputerze.
//
// Port USB to pseudoterminal na wejsciu 0. Otwarcie portu resetuje plytke, tak
// jak w prawdziwym ESP32, a polecenia wyslane w trakcie startu przepadaja.
// Stan elektroniki jest w pliku MO_BOARD, czytanym na biezaco, np.
//
//   adc=48 sht=1 c0=mycelium c1=resistor wifi=1
//
// Impulsy (kazda zmiana DAC i silniczka poza stanem spoczynku) trafiaja do
// pliku MO_PULSES, a numer portu TCP do MO_TCP.

#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <unistd.h>

#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <map>
#include <random>
#include <sstream>
#include <thread>

#include "Arduino.h"
#include "WiFi.h"
#include "Wire.h"
#include "protocol.h"

void setup();
void loop();

SerialPort Serial;
TwoWire Wire;
WiFiClass WiFi;

namespace {

const auto g_start = std::chrono::steady_clock::now();
char** g_argv = nullptr;
bool g_plugged = false;

const char* env(const char* name) {
  const char* value = std::getenv(name);
  return value == nullptr ? "" : value;
}

std::map<std::string, std::string> g_state;
uint32_t g_state_read_ms = 0;

std::string state(const std::string& key, const std::string& fallback) {
  if (g_state.empty() || millis() - g_state_read_ms > 100) {
    std::ifstream file(env("MO_BOARD"));
    std::map<std::string, std::string> fresh;
    for (std::string word; file >> word;) {
      const size_t cut = word.find('=');
      if (cut != std::string::npos) {
        fresh[word.substr(0, cut)] = word.substr(cut + 1);
      }
    }
    if (!fresh.empty()) {
      g_state = fresh;
    }
    g_state_read_ms = millis();
  }
  const auto found = g_state.find(key);
  return found == g_state.end() ? fallback : found->second;
}

void note(const char* name, int value) {
  if (std::ofstream file(env("MO_PULSES"), std::ios::app); file) {
    file << name << ' ' << value << '\n';
  }
}

// Napiecie miedzy dwoma wejsciami ADS1115, w woltach.
double electrodes(const std::string& kind) {
  static std::mt19937 random(7);
  static std::normal_distribution<double> gauss(0.0, 1.0);
  const double noise = gauss(random);
  const double t = millis() / 1000.0;
  if (kind == "resistor") return 10e-6 * noise;
  if (kind == "mycelium") return 0.012 + 1.5e-3 * std::sin(t / 9.0) + 50e-6 * noise;
  if (kind == "open") return 1.65;                     // wejscie poza zakresem
  if (kind == "loose") return 0.012 + 8e-3 * noise;    // styk, ktory trzeszczy
  if (kind == "offset") return 0.020 + 10e-6 * noise;  // zle wpiety opornik
  if (kind == "settling") return 0.090 * std::exp(-t / 20.0) + 50e-6 * noise;
  std::fprintf(stderr, "nieznana elektroda: %s\n", kind.c_str());
  std::exit(2);
}

bool connected(uint8_t address) {
  if (address == 0x44) {
    return state("sht", "1") == "1";
  }
  char hex[8];
  std::snprintf(hex, sizeof(hex), "%02x", address);
  if (("," + state("adc", "48") + ",").find("," + std::string(hex) + ",") == std::string::npos) {
    return false;
  }
  // chwiejny przewod: modul znika co druga sekunde
  return state("flaky", "0") == "0" || (millis() / 1000) % 2 == 0;
}

struct Ads {
  uint16_t config = 0x8583;
  int16_t conversion = 0;
  uint32_t ready_ms = 0;
  uint8_t reg = 0;
};
std::map<uint8_t, Ads> g_ads;

uint8_t crc8(uint8_t a, uint8_t b) {
  uint8_t crc = 0xFF;
  for (const uint8_t byte : {a, b}) {
    crc ^= byte;
    for (int bit = 0; bit < 8; ++bit) {
      crc = static_cast<uint8_t>((crc & 0x80) ? (crc << 1) ^ 0x31 : crc << 1);
    }
  }
  return crc;
}

int waiting(int fd) {
  int count = 0;
  return ioctl(fd, FIONREAD, &count) == 0 ? count : 0;
}

}  // namespace

// -- czas i nozki -------------------------------------------------------------
uint32_t millis() {
  return static_cast<uint32_t>(std::chrono::duration_cast<std::chrono::milliseconds>(
                                   std::chrono::steady_clock::now() - g_start)
                                   .count());
}

void delay(uint32_t ms) { std::this_thread::sleep_for(std::chrono::milliseconds(ms)); }

void digitalWrite(int pin, int value) {
  if (pin == 13 && value == HIGH) note("motor", value);
}

void dacWrite(int pin, uint8_t value) {
  static const uint8_t rest = 128;  // 1,65 V
  if (value != rest) note(pin == 25 ? "dac1" : "dac2", value);
}

// -- port szeregowy -----------------------------------------------------------
void SerialPort::begin(unsigned long) {
  delay(300);  // bootloader: co przyszlo do tej pory, przepada
  while (available() > 0) {
    read();
  }
}
int SerialPort::available() { return waiting(0); }
int SerialPort::read() {
  uint8_t byte = 0;
  return ::read(0, &byte, 1) == 1 ? byte : -1;
}
void SerialPort::println(const char* line) {
  const std::string text = std::string(line) + "\r\n";
  // gdy nikt nie czyta, bajty przepadaja, jak w prawdziwym UART
  [[maybe_unused]] const ssize_t n = ::write(1, text.data(), text.size());
}

// -- I2C ----------------------------------------------------------------------
void TwoWire::beginTransmission(uint8_t address) {
  address_ = address;
  out_.clear();
}

int TwoWire::endTransmission() {
  if (!connected(address_)) {
    return 2;
  }
  if (address_ == 0x44 || out_.empty()) {
    return 0;
  }
  Ads& ads = g_ads[address_];
  ads.reg = out_[0];
  if (out_.size() == 3 && ads.reg == 1) {
    ads.config = static_cast<uint16_t>((out_[1] << 8) | out_[2]);
    const int mux = (ads.config >> 12) & 7;
    const std::string name =
        "c" + std::to_string((address_ - 0x48) * 2 + (mux == 3 ? 1 : 0));
    static const double ranges[8] = {6.144, 4.096, 2.048, 1.024, 0.512, 0.256, 0.256, 0.256};
    const double raw =
        electrodes(state(name, "resistor")) / ranges[(ads.config >> 9) & 7] * 32768.0;
    ads.conversion = static_cast<int16_t>(std::max(-32768.0, std::min(32767.0, std::round(raw))));
    ads.ready_ms = millis() + 8;
  }
  return 0;
}

int TwoWire::requestFrom(uint8_t address, uint8_t count) {
  in_.clear();
  next_ = 0;
  if (!connected(address)) {
    return 0;
  }
  if (address == 0x44) {
    const uint16_t t = static_cast<uint16_t>((21.5 + 45.0) / 175.0 * 65535.0);
    const uint16_t h = static_cast<uint16_t>(0.62 * 65535.0);
    for (const uint16_t value : {t, h}) {
      const uint8_t hi = static_cast<uint8_t>(value >> 8);
      const uint8_t lo = static_cast<uint8_t>(value & 0xFF);
      in_.insert(in_.end(), {hi, lo, crc8(hi, lo)});
    }
  } else {
    const Ads& ads = g_ads[address];
    uint16_t value = static_cast<uint16_t>(ads.conversion);
    if (ads.reg == 1) {
      value = millis() >= ads.ready_ms ? ads.config | 0x8000 : ads.config & 0x7FFF;
    }
    in_ = {static_cast<uint8_t>(value >> 8), static_cast<uint8_t>(value & 0xFF)};
  }
  in_.resize(count);
  return count;
}

int TwoWire::read() { return next_ < in_.size() ? in_[next_++] : -1; }

// -- Wi-Fi --------------------------------------------------------------------
int WiFiClass::status() { return state("wifi", "1") == "1" ? WL_CONNECTED : 0; }

WiFiClient::WiFiClient(int fd)
    : socket_(new int(fd), [](int* p) {
        ::close(*p);
        delete p;
      }) {}

bool WiFiClient::connected() {
  if (!socket_) return false;
  char byte = 0;
  const ssize_t n = recv(*socket_, &byte, 1, MSG_PEEK | MSG_DONTWAIT);
  return n > 0 || (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK));
}
int WiFiClient::available() { return socket_ ? waiting(*socket_) : 0; }
int WiFiClient::read() {
  uint8_t byte = 0;
  return socket_ && recv(*socket_, &byte, 1, MSG_DONTWAIT) == 1 ? byte : -1;
}
void WiFiClient::println(const char* line) {
  const std::string text = std::string(line) + "\r\n";
  if (socket_) send(*socket_, text.data(), text.size(), MSG_NOSIGNAL | MSG_DONTWAIT);
}

void WiFiServer::begin() {
  fd_ = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
  const int yes = 1;
  setsockopt(fd_, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes));
  sockaddr_in address{};
  address.sin_family = AF_INET;
  address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
  // po resecie plytka wraca na ten sam port
  int port = 0;
  std::ifstream(env("MO_TCP")) >> port;
  address.sin_port = htons(static_cast<uint16_t>(port));
  if (bind(fd_, reinterpret_cast<sockaddr*>(&address), sizeof(address)) != 0 ||
      listen(fd_, 4) != 0) {
    std::perror("tcp");
    std::exit(2);
  }
  socklen_t size = sizeof(address);
  getsockname(fd_, reinterpret_cast<sockaddr*>(&address), &size);
  std::ofstream(env("MO_TCP")) << ntohs(address.sin_port);
}
bool WiFiServer::hasClient() {
  pollfd p{fd_, POLLIN, 0};
  return fd_ >= 0 && poll(&p, 1, 0) > 0;
}
WiFiClient WiFiServer::accept() {
  return WiFiClient(accept4(fd_, nullptr, nullptr, SOCK_CLOEXEC));
}

// -- start --------------------------------------------------------------------
int main(int, char** argv) {
  g_argv = argv;
  signal(SIGPIPE, SIG_IGN);
  fcntl(1, F_SETFL, fcntl(1, F_GETFL) | O_NONBLOCK);
  g_plugged = std::getenv("MO_OPEN") != nullptr;
  setup();
  while (true) {
    pollfd p{0, POLLIN, 0};
    poll(&p, 1, 0);
    const bool open = (p.revents & POLLHUP) == 0;
    if (open && !g_plugged) {  // komputer otworzyl port: linia DTR resetuje plytke
      setenv("MO_OPEN", "1", 1);
      execv("/proc/self/exe", g_argv);
    }
    if (!open) {
      unsetenv("MO_OPEN");
    }
    g_plugged = open;
    loop();
    delay(1);
  }
}
