"""Signed endpoint verification with explicit installer/operator trust bindings."""

from __future__ import annotations

import base64
import re
from datetime import datetime, timezone

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from .validation import BridgeError, device_id, jcs_document, require, timestamp


def _verify_endpoints(document: dict, *, thing_name: str, public_keys: dict[str, bytes],
                     allowed_hosts: set[str], previous_version: int = 0,
                     now: datetime | None = None) -> dict:
    """No TOFU, endpoint URL override, standby activation or downloaded trust key."""
    now = now or datetime.now(timezone.utc)
    require(bool(public_keys) and bool(allowed_hosts), "endpoint_trust_unconfigured")
    require(isinstance(document, dict), "invalid_endpoints")
    require(document.get("schema") == "mycosoft.device.endpoints.v1", "invalid_endpoints")
    version = document.get("version")
    require(type(version) is int and previous_version < version <= 4294967295, "endpoint_replay")
    require(timestamp(document.get("issued_at")) <= now < timestamp(document.get("expires_at")),
            "endpoints_expired")
    audience = document.get("audience")
    require(isinstance(audience, dict) and set(audience) <= {"device_types", "device_ids"}
            and isinstance(audience.get("device_types"), list)
            and all(isinstance(item, str) and re.fullmatch(r"[a-z0-9-]{1,64}", item) is not None
                    for item in audience["device_types"])
            and "bridge" in audience["device_types"],
            "endpoint_audience_mismatch")
    device_id(thing_name)
    if "device_ids" in audience:
        ids = audience["device_ids"]
        require(isinstance(ids, list) and all(isinstance(item, str) and "*" not in item for item in ids)
                and thing_name in ids, "endpoint_audience_mismatch")
    require(document.get("sig_alg") == "ECDSA-P256-SHA256", "invalid_endpoint_signature")
    kid = document.get("kid")
    require(isinstance(kid, str) and kid in public_keys, "unknown_endpoint_key")
    try:
        signature = base64.b64decode(document["signature_b64"], validate=True)
        key = serialization.load_pem_public_key(public_keys[kid])
        require(isinstance(key, ec.EllipticCurvePublicKey) and isinstance(key.curve, ec.SECP256R1),
                "invalid_endpoint_key")
        signed = {name: value for name, value in document.items() if name != "signature_b64"}
        key.verify(signature, jcs_document(signed), ec.ECDSA(hashes.SHA256()))
    except (ValueError, TypeError, KeyError, InvalidSignature):
        raise BridgeError("invalid_endpoint_signature") from None
    entries = document.get("endpoints")
    require(isinstance(entries, list) and 1 <= len(entries) <= 4, "invalid_endpoints")
    ids = set()
    for entry in entries:
        require(isinstance(entry, dict), "invalid_endpoints")
        endpoint_id = entry.get("id")
        require(isinstance(endpoint_id, str) and re.fullmatch(r"[a-z0-9-]{1,32}", endpoint_id)
                is not None and endpoint_id not in ids, "invalid_endpoints")
        ids.add(endpoint_id)
        require(entry.get("enabled") is True and entry.get("protocol") == "mqtt-mtls", "invalid_endpoints")
        host = entry.get("host")
        # Exact hostname binding is deliberately stricter than the unapproved wildcard proposal.
        require(isinstance(host, str) and host in allowed_hosts and host == host.lower()
                and re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host) is not None
                and re.fullmatch(r"[a-z0-9-]+\.iot\.[a-z0-9-]+\.amazonaws\.com", host) is not None,
                "endpoint_host_not_allowed")
        ports = entry.get("ports")
        require(isinstance(ports, list) and bool(ports)
                and all(type(port) is int and port in (8883, 443) for port in ports)
                and len(set(ports)) == len(ports), "invalid_endpoints")
        require(443 not in ports or entry.get("alpn_443") == "x-amzn-mqtt-ca", "invalid_endpoints")
        require(type(entry.get("priority")) is int and entry["priority"] >= 1, "invalid_endpoints")
    failover = document.get("failover")
    require(isinstance(failover, dict) and failover.get("only_enabled") is True
            and type(failover.get("max_consecutive_failures")) is int
            and failover["max_consecutive_failures"] >= 1
            and type(failover.get("window_s")) is int and failover["window_s"] >= 60,
            "invalid_endpoints")
    return document


def verify_endpoints(document: dict, **kwargs) -> dict:
    try:
        return _verify_endpoints(document, **kwargs)
    except BridgeError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        raise BridgeError("invalid_endpoints") from None
