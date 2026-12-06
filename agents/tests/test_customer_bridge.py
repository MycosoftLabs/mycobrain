"""Socket-free customer bridge acceptance tests with ephemeral test identities."""

from __future__ import annotations

import base64
import copy
import json
import os
import queue
import socket
import ssl
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from mycobrain_agent.customer_bridge.commands import CommandGate, ExecutionEvidence, UnverifiedSerialExecutor
from mycobrain_agent.customer_bridge.enrollment import Enrollment
from mycobrain_agent.customer_bridge.identity import IdentityStore, protect
from mycobrain_agent.customer_bridge.runtime import BridgeRuntime
from mycobrain_agent.customer_bridge.serial import ChildManager, SerialProfile, SerialSession
from mycobrain_agent.customer_bridge.spool import Spool
from mycobrain_agent.customer_bridge.transport import MqttTransport, retry_delay
from mycobrain_agent.customer_bridge.trust import verify_endpoints
from mycobrain_agent.customer_bridge.validation import (
    BridgeError, UINT64_MAX, jcs_document, json_bytes, strict_json, uint64,
)

BRIDGE = "bridge-0123456789abcdef"
HOST = "unit-test-ats.iot.us-east-1.amazonaws.com"
CHILD = BRIDGE + ".board-a"
NOW = datetime(2026, 12, 5, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def forbid_sockets(monkeypatch):
    def denied(*_args, **_kwargs):
        raise AssertionError("Tests must not connect to a socket")
    monkeypatch.setattr(socket.socket, "connect", denied)
    monkeypatch.setattr(socket, "create_connection", denied)


@pytest.fixture
def signing():
    key = ec.generate_private_key(ec.SECP256R1())
    public = key.public_key().public_bytes(serialization.Encoding.PEM,
                                           serialization.PublicFormat.SubjectPublicKeyInfo)
    return key, {"test-config-key": public}


def signed_document(signing, **changes):
    document = {
        "schema": "mycosoft.device.endpoints.v1", "version": 3,
        "issued_at": "2020-01-01T00:00:00Z", "expires_at": "2099-01-01T00:00:00Z",
        "audience": {"device_types": ["bridge"], "device_ids": [BRIDGE]},
        "endpoints": [{"id": "aws-primary", "priority": 1, "enabled": True,
                       "protocol": "mqtt-mtls", "host": HOST, "ports": [8883, 443],
                       "alpn_443": "x-amzn-mqtt-ca", "server_ca": "amazon-root-ca-1"}],
        "failover": {"max_consecutive_failures": 10, "window_s": 1800, "only_enabled": True},
        "kid": "test-config-key", "sig_alg": "ECDSA-P256-SHA256",
    }
    document.update(changes)
    document["signature_b64"] = base64.b64encode(signing[0].sign(
        jcs_document(document), ec.ECDSA(hashes.SHA256()))).decode("ascii")
    return document


def verify(document, signing, **kwargs):
    return verify_endpoints(document, thing_name=BRIDGE, public_keys=signing[1], allowed_hosts={HOST},
                            now=NOW, **kwargs)


def bundle(signing):
    return {"enrollment_id": str(uuid.uuid4()), "thing_name": BRIDGE, "device_type": "bridge",
            "bootstrap_token": "B" * 43, "bootstrap_expires_in": 600,
            "csr_endpoint": "/api/devices/v2/bridge/certificate",
            "csr_requirements": {"key": "EC P-256", "subject_cn": BRIDGE, "max_csr_bytes": 4096},
            "iot": {"endpoint_ref": "aws-primary", "ports": [8883, 443],
                    "alpn_443": "x-amzn-mqtt-ca", "keepalive_s": 60, "client_id": BRIDGE,
                    "topic_prefix": f"mycosoft/devices/{BRIDGE}"},
            "endpoints": signed_document(signing)}


def device_code():
    return {"device_code": "D" * 43, "user_code": "BCDF-GHJK",
            "verification_uri": "https://mycosoft.com/devices/activate",
            "verification_uri_complete": "https://mycosoft.com/devices/activate?code=BCDF-GHJK",
            "expires_in": 900, "interval": 5}


class FakeHTTP:
    def __init__(self, replies):
        self.replies, self.calls, self.closed = list(replies), [], 0

    def stream(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        item = self.replies.pop(0)
        if callable(item):
            item = item(kwargs)
        status, body = item
        data = body if isinstance(body, bytes) else json_bytes(body)
        owner = self

        class Response:
            status_code = status
            def __enter__(self):
                return self
            def __exit__(self, *_args):
                owner.closed += 1
            def iter_bytes(self):
                for index in range(0, len(data), 4096):
                    yield data[index:index + 4096]
        return Response()


class FakeStore:
    def __init__(self):
        self.created = []
        self.installed = None
    def create_csr(self, thing):
        self.created.append(thing)
        return b"-----BEGIN CERTIFICATE REQUEST-----\ntest-only\n-----END CERTIFICATE REQUEST-----"
    def install(self, certificate, metadata):
        self.installed = (certificate, metadata)


def test_endpoint_signature_preserves_fractional_additive_and_utf16_members(signing):
    extra = {"fraction": 0.000001, "nested": {"\ufb33": 1.5, "😀": -0.0, "a": 1e30}}
    document = signed_document(signing, additive=extra)
    assert verify(document, signing) is document
    document["additive"]["fraction"] = 0.000002
    with pytest.raises(BridgeError, match="invalid_endpoint_signature"):
        verify(document, signing)


def test_rfc8785_key_order_and_numeric_bytes():
    assert jcs_document({"\ufb33": 1, "😀": 2, "a": 1e-7}) == (
        '{"a":1e-7,"😀":2,"דּ":1}'.encode("utf-8"))


@pytest.mark.parametrize("change,error", [
    ({"version": 0}, "endpoint_replay"),
    ({"expires_at": "2021-01-01T00:00:00Z"}, "endpoints_expired"),
    ({"audience": {"device_types": ["droid"]}}, "endpoint_audience_mismatch"),
    ({"audience": {"device_types": ["bridge"], "device_ids": ["*"]}}, "endpoint_audience_mismatch"),
    ({"kid": "untrusted"}, "unknown_endpoint_key"),
    ({"sig_alg": "EdDSA"}, "invalid_endpoint_signature"),
])
def test_endpoint_rejections(signing, change, error):
    with pytest.raises(BridgeError, match=error):
        verify(signed_document(signing, **change), signing)


def test_endpoint_replay_and_destination_denial(signing):
    document = signed_document(signing)
    with pytest.raises(BridgeError, match="endpoint_replay"):
        verify(document, signing, previous_version=3)
    document["endpoints"][0]["host"] = "untrusted.example"
    unsigned = {key: value for key, value in document.items() if key != "signature_b64"}
    document["signature_b64"] = base64.b64encode(signing[0].sign(jcs_document(unsigned),
        ec.ECDSA(hashes.SHA256()))).decode()
    with pytest.raises(BridgeError, match="endpoint_host_not_allowed"):
        verify(document, signing)


def test_enrollment_polling_delays_headers_and_local_key_boundary(signing):
    clock = [0]
    sleeps, shown = [], []
    def sleep(seconds):
        sleeps.append(seconds)
        clock[0] += seconds
    http = FakeHTTP([(200, device_code()), (400, {"error": "authorization_pending"}),
                     (400, {"error": "slow_down", "interval": 10}), (200, bundle(signing)),
                     (201, {"thing_name": BRIDGE, "certificate_id": "a" * 64,
                            "certificate_pem": "test-only", "ca_chain_pem": [], "policy_name": "test-only",
                            "issued_at": "2026-12-05T00:00:00Z", "not_after": "2099-01-01T00:00:00Z"})])
    store = FakeStore()
    enrollment = Enrollment(http, store, api_base="https://mycosoft.com", public_keys=signing[1],
                            allowed_hosts={HOST}, sleep=sleep, clock=lambda: clock[0])
    result = enrollment.enroll(platform="windows", version="1.0.0", show_code=lambda *args: shown.append(args))
    assert sleeps == [5, 5, 10]
    assert shown == [("BCDF-GHJK", "https://mycosoft.com/devices/activate")]
    assert store.created == [BRIDGE] and result["thing_name"] == BRIDGE
    assert "bootstrap_token" not in store.installed[1]
    for _method, url, kwargs in http.calls:
        assert url.startswith("https://mycosoft.com/api/devices/v2/bridge/")
        assert kwargs["follow_redirects"] is False
        assert not ({"Cookie", "X-MYCA-Service-Token", "X-Mycosoft-Tenant-Claims"} & kwargs["headers"].keys())
        assert b"PRIVATE KEY" not in kwargs["content"]
    assert http.calls[-1][2]["headers"]["Authorization"] == "Bootstrap " + "B" * 43
    assert http.closed == len(http.calls)


@pytest.mark.parametrize("error", ["access_denied", "expired_token", "invalid_grant", "invalid_request"])
def test_enrollment_terminal_errors_never_create_key(signing, error):
    http, store = FakeHTTP([(200, device_code()), (400, {"error": error})]), FakeStore()
    enrollment = Enrollment(http, store, api_base="https://mycosoft.com", public_keys=signing[1],
                            allowed_hosts={HOST}, sleep=lambda _: None)
    with pytest.raises(BridgeError, match="enrollment_" + error):
        enrollment.enroll(platform="linux", version="1", show_code=lambda *_: None)
    assert not store.created


def test_enrollment_503_and_unbound_trust_fail_without_key_or_hidden_fallback(signing):
    http, store = FakeHTTP([(503, {"error": {"code": "upstream_not_configured"}})]), FakeStore()
    enrollment = Enrollment(http, store, api_base="https://mycosoft.com", public_keys=signing[1],
                            allowed_hosts={HOST})
    with pytest.raises(BridgeError, match="enrollment_unavailable"):
        enrollment.enroll(platform="linux", version="1", show_code=lambda *_: None)
    enrollment.public_keys = {}
    with pytest.raises(BridgeError, match="endpoint_trust_unconfigured"):
        enrollment.enroll(platform="linux", version="1", show_code=lambda *_: None)
    assert len(http.calls) == 1 and not store.created


def test_enrollment_stream_size_and_duplicate_json_are_bounded(signing):
    for body, code in [(b"x" * 65537, "enrollment_response_too_large"),
                       (b'{"x":1,"x":2}', "duplicate_json_property")]:
        http = FakeHTTP([(200, body)])
        enrollment = Enrollment(http, FakeStore(), api_base="https://mycosoft.com",
                                public_keys=signing[1], allowed_hosts={HOST})
        with pytest.raises(BridgeError, match=code):
            enrollment.post("/api/devices/v2/bridge/token", {})
        assert http.closed == 1


def test_bootstrap_foreign_csr_endpoint_and_identity_mismatch_fail_before_key(signing):
    for mutation in [lambda doc: doc.update(csr_endpoint="https://untrusted.example/csr"),
                     lambda doc: doc["iot"].update(client_id="bridge-other")]:
        document, store = bundle(signing), FakeStore()
        mutation(document)
        enrollment = Enrollment(FakeHTTP([]), store, api_base="https://mycosoft.com",
                                public_keys=signing[1], allowed_hosts={HOST})
        with pytest.raises(BridgeError, match="invalid_bootstrap_bundle"):
            enrollment._certificate(document)
        assert not store.created


def test_identity_csr_private_key_and_certificate_match(tmp_path):
    protected = []
    store = IdentityStore(tmp_path / "identity", protector=lambda path, **_: protected.append(path.name))
    csr = x509.load_pem_x509_csr(store.create_csr(BRIDGE))
    assert csr.is_signature_valid
    assert csr.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value == BRIDGE
    key = serialization.load_pem_private_key((store.home / "private-key.pem").read_bytes(), None)
    cert = x509.CertificateBuilder().subject_name(csr.subject).issuer_name(csr.subject).public_key(
        csr.public_key()).serial_number(1).not_valid_before(NOW).not_valid_after(
        NOW + timedelta(days=1)).sign(key, hashes.SHA256())
    pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    store.install({"thing_name": BRIDGE, "certificate_id": "a" * 64, "certificate_pem": pem,
                   "ca_chain_pem": [pem], "policy_name": "test-only", "issued_at": "2026-12-05T00:00:00Z",
                   "not_after": "2026-12-06T00:00:00Z"},
                  {"thing_name": BRIDGE, "iot": {}, "endpoints": {}})
    metadata = store.load()
    assert set(metadata) == {"thing_name", "iot", "endpoints", "certificate_not_after"}
    assert b"PRIVATE KEY" not in (store.home / "identity.json").read_bytes()
    assert {"private-key.pem", "certificate.pem", "ca-chain.pem", "identity.json"} <= set(protected)
    with pytest.raises(BridgeError, match="identity_already_exists"):
        store.create_csr(BRIDGE)


def test_incomplete_identity_cannot_run(tmp_path):
    store = IdentityStore(tmp_path, protector=lambda *_args, **_kwargs: None)
    store.create_csr(BRIDGE)
    with pytest.raises(BridgeError, match="identity_unavailable"):
        store.load()


class FakeWindowsSecurity:
    def __init__(self, attributes=0, fail=False):
        self.calls, self.flags, self.fail = [], attributes, fail
    def open_nofollow(self, path):
        self.calls.append(("open_nofollow", str(path)))
        return "fixture-handle"
    def attributes(self, handle):
        self.calls.append(("attributes", handle))
        return self.flags
    def current_sid(self):
        return "S-1-5-21-1000"
    def replace_protected_dacl(self, handle, sddl):
        self.calls.append(("atomic_replace", handle, sddl))
        if self.fail:
            raise OSError("sensitive provider error")
    def close(self, handle):
        self.calls.append(("close", handle))


def test_windows_private_key_acl_is_one_atomic_replacement(tmp_path):
    api = FakeWindowsSecurity(attributes=0x10)
    protect(tmp_path, directory=True, windows=True, api=api)
    assert [call[0] for call in api.calls] == ["open_nofollow", "attributes", "atomic_replace", "close"]
    assert api.calls[2][2] == "D:P(A;OICI;FA;;;S-1-5-21-1000)"
    api = FakeWindowsSecurity()
    protect(tmp_path / "private-key.pem", windows=True, api=api)
    assert api.calls[2][2] == "D:P(A;;FA;;;S-1-5-21-1000)"
    assert all("PRIVATE KEY" not in str(argument) for call in api.calls for argument in call)


@pytest.mark.parametrize("attributes,directory", [(0x400, False), (0x410, True), (0x10, False), (0, True)])
def test_windows_reparse_or_object_type_mismatch_never_changes_acl(tmp_path, attributes, directory):
    api = FakeWindowsSecurity(attributes=attributes)
    with pytest.raises(BridgeError, match="unsafe_identity_path"):
        protect(tmp_path, windows=True, directory=directory, api=api)
    assert [call[0] for call in api.calls] == ["open_nofollow", "attributes", "close"]


def test_windows_acl_failure_is_sanitized_and_precedes_key_bytes(tmp_path):
    api = FakeWindowsSecurity(fail=True)
    with pytest.raises(BridgeError, match="^credential_permissions_unavailable$"):
        protect(tmp_path, windows=True, api=api)
    assert api.calls[-1] == ("close", "fixture-handle")
    def protector(path, **kwargs):
        if not kwargs.get("directory"):
            raise BridgeError("credential_permissions_unavailable")
    store = IdentityStore(tmp_path, protector=protector)
    with pytest.raises(BridgeError, match="credential_permissions_unavailable"):
        store.create_csr(BRIDGE)
    assert (tmp_path / "private-key.pem").read_bytes() == b""
    assert not (tmp_path / "identity.json").exists()


@pytest.mark.skipif(os.name != "nt", reason="Win32 disposable-file API validation")
def test_win32_protected_dacl_api_on_disposable_public_file(tmp_path):
    directory = tmp_path / "disposable-public-fixture"
    directory.mkdir()
    protect(directory, directory=True)
    path = directory / "public-fixture.txt"
    path.write_bytes(b"public test bytes; no credentials")
    protect(path)
    protect(path)  # Existing bytes are never exposed through an ACL reset.
    assert path.read_bytes() == b"public test bytes; no credentials"


def test_spool_restart_order_uint64_and_puback(tmp_path):
    path = tmp_path / "outbox.sqlite3"
    spool = Spool(path, max_rows=10, max_bytes=10000)
    first = spool.append_telemetry(CHILD, {"schema": "mycosoft.device.telemetry.v1", "buffered": False})
    assert first["seq"] == "0"
    spool.close()
    spool = Spool(path, max_rows=10, max_bytes=10000)
    second = spool.append_telemetry(CHILD, {"schema": "mycosoft.device.telemetry.v1", "buffered": False})
    assert second["seq"] == "1" and second["boot_id"] == first["boot_id"]
    spool.enqueue(f"mycosoft/devices/{CHILD}/presence",
                  {"schema": "mycosoft.device.presence.v1", "device_id": CHILD, "status": "online"})
    spool.mark_buffered()
    assert spool.db.execute("SELECT count(*) FROM outbox").fetchone()[0] == 2
    row = spool.pending()
    assert strict_json(row[2])["buffered"] is True and strict_json(row[2])["seq"] == "0"
    assert spool.pending()[0] == row[0]
    spool.published(row[0])
    assert strict_json(spool.pending()[2])["seq"] == "1"
    spool.db.execute("UPDATE sequences SET next_seq=? WHERE device_id=?", (str(UINT64_MAX), CHILD))
    assert spool.append_telemetry(CHILD, {})["seq"] == str(UINT64_MAX)
    with pytest.raises(BridgeError, match="sequence_exhausted"):
        spool.append_telemetry(CHILD, {})
    spool.close()


def test_spool_eviction_does_not_reuse_sequence_and_is_bounded(tmp_path):
    spool = Spool(tmp_path / "spool", max_rows=2, max_bytes=1024)
    for _ in range(10):
        spool.append_telemetry(CHILD, {"payload": "x" * 100})
    count, size = spool.db.execute("SELECT count(*),sum(size) FROM outbox").fetchone()
    assert count <= 2 and size <= 1024
    assert strict_json(spool.pending()[2])["seq"] == "8"
    assert spool.db.execute("SELECT value FROM counters WHERE key='dropped'").fetchone()[0] == 8
    spool.close()


def profile(**changes):
    values = dict(name="explicit-test-profile", source_ref="test-only; no installed-board claim",
                  child_serial="board-a", baud=12345, wire_profile="usb-ndjson", identity_field="serial",
                  identity_value="TEST-A", firmware_field="fw", readings_field="readings",
                  board_type=None, port="TEST-A")
    values.update(changes)
    return SerialProfile(**values)


class FakeSerial:
    def __init__(self, port, **kwargs):
        self.port, self.kwargs, self.closed, self.writes = port, kwargs, False, []
        self.data = b""
    def read(self, _size):
        result, self.data = self.data, b""
        return result
    def write(self, data):
        self.writes.append(data)
        return len(data)
    def close(self):
        self.closed = True


def test_two_child_hotplug_and_independent_partial_buffers():
    manager = ChildManager(BRIDGE, [profile(), profile(child_serial="board-b", port="TEST-B",
                            identity_value="TEST-B")], FakeSerial)
    manager.reconcile([SimpleNamespace(device="TEST-A"), SimpleNamespace(device="TEST-B")])
    a, b = manager.sessions[CHILD], manager.sessions[BRIDGE + ".board-b"]
    assert a.handle.kwargs["baudrate"] == 12345
    a.feed(b'{"serial":"TEST-A",')
    b.feed(b'{"serial":"TEST-B","fw":"b"}\n')
    assert b.identified and not a.identified
    a.feed(b'"fw":"a"}\n')
    assert a.identified and a.firmware == "a" and b.firmware == "b"
    assert manager.reconcile([SimpleNamespace(device="TEST-B")]) == [CHILD]
    assert a.handle.closed and not b.handle.closed
    manager.reconcile([SimpleNamespace(device="TEST-A"), SimpleNamespace(device="TEST-B")])
    assert not manager.sessions[CHILD].identified
    manager.close()


def test_ambiguous_port_binding_opens_no_child():
    manager = ChildManager(BRIDGE, [profile(), profile(child_serial="other")], FakeSerial)
    manager.reconcile([SimpleNamespace(device="TEST-A")])
    assert not manager.sessions


def test_serial_unknown_identity_and_unbounded_frames_fail_closed():
    session = SerialSession(profile(), FakeSerial("TEST-A"))
    with pytest.raises(BridgeError, match="serial_identity_mismatch"):
        session.feed(b'{"serial":"FOREIGN","fw":"x"}\n')
    with pytest.raises(BridgeError, match="serial_frame_too_large"):
        session.feed(b"x" * 65537)
    assert not session.identified


def test_explicit_candidate_only_probe_null_identity_denied_nullable_board():
    handle = FakeSerial("TEST-A")
    session = SerialSession(profile(wire_profile="mycobrain-cloud-usb-v1"), handle)
    assert handle.writes == [b"cloud identity\n"]
    identity = {"schema": "mycosoft.usb.identity.v1", "wire_profile": "mycobrain-cloud-usb-v1",
                "serial": "TEST-A", "device_id": None, "firmware_version": "test", "board_type": None}
    with pytest.raises(BridgeError, match="serial_identity_unverified"):
        session.feed(json_bytes(identity) + b"\n")
    identity["device_id"] = "mycobrain-test"
    session.feed(json_bytes(identity) + b"\n")
    assert session.identified


def command(**changes):
    result = {"schema": "mycosoft.device.command.v1", "device_id": CHILD,
              "cmd_id": str(uuid.uuid4()), "cmd": "led", "args": {}, "confirmed": True,
              "issued_at": "2026-12-04T23:59:00Z", "expires_at": "2026-12-05T00:01:00Z"}
    result.update(changes)
    return result


class Executor:
    def __init__(self, *, evidence=True):
        self.calls, self.evidence = [], evidence
    def requires_confirmation(self, _cmd):
        return True
    def execute(self, request):
        self.calls.append(request)
        return ExecutionEvidence(request["cmd_id"], "done", {"test": True}, self.evidence)


@pytest.mark.parametrize("changes,status,code", [
    ({"confirmed": False}, "rejected", "confirmation_required"),
    ({"expires_at": "2026-12-04T23:59:59Z"}, "expired", None),
    ({"confirmed": "true"}, "rejected", "invalid_command"),
])
def test_command_gate_denies_before_execution(tmp_path, changes, status, code):
    spool, executor = Spool(tmp_path / "spool", max_rows=10, max_bytes=10000), Executor()
    ack = CommandGate(BRIDGE, spool, clock=lambda: NOW).handle(f"mycosoft/devices/{CHILD}/cmd",
        json_bytes(command(**changes)), {CHILD: executor})
    assert ack["status"] == status and not executor.calls
    if code:
        assert ack["result"]["code"] == code
    spool.close()


def test_command_dedupe_survives_restart_and_does_not_claim_execution_from_write(tmp_path):
    path, request, executor = tmp_path / "spool", command(), Executor(evidence=False)
    spool = Spool(path, max_rows=10, max_bytes=10000)
    gate = CommandGate(BRIDGE, spool, clock=lambda: NOW)
    ack = gate.handle(f"mycosoft/devices/{CHILD}/cmd", json_bytes(request), {CHILD: executor})
    assert ack["status"] == "rejected" and ack["result"]["code"] == "execution_unverified"
    spool.close()
    spool = Spool(path, max_rows=10, max_bytes=10000)
    ack = CommandGate(BRIDGE, spool, clock=lambda: NOW).handle(f"mycosoft/devices/{CHILD}/cmd",
        json_bytes(request), {CHILD: executor})
    assert ack["status"] == "received" and ack["result"]["code"] == "duplicate_not_reexecuted"
    assert len(executor.calls) == 1
    spool.close()


def test_command_result_evidence_scope_and_unverified_wire(tmp_path):
    spool, executor = Spool(tmp_path / "spool", max_rows=10, max_bytes=10000), Executor()
    gate, request = CommandGate(BRIDGE, spool, clock=lambda: NOW), command()
    assert gate.handle(f"mycosoft/devices/{CHILD}/cmd", json_bytes(request), {CHILD: executor})["status"] == "done"
    with pytest.raises(BridgeError, match="command_scope_denied"):
        gate.handle("mycosoft/devices/foreign/cmd", json_bytes(request), {CHILD: executor})
    ack = gate.handle(f"mycosoft/devices/{CHILD}/cmd", json_bytes(command()), {CHILD: UnverifiedSerialExecutor()})
    assert ack["status"] == "rejected" and ack["result"]["code"] == "wire_command_unverified"
    spool.close()


def test_local_identity_without_authenticated_child_grant_never_queues_upload(tmp_path):
    manager = ChildManager(BRIDGE, [profile()], FakeSerial)
    manager.reconcile([SimpleNamespace(device="TEST-A")])
    session = manager.sessions[CHILD]
    session.handle.data = json_bytes({"serial": "TEST-A", "fw": "test",
        "readings": [{"sensor": "s", "metric": "m", "value": 1, "unit": "C", "quality": "ok"}]}) + b"\n"
    spool = Spool(tmp_path / "spool", max_rows=10, max_bytes=10000)
    report = []
    runtime = BridgeRuntime(identity={"thing_name": BRIDGE}, manager=manager, spool=spool,
        transport=SimpleNamespace(commands=queue.Queue()), public_keys={}, allowed_hosts=set(),
        list_ports=lambda: [], presence_interval_s=60, report=report.append)
    runtime.serial_tick()
    assert session.identified and spool.pending() is None
    assert report == ["child_registration_unconfigured"]
    manager.close()
    spool.close()


class FakeSSL:
    def __init__(self):
        self.alpn = []
    def load_cert_chain(self, *args):
        self.chain = args
    def set_alpn_protocols(self, values):
        self.alpn = values


class FakeMQTT:
    def __init__(self, owner, fail=False):
        self.owner, self.fail, self.subscriptions, self.closed = owner, fail, [], False
    def tls_set_context(self, context):
        self.context = context
    def will_set(self, topic, payload, **kwargs):
        self.will = topic, strict_json(payload), kwargs
    def connect(self, host, port, **kwargs):
        self.owner.append((host, port, kwargs, self))
        if self.fail:
            raise OSError("sensitive source error must never escape")
        return 0
    def loop_start(self):
        self.on_connect(self, None, None, 0)
    def loop_stop(self):
        pass
    def disconnect(self):
        self.closed = True
    def subscribe(self, topic, **kwargs):
        self.subscriptions.append((topic, kwargs))
    def publish(self, topic, payload, **kwargs):
        return SimpleNamespace(rc=0, wait_for_publish=lambda **_: None, is_published=lambda: False)


def test_transport_8883_to_443_alpn_tls_identity_lwt_and_puback(tmp_path):
    connections, clients, contexts = [], [], []
    def client_factory(client_id):
        assert client_id == BRIDGE
        result = FakeMQTT(connections, fail=not clients)
        clients.append(result)
        return result
    def ssl_factory():
        context = FakeSSL()
        contexts.append(context)
        return context
    transport = MqttTransport(thing_name=BRIDGE, home=tmp_path, endpoint={"host": HOST, "ports": [443, 8883]},
        child_ids=[CHILD], offline_presence={"status": "offline"}, client_factory=client_factory,
        ssl_factory=ssl_factory)
    transport.connect()
    assert [row[1] for row in connections] == [8883, 443]
    assert clients[0].closed and contexts[0].alpn == [] and contexts[1].alpn == ["x-amzn-mqtt-ca"]
    assert contexts[1].check_hostname and contexts[1].verify_mode == ssl.CERT_REQUIRED
    assert connections[-1][2] == {"keepalive": 60}
    assert clients[1].subscriptions == [(f"mycosoft/devices/{CHILD}/cmd", {"qos": 1})]
    assert clients[1].will[2] == {"qos": 1, "retain": True}
    with pytest.raises(BridgeError, match="mqtt_puback_unavailable"):
        transport.publish(f"mycosoft/devices/{BRIDGE}/presence", json_bytes({
            "schema": "mycosoft.device.presence.v1", "device_id": BRIDGE, "status": "online"}), True)
    with pytest.raises(BridgeError, match="mqtt_scope_denied"):
        transport.publish("mycosoft/devices/foreign/presence", b"{}", False)
    transport.close()


@pytest.mark.parametrize("value", [b'{"x":1,"x":2}', b'{"x":1e999}', b'"\xff"'])
def test_strict_json_rejects_duplicate_overflow_and_invalid_utf8(value):
    with pytest.raises(BridgeError):
        strict_json(value)


def test_cloud_worker_retains_failed_publish_and_marks_backfill(tmp_path, signing):
    stop = threading.Event()
    class Transport:
        connected = threading.Event()
        commands = queue.Queue()
        def connect(self, _stop):
            self.connected.set()
        def publish(self, _topic, payload, _retained):
            assert strict_json(payload)["buffered"] is True
            stop.set()
            raise BridgeError("mqtt_puback_unavailable")
        def close(self):
            self.connected.clear()
    spool = Spool(tmp_path / "outbox", max_rows=10, max_bytes=10000)
    original = spool.append_telemetry(CHILD, {"schema": "mycosoft.device.telemetry.v1",
                                           "ts": "2026-12-01T00:00:00Z", "buffered": False})
    reports = []
    runtime = BridgeRuntime(identity={"thing_name": BRIDGE, "certificate_not_after": "2099-01-01T00:00:00Z",
        "endpoints": signed_document(signing)}, manager=SimpleNamespace(sessions={}), spool=spool,
        transport=Transport(), public_keys=signing[1], allowed_hosts={HOST}, list_ports=lambda: [],
        presence_interval_s=60, stop=stop, report=reports.append)
    runtime.cloud_loop()
    remaining = strict_json(spool.pending()[2])
    assert remaining["seq"] == original["seq"] and remaining["boot_id"] == original["boot_id"]
    assert remaining["ts"] == original["ts"] and reports == ["mqtt_puback_unavailable"]
    spool.close()


def test_retry_backoff_is_jittered_bounded_and_no_recursion():
    assert retry_delay(0, lambda: 0) == 0.5
    assert retry_delay(0, lambda: 1) == 1
    assert retry_delay(1000000, lambda: 1) == 300


@pytest.mark.parametrize("value", [0, -1, "-1", "01", "18446744073709551616", True, "1e5"])
def test_uint64_never_coerces_or_loses_precision(value):
    with pytest.raises(BridgeError, match="invalid_seq"):
        uint64(value)


def test_import_default_entrypoint_never_loads_listener_or_openclaw():
    import importlib
    import sys
    importlib.import_module("mycobrain_agent.__main__")
    assert "mycobrain_agent.http.server" not in sys.modules
    assert "mycobrain_agent.openclaw.client" not in sys.modules
