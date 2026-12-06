#pragma once
#include <stdint.h>
#include <WiFiClientSecure.h>
namespace fake { inline int connectCalls=0; inline void (*downlink)(char*,uint8_t*,unsigned int)=nullptr; }
class PubSubClient {
 public:
  explicit PubSubClient(WiFiClientSecure&) {}
  bool publish(const char*,const char*,bool) { return true; }
  bool connected() { return false; }
  bool loop() { return false; }
  void disconnect() {}
  void setServer(const char*,uint16_t) {}
  bool connect(const char*,const char*,const char*,const char*,int,bool,const char*) { ++fake::connectCalls; return false; }
  bool setBufferSize(uint16_t) { return true; }
  void setKeepAlive(uint16_t) {} void setSocketTimeout(uint16_t) {}
  void setCallback(void (*cb)(char*,uint8_t*,unsigned int)) { fake::downlink=cb; }
};
