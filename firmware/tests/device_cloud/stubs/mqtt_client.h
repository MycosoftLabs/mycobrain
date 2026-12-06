// Socket-free host fixture for the reviewed ESP-IDF 4.4 API surface only.
#pragma once
#include <stdint.h>
#include <string>
#include <vector>
#include <map>
#define ESP_OK 0
using esp_err_t = int;
using esp_event_base_t = const char*;
using esp_event_handler_t = void (*)(void*, esp_event_base_t, int32_t, void*);
enum esp_mqtt_event_id_t { MQTT_EVENT_ANY=-1, MQTT_EVENT_ERROR=0, MQTT_EVENT_CONNECTED,
  MQTT_EVENT_DISCONNECTED, MQTT_EVENT_SUBSCRIBED, MQTT_EVENT_UNSUBSCRIBED,
  MQTT_EVENT_PUBLISHED, MQTT_EVENT_DATA, MQTT_EVENT_BEFORE_CONNECT, MQTT_EVENT_DELETED };
enum esp_mqtt_transport_t { MQTT_TRANSPORT_UNKNOWN, MQTT_TRANSPORT_OVER_TCP, MQTT_TRANSPORT_OVER_SSL };
struct esp_mqtt_client_config_t {
  const char *host=nullptr, *client_id=nullptr, *cert_pem=nullptr, *client_cert_pem=nullptr,
    *client_key_pem=nullptr, *lwt_topic=nullptr, *lwt_msg=nullptr;
  uint32_t port=0;
  esp_mqtt_transport_t transport=MQTT_TRANSPORT_UNKNOWN;
  bool skip_cert_common_name_check=false, disable_auto_reconnect=false;
  const char** alpn_protos=nullptr;
  int keepalive=0, network_timeout_ms=0, buffer_size=0, out_buffer_size=0, lwt_qos=0, lwt_retain=0;
};
struct FakeClient { esp_mqtt_client_config_t config; esp_event_handler_t handler=nullptr; void* arg=nullptr; std::map<int,int> outbox; };
using esp_mqtt_client_handle_t = FakeClient*;
struct esp_mqtt_event_t { int msg_id; };
using esp_mqtt_event_handle_t = esp_mqtt_event_t*;
namespace fake {
struct Sent { int packet, qos, retained; std::string topic, data; };
inline std::vector<Sent> sent;
inline FakeClient* current=nullptr;
inline int packet=10, stopped=0, destroyed=0;
inline bool failEnqueue=false;
inline void event(int type, int id=0) {
  if (type == MQTT_EVENT_PUBLISHED) current->outbox.erase(id);
  esp_mqtt_event_t e{id}; current->handler(current->arg, "fake", type, &e);
}
}
inline esp_mqtt_client_handle_t esp_mqtt_client_init(const esp_mqtt_client_config_t* c) { fake::current = new FakeClient{*c,nullptr,nullptr,{}}; return fake::current; }
inline int esp_mqtt_client_register_event(FakeClient* c, esp_mqtt_event_id_t, esp_event_handler_t handler, void* arg) { c->handler=handler; c->arg=arg; return ESP_OK; }
inline int esp_mqtt_client_start(FakeClient*) { return ESP_OK; }
inline int esp_mqtt_client_stop(FakeClient*) { ++fake::stopped; return ESP_OK; }
inline int esp_mqtt_client_destroy(FakeClient* c) { ++fake::destroyed; if (fake::current==c) fake::current=nullptr; delete c; return ESP_OK; }
inline int esp_mqtt_client_get_outbox_size(FakeClient* c) { int bytes=0; for (auto x:c->outbox) bytes+=x.second; return bytes; }
inline int esp_mqtt_client_enqueue(FakeClient* c, const char* topic, const char* data, int bytes, int qos, int retained, bool store) {
  if (fake::failEnqueue || !store) return -1;
  const int id=++fake::packet; c->outbox[id]=bytes+200;
  fake::sent.push_back({id,qos,retained,topic,std::string(data,bytes)}); return id;
}
