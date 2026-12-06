"""Customer CLI. Network/serial work starts only after an explicit subcommand."""

from __future__ import annotations

import argparse
import os
import platform
import sys
from pathlib import Path

from .enrollment import Enrollment
from .identity import IdentityStore
from .runtime import BridgeRuntime
from .serial import ChildManager, SerialProfile
from .spool import Spool
from .transport import MqttTransport
from .trust import verify_endpoints
from .validation import BridgeError, require, strict_json


def load_config(path: Path) -> dict:
    document = strict_json(path.read_bytes(), 65536)
    require(isinstance(document, dict), "invalid_bridge_config")
    home = os.environ.get("MYCOSOFT_AGENT_HOME") or document.get("agent_home")
    require(isinstance(home, str) and bool(home), "agent_home_unconfigured")
    document["agent_home"] = Path(home).expanduser().absolute()
    key_paths = document.get("endpoint_public_keys")
    hosts = document.get("allowed_iot_hosts")
    require(isinstance(key_paths, dict) and bool(key_paths) and isinstance(hosts, list)
            and bool(hosts) and all(isinstance(host, str) for host in hosts), "endpoint_trust_unconfigured")
    document["keys"] = {kid: Path(value).read_bytes() for kid, value in key_paths.items()}
    document["hosts"] = set(hosts)
    return document


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Outbound Mycosoft customer USB bridge")
    parser.add_argument("action", choices=("enroll", "run"))
    parser.add_argument("--config", required=True, type=Path)
    args = parser.parse_args(argv)
    spool = None
    try:
        config = load_config(args.config)
        store = IdentityStore(config["agent_home"])
        if args.action == "enroll":
            import httpx
            from mycobrain_agent import __version__
            system = {"Windows": "windows", "Darwin": "macos", "Linux": "linux"}.get(platform.system())
            with httpx.Client(trust_env=False) as http:
                Enrollment(http, store, api_base=os.environ.get("MYCOSOFT_API_BASE", "https://mycosoft.com"),
                           public_keys=config["keys"], allowed_hosts=config["hosts"]).enroll(
                    platform=system, version=__version__,
                    show_code=lambda code, uri: print(f"Approve {code} at {uri}"))
            print("Bridge identity installed. Serial compatibility remains profile-specific.")
            return 0
        identity = store.load()
        verify_endpoints(identity["endpoints"], thing_name=identity["thing_name"],
                         public_keys=config["keys"], allowed_hosts=config["hosts"])
        endpoint = next((entry for entry in identity["endpoints"]["endpoints"]
                         if entry["id"] == identity["iot"]["endpoint_ref"]), None)
        require(endpoint is not None, "endpoint_unavailable")
        profiles = [SerialProfile(**item) for item in config.get("serial_profiles", [])]
        from serial import Serial
        from serial.tools.list_ports import comports
        manager = ChildManager(identity["thing_name"], profiles, Serial)
        spool = Spool(config["agent_home"] / "outbox.sqlite3", max_rows=config.get("spool_max_rows"),
                      max_bytes=config.get("spool_max_bytes"))
        transport = MqttTransport(thing_name=identity["thing_name"], home=config["agent_home"], endpoint=endpoint,
            # Only authenticated registration grants may activate child subscriptions; none is wired yet.
            child_ids=[],
            offline_presence={"schema": "mycosoft.device.presence.v1", "device_id": identity["thing_name"],
                              "status": "offline", "ts": identity["endpoints"]["issued_at"]})
        runtime = BridgeRuntime(identity=identity, manager=manager, spool=spool, transport=transport,
            public_keys=config["keys"], allowed_hosts=config["hosts"], list_ports=comports,
            presence_interval_s=config.get("presence_interval_s"), report=lambda code: print(code, file=sys.stderr))
        try:
            runtime.run()
        except KeyboardInterrupt:
            runtime.stop.set()
        return 0
    except BridgeError as error:
        print(error.code, file=sys.stderr)
        return 2
    except Exception:
        print("bridge_configuration_or_source_unavailable", file=sys.stderr)
        return 2
    finally:
        if spool is not None:
            spool.close()


if __name__ == "__main__":
    raise SystemExit(main())
