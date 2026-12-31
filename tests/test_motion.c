#include "measure.h"
#include "motion.h"

#include <assert.h>
#include <stdio.h>

static motion_detector_t detector;
static median_t median;
static int64_t now;
static unsigned events;

static void start(void)
{
    detector = (motion_detector_t){
        .config = { .trigger_ohm = 50000, .reset_ohm = 20000, .window_ms = 1000 },
    };
    median = (median_t){0};
    now = 0;
    events = 0;
}

static motion_result_t sample(int64_t ohms)
{
    int64_t filtered;
    now += SAMPLE_PERIOD_MS;
    motion_result_t result = median_push(&median, ohms, &filtered)
        ? motion_push(&detector, now, filtered) : motion_unknown(&detector);
    if (result.event != MOTION_UNKNOWN) {
        ++events;
    }
    return result;
}

static motion_result_t hold(int64_t ohms, unsigned samples)
{
    motion_result_t result = {0};
    for (unsigned i = 0; i < samples; ++i) {
        result = sample(ohms);
    }
    return result;
}

static void conversion_and_median(void)
{
    int64_t output;
    assert(divider_resistance(1700, 825, 1600, 1500000, 3300, &output) == MEAS_OK);
    assert(output == 500000);
    assert(divider_resistance(2700, 1320, 1600, 1500000, 3300, &output) == MEAS_OK);
    assert(output == 1000000);
    assert(divider_resistance(2700, 1320, 1600, 1400000, 3300, &output) == MEAS_OK);
    assert(output == 933333);
    assert(divider_resistance(4095, 1866, 1600, 1500000, 3300, &output) == MEAS_ADC_HIGH);
    assert(divider_resistance(0, 0, 1600, 1500000, 3300, &output) == MEAS_ADC_LOW);
    assert(divider_resistance(3900, 1601, 1600, 1500000, 3300, &output) == MEAS_ADC_RANGE);
    assert(divider_resistance(3000, 2900, 2900, 1500000, 2900, &output) == MEAS_DIVIDER);
    assert(divider_resistance(3000, 1601, 2900, 1500000, 3300, &output) == MEAS_OK);

    median_t filter = {0};
    assert(!median_push(&filter, 7, &output));
    assert(!median_push(&filter, 1, &output));
    assert(!median_push(&filter, 3, &output));
    assert(!median_push(&filter, 9, &output));
    assert(median_push(&filter, 500, &output) && output == 7);
    assert(median_push(&filter, 2, &output) && output == 3);
}

static void still_and_small_signal(void)
{
    start();
    motion_result_t result = hold(800000, 4);
    assert(result.motion == MOTION_UNKNOWN && result.last_action == MOTION_UNKNOWN);
    assert(hold(800000, 50).motion == MOTION_UNKNOWN);
    result = sample(800000);
    assert(result.motion == MOTION_STILL && result.last_action == MOTION_UNKNOWN);
    for (unsigned i = 0; i < 6; ++i) {
        hold(750001, 12);
        result = hold(800000, 12);
    }
    assert(result.motion == MOTION_STILL && result.last_action == MOTION_UNKNOWN);
    assert(events == 0);
}

static void isolated_directions_and_hold(void)
{
    start();
    hold(550000, 8);
    hold(500000, 2);
    motion_result_t result = sample(500000);
    assert(result.event == MOTION_BEND && result.motion == MOTION_BEND);
    assert(result.last_action == MOTION_BEND && result.last_action_ms == now);
    assert(now < 1000 && result.delta_ohm == -50000);
    result = hold(500000, 80);
    assert(events == 1 && result.motion == MOTION_STILL && result.last_action == MOTION_BEND);
    hold(550000, 2);
    result = sample(550000);
    assert(result.event == MOTION_EXTEND && result.last_action == MOTION_EXTEND);
    result = hold(550000, 80);
    assert(events == 2 && result.motion == MOTION_STILL && result.last_action == MOTION_EXTEND);
}

static void fast_reversal(void)
{
    start();
    hold(700000, 12);
    assert(hold(630000, 3).event == MOTION_BEND);
    hold(630000, 3);
    motion_result_t reversed = hold(700000, 3);
    assert(reversed.event == MOTION_EXTEND);
    assert(reversed.delta_ohm == 0 && reversed.min_ohm == 630000 && reversed.max_ohm == 700000);
    assert(hold(630000, 3).event == MOTION_BEND);
    assert(hold(700000, 3).event == MOTION_EXTEND && events == 4);
    hold(700000, 70);
    assert(events == 4);
}

static void continued_action_and_rearm(void)
{
    start();
    hold(900000, 55);
    assert(hold(830000, 3).event == MOTION_BEND);
    for (unsigned i = 0; i < 60; ++i) {
        sample(830000 - 2500 * i);
    }
    assert(events == 1 && detector.active == MOTION_BEND);
    hold(680000, 60);
    assert(detector.active == MOTION_STILL);
    assert(hold(630000, 3).event == MOTION_BEND && events == 2);
}

static void window_invalid_and_parameter_changes(void)
{
    start();
    for (unsigned i = 0; i < 160; ++i) {
        sample(900000 - 500 * i);
    }
    assert(events == 0 && detector.active == MOTION_STILL);
    assert(hold(740000, 3).event == MOTION_BEND);
    motion_reset_window(&detector);
    median = (median_t){0}; // Same invalid-frame reset used by the ADC task.
    motion_result_t result = hold(900000, 5);
    assert(result.motion == MOTION_UNKNOWN && result.last_action == MOTION_BEND && events == 1);

    now += 80; // Missing measurements cannot generate an event against the old window.
    result = motion_push(&detector, now, 600000);
    assert(result.motion == MOTION_UNKNOWN && !result.has_delta && result.last_action == MOTION_BEND);

    assert(motion_config_valid((motion_config_t){75000, 30000, 600}));
    assert(!motion_config_valid((motion_config_t){50000, 50000, 1000}));
    assert(!motion_config_valid((motion_config_t){50000, 20000, 3001}));
    motion_reset_window(&detector);
    detector.config = (motion_config_t){75000, 30000, 600};
    median = (median_t){0};
    hold(600000, 40);
    assert(hold(650000, 5).motion == MOTION_STILL && events == 1);
    assert(hold(675000, 3).event == MOTION_EXTEND && events == 2);
}

static void jitter_and_window_edges(void)
{
    start();
    motion_result_t result = {0};
    for (int64_t time = 10; time < 990; time += 21) {
        result = motion_push(&detector, time, 600000);
    }
    assert(result.motion == MOTION_UNKNOWN);
    result = motion_push(&detector, 1015, 600000);
    assert(result.motion == MOTION_STILL);
    result = motion_push(&detector, 1033, 550000);
    assert(result.event == MOTION_BEND && result.delta_ohm == -50000);
}

int main(void)
{
    conversion_and_median();
    puts("OK ADC bounds, two divider references (calculated), median");
    still_and_small_signal();
    puts("OK startup, still, subthreshold");
    isolated_directions_and_hold();
    puts("OK exact threshold, early bend/extend, held pose");
    fast_reversal();
    puts("OK fast reversals, local extrema with zero endpoint delta");
    continued_action_and_rearm();
    puts("OK continuous motion deduplication and rearm");
    window_invalid_and_parameter_changes();
    puts("OK slow drift, rolling window, invalid gap, parameters");
    jitter_and_window_edges();
    puts("OK jitter and time-window boundaries");
    return 0;
}
