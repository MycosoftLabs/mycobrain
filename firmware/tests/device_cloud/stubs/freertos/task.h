#pragma once
#include "FreeRTOS.h"
#define pdPASS 1
#define pdMS_TO_TICKS(x) (x)
using TaskHandle_t=void*;
namespace fake { inline int createdTasks=0; }
inline int xTaskCreate(void (*)(void*),const char*,uint32_t,void*,int,TaskHandle_t* h) { ++fake::createdTasks; *h=reinterpret_cast<void*>(1); return pdPASS; }
inline void vTaskDelay(uint32_t) {}
