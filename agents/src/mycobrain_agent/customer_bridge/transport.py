"""Outbound mTLS MQTT with 8883 then 443/ALPN, bounded callbacks and PUBACK."""

from __future__ import annotations

import queue
import random
import ssl
import threading
import time

from .validation import BridgeError, json_bytes, now_iso, require, strict_json


def retry_delay(attempt: int, random_value=random.random) -> float:
    ceiling = min(300.0, 2.0 ** min(max(attempt, 0), 9))
    return ceiling * (0.5 + 0.5 * random_value())


class MqttTransport:
    def __init__(self, *, thing_name: str, home, endpoint: dict, child_ids: list[str],
                 offline_presence: dict, client_factory=None, ssl_factory=ssl.create_default_context):
        self.thing_name, self.home, self.endpoint = thing_name, home, endpoint
        self.child_ids, self.offline_presence = child_ids, offline_presence
        self.client_factory, self.ssl_factory = client_factory, ssl_factory
        self.client = None
        self.connected = threading.Event()
        self.commands: queue.Queue = queue.Queue(maxsize=128)

    def _new_client(self):
        if self.client_factory is not None:
            return self.client_factory(self.thing_name)
        from paho.mqtt import client as mqtt
        return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=self.thing_name,
                           protocol=mqtt.MQTTv311, transport="tcp", reconnect_on_failure=False)

    def connect(self, stop=None):
        for port in (8883, 443):
            require(stop is None or not stop.is_set(), "bridge_stopping")
            if port not in self.endpoint["ports"]:
                continue
            client = self._new_client()
            self.connected.clear()
            try:
                # AWS ATS server trust uses the OS CA store. The issued client chain is not a server trust root.
                context = self.ssl_factory()
                context.minimum_version = ssl.TLSVersion.TLSv1_2
                context.check_hostname = True
                context.verify_mode = ssl.CERT_REQUIRED
                context.load_cert_chain(str(self.home / "certificate.pem"), str(self.home / "private-key.pem"))
                if port == 443:
                    context.set_alpn_protocols(["x-amzn-mqtt-ca"])
                client.tls_set_context(context)
                client.connect_timeout = 10
                client.on_connect = self._on_connect
                client.on_disconnect = self._on_disconnect
                client.on_message = self._on_message
                client.will_set(f"mycosoft/devices/{self.thing_name}/presence",
                                json_bytes(dict(self.offline_presence, ts=now_iso())), qos=1, retain=True)
                code = client.connect(self.endpoint["host"], port, keepalive=60)
                require(code == 0, "mqtt_unavailable")
                client.loop_start()
                deadline = time.monotonic() + 10
                while not self.connected.is_set() and time.monotonic() < deadline:
                    require(stop is None or not stop.is_set(), "bridge_stopping")
                    self.connected.wait(0.1)
                require(self.connected.is_set(), "mqtt_unavailable")
                self.client = client
                return
            except Exception:
                self.connected.clear()
                try:
                    client.disconnect()
                    client.loop_stop()
                except Exception:
                    pass
        raise BridgeError("mqtt_unavailable")

    def _on_connect(self, client, _userdata, _flags, reason_code, _properties=None):
        if reason_code != 0:
            return
        for child in self.child_ids:
            client.subscribe(f"mycosoft/devices/{child}/cmd", qos=1)
        self.connected.set()

    def _on_disconnect(self, _client, _userdata, *_args):
        self.connected.clear()

    def _on_message(self, _client, _userdata, message):
        if len(message.payload) > 131072 or not isinstance(message.topic, str) or len(message.topic) > 512:
            return
        if message.topic not in {f"mycosoft/devices/{child}/cmd" for child in self.child_ids}:
            return
        try:
            self.commands.put_nowait((message.topic, bytes(message.payload)))
        except queue.Full:
            pass

    def publish(self, topic: str, payload: bytes, retained: bool):
        require(self.client is not None and self.connected.is_set(), "mqtt_unavailable")
        parts = topic.split("/")
        require(len(parts) == 4 and parts[:2] == ["mycosoft", "devices"]
                and parts[2] in {self.thing_name, *self.child_ids}
                and parts[3] in {"telemetry", "presence", "ack", "events"}, "mqtt_scope_denied")
        document = strict_json(payload)
        expected = {"telemetry": "mycosoft.device.telemetry.v1", "presence": "mycosoft.device.presence.v1",
                    "ack": "mycosoft.device.ack.v1"}
        require(isinstance(document, dict) and document.get("device_id") == parts[2]
                and (parts[3] not in expected or document.get("schema") == expected[parts[3]]),
                "mqtt_scope_denied")
        try:
            info = self.client.publish(topic, payload, qos=1, retain=retained)
            require(info.rc == 0, "mqtt_unavailable")
            info.wait_for_publish(timeout=10)
            require(info.is_published(), "mqtt_puback_unavailable")
        except BridgeError:
            raise
        except Exception:
            raise BridgeError("mqtt_puback_unavailable") from None

    def close(self):
        self.connected.clear()
        client, self.client = self.client, None
        if client is not None:
            try:
                client.disconnect()
            finally:
                client.loop_stop()
