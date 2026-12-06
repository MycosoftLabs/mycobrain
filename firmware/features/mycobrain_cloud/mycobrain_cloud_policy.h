// Portable source policy. No board, flash partition, clock or transport is implied.
#pragma once

#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <math.h>

namespace mycocloud {
namespace policy {

constexpr size_t kMaxDocument = 4096;
constexpr size_t kMaxReadings = 32;  // Local resource cap, not a cloud schema limit.
constexpr size_t kMaxDeviceId = 128;
constexpr uint16_t kPrimaryPort = 8883;
constexpr uint16_t kFallbackPort = 443;
constexpr const char* kFallbackAlpn = "x-amzn-mqtt-ca";

enum class Error {
  none, unavailable, invalid_config, invalid_reading, clock_unavailable,
  document_too_large, sequence_exhausted, queue_full, transport_unavailable,
  command_invalid, command_expired, command_unconfirmed, command_unsupported
};

inline bool text(const char* value, size_t max, bool empty = false) {
  if (!value) return false;
  size_t n = 0;
  for (; n <= max && value[n]; ++n) {
    // This candidate accepts printable ASCII metadata only; a UTF-8 profile is
    // not silently inferred. Quotes/backslashes are escaped by Writer.
    if (static_cast<unsigned char>(value[n]) < 32 ||
        static_cast<unsigned char>(value[n]) > 126) return false;
  }
  return n <= max && (empty || n != 0);
}

inline bool deviceId(const char* value) {
  if (!text(value, kMaxDeviceId)) return false;
  for (size_t i = 0; value[i]; ++i) {
    const char c = value[i];
    if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
          (c >= '0' && c <= '9') || c == '-' || c == '_' || c == '.')) return false;
  }
  const char* reserved[] = {"claim", "provision", "bridge", "ingest", "alerts", "fleet", "map", "stream", "mesh", "ota"};
  for (size_t r = 0; r < sizeof(reserved) / sizeof(reserved[0]); ++r) {
    size_t i = 0;
    while (value[i] && reserved[r][i]) {
      const char c = value[i] >= 'A' && value[i] <= 'Z' ? value[i] + ('a' - 'A') : value[i];
      if (c != reserved[r][i]) break;
      ++i;
    }
    if (!value[i] && !reserved[r][i]) return false;
  }
  return true;
}

inline bool awsIotEndpoint(const char* host) {
  // Syntax/custody gate for the AWS-primary source profile, not an operator
  // endpoint allowlist. Never accepts a URL, IP, port, credentials or local host.
  if (!text(host, 253)) return false;
  const char* suffix = strstr(host, ".iot.");
  if (!suffix || suffix == host) return false;
  const size_t n = strlen(host);
  const char* endings[] = {".amazonaws.com", ".amazonaws.com.cn"};
  bool aws = false;
  for (size_t j = 0; j < 2; ++j) {
    const size_t m = strlen(endings[j]);
    if (n > m && strcmp(host + n - m, endings[j]) == 0) aws = true;
  }
  if (!aws) return false;
  bool labelStart = true;
  for (size_t i = 0; i < n; ++i) {
    const char c = host[i];
    if (c == '.') {
      if (labelStart || host[i - 1] == '-') return false;
      labelStart = true;
    } else {
      if (!((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-') ||
          (labelStart && c == '-')) return false;
      labelStart = false;
    }
  }
  return !labelStart && host[n - 1] != '-';
}

class Writer {
 public:
  Writer(char* out, size_t capacity) : out_(out), capacity_(capacity) {
    ok_ = out && capacity;
    if (ok_) out_[0] = 0;
  }
  bool raw(const char* value) {
    if (!ok_ || !value) return ok_ = false;
    const size_t n = strlen(value);
    if (n >= capacity_ || length_ >= capacity_ - n) return ok_ = false;
    memcpy(out_ + length_, value, n + 1);
    length_ += n;
    return true;
  }
  bool quoted(const char* value) {
    if (!value || !raw("\"")) return ok_ = false;
    for (size_t i = 0; value[i]; ++i) {
      char part[3] = {value[i], 0, 0};
      if (value[i] == '"' || value[i] == '\\') {
        part[0] = '\\'; part[1] = value[i];
      }
      if (!raw(part)) return false;
    }
    return raw("\"");
  }
  bool number(uint64_t value, bool asString = false) {
    char digits[21];
    size_t pos = sizeof(digits) - 1;
    digits[pos] = 0;
    do { digits[--pos] = static_cast<char>('0' + value % 10); value /= 10; } while (value);
    return asString ? quoted(digits + pos) : raw(digits + pos);
  }
  bool ok() const { return ok_; }
  size_t size() const { return ok_ ? length_ : 0; }
 private:
  char* out_;
  size_t capacity_;
  size_t length_ = 0;
  bool ok_ = true;
};

// UTC milliseconds are provided only by a verified platform clock binding.
// Unsynchronised uptime is never formatted as a measurement timestamp.
inline bool timestamp(int64_t unixMs, char (&out)[25]) {
  if (unixMs < 0 || unixMs > INT64_C(253402300799999)) return false;
  const int64_t seconds = unixMs / 1000;
  const int64_t days = seconds / 86400;
  const int64_t z = days + 719468;
  const int64_t era = z / 146097;
  const unsigned doe = static_cast<unsigned>(z - era * 146097);
  const unsigned yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
  int year = static_cast<int>(yoe + era * 400);
  const unsigned doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
  const unsigned mp = (5 * doy + 2) / 153;
  const unsigned day = doy - (153 * mp + 2) / 5 + 1;
  const int month = static_cast<int>(mp) + (mp < 10 ? 3 : -9);
  year += month <= 2;
  const int within = static_cast<int>(seconds % 86400);
  return snprintf(out, sizeof(out), "%04d-%02d-%02uT%02d:%02d:%02d.%03dZ",
                  year, month, day, within / 3600, within / 60 % 60,
                  within % 60, static_cast<int>(unixMs % 1000)) == 24;
}

struct Reading {
  const char* sensor;
  const char* metric;
  double value;
  bool valueIsNull;
  const char* unit;  // nullptr is the contract's JSON null.
  const char* quality;
};

struct Observation {
  uint64_t sequence = 0;
  size_t length = 0;
  char document[kMaxDocument] = {};
};

inline bool validReading(const Reading& r) {
  return text(r.sensor, 64, true) && text(r.metric, 64, true) &&
      (r.valueIsNull || isfinite(r.value)) && (!r.unit || text(r.unit, 16, true)) &&
      r.quality && (!strcmp(r.quality, "ok") || !strcmp(r.quality, "degraded") ||
                    !strcmp(r.quality, "bad") || !strcmp(r.quality, "unknown"));
}

inline Error telemetry(char* out, size_t capacity, const char* device,
                       const char* boot, uint64_t seq, int64_t measuredAtMs,
                       const Reading* readings, size_t count, bool buffered,
                       const char* fw = nullptr) {
  if (!deviceId(device) || !text(boot, 64)) return Error::invalid_config;
  if (fw && !text(fw, 128)) return Error::invalid_config;
  char ts[25];
  if (!timestamp(measuredAtMs, ts)) return Error::clock_unavailable;
  if (count > kMaxReadings || (count && !readings)) return Error::invalid_reading;
  for (size_t i = 0; i < count; ++i) if (!validReading(readings[i])) return Error::invalid_reading;
  Writer w(out, capacity);
  w.raw("{\"schema\":\"mycosoft.device.telemetry.v1\",\"device_id\":"); w.quoted(device);
  w.raw(",\"boot_id\":"); w.quoted(boot); w.raw(",\"seq\":"); w.number(seq, true);
  w.raw(",\"ts\":"); w.quoted(ts); w.raw(buffered ? ",\"buffered\":true" : ",\"buffered\":false");
  if (fw) { w.raw(",\"fw\":"); w.quoted(fw); }
  w.raw(",\"readings\":[");
  for (size_t i = 0; i < count; ++i) {
    const Reading& r = readings[i];
    if (i) w.raw(",");
    w.raw("{\"sensor\":"); w.quoted(r.sensor); w.raw(",\"metric\":"); w.quoted(r.metric);
    w.raw(",\"value\":");
    if (r.valueIsNull) w.raw("null");
    else { char value[32]; snprintf(value, sizeof(value), "%.17g", r.value); w.raw(value); }
    w.raw(",\"unit\":"); if (r.unit) w.quoted(r.unit); else w.raw("null");
    w.raw(",\"quality\":"); w.quoted(r.quality); w.raw("}");
  }
  w.raw("]}");
  return w.ok() ? Error::none : Error::document_too_large;
}

inline Error presence(char* out, size_t capacity, const char* device, const char* boot,
                      int64_t atMs, bool online, const char* fw = nullptr) {
  char ts[25];
  if (!deviceId(device) || !text(boot, 64) || (fw && !text(fw, 128))) return Error::invalid_config;
  if (!timestamp(atMs, ts)) return Error::clock_unavailable;
  Writer w(out, capacity);
  w.raw("{\"schema\":\"mycosoft.device.presence.v1\",\"device_id\":"); w.quoted(device);
  w.raw(online ? ",\"status\":\"online\",\"ts\":" : ",\"status\":\"offline\",\"ts\":");
  w.quoted(ts); w.raw(",\"boot_id\":"); w.quoted(boot);
  if (fw) { w.raw(",\"firmware_version\":"); w.quoted(fw); }
  w.raw("}"); return w.ok() ? Error::none : Error::document_too_large;
}

inline bool uuid(const char* value) {
  if (!value || strlen(value) != 36) return false;
  for (size_t i = 0; i < 36; ++i) {
    if (i == 8 || i == 13 || i == 18 || i == 23) { if (value[i] != '-') return false; }
    else if (!((value[i] >= '0' && value[i] <= '9') || (value[i] >= 'a' && value[i] <= 'f') ||
               (value[i] >= 'A' && value[i] <= 'F'))) return false;
  }
  return true;
}

// A strict, bounded schema decoder must produce this input. There is deliberately
// no substring JSON decoder or raw-MDP executor in the network adapter.
struct Command {
  const char* schema;
  const char* device;
  const char* id;
  const char* name;
  int64_t issuedAtMs;
  int64_t expiresAtMs;
  bool requiresConfirm;
  bool confirmed;
};

inline Error command(const Command& c, const char* identity, int64_t trustedNowMs,
                     bool knownReadOnlyCommand, bool physical) {
  if (!c.schema || strcmp(c.schema, "mycosoft.device.command.v1") ||
      !deviceId(identity) || !c.device || strcmp(c.device, identity) ||
      !uuid(c.id) || !text(c.name, 64) || c.issuedAtMs < 0 ||
      c.expiresAtMs <= c.issuedAtMs) return Error::command_invalid;
  if (trustedNowMs < 0) return Error::clock_unavailable;
  if (trustedNowMs >= c.expiresAtMs) return Error::command_expired;
  if (c.issuedAtMs > trustedNowMs) return Error::command_invalid;
  if ((c.requiresConfirm || physical) && !c.confirmed) return Error::command_unconfirmed;
  // Confirmation alone never enables a physical action. No physical executor is
  // qualified by this source candidate.
  if (physical || !knownReadOnlyCommand) return Error::command_unsupported;
  return Error::none;
}

// Bounded FIFO. Replay changes only buffered; never seq, boot_id or measurement
// ts. Producer serialization happens before enqueue.
// Caller provides synchronization. This class performs no I/O or allocations.
template <size_t Slots, size_t MaxBytes = kMaxDocument>
class Spool {
 public:
  static_assert(Slots > 0, "spool needs storage");
  static_assert(MaxBytes > 1 && MaxBytes <= 65535, "record length must fit uint16");
  struct Record { uint64_t sequence; uint16_t length; char document[MaxBytes]; };
  Error push(const char* document, size_t length, uint64_t sequence) {
    if (!document || !length || length >= MaxBytes) return Error::document_too_large;
    if (count_ == Slots) {
      // Keep the in-flight head until its matching PUBACK. Drop the oldest
      // unsent record, with an observable counter, rather than acknowledging it.
      if (pending_ && Slots == 1) { ++rejected_; return Error::queue_full; }
      const size_t drop = pending_ ? 1 : 0;
      for (size_t i = drop; i + 1 < count_; ++i) records_[(head_ + i) % Slots] = records_[(head_ + i + 1) % Slots];
      --count_; ++dropped_;
    }
    Record& r = records_[(head_ + count_) % Slots];
    r.sequence = sequence; r.length = static_cast<uint16_t>(length);
    memcpy(r.document, document, length); r.document[length] = 0; ++count_;
    return Error::none;
  }
  const Record* front() const { return count_ ? &records_[head_] : nullptr; }
  bool markPending(uint64_t connection, int packetId) {
    if (!count_ || pending_ || !connection || packetId <= 0) return false;
    connection_ = connection; packetId_ = packetId; pending_ = true; return true;
  }
  bool puback(uint64_t connection, int packetId) {
    if (!pending_ || connection != connection_ || packetId != packetId_) return false;
    pending_ = false; head_ = (head_ + 1) % Slots; --count_; return true;
  }
  void markBuffered() {
    for (size_t i = 0; i < count_; ++i) {
      Record& r = records_[(head_ + i) % Slots];
      char* flag = strstr(r.document, "\"buffered\":false");
      if (!flag) continue;
      char* value = flag + strlen("\"buffered\":");
      memcpy(value, "true", 4);
      const size_t tail = r.length - static_cast<size_t>(value - r.document) - 5;
      memmove(value + 4, value + 5, tail + 1); --r.length;
    }
  }
  void disconnected() { pending_ = false; markBuffered(); }
  bool pending() const { return pending_; }
  size_t size() const { return count_; }
  uint64_t dropped() const { return dropped_; }
  uint64_t rejected() const { return rejected_; }
 private:
  Record records_[Slots];
  size_t head_ = 0, count_ = 0;
  bool pending_ = false;
  uint64_t connection_ = 0, dropped_ = 0, rejected_ = 0;
  int packetId_ = 0;
};

class Sequence {
 public:
  explicit Sequence(uint64_t initial = 0) : next_(initial) {}
  bool take(uint64_t& result) {
    if (exhausted_) return false;
    result = next_;
    if (next_ == UINT64_MAX) exhausted_ = true; else ++next_;
    return true;
  }
 private:
  uint64_t next_;
  bool exhausted_ = false;
};

// No generic NVS/partition implementation is installed. A future verified
// storage binding must guarantee atomic commit/recovery + checksum validation,
// old boot-id replay, bounded capacity/wear budget and an explicit loss window.
// Call only on the worker: never flush flash from the sampling callback.
struct DurableBinding {
  void* context;
  bool (*checkpoint)(void*, const void*, size_t);
  bool (*recover)(void*, void*, size_t, size_t*);
  uint32_t minimumCheckpointMs;
  size_t verifiedCapacityBytes;
};

inline bool durableAvailable(const DurableBinding* binding, size_t requiredBytes) {
  return binding && binding->checkpoint && binding->recover &&
      binding->minimumCheckpointMs > 0 && binding->verifiedCapacityBytes >= requiredBytes;
}

// Portable injected async transport contract. enqueue MUST return promptly;
// only an actual broker PUBACK event may call Spool::puback. A socket write or
// UART receipt must never do so. No MQTT backend is silently selected here.
struct AsyncQos1Binding {
  void* context;
  int (*enqueue)(void*, const char* topic, const char* document, size_t bytes,
                 uint8_t qos, bool retained);
};

template <size_t Slots, size_t MaxBytes>
inline Error sendNext(Spool<Slots, MaxBytes>& spool, const AsyncQos1Binding* transport,
                      const char* topic, uint64_t connectionGeneration) {
  if (!transport || !transport->enqueue || !connectionGeneration) return Error::transport_unavailable;
  if (spool.pending() || !spool.front()) return Error::none;
  const auto* record = spool.front();
  const int packet = transport->enqueue(transport->context, topic, record->document,
                                         record->length, 1, false);
  if (packet <= 0) return Error::transport_unavailable;
  return spool.markPending(connectionGeneration, packet) ? Error::none : Error::unavailable;
}

// Wear-aware scheduling only, not a flash implementation. No forced per-sample
// writes. A platform binding must document its power-loss window and explicitly
// request the final checkpoint at an owner-approved shutdown point.
class CheckpointGate {
 public:
  explicit CheckpointGate(uint32_t minimumMs) : interval_(minimumMs) {}
  void dirty() { dirty_ = true; }
  bool due(uint32_t now) const {
    return interval_ && dirty_ && static_cast<uint32_t>(now - lastAttempt_) >= interval_;
  }
  void attempted(uint32_t now, bool committed) {
    lastAttempt_ = now;
    if (committed) dirty_ = false;
  }
 private:
  uint32_t interval_, lastAttempt_ = 0;
  bool dirty_ = false;
};

}  // namespace policy
}  // namespace mycocloud
