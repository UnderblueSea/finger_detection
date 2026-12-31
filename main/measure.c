#include "measure.h"

measurement_status_t divider_resistance(int raw, int mv, int max_mv,
                                       int r_ref, int vcc, int64_t *ohms)
{
    if (raw <= 0) {
        return MEAS_ADC_LOW;
    }
    if (raw >= ADC_12BIT_MAX) {
        return MEAS_ADC_HIGH;
    }
    if (mv < 0 || mv > max_mv) {
        return MEAS_ADC_RANGE;
    }
    if (mv == 0) {
        return MEAS_ADC_LOW;
    }
    if (r_ref <= 0 || vcc <= mv) {
        return MEAS_DIVIDER;
    }

    int denominator = vcc - mv;
    *ohms = ((int64_t)r_ref * mv + denominator / 2) / denominator;
    return MEAS_OK;
}

bool median_push(median_t *median, int64_t ohms, int64_t *filtered)
{
    median->values[median->next] = ohms;
    median->next = (median->next + 1) % MEDIAN_POINTS;
    if (median->count < MEDIAN_POINTS) {
        ++median->count;
        if (median->count < MEDIAN_POINTS) {
            return false;
        }
    }

    int64_t sorted[MEDIAN_POINTS];
    for (unsigned i = 0; i < MEDIAN_POINTS; ++i) {
        unsigned j = i;
        while (j > 0 && sorted[j - 1] > median->values[i]) {
            sorted[j] = sorted[j - 1];
            --j;
        }
        sorted[j] = median->values[i];
    }
    *filtered = sorted[MEDIAN_POINTS / 2];
    return true;
}

const char *measurement_status_name(measurement_status_t status)
{
    switch (status) {
    case MEAS_OK: return "OK";
    case MEAS_ADC_READ: return "ADC_READ";
    case MEAS_ADC_CAL: return "ADC_CAL";
    case MEAS_ADC_LOW: return "ADC_LOW";
    case MEAS_ADC_HIGH: return "ADC_HIGH";
    case MEAS_ADC_RANGE: return "ADC_RANGE";
    case MEAS_DIVIDER: return "DIVIDER";
    }
    return "ADC_READ";
}
