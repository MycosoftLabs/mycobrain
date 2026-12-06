# C2 paused source checkpoint — December 5, 2026

Paused at Morgan's request before weekly usage runs out. Incomplete WIP saved for continuity; no merge, deployment, SDK/firmware-target build, cloud binding or physical operation is authorized.

Base main: `40b315b9c71e4b7ea8c36a36b2f87fb576b445eb`. Branch: `codex/dirtnet-c2-customer-bridge-firmware-20261205`. Clean isolated starting clone: `D:/myco-dirtnet-c2-mycobrain-20261205`. The dirty shared CODE/mycobrain checkout and sealed MFG1/V3/V4 packets remain untouched. PR 12 remains separate; its two agent environment-example overlaps were not edited.

Saved bridge source under agents: outbound-only CLI, device-code/CSR/certificate foundation, complete original-document JCS verification, explicit endpoint trust, Windows atomic owner-only DACL adapter, bounded durable SQLite spool and uint64 sequences, independent serial children, MQTT/TLS 8883 to 443 ALPN, presence/backoff and command-evidence policy. Child authorization/profile/execution remain withheld by default. Last targeted run: 60 passing tests (52 bridge and 8 retained codec), no skips on the saved Windows run. Earlier broad legacy-auth run had 13 failures constructing unchanged FastAPI against incompatible installed Starlette; it was not hidden or repaired.

Saved firmware source: explicit profiles, main-loop-safe queues/network worker, optional ESP-IDF 4.4 QoS 1 adapter/PUBACK retention, full uint64/boot/timestamp typed observations shared by USB/MQTT, read-only candidate USB identity, and rejected serial credential mutation/raw command execution. Last host fixture run: 275 checks. Receipt: `firmware/features/mycobrain_cloud/HOST_TEST_RECEIPT_20261205.json`, SHA256 `88d4ca4763c9c96dc9f39d0a3f6f2be41540b01bf025ae5e2f261aed9d39bb02`. This compiled actual module/adapter source against host fixtures, not an ESP SDK target or installed firmware.

Known review findings still open:

1. Failed/ambiguous certificate enrollment can leave an orphan private key that blocks re-enrollment; implement staged/resumable recovery without overwriting completed identity or assuming single-use token retries.
2. Serial-session constructor/probe failure can leak a newly opened port and escape reconciliation; close on all construction failures and test short writes/disconnect.
3. Firmware needs ordinary quiet-device presence refresh; MQTT keepalive alone does not refresh cloud liveness.
4. Candidate identity metadata bounds differ (firmware up to 128 vs browser/ingest 64); align or explicitly withhold.
5. An ambiguous future executor exception currently yields a misleading terminal rejected ACK; preserve unknown execution evidence without retry or invented completion.

Optional qualified-partition NVS durable backend and strict command JSON/typed ACK extensions were planned but **not started**. ArduinoJson headers/source custody is still missing; do not install or fetch merely by reading this checkpoint. Real storage/partition/key custody, source-qualified executor/catalogue, board/USB/installed-image bindings and all physical capabilities remain UNVERIFIED.

Canonical restart kit: shared CODE `outputs/dirtnet-c2-checkpoint-20261205-r01/START_HERE.md`, plus `C2_BRIDGE_PAUSE_20261205.md`, `C2_FIRMWARE_PAUSE_20261205.md`, and `C2_REVIEW_PAUSE_20261205.md` in `outputs/device-ui-cloud-intake-20261204`. Root's save pass records final WIP commits/PRs, exact changed-byte hashes, bundles and tool receipts there. Resume only on Morgan's instruction; no new campaign is implied.
