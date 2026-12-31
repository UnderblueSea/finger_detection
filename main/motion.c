#include "motion.h"

typedef struct {
    motion_point_t low;
    motion_point_t high;
} extrema_t;

static void update_extrema(extrema_t *range, motion_point_t point)
{
    // Prefer the most recent anchor on a plateau.
    if (point.ohms <= range->low.ohms) {
        range->low = point;
    }
    if (point.ohms >= range->high.ohms) {
        range->high = point;
    }
}

bool motion_config_valid(motion_config_t config)
{
    return config.trigger_ohm > 0 && config.trigger_ohm <= MAX_TRIGGER_OHM &&
           config.reset_ohm < config.trigger_ohm &&
           config.window_ms >= MIN_WINDOW_MS && config.window_ms <= MAX_WINDOW_MS;
}

void motion_reset_window(motion_detector_t *detector)
{
    detector->head = 0;
    detector->count = 0;
    detector->event_anchor_ms = 0;
    detector->active = MOTION_UNKNOWN;
}

motion_result_t motion_unknown(const motion_detector_t *detector)
{
    return (motion_result_t){
        .motion = MOTION_UNKNOWN,
        .event = MOTION_UNKNOWN,
        .last_action = detector->last_action,
        .last_action_ms = detector->last_action_ms,
    };
}

motion_result_t motion_push(motion_detector_t *detector, int64_t timestamp_ms, int64_t ohms)
{
    if (detector->count) {
        unsigned newest = (detector->head + detector->count - 1) % MOTION_CAPACITY;
        int64_t gap = timestamp_ms - detector->points[newest].timestamp_ms;
        if (gap <= 0 || gap > SAMPLE_GAP_LIMIT_MS) {
            motion_reset_window(detector);
        }
    }
    if (!detector->count) {
        detector->streak_start_ms = timestamp_ms;
    }

    int64_t cutoff = timestamp_ms - detector->config.window_ms;
    while (detector->count &&
           (detector->points[detector->head].timestamp_ms < cutoff ||
            detector->count == MOTION_CAPACITY)) {
        detector->head = (detector->head + 1) % MOTION_CAPACITY;
        --detector->count;
    }

    motion_point_t current = {timestamp_ms, ohms};
    extrema_t all = {current, current};
    extrema_t eligible = {current, current};
    for (unsigned i = 0; i < detector->count; ++i) {
        motion_point_t point = detector->points[(detector->head + i) % MOTION_CAPACITY];
        update_extrema(&all, point);
        if (point.timestamp_ms >= detector->event_anchor_ms) {
            update_extrema(&eligible, point);
        }
    }

    motion_result_t result = motion_unknown(detector);
    result.has_extrema = true;
    result.min_ohm = all.low.ohms;
    result.max_ohm = all.high.ohms;
    if (detector->count) {
        result.has_delta = true;
        result.delta_ohm = ohms - detector->points[detector->head].ohms;
    }

    int64_t bend_ohm = eligible.high.ohms - ohms;
    int64_t extend_ohm = ohms - eligible.low.ohms;
    bool bend = bend_ohm >= detector->config.trigger_ohm &&
                detector->active != MOTION_BEND;
    bool extend = extend_ohm >= detector->config.trigger_ohm &&
                  detector->active != MOTION_EXTEND;
    if (bend && extend) {
        bend = eligible.high.timestamp_ms > eligible.low.timestamp_ms;
        extend = !bend;
    }
    if (bend || extend) {
        detector->active = bend ? MOTION_BEND : MOTION_EXTEND;
        detector->event_anchor_ms = timestamp_ms;
        detector->last_action = detector->active;
        detector->last_action_ms = timestamp_ms;
        result.event = detector->active;
    } else if ((detector->active == MOTION_BEND &&
                all.high.ohms - ohms <= detector->config.reset_ohm) ||
               (detector->active == MOTION_EXTEND &&
                ohms - all.low.ohms <= detector->config.reset_ohm)) {
        detector->active = MOTION_STILL;
    } else if (detector->active == MOTION_UNKNOWN &&
               timestamp_ms - detector->streak_start_ms >= detector->config.window_ms) {
        detector->active = MOTION_STILL;
    }

    unsigned insert = (detector->head + detector->count) % MOTION_CAPACITY;
    detector->points[insert] = current;
    ++detector->count;
    result.motion = detector->active;
    result.last_action = detector->last_action;
    result.last_action_ms = detector->last_action_ms;
    return result;
}

const char *motion_name(motion_t motion)
{
    switch (motion) {
    case MOTION_STILL: return "STILL";
    case MOTION_BEND: return "BEND";
    case MOTION_EXTEND: return "EXTEND";
    case MOTION_UNKNOWN: return "UNKNOWN";
    }
    return "UNKNOWN";
}
