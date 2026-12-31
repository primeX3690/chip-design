// Compile this source with an EvoHDL-generated evohil_model.hpp.
#include "evohil.h"
#include <algorithm>
#include <array>
#include <cmath>
#include <cstring>
#include <limits>
#include <new>
#include <vector>

namespace {
struct Gate { uint64_t table; int n, input[6], out; };
struct Flop { int q, d; };
struct Port { const char* name; int net; bool input; };
}
#include "evohil_model.hpp"

struct evohil {
    std::vector<uint8_t> values = std::vector<uint8_t>(net_count);
    std::vector<uint8_t> before = std::vector<uint8_t>(net_count);
    std::vector<uint8_t> next = std::vector<uint8_t>(flops.size());
    std::array<uint8_t, ports.size()> staged{};
    uint64_t cycle = 0;
    double power = leakage_w;
    double temp = ambient_c;
    double time = 0.0;
    int mode = 0;
};

namespace {
void evaluate(evohil& model) {
    for (const Gate& gate : gates) {
        unsigned address = 0;
        for (int p = 0; p < gate.n; ++p) address |= unsigned(model.values[gate.input[p]]) << p;
        model.values[gate.out] = uint8_t((gate.table >> address) & 1);
    }
}

double evaluate_changes(evohil& model) {
    evaluate(model);
    double switched_pf = 0;
    for (int i = 0; i < net_count; ++i) if (model.values[i] != model.before[i]) switched_pf += load_pf[i];
    return switched_pf;
}

bool close_time(double a, double b) {
    return std::isfinite(a) && std::isfinite(b) &&
        std::abs(a - b) <= std::max(cycle_s * 1e-7, std::numeric_limits<double>::epsilon() * 8 * std::max(std::abs(a), std::abs(b)));
}

int advance(evohil* model, double time, double step) {
    if (!model || model->mode != 2 || !close_time(time, model->time) || !std::isfinite(step) || step <= 0) return 3;
    const double cycles = std::round(step / cycle_s);
    if (cycles < 1 || cycles > 1e6 || !close_time(step, cycles * cycle_s)) return 3;
    if (evohil_step(model, uint64_t(cycles))) return 3;
    model->time = time + step;
    return 0;
}

int enter(evohil* model, double time) {
    if (!model || !std::isfinite(time) || model->mode != 0) return 3;
    model->time = time;
    model->mode = 1;
    return 0;
}

int exit_init(evohil* model) {
    if (!model || model->mode != 1) return 3;
    for (size_t p = 0; p < ports.size(); ++p) if (ports[p].input) model->values[ports[p].net] = model->staged[p];
    evaluate(*model);
    model->mode = 2;
    return 0;
}

int terminate(evohil* model) {
    if (!model || model->mode != 2) return 3;
    model->mode = 3;
    return 0;
}

int get_reals(const evohil* m, const uint32_t* vrs, size_t n, double* values) {
    if (!m || (n && (!vrs || !values))) return 3;
    for (size_t i = 0; i < n; ++i) {
        const uint32_t vr = vrs[i];
        uint8_t pin = 0;
        if (vr == ports.size()) values[i] = m->power;
        else if (vr == ports.size() + 1) values[i] = m->temp;
        else if (evohil_get_pin(m, vr, &pin)) return 3;
        else values[i] = pin;
    }
    return 0;
}

int set_reals(evohil* m, const uint32_t* vrs, size_t n, const double* values) {
    if (!m || m->mode == 3 || (n && (!vrs || !values))) return 3;
    for (size_t i = 0; i < n; ++i)
        if (vrs[i] >= ports.size() || !ports[vrs[i]].input || (values[i] != 0 && values[i] != 1)) return 3;
    for (size_t i = 0; i < n; ++i) evohil_set_pin(m, vrs[i], uint8_t(values[i]));
    return 0;
}
}

extern "C" {
uint32_t evohil_abi_version() { return 1; }
evohil* evohil_create() {
    try {
        auto* m = new evohil;
        evohil_reset(m);
        return m;
    } catch (...) { return nullptr; }
}
void evohil_destroy(evohil* model) { delete model; }
int evohil_reset(evohil* model) {
    if (!model) return 1;
    std::fill(model->values.begin(), model->values.end(), 0);
    model->values[1] = 1;
    model->staged.fill(0);
    model->cycle = 0;
    model->power = leakage_w;
    model->temp = ambient_c;
    model->time = 0;
    model->mode = 0;
    evaluate(*model);
    return 0;
}
uint32_t evohil_pin_count() { return uint32_t(ports.size()); }
const char* evohil_pin_name(uint32_t pin) { return pin < ports.size() ? ports[pin].name : nullptr; }
int evohil_set_pin(evohil* model, uint32_t pin, uint8_t value) {
    if (!model || pin >= ports.size() || !ports[pin].input || value > 1) return 1;
    model->staged[pin] = value;
    return 0;
}
int evohil_get_pin(const evohil* model, uint32_t pin, uint8_t* value) {
    if (!model || !value || pin >= ports.size()) return 1;
    *value = ports[pin].input ? model->staged[pin] : model->values[ports[pin].net];
    return 0;
}
double evohil_cycle_seconds() { return cycle_s; }
int evohil_step(evohil* m, uint64_t cycles) {
    if (!m || cycles > std::numeric_limits<uint64_t>::max() - m->cycle) return 1;
    const double heat = -std::expm1(-cycle_s / thermal_tau_s);
    for (uint64_t tick = 0; tick < cycles; ++tick) {
        m->before = m->values;
        for (size_t p = 0; p < ports.size(); ++p) if (ports[p].input) m->values[ports[p].net] = m->staged[p];
        double toggled = evaluate_changes(*m);
        m->before = m->values;
        for (size_t i = 0; i < flops.size(); ++i) m->next[i] = m->values[flops[i].d];
        for (size_t i = 0; i < flops.size(); ++i) m->values[flops[i].q] = m->next[i];
        toggled += evaluate_changes(*m) + 2 * clock_cap_pf;
        m->power = leakage_w + toggled * 0.5e-12 * voltage_v * voltage_v / cycle_s;
        m->temp += heat * (ambient_c + m->power * thermal_k_w - m->temp);
        ++m->cycle;
    }
    return 0;
}
int evohil_metrics(const evohil* m, uint64_t* cycle, double* power, double* temp) {
    if (!m || !cycle || !power || !temp) return 1;
    *cycle = m->cycle;
    *power = m->power;
    *temp = m->temp;
    return 0;
}

EVOHIL_API const char* fmi2GetVersion() { return "2.0"; }
EVOHIL_API const char* fmi2GetTypesPlatform() { return "default"; }
EVOHIL_API evohil* fmi2Instantiate(const char*, int kind, const char* guid, const char*, const void*, int, int) {
    return kind == 1 && guid && std::strcmp(guid, model_token) == 0 ? evohil_create() : nullptr;
}
EVOHIL_API int fmi2SetupExperiment(evohil* m, int, double, double start, int, double) {
    if (!m || !std::isfinite(start) || m->mode != 0) return 3;
    m->time = start;
    return 0;
}
EVOHIL_API int fmi2EnterInitializationMode(evohil* m) { return m ? enter(m, m->time) : 3; }
EVOHIL_API int fmi2ExitInitializationMode(evohil* m) { return exit_init(m); }
EVOHIL_API int fmi2DoStep(evohil* m, double t, double dt, int) { return advance(m, t, dt); }
EVOHIL_API int fmi2Terminate(evohil* m) { return terminate(m); }
EVOHIL_API int fmi2Reset(evohil* m) { return evohil_reset(m) ? 3 : 0; }
EVOHIL_API void fmi2FreeInstance(evohil* m) { evohil_destroy(m); }
EVOHIL_API int fmi2SetDebugLogging(evohil* m, int, size_t, const char* const*) { return m ? 0 : 3; }
EVOHIL_API int fmi2GetReal(const evohil* m, const uint32_t* r, size_t n, double* v) { return get_reals(m, r, n, v); }
EVOHIL_API int fmi2SetReal(evohil* m, const uint32_t* r, size_t n, const double* v) { return set_reals(m, r, n, v); }
EVOHIL_API int fmi2GetRealStatus(const evohil* m, int code, double* v) {
    if (!m || !v || code != 2) return 3;
    *v = m->time;
    return 0;
}
EVOHIL_API int fmi2GetBooleanStatus(const evohil* m, int code, int* v) {
    if (!m || !v || code != 3) return 3;
    *v = m->mode == 3;
    return 0;
}
#define EVO_FMI2_UNUSED_TYPE(Name, Type) \
EVOHIL_API int fmi2Get##Name(evohil*, const uint32_t*, size_t n, Type*) { return n ? 3 : 0; } \
EVOHIL_API int fmi2Set##Name(evohil*, const uint32_t*, size_t n, const Type*) { return n ? 3 : 0; }
EVO_FMI2_UNUSED_TYPE(Integer, int)
EVO_FMI2_UNUSED_TYPE(Boolean, int)
using CString = const char*;
EVO_FMI2_UNUSED_TYPE(String, CString)
#undef EVO_FMI2_UNUSED_TYPE
EVOHIL_API int fmi2GetStatus(const evohil* m, int kind, int* value) {
    if (!m || !value || kind != 0) return 3;
    *value = 0;
    return 0;
}
EVOHIL_API int fmi2GetIntegerStatus(evohil*, int, int*) { return 3; }
EVOHIL_API int fmi2GetStringStatus(evohil*, int, const char**) { return 3; }
EVOHIL_API int fmi2CancelStep(evohil*) { return 3; }
EVOHIL_API int fmi2GetFMUstate(evohil*, void**) { return 3; }
EVOHIL_API int fmi2SetFMUstate(evohil*, void*) { return 3; }
EVOHIL_API int fmi2FreeFMUstate(evohil*, void**) { return 3; }
EVOHIL_API int fmi2SerializedFMUstateSize(evohil*, void*, size_t*) { return 3; }
EVOHIL_API int fmi2SerializeFMUstate(evohil*, void*, char*, size_t) { return 3; }
EVOHIL_API int fmi2DeSerializeFMUstate(evohil*, const char*, size_t, void**) { return 3; }
EVOHIL_API int fmi2GetDirectionalDerivative(evohil*, const uint32_t*, size_t, const uint32_t*, size_t,
                                            const double*, double*) { return 3; }
EVOHIL_API int fmi2SetRealInputDerivatives(evohil*, const uint32_t*, size_t, const int*, const double*) { return 3; }
EVOHIL_API int fmi2GetRealOutputDerivatives(evohil*, const uint32_t*, size_t, const int*, double*) { return 3; }

EVOHIL_API const char* fmi3GetVersion() { return "3.0"; }
using LogMessage = void (*)(void*, int, const char*, const char*);
using Intermediate = void (*)(void*, double, bool, bool, bool, bool, bool*, double*);
EVOHIL_API evohil* fmi3InstantiateCoSimulation(const char*, const char* token, const char*, bool, bool, bool event_mode,
                                             bool, const uint32_t*, size_t n, void*, LogMessage, Intermediate) {
    return !event_mode && n == 0 && token && std::strcmp(token, model_token) == 0 ? evohil_create() : nullptr;
}
EVOHIL_API int fmi3EnterInitializationMode(evohil* m, bool, double, double t, bool, double) { return enter(m, t); }
EVOHIL_API int fmi3ExitInitializationMode(evohil* m) { return exit_init(m); }
EVOHIL_API int fmi3DoStep(evohil* m, double t, double dt, bool, bool* event, bool* term, bool* early, double* last) {
    if (!event || !term || !early || !last) return 3;
    *event = *term = *early = false;
    const int rc = advance(m, t, dt);
    *last = m ? m->time : t;
    return rc;
}
EVOHIL_API int fmi3Terminate(evohil* m) { return terminate(m); }
EVOHIL_API int fmi3Reset(evohil* m) { return evohil_reset(m) ? 3 : 0; }
EVOHIL_API void fmi3FreeInstance(evohil* m) { evohil_destroy(m); }
EVOHIL_API int fmi3SetDebugLogging(evohil* m, bool, size_t, const char* const*) { return m ? 0 : 3; }
EVOHIL_API int fmi3GetFloat64(evohil* m, const uint32_t* r, size_t n, double* v, size_t nv) {
    return n == nv ? get_reals(m, r, n, v) : 3;
}
EVOHIL_API int fmi3SetFloat64(evohil* m, const uint32_t* r, size_t n, const double* v, size_t nv) {
    return n == nv ? set_reals(m, r, n, v) : 3;
}
#define EVO_FMI3_UNUSED_TYPE(Name, Type) \
EVOHIL_API int fmi3Get##Name(evohil*, const uint32_t*, size_t n, Type*, size_t nv) { return n || nv ? 3 : 0; } \
EVOHIL_API int fmi3Set##Name(evohil*, const uint32_t*, size_t n, const Type*, size_t nv) { return n || nv ? 3 : 0; }
EVO_FMI3_UNUSED_TYPE(Float32, float)
EVO_FMI3_UNUSED_TYPE(Int8, int8_t)
EVO_FMI3_UNUSED_TYPE(UInt8, uint8_t)
EVO_FMI3_UNUSED_TYPE(Int16, int16_t)
EVO_FMI3_UNUSED_TYPE(UInt16, uint16_t)
EVO_FMI3_UNUSED_TYPE(Int32, int32_t)
EVO_FMI3_UNUSED_TYPE(UInt32, uint32_t)
EVO_FMI3_UNUSED_TYPE(Int64, int64_t)
EVO_FMI3_UNUSED_TYPE(UInt64, uint64_t)
EVO_FMI3_UNUSED_TYPE(Boolean, bool)
EVO_FMI3_UNUSED_TYPE(String, CString)
#undef EVO_FMI3_UNUSED_TYPE
EVOHIL_API int fmi3GetBinary(evohil*, const uint32_t*, size_t n, size_t*, const uint8_t**, size_t nv) { return n || nv ? 3 : 0; }
EVOHIL_API int fmi3SetBinary(evohil*, const uint32_t*, size_t n, const size_t*, const uint8_t* const*, size_t nv) { return n || nv ? 3 : 0; }
EVOHIL_API int fmi3GetClock(evohil*, const uint32_t*, size_t n, bool*) { return n ? 3 : 0; }
EVOHIL_API int fmi3SetClock(evohil*, const uint32_t*, size_t n, const bool*) { return n ? 3 : 0; }
EVOHIL_API int fmi3GetFMUState(evohil*, void**) { return 3; }
EVOHIL_API int fmi3SetFMUState(evohil*, void*) { return 3; }
EVOHIL_API int fmi3FreeFMUState(evohil*, void**) { return 3; }
EVOHIL_API int fmi3SerializedFMUStateSize(evohil*, void*, size_t*) { return 3; }
EVOHIL_API int fmi3SerializeFMUState(evohil*, void*, uint8_t*, size_t) { return 3; }
EVOHIL_API int fmi3DeserializeFMUState(evohil*, const uint8_t*, size_t, void**) { return 3; }
EVOHIL_API int fmi3GetDirectionalDerivative(evohil*, const uint32_t*, size_t, const uint32_t*, size_t,
                                            const double*, size_t, double*, size_t) { return 3; }
EVOHIL_API int fmi3GetAdjointDerivative(evohil*, const uint32_t*, size_t, const uint32_t*, size_t,
                                        const double*, size_t, double*, size_t) { return 3; }
EVOHIL_API int fmi3GetNumberOfVariableDependencies(evohil*, uint32_t, size_t*) { return 3; }
EVOHIL_API int fmi3GetVariableDependencies(evohil*, uint32_t, size_t*, uint32_t*, size_t*, int*, size_t) { return 3; }
EVOHIL_API int fmi3EnterConfigurationMode(evohil*) { return 3; }
EVOHIL_API int fmi3ExitConfigurationMode(evohil*) { return 3; }
EVOHIL_API int fmi3EnterEventMode(evohil*) { return 3; }
EVOHIL_API int fmi3EnterStepMode(evohil*) { return 3; }
EVOHIL_API int fmi3EvaluateDiscreteStates(evohil*) { return 3; }
EVOHIL_API int fmi3UpdateDiscreteStates(evohil*, bool*, bool*, bool*, bool*, bool*, double*) { return 3; }
EVOHIL_API int fmi3GetIntervalDecimal(evohil*, const uint32_t*, size_t, double*, int*) { return 3; }
EVOHIL_API int fmi3GetIntervalFraction(evohil*, const uint32_t*, size_t, uint64_t*, uint64_t*, int*) { return 3; }
EVOHIL_API int fmi3GetShiftDecimal(evohil*, const uint32_t*, size_t, double*) { return 3; }
EVOHIL_API int fmi3GetShiftFraction(evohil*, const uint32_t*, size_t, uint64_t*, uint64_t*) { return 3; }
EVOHIL_API int fmi3SetIntervalDecimal(evohil*, const uint32_t*, size_t, const double*) { return 3; }
EVOHIL_API int fmi3SetIntervalFraction(evohil*, const uint32_t*, size_t, const uint64_t*, const uint64_t*) { return 3; }
EVOHIL_API int fmi3SetShiftDecimal(evohil*, const uint32_t*, size_t, const double*) { return 3; }
EVOHIL_API int fmi3SetShiftFraction(evohil*, const uint32_t*, size_t, const uint64_t*, const uint64_t*) { return 3; }
EVOHIL_API int fmi3GetOutputDerivatives(evohil*, const uint32_t*, size_t, const int32_t*, double*, size_t) { return 3; }
}
