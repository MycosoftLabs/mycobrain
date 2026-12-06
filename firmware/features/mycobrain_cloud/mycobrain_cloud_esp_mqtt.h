// Optional source adapter, pinned to ESP-IDF 4.4 esp-mqtt API. No target binding.
#pragma once
#include "mycobrain_cloud_policy.h"

namespace mycocloud { namespace esptransport {
struct Config {
  const char *endpoint, *device, *boot, *firmware, *ca, *certificate, *privateKey;
};
// Configuration strings must outlive the adapter. Called before worker starts.
bool configure(const Config& config);
// Only worker calls tick; esp-mqtt owns network I/O in its own task.
void tick(uint32_t uptimeMs, int64_t verifiedUtcMs, bool networkReady);
// Non-waiting producer; stores only bounded RAM, never does network/flash I/O.
policy::Error enqueue(const char* document, size_t bytes, uint64_t sequence);
bool connected();
size_t buffered();
uint64_t dropped();
} }  // namespace mycocloud::esptransport
