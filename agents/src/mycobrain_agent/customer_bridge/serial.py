"""Explicit passive wire profiles; no guessed baud, USB identity or universal hello."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from mycobrain_agent.core.mdp_codec import HEADER_SIZE, cobs_decode, decode_frame

from .validation import BridgeError, device_id, readings, require, strict_json


@dataclass(frozen=True)
class SerialProfile:
    name: str
    source_ref: str
    child_serial: str
    baud: int
    wire_profile: str
    identity_field: str
    identity_value: str
    firmware_field: str
    readings_field: str
    board_type: str | None
    port: str | None = None
    vid: int | None = None
    pid: int | None = None
    usb_serial: str | None = None
    mdp_source: int | None = None

    def __post_init__(self):
        for value in (self.name, self.source_ref, self.identity_value):
            require(isinstance(value, str) and 1 <= len(value) <= 256, "invalid_serial_profile")
        device_id(self.child_serial)
        require(type(self.baud) is int and 1 <= self.baud <= 4000000, "invalid_serial_profile")
        require(self.board_type is None or isinstance(self.board_type, str), "invalid_serial_profile")
        require(self.wire_profile in {"usb-ndjson", "usb-ascii", "mdp16-le", "mycobrain-cloud-usb-v1"},
                "unsupported_wire_profile")
        for field in (self.identity_field, self.firmware_field, self.readings_field):
            require(isinstance(field, str) and 1 <= len(field) <= 64, "invalid_serial_profile")
        require(bool(self.port) or (type(self.vid) is int and type(self.pid) is int
                and bool(self.usb_serial)), "serial_selector_unconfigured")
        for number in (self.vid, self.pid):
            require(number is None or (type(number) is int and 0 <= number <= 65535),
                    "invalid_serial_profile")
        require(self.wire_profile != "mdp16-le" or
                (type(self.mdp_source) is int and 0 <= self.mdp_source <= 255), "invalid_serial_profile")

    def matches(self, port: Any) -> bool:
        return all(expected is None or getattr(port, field, None) == expected for field, expected in (
            ("device", self.port), ("vid", self.vid), ("pid", self.pid), ("serial_number", self.usb_serial)))


class SerialSession:
    def __init__(self, profile: SerialProfile, handle):
        self.profile, self.handle = profile, handle
        self.buffer = bytearray()
        self.identified = False
        self.firmware: str | None = None
        self.observation_count = 0
        if profile.wire_profile == "mycobrain-cloud-usb-v1":
            # Explicit user-selected SOURCE-CANDIDATE profile, never an automatic probe.
            require(handle.write(b"cloud identity\n") == len(b"cloud identity\n"), "serial_identity_unavailable")

    def feed(self, chunk: bytes) -> list[dict]:
        self.buffer.extend(chunk)
        if len(self.buffer) > 65536:
            self.buffer.clear()
            raise BridgeError("serial_frame_too_large")
        output = []
        delimiter = b"\0" if self.profile.wire_profile == "mdp16-le" else b"\n"
        while delimiter in self.buffer:
            raw, _, tail = self.buffer.partition(delimiter)
            self.buffer = bytearray(tail)
            if not raw:
                continue
            try:
                if self.profile.wire_profile == "mdp16-le":
                    frame = decode_frame(bytes(raw))
                    require(frame.header.src == self.profile.mdp_source, "serial_identity_mismatch")
                    payload_bytes = cobs_decode(bytes(raw))[HEADER_SIZE:-2]
                    document = strict_json(payload_bytes or b"{}", 65536)
                else:
                    # ASCII status lines are ignored; never send a format/hello command by guessing.
                    if not raw.lstrip().startswith(b"{"):
                        continue
                    document = strict_json(bytes(raw), 65536)
                require(isinstance(document, dict), "unsupported_wire_frame")
                if self.profile.wire_profile == "mycobrain-cloud-usb-v1":
                    if document.get("schema") == "mycosoft.usb.identity.v1":
                        require(document.get("wire_profile") == "mycobrain-cloud-usb-v1"
                                and isinstance(document.get("serial"), str) and bool(document["serial"])
                                and isinstance(document.get("device_id"), str) and bool(document["device_id"]),
                                "serial_identity_unverified")
                        device_id(document["device_id"])
                        require(document["serial"] == self.profile.identity_value, "serial_identity_mismatch")
                        firmware = document.get("firmware_version")
                        require(isinstance(firmware, str) and bool(firmware), "serial_firmware_unverified")
                        self.identified, self.firmware = True, firmware
                        self.observation_count += 1
                        continue
                    # Candidate telemetry stays in its original envelope. No sensor conversion.
                    if self.identified and document.get("schema") == "mycosoft.device.telemetry.v1":
                        readings(document.get("readings"))
                        self.observation_count += 1
                        output.append(document)
                    continue
                if self.profile.identity_field in document:
                    require(document[self.profile.identity_field] == self.profile.identity_value,
                            "serial_identity_mismatch")
                    firmware = document.get(self.profile.firmware_field)
                    require(isinstance(firmware, str) and 1 <= len(firmware) <= 64,
                            "serial_firmware_unverified")
                    self.identified, self.firmware = True, firmware
                    self.observation_count += 1
                if self.identified and self.profile.readings_field in document:
                    payload = {"fw": self.firmware, "readings": readings(document[self.profile.readings_field])}
                    if self.profile.board_type is not None:
                        payload["board_type"] = self.profile.board_type
                    output.append(payload)
                    self.observation_count += 1
            except (ValueError, UnicodeError, TypeError):
                raise BridgeError("invalid_serial_frame") from None
        return output

    def close(self):
        try:
            self.handle.close()
        except OSError:
            pass


class ChildManager:
    """Each attached child owns its parser/handle; ambiguity closes both candidates."""
    def __init__(self, bridge_id: str, profiles: list[SerialProfile], open_serial):
        self.bridge_id = device_id(bridge_id)
        self.profiles, self.open_serial = profiles, open_serial
        ids = [device_id(f"{bridge_id}.{profile.child_serial}") for profile in profiles]
        require(len(set(ids)) == len(ids), "duplicate_child_binding")
        self.sessions: dict[str, SerialSession] = {}

    def reconcile(self, ports: list) -> list[str]:
        desired = {}
        owners = {}
        for profile in self.profiles:
            matches = [port for port in ports if profile.matches(port)]
            if len(matches) == 1:
                port = matches[0]
                child = f"{self.bridge_id}.{profile.child_serial}"
                desired[child] = (profile, port)
                owners.setdefault(port.device, []).append(child)
        for children in owners.values():
            if len(children) > 1:
                for child in children:
                    desired.pop(child, None)
        detached = []
        for child, session in list(self.sessions.items()):
            target = desired.get(child)
            if target is None or target[1].device != session.handle.port:
                session.close()
                del self.sessions[child]
                detached.append(child)
        for child, (profile, port) in desired.items():
            if child not in self.sessions:
                try:
                    # Existing ports are opened only after explicit selector/profile binding.
                    handle = self.open_serial(port.device, baudrate=profile.baud, timeout=0,
                                              write_timeout=1)
                    self.sessions[child] = SerialSession(profile, handle)
                except OSError:
                    continue
        return detached

    def close(self):
        for session in self.sessions.values():
            session.close()
        self.sessions.clear()
