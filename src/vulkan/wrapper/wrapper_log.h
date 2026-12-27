#ifndef WRAPPER_LOG_H
#define WRAPPER_LOG_H

#include <stddef.h>
#include <stdint.h>
#include <vulkan/vulkan.h>

#define WRAPPER_LOG_INFO       (1ull << 0)
#define WRAPPER_LOG_ERROR      (1ull << 1)
#define WRAPPER_LOG_SHADER     (1ull << 2)
#define WRAPPER_LOG_VALIDATION (1ull << 3)
#define WRAPPER_LOG_BCN        (1ull << 4)
#define WRAPPER_LOG_APIDUMP    (1ull << 5)

#ifdef __cplusplus
extern "C" {
#endif

/* Parses WRAPPER_LOG_LEVEL (comma separated: info,error,shader,validation,
 * bcn,apidump).  Called once before anything else is logged. */
void
init_wrapper_logging(void);

enum wrapper_trace_category {
   WRAPPER_TRACE_RENDERING = 1,
   WRAPPER_TRACE_PIPELINES = 2,
};

extern unsigned wrapper_trace_mask;
int wrapper_trace_take(void);

#define WRAPPER_TRACE(category, fmt, ...) do { \
   if ((wrapper_trace_mask & WRAPPER_TRACE_##category) && wrapper_trace_take()) \
      write_to_logfile(fmt, "trace", ##__VA_ARGS__); \
} while (0)

void
dump_shader_code(const uint32_t *code, size_t size);

int
get_wrapper_log_level(const char *option);

void
write_to_logfile(const char *fmt, const char *level, ...)
   __attribute__((format(printf, 1, 3)));

/* Name of the running executable (basename of argv[0], also stripped of a
 * Windows path for Wine processes).  The returned string is static. */
const char *
get_executable_name(void);

VKAPI_ATTR VkBool32 VKAPI_CALL
wrapper_debug_utils_messenger(VkDebugUtilsMessageSeverityFlagBitsEXT messageSeverity,
                              VkDebugUtilsMessageTypeFlagsEXT messageTypes,
                              const VkDebugUtilsMessengerCallbackDataEXT *callbackData,
                              void *userData);

#ifdef __cplusplus
}
#endif

#define WRAPPER_LOG_LEVEL(s) (get_wrapper_log_level(#s))

#define WRAPPER_LOG(level, fmt, ...) \
do { \
   if (WRAPPER_LOG_LEVEL(level)) \
      write_to_logfile(fmt, #level, ##__VA_ARGS__); \
} while (0)

#endif
