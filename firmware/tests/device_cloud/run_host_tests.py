"""Compile only portable host tests; never invoke a board SDK/build or network."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--compiler", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--sdk-root", type=Path)
    args = parser.parse_args()
    here = Path(__file__).resolve().parent
    feature = here.parents[1] / "features" / "mycobrain_cloud"
    args.output_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["ZIG_GLOBAL_CACHE_DIR"] = str(args.output_dir / "global-cache")
    env["ZIG_LOCAL_CACHE_DIR"] = str(args.output_dir / "local-cache")
    version = subprocess.run([str(args.compiler), "version"], check=True, capture_output=True,
                             text=True, timeout=10, env=env).stdout.strip()
    common = [str(args.compiler), "c++", "-target", "x86_64-windows-gnu", "-std=c++17",
              "-Wall", "-Wextra", "-Werror", "-I", str(feature)]
    results = []
    commands = []
    for name, sources, extra in [
        ("policy_test", [here / "policy_test.cpp"], []),
        ("esp_mqtt_test", [here / "esp_mqtt_test.cpp", feature / "mycobrain_cloud_esp_mqtt.cpp"],
         ["-DMYCOCLOUD_ENABLE_ESP_MQTT_V44=1", "-I", str(here / "stubs")]),
        ("module_test", [here / "module_test.cpp", feature / "mycobrain_cloud.cpp", feature / "mycobrain_cloud_esp_mqtt.cpp"],
         ["-I", str(here / "stubs")]),
        ("module_typed_test", [here / "module_test.cpp", feature / "mycobrain_cloud.cpp", feature / "mycobrain_cloud_esp_mqtt.cpp"],
         ["-DMYCOCLOUD_ENABLE_ESP_MQTT_V44=1", "-I", str(here / "stubs")]),
    ]:
        binary = args.output_dir / (name + ".exe")
        command = common + extra + list(map(str, sources)) + ["-o", str(binary)]
        compile_result = subprocess.run(command, check=False, capture_output=True, text=True,
                                        timeout=60, env=env)
        if compile_result.returncode:
            raise RuntimeError(f"{name} compile failed:\n{compile_result.stderr[:6000]}")
        scenarios = ["unknown", "legacy", "typed-disabled"] if name == "module_test" else (["typed-enabled"] if name == "module_typed_test" else [None])
        for scenario in scenarios:
            invocation = [str(binary)] + ([scenario] if scenario else [])
            run = subprocess.run(invocation, check=False, capture_output=True, text=True,
                                 timeout=10, env=env)
            if run.returncode:
                raise RuntimeError(f"{name} {scenario or ''} failed:\n{run.stderr[:6000]}")
            results.append(json.loads(run.stdout))
        commands.append(command)
    files = sorted(list(feature.glob("*.h")) + list(feature.glob("*.cpp")) + list(feature.glob("*.md")) +
                   [p for p in here.rglob("*") if p.is_file() and "__pycache__" not in p.parts])
    receipt = {
        "scope": "portable host policy and actual optional adapter control flow with socket-free SDK fixtures",
        "firmware_target_built": False, "hardware_qualified": False, "network_used": False,
        "durable_flash_implemented": False,
        "compiler": {"path": str(args.compiler), "version": version, "exe_sha256": sha(args.compiler)},
        "commands": commands, "results": results,
        "checks": sum(result["checks"] for result in results),
        "source_sha256": {str(p.relative_to(feature.parents[1])): sha(p) for p in files},
    }
    if args.sdk_root:
        header = args.sdk_root / "tools/sdk/esp32s3/include/mqtt/esp-mqtt/include/mqtt_client.h"
        receipt["reviewed_sdk"] = {"package_version": json.loads((args.sdk_root / "package.json").read_text())["version"],
                                   "mqtt_client_header_sha256": sha(header), "compiled_against_sdk": False}
    receipt_path = args.output_dir / "receipt.json"
    receipt_path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"checks": receipt["checks"], "results": results,
                      "receipt": str(receipt_path), "sha256": sha(receipt_path)}))


if __name__ == "__main__":
    main()
