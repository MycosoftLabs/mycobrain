#include "mycobrain_cloud.h"
#include "mycobrain_cloud_esp_mqtt.h"
#include <mqtt_client.h>
#include <Preferences.h>
#include <PubSubClient.h>
#include <freertos/task.h>
#include <iostream>
using namespace mycocloud;
int checks=0, commands=0;
#define CHECK(x) do { ++checks; if (!(x)) { std::cerr << "failed line " << __LINE__ << "\n"; return 1; } } while (0)
void rawCommand(const uint8_t*,uint16_t) { ++commands; }
int64_t clockFixture() { return 0; }
int main(int argc,char** argv) {
  const std::string mode=argc>1?argv[1]:"unknown";
  const bool typed=mode=="typed-enabled";
  const bool active=mode=="legacy" || typed;
  fake::nvs={{"endpoint","fixture-ats.iot.us-east-1.amazonaws.com"},{"thing","fixture-1"},
    {"serial","assigned-fixture-serial"},{"ca","fixture-ca"},{"cert","fixture-cert"},{"key","fixture-private-label"}};
  if (mode=="legacy") fake::nvs["profile"]="legacy-mdp-qos0-v1";
  if (mode=="typed-disabled" || typed) fake::nvs["profile"]="telemetry-qos1-v1";
  CHECK(bindTrustedClock(clockFixture));
  CHECK(begin(rawCommand,"fixture-fw")==active);
  CHECK(!bindTrustedClock(clockFixture)); CHECK(fake::readOnlyOpens==1);
  CHECK(isProvisioned()==active && !isConnected());
  CHECK(!handleSerialLine(nullptr)); CHECK(!handleSerialLine("cloudy identity"));
  Serial.output.clear(); CHECK(handleSerialLine("cloud identity"));
  CHECK(Serial.output.find("\"schema\":\"mycosoft.usb.identity.v1\"")!=std::string::npos);
  CHECK(Serial.output.find("\"wire_profile\":\"mycobrain-cloud-usb-v1\"")!=std::string::npos);
  CHECK(Serial.output.find("\"serial\":\"assigned-fixture-serial\"")!=std::string::npos);
  CHECK(Serial.output.find("\"device_id\":\"fixture-1\"")!=std::string::npos);
  CHECK(Serial.output.find("\"board_type\":null")!=std::string::npos);
  CHECK(Serial.output.find("\"credential_loading\":false,\"command_downlink\":false")!=std::string::npos);
  CHECK(Serial.output.find("fixture-private-label")==std::string::npos);
  CHECK(handleSerialLine("cloud set thing other-device")); CHECK(handleSerialLine("cloud pem key")); CHECK(handleSerialLine("cloud clear"));
  CHECK(fake::readOnlyOpens==1 && fake::nvs["thing"]=="fixture-1");
  policy::Reading r{"sensor","temperature",20,false,"C","ok"};
  policy::Observation observation;
  CHECK(captureTelemetry(&r,1,-1,observation)==policy::Error::clock_unavailable && observation.length==0);
  CHECK(captureTelemetry(&r,1,0,observation)==policy::Error::none && observation.sequence==0);
  const std::string first=observation.document;
  CHECK(first.find("\"seq\":\"0\"")!=std::string::npos && first.find("\"fw\":\"fixture-fw\"")!=std::string::npos);
  CHECK(queueTelemetry(observation)==(typed ? policy::Error::none : policy::Error::transport_unavailable));
  Serial.output.clear(); CHECK(emitTelemetry(observation)==policy::Error::none && Serial.output==first+"\r\n");
  if (typed) {
    esptransport::tick(0,0,true); fake::event(MQTT_EVENT_CONNECTED); esptransport::tick(1,0,true);
    fake::event(MQTT_EVENT_PUBLISHED,fake::sent.back().packet); esptransport::tick(2,0,true);
    CHECK(fake::sent.back().topic=="mycosoft/devices/fixture-1/telemetry");
    std::string expected=first; const size_t flag=expected.find("\"buffered\":false");
    expected.replace(flag,strlen("\"buffered\":false"),"\"buffered\":true");
    CHECK(fake::sent.back().data==expected);  // Same observation, only replay flag changes.
    CHECK(esptransport::buffered()==1);
    fake::event(MQTT_EVENT_PUBLISHED,fake::sent.back().packet); esptransport::tick(3,0,true);
    CHECK(esptransport::buffered()==0);
  }
  CHECK(captureTelemetry(&r,1,0,observation)==policy::Error::none && observation.sequence==1);
  CHECK(std::string(observation.document).find("\"boot_id\":\"00000007000000070000000700000007\"")!=std::string::npos);
  const uint8_t bytes[]={1,2};
  CHECK(!publishMdp(nullptr,2)); CHECK(!publishMdp(bytes,0));
  CHECK(publishMdp(bytes,2)== (mode=="legacy"));
  loop(123); CHECK(fake::connectCalls==0); CHECK(fake::createdTasks==(active?1:0));
  if (fake::downlink) { char topic[]="mycosoft/devices/fixture-1/cmd"; uint8_t payload[]={1}; fake::downlink(topic,payload,1); }
  CHECK(commands==0);
  CHECK(Serial.output.find("fixture-private-label")==std::string::npos);
  std::cout << "{\"suite\":\"module_" << mode << "\",\"checks\":" << checks << "}\n";
  return 0;
}
