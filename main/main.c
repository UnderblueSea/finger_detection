#include <inttypes.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "driver/usb_serial_jtag.h"
#include "esp_adc/adc_cali.h"
#include "esp_adc/adc_cali_scheme.h"
#include "esp_adc/adc_oneshot.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"

#include "measure.h"
#include "motion.h"

#if CONFIG_HYDROGEL_ATTEN_12
#define ADC_ATTEN ADC_ATTEN_DB_12
#define ATTEN_DB 12
#define ADC_MAX_MV 2900
#else
#define ADC_ATTEN ADC_ATTEN_DB_6
#define ATTEN_DB 6
#define ADC_MAX_MV 1600
#endif

static const char *TAG = "hydrogel";
static const char CSV_HEADER[] =
    "timestamp_ms,adc_mv,resistance_raw_ohm,resistance_filtered_ohm,delta_1s_ohm,"
    "motion,event,last_action,valid,adc_raw,reason,seq,window_min_ohm,window_max_ohm,"
    "last_action_ms,window_ms,trigger_ohm,reset_ohm,config_seq\r\n";

typedef struct {
    motion_config_t motion;
    uint32_t revision;
} config_t;

typedef struct {
    int64_t timestamp_ms;
    uint64_t seq;
    int raw;
    int mv;
    int64_t resistance;
    int64_t filtered;
    bool has_filtered;
    measurement_status_t status;
    motion_result_t result;
    config_t config;
} sample_t;

static const config_t DEFAULT_CONFIG = {
    .motion = {.trigger_ohm = 50000, .reset_ohm = 20000, .window_ms = 1000},
};
static adc_oneshot_unit_handle_t adc;
static adc_channel_t channel;
static adc_cali_handle_t calibration;
static QueueHandle_t sample_queue;
static QueueHandle_t config_queue;

static void init_adc(void)
{
    adc_unit_t unit;
    ESP_ERROR_CHECK(adc_oneshot_io_to_channel(CONFIG_HYDROGEL_GPIO, &unit, &channel));
    ESP_ERROR_CHECK(unit == ADC_UNIT_1 ? ESP_OK : ESP_ERR_INVALID_ARG);
    adc_oneshot_unit_init_cfg_t unit_config = {
        .unit_id = unit, .ulp_mode = ADC_ULP_MODE_DISABLE,
    };
    ESP_ERROR_CHECK(adc_oneshot_new_unit(&unit_config, &adc));
    adc_oneshot_chan_cfg_t channel_config = {
        .atten = ADC_ATTEN, .bitwidth = ADC_BITWIDTH_12,
    };
    ESP_ERROR_CHECK(adc_oneshot_config_channel(adc, channel, &channel_config));
    adc_cali_curve_fitting_config_t calibration_config = {
        .unit_id = unit, .chan = channel, .atten = ADC_ATTEN, .bitwidth = ADC_BITWIDTH_12,
    };
    esp_err_t error = adc_cali_create_scheme_curve_fitting(&calibration_config, &calibration);
    if (error != ESP_OK) {
        calibration = NULL;
        ESP_LOGE(TAG, "ADC curve-fitting calibration: %s", esp_err_to_name(error));
    }
}

static measurement_status_t read_measurement(sample_t *sample)
{
    int raw;
    if (adc_oneshot_read(adc, channel, &raw) != ESP_OK) {
        return MEAS_ADC_READ;
    }
    sample->raw = raw;
    int mv;
    if (!calibration || adc_cali_raw_to_voltage(calibration, raw, &mv) != ESP_OK) {
        return MEAS_ADC_CAL;
    }
    sample->mv = mv;
    return divider_resistance(raw, mv, ADC_MAX_MV, CONFIG_HYDROGEL_REF_OHM,
                              CONFIG_HYDROGEL_VCC_MV, &sample->resistance);
}

static void sample_task(void *unused)
{
    static motion_detector_t detector;
    config_t config = DEFAULT_CONFIG;
    detector.config = config.motion;
    median_t median = {0};
    uint64_t sequence = 0;
    int64_t previous_ms = -1;

    for (;;) {
        ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
        int64_t timestamp_ms = esp_timer_get_time() / 1000;
        if (xQueueReceive(config_queue, &config, 0) == pdTRUE) {
            detector.config = config.motion;
            motion_reset_window(&detector);
        }
        if (previous_ms >= 0 && timestamp_ms - previous_ms > SAMPLE_GAP_LIMIT_MS) {
            median = (median_t){0};
            motion_reset_window(&detector);
        }
        previous_ms = timestamp_ms;

        sample_t sample = {
            .timestamp_ms = timestamp_ms, .seq = ++sequence, .raw = -1, .mv = -1,
            .config = config,
        };
        sample.status = read_measurement(&sample);
        if (sample.status != MEAS_OK) {
            median = (median_t){0};
            motion_reset_window(&detector);
        } else {
            sample.has_filtered = median_push(&median, sample.resistance, &sample.filtered);
        }
        sample.result = sample.has_filtered ? motion_push(&detector, timestamp_ms, sample.filtered)
                                            : motion_unknown(&detector);
        // Telemetry can be lost under USB backpressure. The detector keeps sampling.
        xQueueSend(sample_queue, &sample, 0);
    }
}

static void sample_tick(void *task)
{
    xTaskNotifyGive((TaskHandle_t)task);
}

static const char *csv_number(char *text, size_t size, bool has_value, int64_t value)
{
    if (!has_value) {
        return "";
    }
    snprintf(text, size, "%" PRId64, value);
    return text;
}

#define CSV_NUMBER(buffer, has_value, value) csv_number(buffer, sizeof(buffer), has_value, value)

static void send_sample(const sample_t *sample)
{
    char mv[24], raw[24], ohms[24], filtered[24], delta[24], low[24], high[24], action_ms[24];
    char line[320];
    const motion_result_t *result = &sample->result;
    bool valid = sample->status == MEAS_OK;
    int size = snprintf(line, sizeof(line),
        "%" PRId64 ",%s,%s,%s,%s,%s,%s,%s,%d,%s,%s,%" PRIu64 ",%s,%s,%s,"
        "%" PRIu32 ",%" PRIu32 ",%" PRIu32 ",%" PRIu32 "\r\n",
        sample->timestamp_ms, CSV_NUMBER(mv, sample->mv >= 0, sample->mv),
        CSV_NUMBER(ohms, valid, sample->resistance),
        CSV_NUMBER(filtered, sample->has_filtered, sample->filtered),
        CSV_NUMBER(delta, result->has_delta, result->delta_ohm),
        motion_name(result->motion),
        result->event == MOTION_UNKNOWN ? "NONE" : motion_name(result->event),
        motion_name(result->last_action), valid, CSV_NUMBER(raw, sample->raw >= 0, sample->raw),
        measurement_status_name(sample->status), sample->seq,
        CSV_NUMBER(low, result->has_extrema, result->min_ohm),
        CSV_NUMBER(high, result->has_extrema, result->max_ohm),
        CSV_NUMBER(action_ms, result->last_action != MOTION_UNKNOWN, result->last_action_ms),
        sample->config.motion.window_ms, sample->config.motion.trigger_ohm,
        sample->config.motion.reset_ohm, sample->config.revision);
    if (size > 0 && size < sizeof(line)) {
        usb_serial_jtag_write_bytes(line, (size_t)size, 0);
    }
}

static bool parse_uint(const char *text, uint32_t *value)
{
    if (!text || !*text) {
        return false;
    }
    uint32_t parsed = 0;
    for (; *text; ++text) {
        unsigned digit = (unsigned)(*text - '0');
        if (digit > 9 || parsed > (UINT32_MAX - digit) / 10) {
            return false;
        }
        parsed = parsed * 10 + digit;
    }
    *value = parsed;
    return true;
}

static void handle_command(char *line, config_t *config, char *reply, size_t size)
{
    char *cursor = line;
    const char *command = strsep(&cursor, ",");
    uint32_t id = 0;
    bool valid_id = parse_uint(strsep(&cursor, ","), &id);
    if (!valid_id || (strcmp(command, "GET") != 0 && strcmp(command, "SET") != 0)) {
        snprintf(reply, size, "#ERROR,%" PRIu32 ",BAD_COMMAND\r\n", id);
        return;
    }
    if (strcmp(command, "SET") == 0) {
        motion_config_t next;
        if (!parse_uint(strsep(&cursor, ","), &next.trigger_ohm) ||
            !parse_uint(strsep(&cursor, ","), &next.reset_ohm) ||
            !parse_uint(strsep(&cursor, ","), &next.window_ms) || cursor ||
            !motion_config_valid(next)) {
            snprintf(reply, size, "#ERROR,%" PRIu32 ",BAD_CONFIG\r\n", id);
            return;
        }
        if (next.trigger_ohm != config->motion.trigger_ohm ||
            next.reset_ohm != config->motion.reset_ohm ||
            next.window_ms != config->motion.window_ms) {
            config->motion = next;
            ++config->revision;
            xQueueOverwrite(config_queue, config);
        }
    } else if (cursor) {
        snprintf(reply, size, "#ERROR,%" PRIu32 ",BAD_COMMAND\r\n", id);
        return;
    }

    snprintf(reply, size,
        "#CONFIG,%" PRIu32 ",%" PRIu32 ",%" PRIu32 ",%" PRIu32 ",%" PRIu32 ",%d,%d,%d,%d\r\n",
        id, config->motion.trigger_ohm, config->motion.reset_ohm, config->motion.window_ms,
        config->revision, CONFIG_HYDROGEL_GPIO, CONFIG_HYDROGEL_REF_OHM,
        CONFIG_HYDROGEL_VCC_MV, ATTEN_DB);
}

static void transport_task(void *unused)
{
    config_t config = DEFAULT_CONFIG;
    char command[80], reply[128] = {0};
    size_t used = 0;
    bool oversized = false;
    usb_serial_jtag_write_bytes(CSV_HEADER, sizeof(CSV_HEADER) - 1, 0);

    for (;;) {
        char byte;
        for (unsigned i = 0; i < sizeof(command) && !reply[0] &&
             usb_serial_jtag_read_bytes(&byte, 1, 0) == 1; ++i) {
            if (byte == '\n') {
                if (oversized) {
                    snprintf(reply, sizeof(reply), "#ERROR,0,BAD_COMMAND\r\n");
                } else if (used) {
                    command[used] = '\0';
                    handle_command(command, &config, reply, sizeof(reply));
                }
                used = 0;
                oversized = false;
            } else if (byte != '\r') {
                if (used < sizeof(command) - 1 && byte != '\0') {
                    command[used++] = byte;
                } else {
                    oversized = true;
                }
            }
        }
        if (reply[0] && usb_serial_jtag_write_bytes(reply, strlen(reply), 0) > 0) {
            reply[0] = '\0';
        }

        sample_t sample;
        for (unsigned i = 0; i < 8 && !reply[0] &&
             xQueueReceive(sample_queue, &sample, 0) == pdTRUE; ++i) {
            send_sample(&sample);
        }
        vTaskDelay(pdMS_TO_TICKS(4));
    }
}

void app_main(void)
{
    init_adc();
    sample_queue = xQueueCreate(16, sizeof(sample_t));
    config_queue = xQueueCreate(1, sizeof(config_t));
    ESP_ERROR_CHECK(sample_queue && config_queue ? ESP_OK : ESP_ERR_NO_MEM);

    usb_serial_jtag_driver_config_t usb_config = {.tx_buffer_size = 1024, .rx_buffer_size = 256};
    ESP_ERROR_CHECK(usb_serial_jtag_driver_install(&usb_config));
    TaskHandle_t sampler;
    ESP_ERROR_CHECK(xTaskCreate(sample_task, "hydrogel_adc", 4096, NULL, 6, &sampler) ==
                    pdPASS ? ESP_OK : ESP_ERR_NO_MEM);
    ESP_ERROR_CHECK(xTaskCreate(transport_task, "hydrogel_usb", 4096, NULL, 4, NULL) ==
                    pdPASS ? ESP_OK : ESP_ERR_NO_MEM);

    const esp_timer_create_args_t timer_args = {
        .callback = sample_tick, .arg = sampler, .name = "hydrogel_50hz",
        .skip_unhandled_events = true,
    };
    esp_timer_handle_t timer;
    ESP_ERROR_CHECK(esp_timer_create(&timer_args, &timer));
    vTaskDelay(pdMS_TO_TICKS(100));
    ESP_ERROR_CHECK(esp_timer_start_periodic(timer, SAMPLE_PERIOD_MS * 1000));
}
