"""Cloud intent admission, durable dedupe and honest application-result ACKs."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from .validation import BridgeError, device_id, now_iso, require, strict_json, timestamp


@dataclass(frozen=True)
class ExecutionEvidence:
    cmd_id: str
    status: str
    result: dict
    application_result: bool = False


class CommandGate:
    def __init__(self, bridge_id: str, spool, *, clock=lambda: datetime.now(timezone.utc)):
        self.bridge_id, self.spool, self.clock = device_id(bridge_id), spool, clock

    def handle(self, topic: str, raw: bytes, executors: dict) -> dict | None:
        command = strict_json(raw)
        require(isinstance(command, dict) and command.get("schema") == "mycosoft.device.command.v1",
                "invalid_command")
        child = device_id(command.get("device_id"))
        require(child.startswith(self.bridge_id + ".") and child in executors
                and topic == f"mycosoft/devices/{child}/cmd", "command_scope_denied")
        cmd_id = command.get("cmd_id")
        try:
            require(isinstance(cmd_id, str) and str(uuid.UUID(cmd_id)) == cmd_id, "invalid_command")
        except ValueError:
            raise BridgeError("invalid_command") from None
        ack = {"schema": "mycosoft.device.ack.v1", "device_id": child,
               "cmd_id": cmd_id, "status": "rejected", "ts": now_iso()}
        try:
            cmd = command.get("cmd")
            require(isinstance(cmd, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,31}", cmd) is not None,
                    "invalid_command")
            require(isinstance(command.get("args", {}), dict), "invalid_command")
            for key in ("requires_confirm", "confirmed"):
                require(key not in command or type(command[key]) is bool, "invalid_command")
            issued, expiry = timestamp(command.get("issued_at")), timestamp(command.get("expires_at"))
            now = self.clock()
            require(issued <= now and issued < expiry, "invalid_command")
            if now >= expiry:
                ack["status"] = "expired"
                return ack
            executor = executors[child]
            # A profile-specific capability/lease adapter must supply classification.
            confirmation = executor.requires_confirmation(cmd)
            require(type(confirmation) is bool, "wire_command_unverified")
            require(not (confirmation or command.get("requires_confirm", False))
                    or command.get("confirmed") is True, "confirmation_required")
            normalized = lambda dt: dt.isoformat(timespec="microseconds").replace("+00:00", "Z")
            fresh = self.spool.claim_command(cmd_id, child, normalized(expiry), normalized(now))
            if not fresh:
                ack.update(status="received", result={"code": "duplicate_not_reexecuted"})
                return ack
            # Recheck immediately before the adapter. The adapter also owns leases/E-stop/watchdogs.
            require(self.clock() < expiry, "command_expired")
            evidence = executor.execute(command)
            require(isinstance(evidence, ExecutionEvidence) and evidence.cmd_id == cmd_id
                    and evidence.status in {"received", "executing", "done", "failed", "rejected", "expired"},
                    "execution_unverified")
            require(evidence.status not in {"done", "failed"} or evidence.application_result,
                    "execution_unverified")
            ack.update(status=evidence.status, result=evidence.result)
        except BridgeError as error:
            ack["result"] = {"code": error.code}
            if error.code == "command_expired":
                ack["status"] = "expired"
        except Exception:
            # A transport exception cannot prove that execution did or did not occur.
            ack["result"] = {"code": "execution_unverified"}
        return ack


class UnverifiedSerialExecutor:
    """No accepted per-revision command/lease/result mapping is supplied yet."""
    def requires_confirmation(self, _command: str):
        return None

    def execute(self, _command):
        raise BridgeError("wire_command_unverified")
