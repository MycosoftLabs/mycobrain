"""RFC8628-style public website enrolment; never uses AWS credentials."""

from __future__ import annotations

import re
import time
import uuid

from .trust import verify_endpoints
from .validation import BridgeError, device_id, json_bytes, require, strict_json


class Enrollment:
    def __init__(self, http, store, *, api_base: str, public_keys: dict[str, bytes],
                 allowed_hosts: set[str], sleep=time.sleep, clock=time.monotonic):
        # Public website public-agent routes; never accept a local/direct MAS service binding.
        require(api_base == "https://mycosoft.com", "api_origin_not_allowed")
        self.http, self.store, self.api_base = http, store, api_base
        self.public_keys, self.allowed_hosts = public_keys, allowed_hosts
        self.sleep, self.clock = sleep, clock

    def post(self, path: str, body: dict, *, authorization: str | None = None):
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if authorization is not None:
            headers["Authorization"] = authorization
        try:
            deadline = self.clock() + 15
            with self.http.stream("POST", self.api_base + path, content=json_bytes(body), headers=headers,
                                  timeout=15, follow_redirects=False) as response:
                raw = bytearray()
                for chunk in response.iter_bytes():
                    require(self.clock() < deadline, "enrollment_unavailable")
                    require(len(raw) + len(chunk) <= 65536, "enrollment_response_too_large")
                    raw.extend(chunk)
                document = strict_json(bytes(raw), 65536)
                require(isinstance(document, dict), "invalid_enrollment_response")
                return response.status_code, document
        except BridgeError:
            raise
        except Exception:
            raise BridgeError("enrollment_unavailable") from None

    def enroll(self, *, platform: str, version: str, show_code) -> dict:
        require(platform in {"windows", "macos", "linux"}, "unsupported_platform")
        require(isinstance(version, str) and 1 <= len(version) <= 32, "invalid_agent_version")
        require(bool(self.public_keys) and bool(self.allowed_hosts), "endpoint_trust_unconfigured")
        status, code = self.post("/api/devices/v2/bridge/device-code", {
            "client_id": "mycosoft-bridge-agent", "agent_version": version,
            "device_type": "bridge", "platform": platform})
        require(status == 200, "enrollment_unavailable")
        opaque = code.get("device_code")
        require(isinstance(opaque, str) and re.fullmatch(r"[A-Za-z0-9_-]{43,128}", opaque) is not None,
                "invalid_enrollment_response")
        user_code = code.get("user_code")
        require(isinstance(user_code, str) and re.fullmatch(r"[BCDFGHJKLMNPQRSTVWXZ]{4}-?[BCDFGHJKLMNPQRSTVWXZ]{4}",
                                                         user_code, re.I) is not None,
                "invalid_enrollment_response")
        require(code.get("verification_uri") == "https://mycosoft.com/devices/activate"
                and code.get("expires_in") == 900, "invalid_enrollment_response")
        require(isinstance(code.get("verification_uri_complete"), str)
                and code["verification_uri_complete"].startswith(
                    "https://mycosoft.com/devices/activate?"), "invalid_enrollment_response")
        interval = code.get("interval")
        require(type(interval) is int and 5 <= interval <= 900, "invalid_enrollment_response")
        # Show only the human approval code. Never log the polling credential or bootstrap bundle.
        show_code(user_code, code["verification_uri"])
        deadline = self.clock() + 900
        while self.clock() < deadline:
            self.sleep(interval)
            if self.clock() >= deadline:
                break
            status, bundle = self.post("/api/devices/v2/bridge/token", {
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code", "device_code": opaque})
            if status == 200:
                return self._certificate(bundle)
            if status != 400:
                raise BridgeError("enrollment_unavailable")
            error = bundle.get("error")
            if error == "authorization_pending":
                continue
            if error == "slow_down":
                interval += 5
                supplied = bundle.get("interval", interval)
                require(type(supplied) is int and interval <= supplied <= 900,
                        "invalid_enrollment_response")
                interval = supplied
                continue
            require(error in {"access_denied", "expired_token", "invalid_grant", "invalid_request"},
                    "invalid_enrollment_response")
            raise BridgeError("enrollment_" + error)
        raise BridgeError("enrollment_expired_token")

    def _certificate(self, bundle):
        bootstrap_deadline = self.clock() + 600
        try:
            require(isinstance(bundle.get("enrollment_id"), str) and
                    str(uuid.UUID(bundle["enrollment_id"])) == bundle["enrollment_id"], "invalid_bootstrap_bundle")
        except ValueError:
            raise BridgeError("invalid_bootstrap_bundle") from None
        thing = device_id(bundle.get("thing_name"))
        require(re.fullmatch(r"bridge-[0-9a-f]{16}", thing) is not None
                and bundle.get("device_type") == "bridge", "invalid_bootstrap_bundle")
        require(bundle.get("csr_endpoint") == "/api/devices/v2/bridge/certificate"
                and bundle.get("bootstrap_expires_in") == 600, "invalid_bootstrap_bundle")
        csr = bundle.get("csr_requirements")
        require(isinstance(csr, dict) and csr.get("key") == "EC P-256"
                and csr.get("subject_cn") == thing and csr.get("max_csr_bytes") == 4096,
                "invalid_bootstrap_bundle")
        token = bundle.get("bootstrap_token")
        require(isinstance(token, str) and re.fullmatch(r"[A-Za-z0-9_-]{43,128}", token) is not None,
                "invalid_bootstrap_bundle")
        endpoints = verify_endpoints(bundle.get("endpoints"), thing_name=thing,
                                     public_keys=self.public_keys, allowed_hosts=self.allowed_hosts)
        iot = bundle.get("iot")
        require(isinstance(iot, dict) and iot.get("client_id") == thing
                and iot.get("topic_prefix") == f"mycosoft/devices/{thing}"
                and iot.get("keepalive_s") == 60 and iot.get("alpn_443") == "x-amzn-mqtt-ca",
                "invalid_bootstrap_bundle")
        selected = [entry for entry in endpoints["endpoints"] if entry["id"] == iot.get("endpoint_ref")]
        require(len(selected) == 1 and iot.get("ports") == selected[0]["ports"], "invalid_bootstrap_bundle")
        request = self.store.create_csr(thing)
        require(len(request) <= 4096, "invalid_csr")
        body = {"csr_pem": request.decode("ascii")}
        require(len(json_bytes(body)) <= 4096, "invalid_csr")
        require(self.clock() < bootstrap_deadline, "enrollment_expired_token")
        status, certificate = self.post("/api/devices/v2/bridge/certificate", body,
                                        authorization="Bootstrap " + token)
        require(status == 201, "certificate_unavailable")
        require(certificate.get("thing_name") == thing
                and isinstance(certificate.get("certificate_id"), str)
                and re.fullmatch(r"[0-9a-f]{64}", certificate["certificate_id"]) is not None
                and isinstance(certificate.get("certificate_pem"), str)
                and isinstance(certificate.get("ca_chain_pem"), list)
                and all(isinstance(pem, str) for pem in certificate["ca_chain_pem"])
                and isinstance(certificate.get("policy_name"), str)
                and isinstance(certificate.get("issued_at"), str)
                and isinstance(certificate.get("not_after"), str), "invalid_certificate")
        metadata = {"thing_name": thing, "iot": iot, "endpoints": endpoints}
        self.store.install(certificate, metadata)
        return metadata
