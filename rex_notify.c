#include QMK_KEYBOARD_H
#include <lib/lib8tion/lib8tion.h>

#define REX_NOTIFY_VIA_CHANNEL  id_custom_channel
#define REX_NOTIFY_VIA_VALUE_ID 0x01

#define REX_NOTIFY_LED_COL 11

#define REX_NOTIFY_COLOR_R         255
#define REX_NOTIFY_COLOR_G         15
#define REX_NOTIFY_COLOR_B         0
#define REX_NOTIFY_PERIOD_MS       2200UL
#define REX_NOTIFY_ROW_PHASE_STEP  22
#define REX_NOTIFY_MIN_LEVEL       35
#define REX_NOTIFY_FADE_IN_MS      250UL
#define REX_NOTIFY_FADE_OUT_MS     250UL
#define REX_NOTIFY_DIM_AFTER_MS    (3UL * 60UL * 1000UL)
#define REX_NOTIFY_DIM_SCALE       90
#define REX_NOTIFY_TIMEOUT_MS      (15UL * 60UL * 1000UL)

static bool     rex_notify_active        = false;
static bool     rex_notify_fading        = false;
static uint32_t rex_notify_start         = 0;
static uint32_t rex_notify_activity_time = 0;
static uint32_t rex_notify_fade_start    = 0;
static uint8_t  rex_notify_r             = REX_NOTIFY_COLOR_R;
static uint8_t  rex_notify_g             = REX_NOTIFY_COLOR_G;
static uint8_t  rex_notify_b             = REX_NOTIFY_COLOR_B;

static void rex_notify_deactivate(void) {
    rex_notify_active     = false;
    rex_notify_fading     = true;
    rex_notify_fade_start = timer_read32();
}

static bool rex_notify_is_visible(void) {
    if (rex_notify_active) {
        if (timer_elapsed32(rex_notify_activity_time) >= REX_NOTIFY_TIMEOUT_MS) {
            rex_notify_deactivate();
        }
    }
    if (rex_notify_fading) {
        if (timer_elapsed32(rex_notify_fade_start) >= REX_NOTIFY_FADE_OUT_MS) {
            rex_notify_fading = false;
        }
    }
    return rex_notify_active || rex_notify_fading;
}

void via_custom_value_command_kb(uint8_t *data, uint8_t length) {
    uint8_t *command_id = &(data[0]);
    uint8_t *channel_id = &(data[1]);
    uint8_t *value_id   = &(data[2]);
    uint8_t *value_data = &(data[3]);

    if (length < 4 || *channel_id != REX_NOTIFY_VIA_CHANNEL || *value_id != REX_NOTIFY_VIA_VALUE_ID) {
        *command_id = id_unhandled;
        return;
    }

    switch (*command_id) {
        case id_custom_set_value: {
            bool enable = (value_data[0] != 0);
            if (length >= 7 && (value_data[1] | value_data[2] | value_data[3])) {
                rex_notify_r = value_data[1];
                rex_notify_g = value_data[2];
                rex_notify_b = value_data[3];
            }
            if (enable) {
                uint32_t now = timer_read32();
                if (!rex_notify_active) {
                    rex_notify_start = now;
                }
                rex_notify_activity_time = now;
                rex_notify_active        = true;
                rex_notify_fading        = false;
            } else if (rex_notify_active) {
                rex_notify_deactivate();
            }
            break;
        }
        case id_custom_get_value:
            value_data[0] = rex_notify_active ? 1 : 0;
            break;
        case id_custom_save:
            break;
        default:
            *command_id = id_unhandled;
            break;
    }
}

bool process_record_kb(uint16_t keycode, keyrecord_t *record) {
    if (keycode == KC_ESC && record->event.pressed && rex_notify_active) {
        rex_notify_deactivate();
    }
    return process_record_user(keycode, record);
}

static int8_t rex_notify_led_row(uint8_t led) {
    for (uint8_t row = 0; row < MATRIX_ROWS; row++) {
        uint8_t target = g_led_config.matrix_co[row][REX_NOTIFY_LED_COL];
        if (target != NO_LED && led == target) {
            return (int8_t)row;
        }
    }
    return -1;
}

static void rex_notify_row_color(uint8_t row, uint8_t *r, uint8_t *g, uint8_t *b) {
    uint32_t elapsed   = timer_elapsed32(rex_notify_start);
    uint8_t  phase     = (uint8_t)(((elapsed % REX_NOTIFY_PERIOD_MS) * 256UL) / REX_NOTIFY_PERIOD_MS);
    // Offset by a quarter cycle so the wave starts low; per-row lag creates a gentle downward ripple.
    uint8_t  row_phase = (uint8_t)(phase - 64 - row * REX_NOTIFY_ROW_PHASE_STEP);
    uint8_t  wave      = sin8(row_phase);
    uint8_t  level     = REX_NOTIFY_MIN_LEVEL + scale8(wave, 255 - REX_NOTIFY_MIN_LEVEL);

    if (elapsed < REX_NOTIFY_FADE_IN_MS) {
        uint8_t fade_in = (uint8_t)((elapsed * 255UL) / REX_NOTIFY_FADE_IN_MS);
        level           = scale8(level, fade_in);
    }
    if (timer_elapsed32(rex_notify_activity_time) >= REX_NOTIFY_DIM_AFTER_MS) {
        level = scale8(level, REX_NOTIFY_DIM_SCALE);
    }
    if (rex_notify_fading) {
        uint32_t fade_elapsed = timer_elapsed32(rex_notify_fade_start);
        uint8_t  fade_out     = fade_elapsed >= REX_NOTIFY_FADE_OUT_MS
                                    ? 0
                                    : (uint8_t)(255UL - (fade_elapsed * 255UL) / REX_NOTIFY_FADE_OUT_MS);
        level                 = scale8(level, fade_out);
    }

    *r = scale8(rex_notify_r, level);
    *g = scale8(rex_notify_g, level);
    *b = scale8(rex_notify_b, level);
}

bool rex_notify_get_led_color(uint8_t led, uint8_t *r, uint8_t *g, uint8_t *b) {
    if (!rex_notify_is_visible()) {
        return false;
    }

    int8_t row = rex_notify_led_row(led);
    if (row < 0) {
        return false;
    }

    rex_notify_row_color((uint8_t)row, r, g, b);
    return true;
}

bool rgb_matrix_indicators_advanced_kb(uint8_t led_min, uint8_t led_max) {
    bool result = rgb_matrix_indicators_advanced_user(led_min, led_max);
    // PRESS_GLOW renders notify LEDs in-order so Led_Flash_Busy resets cleanly at the last LED.
    if (rgb_matrix_get_mode() == RGB_MATRIX_CUSTOM_PRESS_GLOW || !rex_notify_is_visible()) {
        return result;
    }

    for (uint8_t row = 0; row < MATRIX_ROWS; row++) {
        uint8_t target = g_led_config.matrix_co[row][REX_NOTIFY_LED_COL];
        if (target != NO_LED) {
            uint8_t r, g, b;
            rex_notify_row_color(row, &r, &g, &b);
            RGB_MATRIX_INDICATOR_SET_COLOR(target, r, g, b);
        }
    }
    return result;
}
