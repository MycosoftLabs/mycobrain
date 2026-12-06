#pragma once
#include <stddef.h>
inline int mbedtls_base64_encode(unsigned char* out,size_t capacity,size_t* length,const unsigned char*,size_t) {
  if (capacity<4) return -1;
  out[0]='Q';out[1]='g';out[2]='=';out[3]='=';*length=4;return 0;
}
