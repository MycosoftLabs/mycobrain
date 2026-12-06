#include "mycobrain_cloud.h"
#include "mycobrain_cloud_esp_mqtt.h"
#include <PubSubClient.h>
#include <Preferences.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <esp_random.h>
#include <mbedtls/base64.h>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>
#include <freertos/task.h>
#include <atomic>

namespace mycocloud {
namespace {
constexpr const char* kLegacyProfile = "legacy-mdp-qos0-v1";
constexpr const char* kTypedProfile = "telemetry-qos1-v1";
constexpr size_t kMaxMdp = 900, kRingSlots = 32;
constexpr uint32_t kBackoffMinMs = 1000, kBackoffMaxMs = 300000;
struct Config { String endpoint, thing, serial, profile, ca, cert, key; };
struct Slot { uint16_t len; uint8_t data[kMaxMdp]; };

// Configuration is immutable after begin. No secret is printed or rewritten.
Config cfg;
String firmware;
char bootId[33];
TrustedClock trustedClock = nullptr;
std::atomic<bool> begun(false), provisioned(false), connected(false), serialBusy(false);
std::atomic<bool> observationBusy(false);
std::atomic<uint32_t> dropped(0), contention(0), locallySent(0), buffered(0);
policy::Sequence sequence;
SemaphoreHandle_t ringMutex = nullptr;
TaskHandle_t workerHandle = nullptr;
Slot ring[kRingSlots];
size_t head = 0, count = 0;
WiFiClientSecure tls;
PubSubClient mqtt(tls);
String presenceTopic, frameTopic;
const char* kAlpn[] = {policy::kFallbackAlpn, nullptr};

struct SerialGuard {
  bool locked;
  SerialGuard() : locked(!serialBusy.exchange(true)) {}
  ~SerialGuard() { if (locked) serialBusy.store(false); }
};
void report(const char* code) {
  SerialGuard guard; if (!guard.locked) return;
  // Fixed codes only. No endpoint, untrusted payload, PEM or error strings.
  Serial.print("{\"cloud\":\""); Serial.print(code); Serial.println("\"}");
}
bool loadConfig() {
  Preferences prefs;
  if (!prefs.begin("mycocloud", true)) return false;
  cfg.endpoint = prefs.getString("endpoint", "");
  cfg.thing = prefs.getString("thing", "");
  cfg.serial = prefs.getString("serial", "");
  cfg.profile = prefs.getString("profile", "");
  cfg.ca = prefs.getString("ca", "");
  cfg.cert = prefs.getString("cert", "");
  cfg.key = prefs.getString("key", "");
  prefs.end();
  if (!policy::deviceId(cfg.thing.c_str())) cfg.thing = "";
  if (!policy::text(cfg.serial.c_str(), 128)) cfg.serial = "";
  return (cfg.profile == kLegacyProfile || cfg.profile == kTypedProfile) && policy::awsIotEndpoint(cfg.endpoint.c_str()) &&
      cfg.thing.length() && cfg.ca.length() && cfg.cert.length() && cfg.key.length();
}
void discardDownlink(char*, uint8_t*, unsigned int) {
  // No strict decoder/capability executor or execution receipt is bound to
  // legacy raw MDP. Never invoke the old void CommandHandler.
  report("command_binding_unavailable");
}
bool sendFrame(const Slot& slot) {
  unsigned char encoded[((kMaxMdp + 2) / 3) * 4 + 1]; size_t length = 0;
  if (mbedtls_base64_encode(encoded, sizeof(encoded) - 1, &length, slot.data, slot.len) != 0) return false;
  encoded[length] = 0;
  String body = "{\"frame_b64\":\"";
  body += reinterpret_cast<const char*>(encoded); body += "\"}";
  // PubSubClient publish is QoS0: success means local stream write ONLY.
  return mqtt.publish(frameTopic.c_str(), body.c_str(), false);
}
void flushOne() {
  // One fixed-size record per worker turn. No lock spans network work.
  Slot slot;
  if (xSemaphoreTake(ringMutex, 0) != pdTRUE) return;
  if (!count) { xSemaphoreGive(ringMutex); return; }
  slot = ring[head]; head = (head + 1) % kRingSlots; --count;
  buffered.store(static_cast<uint32_t>(count)); xSemaphoreGive(ringMutex);
  // Explicitly lossy compatibility profile: local failure is counted. This is
  // not the QoS1 spool, and never claims a cloud/durable acknowledgement.
  if (sendFrame(slot)) ++locallySent; else ++dropped;
}
bool tryConnect(uint16_t port) {
  char will[512], online[768];
  const int64_t now = trustedClock ? trustedClock() : -1;
  if (policy::presence(will, sizeof(will), cfg.thing.c_str(), bootId, now, false) != policy::Error::none ||
      policy::presence(online, sizeof(online), cfg.thing.c_str(), bootId, now, true, firmware.c_str()) != policy::Error::none) {
    report("clock_unavailable"); return false;
  }
  tls.stop(); tls.setCACert(cfg.ca.c_str()); tls.setCertificate(cfg.cert.c_str());
  tls.setPrivateKey(cfg.key.c_str()); tls.setHandshakeTimeout(15);
  // Clear fallback ALPN on the next primary-port attempt.
  tls.setAlpnProtocols(port == policy::kFallbackPort ? kAlpn : nullptr);
  mqtt.setServer(cfg.endpoint.c_str(), port);
  if (!mqtt.connect(cfg.thing.c_str(), nullptr, nullptr, presenceTopic.c_str(), 1, true, will)) return false;
  // No cmd subscription until strict schema/time/authorization/ACK are bound.
  // Typed presence remains QoS0 in this compatibility adapter.
  if (!mqtt.publish(presenceTopic.c_str(), online, true)) { mqtt.disconnect(); return false; }
  return true;
}
void networkWorker(void*) {
  uint32_t backoff = kBackoffMinMs, next = 0;
  for (;;) {
    if (cfg.profile == kTypedProfile) {
      esptransport::tick(millis(), trustedClock ? trustedClock() : -1, WiFi.status() == WL_CONNECTED);
      connected.store(esptransport::connected());
      vTaskDelay(pdMS_TO_TICKS(20)); continue;
    }
    if (mqtt.connected()) {
      connected.store(true);
      if (!mqtt.loop()) connected.store(false); else flushOne();
    } else {
      connected.store(false);
      const uint32_t now = millis();
      if (WiFi.status() == WL_CONNECTED && static_cast<int32_t>(now - next) >= 0) {
        // Blocking TLS/MQTT calls run only here, never in loop/publishMdp.
        if (tryConnect(policy::kPrimaryPort) || tryConnect(policy::kFallbackPort)) {
          connected.store(true); backoff = kBackoffMinMs; report("legacy_connected_qos0");
        } else {
          next = millis() + backoff + esp_random() % (backoff / 2 + 1);
          backoff = backoff < kBackoffMaxMs / 2 ? backoff * 2 : kBackoffMaxMs;
          report("connect_unavailable");
        }
      }
    }
    vTaskDelay(pdMS_TO_TICKS(20));
  }
}
void printStatus() {
  SerialGuard guard; if (!guard.locked) return;
  Serial.print("{\"cloud\":\"status\",\"source_target\":\"unverified\",\"provisioned\":");
  Serial.print(provisioned.load() ? "true" : "false");
  Serial.print(",\"connected\":"); Serial.print(connected.load() ? "true" : "false");
  const bool typed = cfg.profile == kTypedProfile;
  Serial.print(",\"profile\":");
  Serial.print(provisioned.load() ? (typed ? "\"telemetry-qos1-v1\"" : "\"legacy-mdp-qos0-v1\"") : "null");
  Serial.print(typed ? ",\"delivery\":\"mqtt_puback\"" : ",\"delivery\":\"local_send_only\"");
  Serial.print(",\"durable\":false,\"buffered\":"); Serial.print(typed ? static_cast<uint32_t>(esptransport::buffered()) : buffered.load());
  Serial.print(",\"dropped\":"); Serial.print(typed ? static_cast<uint32_t>(esptransport::dropped()) : dropped.load());
  Serial.print(",\"contention_rejected\":"); Serial.print(contention.load());
  Serial.print(",\"locally_sent\":"); Serial.print(locallySent.load()); Serial.println("}");
}
void printIdentity() {
  SerialGuard guard; if (!guard.locked) return;
  char doc[1024]; policy::Writer w(doc, sizeof(doc));
  w.raw("{\"schema\":\"mycosoft.usb.identity.v1\",\"wire_profile\":\"mycobrain-cloud-usb-v1\",\"serial\":");
  if (cfg.serial.length()) w.quoted(cfg.serial.c_str()); else w.raw("null");
  w.raw(",\"device_id\":"); if (cfg.thing.length()) w.quoted(cfg.thing.c_str()); else w.raw("null");
  w.raw(",\"firmware_version\":"); w.quoted(firmware.c_str());
  w.raw(",\"board_type\":null,\"capabilities\":{\"telemetry_ndjson\":true,\"credential_loading\":false,\"command_downlink\":false}}");
  if (w.ok()) Serial.println(doc);
}
}  // namespace

bool bindTrustedClock(TrustedClock clock) {
  if (begun.load() || !clock) return false;
  trustedClock = clock; return true;
}
bool begin(CommandHandler unusedLegacyHandler, const char* firmwareVersion) {
  (void)unusedLegacyHandler;
  if (begun.exchange(true)) return provisioned.load();
  firmware = policy::text(firmwareVersion, 128) ? firmwareVersion : "unknown";
  for (size_t i = 0; i < 4; ++i) snprintf(bootId + i * 8, 9, "%08lx", static_cast<unsigned long>(esp_random()));
  if (!loadConfig()) { report("profile_unavailable"); return false; }
  if (!trustedClock) { report("clock_binding_unavailable"); return false; }
  if (cfg.profile == kTypedProfile) {
    const esptransport::Config config{cfg.endpoint.c_str(), cfg.thing.c_str(), bootId,
        firmware.c_str(), cfg.ca.c_str(), cfg.cert.c_str(), cfg.key.c_str()};
    if (!esptransport::configure(config)) { report("typed_transport_unavailable"); return false; }
  }
  ringMutex = xSemaphoreCreateMutex();
  if (!ringMutex || !mqtt.setBufferSize(2048)) { report("resource_unavailable"); return false; }
  presenceTopic = "mycosoft/devices/" + cfg.thing + "/presence";
  frameTopic = "mycosoft/devices/" + cfg.thing + "/mdp/frames";
  mqtt.setKeepAlive(60); mqtt.setSocketTimeout(15); mqtt.setCallback(discardDownlink);
  if (xTaskCreate(networkWorker, "mycocloud", 6144, nullptr, 1, &workerHandle) != pdPASS) {
    report("worker_unavailable"); return false;
  }
  provisioned.store(true); return true;
}
void loop(uint32_t nowMs) { (void)nowMs; }
bool publishMdp(const uint8_t* mdp, uint16_t len) {
  if (!provisioned.load() || cfg.profile != kLegacyProfile || !mdp || !len || len > kMaxMdp) return false;
  if (xSemaphoreTake(ringMutex, 0) != pdTRUE) { ++contention; return false; }
  if (count == kRingSlots) { head = (head + 1) % kRingSlots; --count; ++dropped; }
  Slot& slot = ring[(head + count) % kRingSlots]; slot.len = len; memcpy(slot.data, mdp, len);
  ++count; buffered.store(static_cast<uint32_t>(count)); xSemaphoreGive(ringMutex); return true;
}
policy::Error captureTelemetry(const policy::Reading* readings, size_t count, int64_t atMs,
                               policy::Observation& observation) {
  observation.length = 0;
  if (!begun.load() || !cfg.thing.length()) return policy::Error::invalid_config;
  if (observationBusy.exchange(true)) return policy::Error::queue_full;
  uint64_t seq = 0;
  policy::Error error = policy::telemetry(observation.document, sizeof(observation.document), cfg.thing.c_str(), bootId, 0, atMs, readings, count, false, firmware.c_str());
  if (error == policy::Error::none && !sequence.take(seq)) error = policy::Error::sequence_exhausted;
  if (error == policy::Error::none) {
    error = policy::telemetry(observation.document, sizeof(observation.document), cfg.thing.c_str(), bootId, seq, atMs, readings, count, false, firmware.c_str());
    if (error == policy::Error::none) { observation.sequence = seq; observation.length = strlen(observation.document); }
  }
  observationBusy.store(false);
  return error;
}
policy::Error queueTelemetry(const policy::Observation& observation) {
  if (!provisioned.load() || cfg.profile != kTypedProfile) return policy::Error::transport_unavailable;
  if (!observation.length || observation.length >= sizeof(observation.document) ||
      observation.document[observation.length] != 0) return policy::Error::invalid_reading;
  return esptransport::enqueue(observation.document, observation.length, observation.sequence);
}
policy::Error emitTelemetry(const policy::Observation& observation) {
  if (!observation.length || observation.length >= sizeof(observation.document) ||
      observation.document[observation.length] != 0) return policy::Error::invalid_reading;
  SerialGuard guard; if (!guard.locked) return policy::Error::queue_full;
  return Serial.println(observation.document) == observation.length + 2 ? policy::Error::none : policy::Error::unavailable;
}
policy::Error emitTelemetry(const policy::Reading* readings, size_t count, int64_t atMs) {
  policy::Observation observation;
  const policy::Error error = captureTelemetry(readings, count, atMs, observation);
  return error == policy::Error::none ? emitTelemetry(observation) : error;
}
bool isProvisioned() { return provisioned.load(); }
bool isConnected() { return connected.load(); }
bool handleSerialLine(const char* raw) {
  if (!raw) return false;
  if (!strcmp(raw, "cloud identity")) { printIdentity(); return true; }
  if (!strcmp(raw, "cloud status")) { printStatus(); return true; }
  if (!strncmp(raw, "cloud", 5) && (!raw[5] || raw[5] == ' ')) { report("serial_mutation_disabled"); return true; }
  return false;
}
}  // namespace mycocloud
