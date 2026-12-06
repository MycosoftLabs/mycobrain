#include "mycobrain_cloud_esp_mqtt.h"

// Explicit source opt-in. The generic, unpinned PlatformIO target is unchanged.
// Qualification must pin the recorded SDK/header and resolve board/flash gates.
#if defined(MYCOCLOUD_ENABLE_ESP_MQTT_V44) && MYCOCLOUD_ENABLE_ESP_MQTT_V44
#include <mqtt_client.h>
#include <esp_idf_version.h>
#include <esp_random.h>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>
#include <freertos/queue.h>
#include <atomic>
#if ESP_IDF_VERSION_MAJOR != 4 || ESP_IDF_VERSION_MINOR != 4
#error "mycobrain_cloud esp-mqtt adapter requires the reviewed ESP-IDF 4.4 API"
#endif

namespace mycocloud { namespace esptransport { namespace {
constexpr size_t kSlots = 8;
constexpr int kOutboxCap = static_cast<int>(policy::kMaxDocument) + 2048;
constexpr uint32_t kAttemptMs = 20000, kAckMs = 30000;
struct Event { int32_t type; int packet; uint64_t generation; };
Config cfg{};
policy::Spool<kSlots> spool;
SemaphoreHandle_t mutex = nullptr;
QueueHandle_t events = nullptr;
esp_mqtt_client_handle_t client = nullptr;
std::atomic<bool> online(false), overflow(false);
std::atomic<size_t> queued(0);
std::atomic<uint64_t> losses(0);
uint64_t generation = 0;
uint32_t nextAttempt = 0, attemptAt = 0, pendingAt = 0, backoff = 1000;
uint16_t port = policy::kPrimaryPort;
int presencePacket = 0;
bool presenceConfirmed = false, fault = false;
char presenceTopic[180], telemetryTopic[180], will[768], presenceDocument[1024];
const char* alpn[] = {policy::kFallbackAlpn, nullptr};

void eventHandler(void*, esp_event_base_t, int32_t type, void* data) {
  const auto* e = static_cast<esp_mqtt_event_handle_t>(data);
  // The callback only transfers fixed-size control events. No schema parsing,
  // serial writes, flash, client stop/destroy, command execution or lock waits.
  Event event{type, e ? e->msg_id : 0, generation};
  if (xQueueSend(events, &event, 0) != pdTRUE) overflow.store(true);
}
void retireClient(uint32_t now) {
  online.store(false);
  if (client) {
    // Not an MQTT callback: stop/destroy may wait only in the owner worker.
    esp_mqtt_client_stop(client); esp_mqtt_client_destroy(client); client = nullptr;
  }
  // stop/destroy quiesces callbacks before the next generation. Discard queued
  // old events and replay the same seq/boot/ts after any interrupted delivery.
  xQueueReset(events);
  if (xSemaphoreTake(mutex, portMAX_DELAY) == pdTRUE) {
    spool.disconnected(); xSemaphoreGive(mutex);
  }
  presencePacket = 0; presenceConfirmed = false; fault = false; overflow.store(false);
  if (port == policy::kPrimaryPort) { port = policy::kFallbackPort; nextAttempt = now; }
  else {
    port = policy::kPrimaryPort;
    nextAttempt = now + backoff + esp_random() % (backoff / 2 + 1);
    backoff = backoff < 150000 ? backoff * 2 : 300000;
  }
}
bool startClient(uint32_t now, int64_t utc) {
  if (generation == UINT64_MAX) return false;  // Never reuse a generation.
  if (policy::presence(will, sizeof(will), cfg.device, cfg.boot, utc, false) != policy::Error::none ||
      policy::presence(presenceDocument, sizeof(presenceDocument), cfg.device, cfg.boot, utc, true, cfg.firmware) != policy::Error::none) return false;
  esp_mqtt_client_config_t c{};
  c.host = cfg.endpoint; c.port = port; c.transport = MQTT_TRANSPORT_OVER_SSL;
  c.client_id = cfg.device; c.cert_pem = cfg.ca;
  c.client_cert_pem = cfg.certificate; c.client_key_pem = cfg.privateKey;
  c.skip_cert_common_name_check = false; c.alpn_protos = port == policy::kFallbackPort ? alpn : nullptr;
  c.keepalive = 60; c.disable_auto_reconnect = true; c.network_timeout_ms = 15000;
  c.buffer_size = 2048; c.out_buffer_size = 2048;
  c.lwt_topic = presenceTopic; c.lwt_msg = will; c.lwt_qos = 1; c.lwt_retain = 1;
  // Zero initialization leaves secure-element/DS flags off: no hardware claim.
  ++generation; client = esp_mqtt_client_init(&c);
  if (!client) return false;
  if (esp_mqtt_client_register_event(client, MQTT_EVENT_ANY, eventHandler, nullptr) != ESP_OK ||
      esp_mqtt_client_start(client) != ESP_OK) { fault = true; return false; }
  attemptAt = now; return true;
}
int asyncEnqueue(void*, const char* topic, const char* document, size_t bytes, uint8_t qos, bool retained) {
  if (!client || !online.load() || bytes > policy::kMaxDocument ||
      esp_mqtt_client_get_outbox_size(client) > kOutboxCap - static_cast<int>(bytes) - 256) return -1;
  return esp_mqtt_client_enqueue(client, topic, document, static_cast<int>(bytes), qos, retained ? 1 : 0, true);
}
}  // namespace

bool configure(const Config& config) {
  if (mutex || !policy::awsIotEndpoint(config.endpoint) || !policy::deviceId(config.device) ||
      !policy::text(config.boot, 64) || !policy::text(config.firmware, 128) ||
      !config.ca || !*config.ca || !config.certificate || !*config.certificate || !config.privateKey || !*config.privateKey) return false;
  cfg = config;
  snprintf(presenceTopic, sizeof(presenceTopic), "mycosoft/devices/%s/presence", cfg.device);
  snprintf(telemetryTopic, sizeof(telemetryTopic), "mycosoft/devices/%s/telemetry", cfg.device);
  mutex = xSemaphoreCreateMutex(); events = xQueueCreate(16, sizeof(Event));
  return mutex && events;
}
void tick(uint32_t now, int64_t utc, bool networkReady) {
  if (!mutex || !events) return;
  Event event;
  for (size_t i = 0; i < 16 && xQueueReceive(events, &event, 0) == pdTRUE; ++i) {
    if (event.generation != generation) continue;
    if (event.type == MQTT_EVENT_CONNECTED) {
      online.store(true); backoff = 1000;
      presencePacket = asyncEnqueue(nullptr, presenceTopic, presenceDocument, strlen(presenceDocument), 1, true);
      pendingAt = now; if (presencePacket <= 0) fault = true;
    } else if (event.type == MQTT_EVENT_PUBLISHED) {
      if (event.packet == presencePacket) { presenceConfirmed = true; presencePacket = 0; }
      else if (xSemaphoreTake(mutex, portMAX_DELAY) == pdTRUE) {
        spool.puback(generation, event.packet); queued.store(spool.size()); xSemaphoreGive(mutex);
      }
    } else if (event.type == MQTT_EVENT_DISCONNECTED || event.type == MQTT_EVENT_ERROR || event.type == MQTT_EVENT_DELETED) {
      fault = true;
    }
    // DATA is intentionally ignored; there is no cmd subscription/executor.
  }
  if (client && (fault || overflow.load() || !networkReady ||
      (!online.load() && static_cast<uint32_t>(now - attemptAt) >= kAttemptMs) ||
      ((presencePacket > 0 || spool.pending()) && static_cast<uint32_t>(now - pendingAt) >= kAckMs))) retireClient(now);
  if (!client) {
    if (networkReady && utc >= 0 && static_cast<int32_t>(now - nextAttempt) >= 0 && !startClient(now, utc)) retireClient(now);
    return;
  }
  if (online.load() && presenceConfirmed && xSemaphoreTake(mutex, 0) == pdTRUE) {
    const bool wasPending = spool.pending();
    policy::AsyncQos1Binding transport{nullptr, asyncEnqueue};
    policy::sendNext(spool, &transport, telemetryTopic, generation);
    if (!wasPending && spool.pending()) pendingAt = now;
    queued.store(spool.size()); losses.store(spool.dropped()); xSemaphoreGive(mutex);
  }
}
policy::Error enqueue(const char* document, size_t bytes, uint64_t sequence) {
  if (!mutex || !events) return policy::Error::transport_unavailable;
  if (xSemaphoreTake(mutex, 0) != pdTRUE) return policy::Error::queue_full;
  const policy::Error result = spool.push(document, bytes, sequence);
  if (!online.load()) spool.markBuffered();
  queued.store(spool.size()); losses.store(spool.dropped()); xSemaphoreGive(mutex); return result;
}
bool connected() { return online.load(); }
size_t buffered() { return queued.load(); }
uint64_t dropped() { return losses.load(); }
} }  // namespace mycocloud::esptransport
#else
namespace mycocloud { namespace esptransport {
bool configure(const Config&) { return false; }
void tick(uint32_t, int64_t, bool) {}
policy::Error enqueue(const char*, size_t, uint64_t) { return policy::Error::transport_unavailable; }
bool connected() { return false; }
size_t buffered() { return 0; }
uint64_t dropped() { return 0; }
} }
#endif
