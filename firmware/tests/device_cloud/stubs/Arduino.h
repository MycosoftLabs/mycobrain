#pragma once
#include <stdint.h>
#include <stddef.h>
#include <string>
#include <sstream>
#include <cstring>
class String {
 public:
  String()=default;
  String(const char* s):value_(s?s:"") {}
  String(std::string s):value_(s) {}
  String& operator=(const char* s) { value_=s?s:""; return *this; }
  size_t length() const { return value_.size(); }
  const char* c_str() const { return value_.c_str(); }
  bool operator==(const char* s) const { return value_==s; }
  bool operator!=(const char* s) const { return value_!=s; }
  String& operator+=(const char* s) { value_+=s; return *this; }
  friend String operator+(const String& a,const String& b) { return String(a.value_+b.value_); }
 private: std::string value_;
};
struct FakeSerial {
  std::string output;
  template<class T> size_t print(T v) { std::ostringstream s; s<<v; output+=s.str(); return s.str().size(); }
  size_t println(const char* s) { output+=s; output+="\r\n"; return strlen(s)+2; }
};
inline FakeSerial Serial;
inline uint32_t millis() { return 0; }
