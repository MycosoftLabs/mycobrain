"""Crash-durable bounded outbox. uint64 values are TEXT, never SQLite INTEGER."""

from __future__ import annotations

import sqlite3
import threading
import uuid
from pathlib import Path

from .validation import BridgeError, UINT64_MAX, device_id, json_bytes, strict_json, uint64


class Spool:
    def __init__(self, path: Path, *, max_rows: int, max_bytes: int):
        if type(max_rows) is not int or max_rows < 1 or type(max_bytes) is not int or max_bytes < 1024:
            raise BridgeError("invalid_spool_bounds")
        self.max_rows, self.max_bytes = max_rows, max_bytes
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA auto_vacuum=FULL")
        self.db.execute("PRAGMA journal_mode=DELETE")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS sequences (
                device_id TEXT PRIMARY KEY, boot_id TEXT NOT NULL, next_seq TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT, topic TEXT NOT NULL,
                payload BLOB NOT NULL, retained INTEGER NOT NULL, size INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS commands (
                cmd_id TEXT PRIMARY KEY, device_id TEXT NOT NULL, expires_at TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS counters (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
            INSERT OR IGNORE INTO counters VALUES ('dropped', 0);
        """)

    def _put(self, topic: str, payload: dict, retained: bool):
        data = json_bytes(payload)
        if len(data) > min(self.max_bytes, 131072):
            raise BridgeError("message_too_large")
        self.db.execute("INSERT INTO outbox(topic,payload,retained,size) VALUES (?,?,?,?)",
                        (topic, data, int(retained), len(data)))
        while True:
            count, size = self.db.execute("SELECT count(*),coalesce(sum(size),0) FROM outbox").fetchone()
            if count <= self.max_rows and size <= self.max_bytes:
                break
            self.db.execute("DELETE FROM outbox WHERE id=(SELECT min(id) FROM outbox)")
            self.db.execute("UPDATE counters SET value=min(value+1,2147483647) WHERE key='dropped'")

    def enqueue(self, topic: str, payload: dict, *, retained: bool = False):
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                self._put(topic, payload, retained)
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    def append_telemetry(self, child_id: str, envelope: dict) -> dict:
        device_id(child_id)
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                row = self.db.execute("SELECT boot_id,next_seq FROM sequences WHERE device_id=?",
                                      (child_id,)).fetchone()
                if row is None and self.db.execute("SELECT count(*) FROM sequences").fetchone()[0] >= self.max_rows:
                    raise BridgeError("device_sequence_capacity")
                boot_id, seq = row or (str(uuid.uuid4()), "0")
                if int(seq) > UINT64_MAX:
                    raise BridgeError("sequence_exhausted")
                seq = uint64(seq)
                payload = dict(envelope, device_id=child_id, boot_id=boot_id, seq=seq)
                self._put(f"mycosoft/devices/{child_id}/telemetry", payload, False)
                self.db.execute("INSERT OR REPLACE INTO sequences VALUES (?,?,?)",
                                (child_id, boot_id, str(int(seq) + 1)))
                self.db.execute("COMMIT")
                return payload
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    def pending(self):
        with self.lock:
            row = self.db.execute("SELECT id,topic,payload,retained FROM outbox ORDER BY id LIMIT 1").fetchone()
            return row

    def published(self, row_id: int):
        """Call only after MQTT PUBACK, never merely after publish()/serial.write()."""
        with self.lock:
            self.db.execute("DELETE FROM outbox WHERE id=?", (row_id,))

    def mark_buffered(self):
        """Mark queued telemetry on reconnect, preserving its identity/sequence/time."""
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                for row_id, payload in self.db.execute("SELECT id,payload FROM outbox").fetchall():
                    document = strict_json(payload)
                    if document.get("schema") == "mycosoft.device.presence.v1":
                        # Retained state must be regenerated from current observations, never replayed as live.
                        self.db.execute("DELETE FROM outbox WHERE id=?", (row_id,))
                    elif document.get("schema") == "mycosoft.device.telemetry.v1":
                        document["buffered"] = True
                        encoded = json_bytes(document)
                        self.db.execute("UPDATE outbox SET payload=?,size=? WHERE id=?",
                                        (encoded, len(encoded), row_id))
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    def boot_id(self, child_id: str):
        with self.lock:
            row = self.db.execute("SELECT boot_id FROM sequences WHERE device_id=?", (child_id,)).fetchone()
            return row[0] if row else None

    def claim_command(self, cmd_id: str, child_id: str, expires_at: str, now: str) -> bool:
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                # ISO UTC timestamps are normalized by the command gate first.
                self.db.execute("DELETE FROM commands WHERE expires_at<=?", (now,))
                existing = self.db.execute("SELECT device_id FROM commands WHERE cmd_id=?", (cmd_id,)).fetchone()
                if existing:
                    if existing[0] != child_id:
                        raise BridgeError("command_id_reused")
                    self.db.execute("COMMIT")
                    return False
                if self.db.execute("SELECT count(*) FROM commands").fetchone()[0] >= self.max_rows:
                    raise BridgeError("command_dedupe_full")
                cursor = self.db.execute("INSERT OR IGNORE INTO commands VALUES (?,?,?)",
                                         (cmd_id, child_id, expires_at))
                self.db.execute("COMMIT")
                return cursor.rowcount == 1
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    def close(self):
        with self.lock:
            self.db.close()
