// Generic cloud/USB source candidate. Installed target and board are UNVERIFIED.
#pragma once
#include <Arduino.h>
#include "mycobrain_cloud_policy.h"

namespace mycocloud {
// Kept for source compatibility only: opaque MDP downlinks are never executed.
using CommandHandler = void (*)(const uint8_t* mdp, uint16_t len);
using TrustedClock = int64_t (*)();  // UTC milliseconds; negative means unavailable.

// Bind only an owner-verified synchronized clock, before begin(). No clock
// trust is inferred from uptime, browser input or a plausible system date.
bool bindTrustedClock(TrustedClock clock);

// Reads existing owner-provisioned NVS credentials; never writes them.
// Unknown/missing profile fails closed. The bundled MQTT profile must be
// explicitly selected as "legacy-mdp-qos0-v1". It is not telemetry.v1 or proof
// of a qualified target. CSR/customer credential enrollment is not bound here.
// Optional "telemetry-qos1-v1" additionally requires the explicit reviewed
// MYCOCLOUD_ENABLE_ESP_MQTT_V44 source opt-in and real broker PUBACK adapter.
bool begin(CommandHandler unusedLegacyHandler, const char* firmwareVersion);

// Sampling-safe: performs no network, filesystem, MQTT work or queue flushing.
void loop(uint32_t nowMs);

// Explicit legacy /mdp/frames QoS0 compatibility. True means RAM-enqueued,
// never broker/cloud receipt, execution ACK or durable storage. No lock wait.
bool publishMdp(const uint8_t* mdp, uint16_t len);

// Capture once, then pass this same observation to queueTelemetry and/or USB.
// Capture/queue are bounded, non-waiting and do no network, serial or flash I/O.
// Keep the observation storage outside an ISR/small task stack.
policy::Error captureTelemetry(const policy::Reading*, size_t count,
                               int64_t trustedMeasurementUnixMs,
                               policy::Observation& observation);
policy::Error queueTelemetry(const policy::Observation& observation);
policy::Error emitTelemetry(const policy::Observation& observation);

// Explicit SOURCE-CANDIDATE USB profile. Caller supplies typed readings and
// verified UTC measurement time. Emits telemetry.v1 NDJSON, not raw-MDP-derived
// readings. Convenience serial-only capture; use the shared-observation API
// above when publishing the same observation to MQTT and serial.
// USB Stream writes may block: call from an owner worker, never a sampling ISR.
policy::Error emitTelemetry(const policy::Reading* readings, size_t count,
                            int64_t trustedMeasurementUnixMs);

bool isProvisioned();
bool isConnected();

// Exact read-only queries: "cloud status" and "cloud identity".
// cloud set/pem/clear always reject. No credential loader or claim proof.
bool handleSerialLine(const char* line);
}  // namespace mycocloud
