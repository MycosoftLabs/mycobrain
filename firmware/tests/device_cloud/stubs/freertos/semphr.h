#pragma once
#include "FreeRTOS.h"
struct FakeMutex { bool locked = false; };
using SemaphoreHandle_t = FakeMutex*;
inline SemaphoreHandle_t xSemaphoreCreateMutex() { return new FakeMutex; }
inline int xSemaphoreTake(SemaphoreHandle_t m, uint32_t) { if (m->locked) return pdFALSE; m->locked = true; return pdTRUE; }
inline void xSemaphoreGive(SemaphoreHandle_t m) { m->locked = false; }
