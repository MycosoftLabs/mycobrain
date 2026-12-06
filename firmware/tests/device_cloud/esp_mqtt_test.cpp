#include "mycobrain_cloud_esp_mqtt.h"
#include <mqtt_client.h>
#include <iostream>
using namespace mycocloud;
int checks=0;
#define CHECK(x) do { ++checks; if (!(x)) { std::cerr << "failed line " << __LINE__ << "\n"; return 1; } } while (0)
int main() {
  const esptransport::Config config{"fixture-ats.iot.us-east-1.amazonaws.com", "fixture-1", "boot-1", "fixture-fw", "fixture-ca", "fixture-cert", "fixture-key-label"};
  CHECK(esptransport::configure(config)); CHECK(!esptransport::configure(config));
  policy::Reading reading{"sensor", "temperature", 20, false, "C", "ok"};
  char document[policy::kMaxDocument];
  CHECK(policy::telemetry(document,sizeof(document),"fixture-1","boot-1",UINT64_MAX,0,&reading,1,false) == policy::Error::none);
  CHECK(esptransport::enqueue(document,strlen(document),UINT64_MAX) == policy::Error::none);
  CHECK(esptransport::buffered()==1 && !esptransport::connected());
  esptransport::tick(0,0,true);
  CHECK(fake::current && fake::current->config.port==8883);
  CHECK(fake::current->config.alpn_protos==nullptr && !fake::current->config.skip_cert_common_name_check);
  CHECK(fake::current->config.transport==MQTT_TRANSPORT_OVER_SSL && fake::current->config.keepalive==60);
  CHECK(!strcmp(fake::current->config.client_id,"fixture-1"));
  CHECK(fake::current->config.lwt_qos==1 && fake::current->config.lwt_retain==1);
  CHECK(strstr(fake::current->config.lwt_msg,"mycosoft.device.presence.v1") && strstr(fake::current->config.lwt_msg,"offline"));
  fake::event(MQTT_EVENT_CONNECTED); esptransport::tick(1,0,true);
  CHECK(fake::sent.size()==1 && fake::sent.back().qos==1 && fake::sent.back().retained==1);
  CHECK(fake::sent.back().topic=="mycosoft/devices/fixture-1/presence");
  const int presence=fake::sent.back().packet;
  CHECK(esptransport::buffered()==1); esptransport::tick(2,0,true); CHECK(fake::sent.size()==1);
  fake::event(MQTT_EVENT_PUBLISHED,presence); esptransport::tick(3,0,true);
  CHECK(fake::sent.size()==2 && fake::sent.back().qos==1 && fake::sent.back().retained==0);
  CHECK(fake::sent.back().topic=="mycosoft/devices/fixture-1/telemetry");
  CHECK(fake::sent.back().data.find("\"seq\":\"18446744073709551615\"")!=std::string::npos);
  CHECK(fake::sent.back().data.find("\"buffered\":true")!=std::string::npos);
  CHECK(fake::sent.back().data.find("\"boot_id\":\"boot-1\"")!=std::string::npos);
  const int telemetry=fake::sent.back().packet;
  fake::event(MQTT_EVENT_PUBLISHED,9999); esptransport::tick(4,0,true); CHECK(esptransport::buffered()==1);
  fake::event(MQTT_EVENT_PUBLISHED,telemetry); esptransport::tick(5,0,true); CHECK(esptransport::buffered()==0);
  for (uint64_t seq=1;seq<=3;++seq) {
    CHECK(policy::telemetry(document,sizeof(document),"fixture-1","boot-1",seq,0,&reading,1,false)==policy::Error::none);
    CHECK(esptransport::enqueue(document,strlen(document),seq)==policy::Error::none);
  }
  esptransport::tick(6,0,true); const int oldPacket=fake::sent.back().packet;
  CHECK(esptransport::buffered()==3);
  fake::event(MQTT_EVENT_DISCONNECTED); esptransport::tick(7,0,true);
  CHECK(fake::stopped==1 && fake::destroyed==1 && fake::current->config.port==443);
  CHECK(fake::current->config.alpn_protos && !strcmp(fake::current->config.alpn_protos[0],"x-amzn-mqtt-ca"));
  CHECK(esptransport::buffered()==3 && !esptransport::connected());
  fake::event(MQTT_EVENT_CONNECTED); esptransport::tick(8,0,true);
  const int newPresence=fake::sent.back().packet;
  fake::event(MQTT_EVENT_PUBLISHED,oldPacket); esptransport::tick(9,0,true); CHECK(esptransport::buffered()==3);
  fake::event(MQTT_EVENT_PUBLISHED,newPresence); esptransport::tick(10,0,true);
  CHECK(fake::sent.back().data.find("\"seq\":\"1\"")!=std::string::npos);
  CHECK(fake::sent.back().data.find("\"buffered\":true")!=std::string::npos);
  CHECK(fake::sent.back().data.find("1970-01-01T00:00:00.000Z")!=std::string::npos);
  fake::event(MQTT_EVENT_PUBLISHED,fake::sent.back().packet); esptransport::tick(11,0,true);
  CHECK(esptransport::buffered()==2 && fake::sent.back().data.find("\"seq\":\"2\"")!=std::string::npos);
  // Lost ACK retires the client and retains the record; fallback failure backs
  // off and next attempt clears ALPN for primary 8883.
  esptransport::tick(30012,0,true);
  CHECK(fake::current==nullptr && esptransport::buffered()==2);
  esptransport::tick(31020,0,true);
  CHECK(fake::current && fake::current->config.port==8883 && !fake::current->config.alpn_protos);
  // No clock/no network never creates a replacement connection.
  esptransport::tick(31021,-1,false); CHECK(fake::current==nullptr);
  esptransport::tick(999999,-1,true); CHECK(fake::current==nullptr && esptransport::buffered()==2);
  std::cout << "{\"suite\":\"esp_mqtt_mock_control\",\"checks\":" << checks << "}\n";
  return 0;
}
