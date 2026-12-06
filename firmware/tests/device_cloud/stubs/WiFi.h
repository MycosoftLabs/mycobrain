#pragma once
#define WL_CONNECTED 3
struct FakeWiFi { int status() { return 0; } };
inline FakeWiFi WiFi;
