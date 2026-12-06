# Device cloud source candidate — C2

This directory is generic source, **target and installed hardware UNVERIFIED**.
It does not qualify V1, V3 MFG1, V4/V4.1, a USB VID/PID, Ethernet PHY, flash
partition, secure element, OTA slot, eFuse, secure boot or flash encryption.
Side A/B pin maps, build environments and sealed output candidates are unchanged.
No firmware binary has been built or flashed for this increment.

## Explicit profiles and credential boundary

The immutable owner-provisioned NVS namespace is `mycocloud`. Field names are
`endpoint`, `thing`, `serial`, `profile`, `ca`, `cert`, `key`. Missing/unknown
`profile` fails closed. There is no endpoint or credential fallback. Endpoint
syntax accepts only AWS IoT DNS names, never a URL, IP, local name or embedded
port. This syntax check is not an operator-approved endpoint allowlist.
`thing` supplies the device/client ID; tenancy remains certificate/registry
authority in cloud. No tenant ID is accepted from telemetry.

Legacy `cloud set`, `cloud pem`, and `cloud clear` always reject. Existing
credentials are read-only; no private-key or Wi-Fi secret is loaded from a
browser or printed. A customer CSR/proof-of-possession/credential-installation
protocol is still **unbound**. NVS existence alone is not a secure-storage or
certificate-to-physical-board qualification.

- `legacy-mdp-qos0-v1`: explicitly retains the existing `/mdp/frames`
  `{frame_b64}` source profile through PubSubClient. `publishMdp()` means
  RAM-enqueued; publication means local QoS 0 stream write only. The 32-slot
  volatile queue drops oldest on overflow; send failures and contention are
  counted. It is separate from typed readings, cloud acceptance and execution.
- `telemetry-qos1-v1`: requires explicit source flag
  `MYCOCLOUD_ENABLE_ESP_MQTT_V44=1` and the reviewed ESP-IDF 4.4 API. Disabled
  adapter builds return unavailable. It uses `esp_mqtt_client_enqueue`, never
  synchronous publish. Eight RAM records (including the in-flight head) and a
  bounded SDK outbox prevent unbounded accumulation. Retained presence must
  receive PUBACK before telemetry starts. Only matching `MQTT_EVENT_PUBLISHED`
  releases the telemetry head. Local enqueue, socket write, UART receipt and a
  wrong/stale packet ID cannot release it. Disconnect/error/ACK timeout destroys
  the old SDK outbox in the worker and replays the same measurement identity.

Both profiles attempt mTLS 8883 first, then 443 with ALPN `x-amzn-mqtt-ca`;
the next primary attempt clears ALPN. CA/client certificate/private key are
required and server common-name validation stays enabled. Keepalive is 60 s.
Only ordinary contracted topics are used; Basic Ingest, heartbeat/reporting
cadence changes, standby activation, commands and OTA are not enabled.
Presence and precomposed retained offline LWT carry the typed schema/device/
timestamp/boot fields. LWT timestamp records composition time; cloud receipt
time determines connection liveness, not this timestamp or buffered telemetry.

`bindTrustedClock()` must be bound before `begin()` to a verified UTC clock;
otherwise MQTT remains unavailable. A plausible system date, uptime or browser
timestamp does not create that binding. Network/TLS/reconnect work runs on a
separate worker. `loop()` performs no network or filesystem work. Producer
queue locks are non-waiting. Worker timing, memory/stack sizing, SDK task behavior
and entropy remain target qualification gates.

## One typed observation, two outputs

`captureTelemetry(readings, count, trustedMeasurementUnixMs, observation)`
allocates one decimal-string uint64 sequence and a boot ID generated once at
startup. `queueTelemetry(observation)` and `emitTelemetry(observation)` reuse
the same captured observation. They do not allocate another sequence. The
convenience `emitTelemetry(readings, count, time)` captures for serial only.
No existing raw-MDP or sampling call site is silently converted to readings.

The portable serializer emits `telemetry.v1` including `fw`, readings,
original `boot_id`/`seq`/`ts` and `buffered`. Reconnects never reset the sequence;
uint64 exhaustion fails closed rather than wrapping. Reboot changes boot ID.
Replay changes only `buffered` to true; measurement identity stays unchanged.
Location, board type and unknown capabilities are omitted. Resource limits in
this candidate are 32 readings and 4096 bytes per document; printable ASCII
metadata is accepted and JSON quotes/backslashes are escaped. These are local
resource limits, not changes to the cloud schema. A full FIFO preserves its
in-flight head and drops the oldest unsent record, counting the loss.

USB writes can block and must run in an owner worker, not the sampling callback
or ISR. The caller retains its observation until each desired output has
accepted it and handles backpressure. Module serial writes are serialized;
the target owner must also coordinate other firmware writers sharing the same
USB stream before qualifying NDJSON behavior. No sampling cadence is invented.

## Narrow read-only USB source profile

The exact explicit query is `cloud identity`. It is not a universal serial
probe. One NDJSON record uses schema `mycosoft.usb.identity.v1` and
`wire_profile: "mycobrain-cloud-usb-v1"`, with:

- `serial`: configured/assigned serial, or null; never a nickname/MAC suffix.
- `device_id`: validated configured thing, or null.
- `firmware_version`: source firmware version; `board_type`: null.
- `capabilities`: `telemetry_ndjson: true`, `credential_loading: false`,
  `command_downlink: false`.

Telemetry capability describes the explicit typed source API, not an installed
sensor, live data stream, certificate identity, claim proof or qualified target.
The browser must validate the profile and envelope device match. Identity alone
never establishes account tenancy, ownership or a cloud claim.

## Command and storage gates

The legacy raw command callback is no longer invoked and no command topic is
subscribed. `policy::command` validates typed schema/device/UUID/time ordering,
rejects expired commands and untrusted time, requires confirmation where needed,
and rejects all physical actions even when confirmed. A strict bounded command
decoder, command dedupe, safe executor and actual execution-result/ACK binding
are still **unbound**. No link receipt is labeled `done` or execution success.

RAM buffering is implemented; power-loss durability is **unavailable**.
`DurableBinding` and `CheckpointGate` describe an opt-in recovery/capacity/wear
boundary only. No flash backend or partition is assumed. A target owner must
verify atomic journal commit, checksum/torn-write recovery, retained old boot IDs,
monotonic sequence recovery, bounded capacity/wear and the explicit checkpoint
loss window before a durable backend can be added. No per-sample flash writes
or NVS spool are enabled by this candidate.

## Source custody and portable checks

Base repository source: `40b315b9c71e4b7ea8c36a36b2f87fb576b445eb`.
Reviewed installed SDK package: Arduino 2.0.17,
`framework-arduinoespressif32` version `3.20017.241212+sha.dcc1105b`.
Reviewed `tools/sdk/esp32s3/include/mqtt/esp-mqtt/include/mqtt_client.h` SHA256:
`4ebeb9bc03357ebe9f1569072ec5ed6e091141622d5e376c3524dbead61268c0`.
This is API evidence, not a pin change or compiled target. Official API:
[ESP-IDF 4.4.6 ESP32-S3 MQTT](https://docs.espressif.com/projects/esp-idf/en/v4.4.6/esp32s3/api-reference/protocols/mqtt.html).

`firmware/tests/device_cloud/run_host_tests.py` builds portable policy tests and
the actual optional adapter source against socket-free SDK fixtures with an
explicit existing host compiler. It does not compile Arduino firmware, link
the ESP SDK, validate radio/TLS behavior, connect to a broker or qualify a board.
The receipt records compiler/source hashes, commands, counts and these limits.
