#pragma once

#include <stdbool.h>
#include <stdint.h>

#define SAMPLE_PERIOD_MS 20
#define SAMPLE_GAP_LIMIT_MS (3 * SAMPLE_PERIOD_MS)
#define MIN_WINDOW_MS 100
#define MAX_WINDOW_MS 3000
#define MAX_TRIGGER_OHM 5000000
#define MOTION_CAPACITY (MAX_WINDOW_MS / SAMPLE_PERIOD_MS + 5)

typedef enum {
    MOTION_UNKNOWN,
    MOTION_STILL,
    MOTION_BEND,
    MOTION_EXTEND,
} motion_t;

typedef struct {
    uint32_t trigger_ohm;
    uint32_t reset_ohm;
    uint32_t window_ms;
} motion_config_t;

typedef struct {
    int64_t timestamp_ms;
    int64_t ohms;
} motion_point_t;

typedef struct {
    motion_point_t points[MOTION_CAPACITY];
    motion_config_t config;
    unsigned head;
    unsigned count;
    int64_t streak_start_ms;
    int64_t event_anchor_ms;
    int64_t last_action_ms;
    motion_t active;
    motion_t last_action;
} motion_detector_t;

typedef struct {
    bool has_delta;
    bool has_extrema;
    int64_t delta_ohm;
    int64_t min_ohm;
    int64_t max_ohm;
    motion_t motion;
    motion_t event;
    motion_t last_action;
    int64_t last_action_ms;
} motion_result_t;

bool motion_config_valid(motion_config_t config);
void motion_reset_window(motion_detector_t *detector);
motion_result_t motion_unknown(const motion_detector_t *detector);
motion_result_t motion_push(motion_detector_t *detector, int64_t timestamp_ms, int64_t ohms);
const char *motion_name(motion_t motion);
