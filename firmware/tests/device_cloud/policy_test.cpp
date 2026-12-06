#include "mycobrain_cloud_policy.h"
#include <assert.h>
#include <string>
#include <limits>
#include <iostream>
using namespace mycocloud::policy;
int checks = 0;
#define CHECK(x) do { ++checks; if (!(x)) { std::cerr << "failed line " << __LINE__ << "\n"; return 1; } } while (0)

struct Capture { int calls = 0; int result = 19; uint8_t qos = 0; bool retained = true; std::string data; };
int enqueue(void* raw, const char*, const char* bytes, size_t length, uint8_t qos, bool retained) {
  auto& c = *static_cast<Capture*>(raw); ++c.calls; c.qos = qos; c.retained = retained;
  c.data.assign(bytes, length); return c.result;
}
int main() {
  CHECK(deviceId("MycoBrain-fixture-1")); CHECK(deviceId("fixture.child"));
  for (const char* bad : {"", "FLEET", "claim", "device/+", "../#", "a b", "a\n"}) CHECK(!deviceId(bad));
  CHECK(awsIotEndpoint("fixture-ats.iot.us-east-1.amazonaws.com"));
  CHECK(awsIotEndpoint("fixture-ats.iot.cn-north-1.amazonaws.com.cn"));
  for (const char* bad : {"", "localhost", "192.168.1.1", "https://fixture-ats.iot.us-east-1.amazonaws.com",
      "fixture-ats.iot.us-east-1.amazonaws.com:443", "fixture.iot.aws.invalid", "a..iot.us-east-1.amazonaws.com",
      "a.iot.us-east-1.amazonaws.com.evil", "-a.iot.us-east-1.amazonaws.com", "a.iot.us-east-1.amazonaws.com/"}) CHECK(!awsIotEndpoint(bad));
  CHECK(kPrimaryPort == 8883 && kFallbackPort == 443 && !strcmp(kFallbackAlpn, "x-amzn-mqtt-ca"));
  char ts[25]; CHECK(timestamp(0, ts) && !strcmp(ts, "1970-01-01T00:00:00.000Z"));
  CHECK(timestamp(INT64_C(951782400123), ts) && !strcmp(ts, "2000-02-29T00:00:00.123Z"));
  CHECK(timestamp(INT64_C(253402300799999), ts) && !strcmp(ts, "9999-12-31T23:59:59.999Z"));
  CHECK(!timestamp(-1, ts)); CHECK(!timestamp(INT64_C(253402300800000), ts));
  Reading r{"sensor\"1", "temperature", 21.4, false, "C", "ok"};
  char doc[kMaxDocument];
  CHECK(telemetry(doc, sizeof(doc), "fixture-1", "boot-1", UINT64_MAX, 0, &r, 1, false, "fixture-fw") == Error::none);
  const std::string original(doc);
  CHECK(original.find("\"seq\":\"18446744073709551615\"") != std::string::npos);
  CHECK(original.find("sensor\\\"1") != std::string::npos);
  CHECK(original.find("\"fw\":\"fixture-fw\"") != std::string::npos);
  CHECK(original.find("firmware_version") == std::string::npos);
  CHECK(original.find("tenant") == std::string::npos && original.find("location") == std::string::npos);
  CHECK(telemetry(doc, 16, "fixture-1", "boot-1", 1, 0, &r, 1, false) == Error::document_too_large);
  CHECK(telemetry(nullptr, 10, "fixture-1", "boot-1", 1, 0, &r, 1, false) == Error::document_too_large);
  CHECK(telemetry(doc, sizeof(doc), "fixture-1", "boot-1", 1, -1, &r, 1, false) == Error::clock_unavailable);
  CHECK(telemetry(doc, sizeof(doc), "fixture-1", "boot-1", 1, 0, nullptr, 1, false) == Error::invalid_reading);
  CHECK(telemetry(doc, sizeof(doc), "fixture-1", "boot-1", 1, 0, &r, kMaxReadings + 1, false) == Error::invalid_reading);
  r.value = std::numeric_limits<double>::infinity(); CHECK(!validReading(r));
  r.value = std::numeric_limits<double>::quiet_NaN(); CHECK(!validReading(r));
  r.valueIsNull = true; r.unit = nullptr; CHECK(validReading(r));
  CHECK(telemetry(doc, sizeof(doc), "fixture-1", "boot-1", 1, 0, &r, 1, true) == Error::none);
  CHECK(strstr(doc, "\"value\":null,\"unit\":null") != nullptr);
  r.quality = "fabricated"; CHECK(!validReading(r)); r.quality = "unknown";
  CHECK(presence(doc, sizeof(doc), "fixture-1", "boot-1", 0, true, "fw\"1") == Error::none);
  CHECK(strstr(doc, "mycosoft.device.presence.v1") && strstr(doc, "fw\\\"1"));
  CHECK(!strstr(doc, "board_type") && !strstr(doc, "capabilities") && !strstr(doc, "ip"));
  CHECK(presence(doc, sizeof(doc), "fixture-1", "boot-1", 0, false) == Error::none && strstr(doc, "offline"));
  CHECK(presence(doc, sizeof(doc), "fixture-1", "boot-1", -1, false) == Error::clock_unavailable);
  Sequence s(UINT64_MAX - 1); uint64_t seq;
  CHECK(s.take(seq) && seq == UINT64_MAX - 1); CHECK(s.take(seq) && seq == UINT64_MAX); CHECK(!s.take(seq));
  Command c{"mycosoft.device.command.v1", "fixture-1", "00000000-0000-4000-8000-000000000001", "status", 1000, 2000, false, false};
  CHECK(command(c, "fixture-1", 1000, true, false) == Error::none);
  CHECK(command(c, "fixture-1", 2000, true, false) == Error::command_expired);
  CHECK(command(c, "fixture-1", 1999, true, false) == Error::none);
  CHECK(command(c, "fixture-1", -1, true, false) == Error::clock_unavailable);
  CHECK(command(c, "fixture-1", 999, true, false) == Error::command_invalid);
  CHECK(command(c, "other-1", 1500, true, false) == Error::command_invalid);
  CHECK(command(c, "fixture-1", 1500, false, false) == Error::command_unsupported);
  CHECK(command(c, "fixture-1", 1500, true, true) == Error::command_unconfirmed);
  c.confirmed = true; CHECK(command(c, "fixture-1", 1500, true, true) == Error::command_unsupported);
  c.requiresConfirm = true; c.confirmed = false;
  CHECK(command(c, "fixture-1", 1500, true, false) == Error::command_unconfirmed);
  c.expiresAtMs = c.issuedAtMs; CHECK(command(c, "fixture-1", 1000, true, false) == Error::command_invalid);
  c.expiresAtMs = 2000; c.id = "bad"; CHECK(command(c, "fixture-1", 1000, true, false) == Error::command_invalid);
  Spool<3> spool;
  CHECK(spool.push(original.c_str(), original.size(), UINT64_MAX) == Error::none);
  Capture capture; AsyncQos1Binding transport{&capture, enqueue};
  CHECK(sendNext(spool, nullptr, "topic", 1) == Error::transport_unavailable);
  CHECK(sendNext(spool, &transport, "topic", 1) == Error::none);
  CHECK(capture.calls == 1 && capture.qos == 1 && !capture.retained);
  CHECK(spool.size() == 1 && spool.pending());
  CHECK(sendNext(spool, &transport, "topic", 1) == Error::none && capture.calls == 1);
  CHECK(!spool.puback(1, 18) && !spool.puback(2, 19));
  CHECK(spool.size() == 1); spool.disconnected();
  CHECK(!spool.pending() && spool.size() == 1 && spool.front()->sequence == UINT64_MAX);
  const std::string replay(spool.front()->document);
  CHECK(replay.find("\"buffered\":true") != std::string::npos);
  CHECK(replay.find("\"seq\":\"18446744073709551615\"") != std::string::npos);
  CHECK(replay.find("\"boot_id\":\"boot-1\"") != std::string::npos && replay.find("1970-01-01T00:00:00.000Z") != std::string::npos);
  CHECK(!spool.puback(1, 19)); CHECK(sendNext(spool, &transport, "topic", 2) == Error::none);
  CHECK(!spool.puback(1, 19)); CHECK(spool.puback(2, 19) && spool.size() == 0);
  capture.result = -1;
  CHECK(spool.push(original.c_str(), original.size(), 1) == Error::none);
  CHECK(sendNext(spool, &transport, "topic", 3) == Error::transport_unavailable && !spool.pending());
  CHECK(spool.push(original.c_str(), original.size(), 2) == Error::none);
  CHECK(spool.push(original.c_str(), original.size(), 3) == Error::none);
  CHECK(spool.push(original.c_str(), original.size(), 4) == Error::none && spool.dropped() == 1 && spool.front()->sequence == 2);
  CHECK(spool.markPending(4, 20));
  CHECK(spool.push(original.c_str(), original.size(), 5) == Error::none && spool.dropped() == 2 && spool.front()->sequence == 2);
  CHECK(spool.puback(4, 20) && spool.front()->sequence == 4);  // Oldest unsent 3 was dropped.
  Spool<1> one; CHECK(one.push("{}", 2, 1) == Error::none && one.markPending(1, 1));
  CHECK(one.push("{}", 2, 2) == Error::queue_full && one.rejected() == 1);
  CHECK(!durableAvailable(nullptr, 100));
  DurableBinding missing{}; CHECK(!durableAvailable(&missing, 100));
  CheckpointGate gate(1000); CHECK(!gate.due(1000)); gate.dirty(); CHECK(!gate.due(999)); CHECK(gate.due(1000));
  gate.attempted(1000, false); CHECK(!gate.due(1999) && gate.due(2000));
  gate.attempted(2000, true); CHECK(!gate.due(9999));
  gate.dirty(); gate.attempted(UINT32_MAX - 499, false); CHECK(!gate.due(499) && gate.due(500));
  std::cout << "{\"suite\":\"portable_policy\",\"checks\":" << checks << "}\n";
  return 0;
}
