"""Independent serial and cloud loops. No listener, LAN or GCS imports."""

from __future__ import annotations

import queue
import threading
import time
import uuid
from datetime import datetime, timezone

from .commands import CommandGate, UnverifiedSerialExecutor
from .transport import retry_delay
from .trust import verify_endpoints
from .validation import BridgeError, now_iso, require, timestamp


class BridgeRuntime:
    def __init__(self, *, identity: dict, manager, spool, transport, public_keys, allowed_hosts,
                 list_ports, presence_interval_s: int, stop=None, report=lambda _code: None,
                 child_authorizer=None, qualified_profiles=frozenset()):
        require(type(presence_interval_s) is int and 1 <= presence_interval_s <= 120,
                "presence_interval_unconfigured")
        self.identity, self.manager, self.spool, self.transport = identity, manager, spool, transport
        self.public_keys, self.allowed_hosts, self.list_ports = public_keys, allowed_hosts, list_ports
        self.presence_interval_s, self.report = presence_interval_s, report
        self.stop = stop or threading.Event()
        self.boot_id = str(uuid.uuid4())
        self.gate = CommandGate(identity["thing_name"], spool)
        self.announced: set[str] = set()
        # No accepted registry creation/grant interface exists yet. Local profile config is not authority.
        self.child_authorizer = child_authorizer
        self.qualified_profiles = frozenset(qualified_profiles)
        self.denied: set[str] = set()

    def eligible(self, child, session):
        return (session.identified and session.profile.name in self.qualified_profiles
                and self.child_authorizer is not None
                and self.child_authorizer(child, session) is True)

    def presence(self, child: str, status: str):
        payload = {"schema": "mycosoft.device.presence.v1", "device_id": child,
                   "status": status, "ts": now_iso(), "transport": "usb-bridge"}
        boot = self.boot_id if child == self.identity["thing_name"] else self.spool.boot_id(child)
        if boot is not None:
            payload["boot_id"] = boot
        return payload

    def _presence(self, child, status):
        self.spool.enqueue(f"mycosoft/devices/{child}/presence", self.presence(child, status), retained=True)

    def serial_tick(self, *, reconcile=False):
        if reconcile:
            for child in self.manager.reconcile(list(self.list_ports())):
                if child in self.announced:
                    self._presence(child, "offline")
                self.announced.discard(child)
        for child, session in list(self.manager.sessions.items()):
            try:
                before = session.observation_count
                observations = session.feed(session.handle.read(4096))
                if not self.eligible(child, session):
                    if session.identified and child not in self.denied:
                        self.report("child_registration_unconfigured")
                        self.denied.add(child)
                    continue
                for payload in observations:
                    # Forwarding this candidate's original seq/boot/time needs the paired child grant contract.
                    if session.profile.wire_profile == "mycobrain-cloud-usb-v1":
                        self.report("child_envelope_binding_unconfigured")
                        continue
                    self.spool.append_telemetry(child, dict(payload,
                        schema="mycosoft.device.telemetry.v1", ts=now_iso(), buffered=False,
                        via="usb-bridge", gateway_id=self.identity["thing_name"]))
                if session.observation_count > before and child not in self.announced:
                    self._presence(child, "online")
                    self.announced.add(child)
            except Exception:
                session.close()
                del self.manager.sessions[child]
                if child in self.announced:
                    self._presence(child, "offline")
                self.announced.discard(child)
                self.report("serial_source_unavailable")

    def command_tick(self):
        try:
            topic, raw = self.transport.commands.get_nowait()
        except queue.Empty:
            return
        try:
            executors = {child: UnverifiedSerialExecutor() for child, session in self.manager.sessions.items()
                         if self.eligible(child, session)}
            ack = self.gate.handle(topic, raw, executors)
            if ack:
                self.spool.enqueue(f"mycosoft/devices/{ack['device_id']}/ack", ack)
        except BridgeError as error:
            self.report(error.code)

    def cloud_loop(self):
        attempts = 0
        last_presence = 0.0
        while not self.stop.is_set():
            try:
                now = datetime.now(timezone.utc)
                require(now < timestamp(self.identity.get("certificate_not_after")), "certificate_expired")
                verify_endpoints(self.identity["endpoints"], thing_name=self.identity["thing_name"],
                                 public_keys=self.public_keys, allowed_hosts=self.allowed_hosts, now=now)
                if not self.transport.connected.is_set():
                    self.transport.connect(self.stop)
                    verify_endpoints(self.identity["endpoints"], thing_name=self.identity["thing_name"],
                                     public_keys=self.public_keys, allowed_hosts=self.allowed_hosts)
                    self.spool.mark_buffered()
                    self.announced.clear()
                    self._presence(self.identity["thing_name"], "online")
                    last_presence = time.monotonic()
                    attempts = 0
                if time.monotonic() - last_presence >= self.presence_interval_s:
                    self._presence(self.identity["thing_name"], "online")
                    last_presence = time.monotonic()
                row = self.spool.pending()
                if row:
                    row_id, topic, payload, retained = row
                    self.transport.publish(topic, payload, bool(retained))
                    self.spool.published(row_id)
                else:
                    self.stop.wait(0.1)
            except BridgeError as error:
                self.transport.close()
                self.report(error.code)
                self.stop.wait(retry_delay(attempts))
                attempts += 1
            except Exception:
                self.transport.close()
                self.report("cloud_unavailable")
                self.stop.wait(retry_delay(attempts))
                attempts += 1

    def run(self):
        worker = threading.Thread(target=self.cloud_loop, name="customer-cloud", daemon=True)
        worker.start()
        next_scan = 0.0
        try:
            while not self.stop.is_set():
                scan = time.monotonic() >= next_scan
                self.serial_tick(reconcile=scan)
                if scan:
                    next_scan = time.monotonic() + 5
                self.command_tick()
                self.stop.wait(0.05)
        finally:
            self.stop.set()
            self.manager.close()
            self.transport.close()
            # connect() uses a 10s socket timeout and a cancellable CONNACK wait.
            worker.join(timeout=25)
            require(not worker.is_alive(), "cloud_shutdown_incomplete")
