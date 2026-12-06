"""Small strict boundary helpers; failures contain codes, never source values."""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from typing import Any

import rfc8785

UINT64_MAX = (1 << 64) - 1
DEVICE_ID = re.compile(r"[A-Za-z0-9._-]{1,128}\Z")


class BridgeError(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def require(condition: bool, code: str = "invalid_contract") -> None:
    if not condition:
        raise BridgeError(code)


def uint64(value: Any) -> str:
    require(isinstance(value, str) and bool(re.fullmatch(r"0|[1-9][0-9]{0,19}", value)), "invalid_seq")
    require(int(value) <= UINT64_MAX, "invalid_seq")
    return value


def device_id(value: Any) -> str:
    require(isinstance(value, str) and bool(DEVICE_ID.fullmatch(value)), "invalid_device_id")
    return value


def timestamp(value: Any) -> datetime:
    try:
        require(isinstance(value, str) and re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})", value)
            is not None, "invalid_timestamp")
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        require(parsed.tzinfo is not None, "invalid_timestamp")
        return parsed.astimezone(timezone.utc)
    except (ValueError, TypeError):
        raise BridgeError("invalid_timestamp") from None


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def strict_json(raw: bytes, limit: int = 131072) -> Any:
    require(len(raw) <= limit, "message_too_large")

    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "duplicate_json_property")
            result[key] = value
        return result

    def invalid_constant(_value):
        raise BridgeError("invalid_json")

    def finite_float(value):
        number = float(value)
        require(math.isfinite(number), "invalid_json")
        return number

    try:
        return json.loads(raw.decode("utf-8", errors="strict"), object_pairs_hook=pairs,
                          parse_constant=invalid_constant, parse_float=finite_float)
    except (ValueError, UnicodeError, RecursionError):
        raise BridgeError("invalid_json") from None


def json_bytes(value: Any) -> bytes:
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False,
                          separators=(",", ":")).encode("utf-8")
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise BridgeError("invalid_json") from None


def jcs_document(value: Any) -> bytes:
    """Canonicalize the complete signed object using the RFC8785 implementation."""
    try:
        return rfc8785.dumps(value)
    except (rfc8785.CanonicalizationError, TypeError, UnicodeError, RecursionError):
        raise BridgeError("invalid_json") from None


def readings(value: Any) -> list[dict]:
    require(isinstance(value, list), "unsupported_telemetry")
    for item in value:
        require(isinstance(item, dict), "unsupported_telemetry")
        for key in ("sensor", "metric"):
            require(isinstance(item.get(key), str) and len(item[key]) <= 64,
                    "unsupported_telemetry")
        require("unit" in item and (item["unit"] is None or
                (isinstance(item["unit"], str) and len(item["unit"]) <= 16)), "unsupported_telemetry")
        number = item.get("value")
        require("value" in item and (number is None or type(number) in (int, float)), "unsupported_telemetry")
        if number is not None:
            try:
                require(math.isfinite(number), "unsupported_telemetry")
            except OverflowError:
                raise BridgeError("unsupported_telemetry") from None
        require(item.get("quality") in {"ok", "degraded", "bad", "unknown"}, "unsupported_telemetry")
    return value
