#ifndef EVOHDL_HIL_H
#define EVOHDL_HIL_H
#include <stdint.h>
#if defined(_WIN32)
#define EVOHIL_API __declspec(dllexport)
#else
#define EVOHIL_API __attribute__((visibility("default")))
#endif
#ifdef __cplusplus
extern "C" {
#endif

typedef struct evohil evohil;
EVOHIL_API uint32_t evohil_abi_version(void);
EVOHIL_API evohil* evohil_create(void);
EVOHIL_API void evohil_destroy(evohil* model);
EVOHIL_API int evohil_reset(evohil* model);
EVOHIL_API uint32_t evohil_pin_count(void);
EVOHIL_API const char* evohil_pin_name(uint32_t pin);
EVOHIL_API int evohil_set_pin(evohil* model, uint32_t pin, uint8_t value);
EVOHIL_API int evohil_get_pin(const evohil* model, uint32_t pin, uint8_t* value);
EVOHIL_API int evohil_step(evohil* model, uint64_t cycles);
EVOHIL_API int evohil_metrics(const evohil* model, uint64_t* cycle, double* power_w, double* junction_c);
EVOHIL_API double evohil_cycle_seconds(void);

#ifdef __cplusplus
}
#endif
#endif
