#pragma once
#include <Arduino.h>
#include <map>
namespace fake { inline std::map<std::string,std::string> nvs; inline int readOnlyOpens=0; }
class Preferences {
 public:
  bool begin(const char*, bool readOnly) { if (readOnly) ++fake::readOnlyOpens; return readOnly; }
  String getString(const char* key,const char* fallback) { auto i=fake::nvs.find(key); return i==fake::nvs.end()?String(fallback):String(i->second); }
  void end() {}
  // Deliberately no writable API: product source cannot compile a write here.
};
