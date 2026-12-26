// Namiastka Wi-Fi: zwykle gniazda TCP na tym komputerze (patrz board.cpp).
#pragma once

#include <memory>
#include <string>

constexpr int WIFI_STA = 1;
constexpr int WL_CONNECTED = 3;

struct IPAddress {
  std::string toString() const { return "127.0.0.1"; }
};

struct WiFiClass {
  void mode(int) {}
  void begin(const char*, const char*) {}
  int status();
  IPAddress localIP() { return {}; }
};
extern WiFiClass WiFi;

class WiFiClient {
 public:
  WiFiClient() = default;
  explicit WiFiClient(int fd);
  explicit operator bool() const { return socket_ != nullptr; }
  bool connected();
  int available();
  int read();
  void println(const char* line);
  void stop() { socket_.reset(); }

 private:
  std::shared_ptr<int> socket_;
};

class WiFiServer {
 public:
  explicit WiFiServer(int) {}  // port dobiera system, zeby testy sie nie zderzaly
  void begin();
  bool hasClient();
  WiFiClient accept();

 private:
  int fd_ = -1;
};
