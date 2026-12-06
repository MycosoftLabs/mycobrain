#pragma once
#include "FreeRTOS.h"
#include <deque>
#include <vector>
#include <cstring>
struct FakeQueue { size_t capacity, bytes; std::deque<std::vector<unsigned char>> data; };
using QueueHandle_t = FakeQueue*;
inline QueueHandle_t xQueueCreate(size_t capacity, size_t bytes) { return new FakeQueue{capacity, bytes, {}}; }
inline int xQueueSend(QueueHandle_t q, const void* data, uint32_t) {
  if (q->data.size() == q->capacity) return pdFALSE;
  const auto* p = static_cast<const unsigned char*>(data); q->data.emplace_back(p, p + q->bytes); return pdTRUE;
}
inline int xQueueReceive(QueueHandle_t q, void* data, uint32_t) {
  if (q->data.empty()) return pdFALSE;
  memcpy(data, q->data.front().data(), q->bytes); q->data.pop_front(); return pdTRUE;
}
inline void xQueueReset(QueueHandle_t q) { q->data.clear(); }
