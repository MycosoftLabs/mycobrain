# Customer bridge C2 source foundation

`mycosoft-bridge` and `mycobrain-agent` now run the same outbound customer CLI.
The default entrypoint does not import the retained HTTP, GCS or OpenClaw
composition, start a listener, discover LAN hosts, use AWS account credentials,
or load the legacy agent environment examples. The previous truncated entrypoint
remains in Git history. Existing service installers need an explicit configuration
path before they can use this entrypoint; signed installers and self-update are
later release work.

This is source work for Windows, macOS and Linux, with fake-I/O tests. No board,
certificate issuance backend, hosted customer flow or physical USB link was
qualified by this change. MAS G1 code pin
`5a29879635510ceac52c994c3221e224dfea726a` currently returns typed unavailable for
enrollment. Successful synthetic tests do not make that backend available.

## Start and trust configuration

Use `mycosoft-bridge enroll --config <configuration-file>` to request device-code
approval, then `mycosoft-bridge run --config <configuration-file>` after certificate
issuance is available. The approval code and public activation URL are displayed;
polling credentials, bootstrap tokens, PEMs, payloads and upstream errors are not
logged. The agent contacts only the canonical public website for enrollment.
`MYCOSOFT_API_BASE`, if supplied, must be that same canonical HTTPS origin.

Configuration fields are names only here; no production endpoint/key/profile
binding is bundled:

| Name | Required binding |
|---|---|
| `agent_home` / `MYCOSOFT_AGENT_HOME` | Explicit private per-user directory; no workstation/default mount discovery. |
| `endpoint_public_keys` | Mapping from accepted endpoint-signing key ID to a local public PEM path. This is installer/operator trust, never a key from the received document. |
| `allowed_iot_hosts` | Explicit exact AWS IoT hostnames. No wildcard, IP, fallback hostname or standby activation. |
| `spool_max_rows`, `spool_max_bytes` | Explicit positive queue budgets; bytes at least1024. Oldest messages drop first; a persistent counter records overflow. |
| `presence_interval_s` | Explicit bridge retained-presence refresh, at most the accepted120s fallback TTL. No D4 heartbeat-v1 policy is selected. |
| `serial_profiles` | Explicit source-qualified selectors and wire metadata; may be empty. No VID/PID, baud, board type or hello defaults. |

The enrollment path implements accepted `/bridge/device-code`, `/bridge/token`
and `/bridge/certificate`. It respects pending/slow-down/terminal errors, enforces
response byte/time bounds, keeps cookies/service/AWS credentials out of agent
requests, generates EC P-256 locally, and sends only the CSR with single-use
Bootstrap authorization. The private key is persisted before requesting the
certificate; readiness metadata is written last. An interrupted enrollment is
unavailable until explicitly recovered: automatic retry after a lost single-use
certificate response is not invented, and an existing key is never overwritten.

POSIX directories/files are restricted to0700/0600. Windows uses a no-follow
Win32 handle, rejects reparse points, obtains the current process SID and makes
one atomic protected current-user-only DACL replacement. It never resets a live
key to inherited access or passes key bytes through a subprocess. A permission
failure stops before writing key bytes. OS keystore/secure-element integration is
not claimed. Tests include injected Windows API failures and an actual disposable
public-file Win32 API call; installed credential-store security remains a release
check.

Signed `endpoints.v1` uses `rfc8785` for the entire original document minus
`signature_b64`, including additive fractional values and UTF-16 key ordering.
Verification uses DER ECDSA-P256/SHA256, injected keys, audience, version,
clock/expiry and exact configured AWS hosts. Unknown trust fails closed. No
shadow-delivered endpoint update or standby is activated. MQTT server TLS uses
the OS trusted CA store and hostname verification; the returned client-issuer
chain is not silently treated as the broker's server trust root.

## Serial and command boundaries

Profiles explicitly bind `name`, `source_ref`, `child_serial`, `baud`,
`wire_profile`, `identity_field`, `identity_value`, `firmware_field`,
`readings_field`, nullable `board_type`, and either a selected `port` or exact
`vid`/`pid`/`usb_serial`. `mdp16-le` additionally needs an explicit `mdp_source`.
The reused16-byte little-endian COBS/CRC codec is distinct from the retained
13-byte big-endian MAS protocol; neither is assumed to be a USB protocol.
`usb-ndjson` and `usb-ascii` passively parse explicitly mapped typed readings.
No sensor value conversion is guessed. Separate child sessions own their parser
and handle. Ambiguous selectors open no child; scanning is every5s, and detach
closes the corresponding session without borrowing another child's port.

The explicit `mycobrain-cloud-usb-v1` SOURCE-CANDIDATE profile sends only
`cloud identity` plus newline when selected by the operator. It recognizes
`mycosoft.usb.identity.v1`; null/unassigned serial/device identity is unavailable.
Nullable board type is display metadata and never identity proof. This candidate
is not an observed USB descriptor, installed firmware qualification or claim
credential. Its typed telemetry envelope is preserved locally; forwarding needs
the still-missing authenticated child registration/envelope binding.

Local identity alone never permits upload. The runtime requires both an explicitly
qualified profile and an injected authenticated child-authorizer. The shipped CLI
has neither binding, opens no child MQTT subscription and returns
`child_registration_unconfigured`. No new registration endpoint, registry
creation event, tenant input or certificate grant is invented.

The command gate checks exact child/topic, schema/UUID, issued/expiry times,
profile-owned classification and confirmation, then persists dedupe before an
executor is called. Expired/unconfirmed/unsupported commands do not reach serial
execution. A duplicate is acknowledged as received without re-execution, including
after restart. `done`/`failed` requires correlated application-result evidence;
serial write, link ACK and MQTT PUBACK are insufficient. No board execution/lease
mapping is installed: the default executor rejects `wire_command_unverified`.
Physical E-stop, watchdog, control ownership and actuation acceptance stay with
the owning device profile.

## Durable transport and validation

The SQLite outbox commits sequence allocation and payload together with FULL
synchronous durability. Sequences are canonical uint64 decimal strings, never
SQLite signed integers or floats; exhaustion refuses new samples instead of
wrapping. Each child has its own persisted boot/sequence state. Eviction cannot
reuse a sequence. Records remain until MQTT QoS1 PUBACK; uncertain sends retry
with the same identity. Reconnect marks telemetry buffered while preserving its
measurement identity/time. Old queued presence is discarded and current presence
must be regenerated from fresh local observations, so backfill does not assert
liveness. Disk/row/identity/dedupe bounds fail closed rather than dropping an
unexpired command record and risking re-execution.

The independent cloud loop attempts mTLS8883 then mTLS443 with
`x-amzn-mqtt-ca`, keepalive60s, retained presence and LWT. Reconnect has jittered
exponential backoff capped at300s. Serial capture continues during backoff.
Credential/endpoint expiry is checked before new cloud work; a missing PUBACK
does not delete data. MQTT callback queues and serial framing buffers are bounded.

Run the socket-free source checks with an existing environment:

```
PYTHONPATH=agents/src python -m pytest agents/tests/test_customer_bridge.py agents/tests/test_mdp_codec.py -q
```

No new test environment is installed. The separate legacy-auth suite is blocked
in the inspected environment by FastAPI0.111.1 / Starlette1.7.0 incompatibility
(`Router` rejects `on_startup` before route/auth execution). This change neither
imports that legacy stack on the customer path nor changes its auth behavior.
Ruff/mypy were not installed or claimed. Real hosted enrollment, TLS/ALPN,
two-board hot-plug, ten-minute offline recovery and execution round trips remain
separate C2 staging/physical acceptance, not simulated passes.
