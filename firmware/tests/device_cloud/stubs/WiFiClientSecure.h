#pragma once
struct WiFiClientSecure {
  void stop() {} void setCACert(const char*) {} void setCertificate(const char*) {}
  void setPrivateKey(const char*) {} void setHandshakeTimeout(unsigned long) {}
  void setAlpnProtocols(const char**) {}
};
