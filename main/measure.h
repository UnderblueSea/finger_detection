#pragma once

#include <stdbool.h>
#include <stdint.h>

#define MEDIAN_POINTS 5
#define ADC_12BIT_MAX 4095

typedef enum {
    MEAS_OK,
    MEAS_ADC_READ,
    MEAS_ADC_CAL,
    MEAS_ADC_LOW,
    MEAS_ADC_HIGH,
    MEAS_ADC_RANGE,
    MEAS_DIVIDER,
} measurement_status_t;

typedef struct {
    int64_t values[MEDIAN_POINTS];
    unsigned next;
    unsigned count;
} median_t;

measurement_status_t divider_resistance(int raw, int mv, int max_mv,
                                       int r_ref, int vcc, int64_t *ohms);
bool median_push(median_t *median, int64_t ohms, int64_t *filtered);
const char *measurement_status_name(measurement_status_t status);
