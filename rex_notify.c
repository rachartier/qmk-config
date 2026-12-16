#include QMK_KEYBOARD_H
#include <lib/lib8tion/lib8tion.h>

#define REX_NOTIFY_VIA_CHANNEL  id_custom_channel
#define REX_NOTIFY_VIA_VALUE_ID 0x01

#define REX_NOTIFY_LED_COL 11

#define REX_NOTIFY_COLOR_R         255
#define REX_NOTIFY_COLOR_G         15
#define REX_NOTIFY_COLOR_B         0
#define REX_NOTIFY_PERIOD_MS       1900UL
#define REX_NOTIFY_ROW_DELAY_MS    35UL
#define REX_NOTIFY_SWELL_RISE_MS   420UL
#define REX_NOTIFY_SWELL_HOLD_MS   90UL
#define REX_NOTIFY_BREATH_INHALE   102U
#define REX_NOTIFY_BREATH_HOLD     136U
#define REX_NOTIFY_BREATH_EXHALE   246U
#define REX_NOTIFY_MIN_LEVEL       35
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

// CIE 1931 lightness-to-luminance curve so linear level steps look perceptually even on LEDs.
static const uint8_t rex_notify_cie1931[256] PROGMEM = {
      0,   0,   0,   0,   0,   1,   1,   1,   1,   1,   1,   1,   1,   1,   2,   2,
      2,   2,   2,   2,   2,   2,   2,   3,   3,   3,   3,   3,   3,   3,   3,   4,
      4,   4,   4,   4,   4,   5,   5,   5,   5,   5,   6,   6,   6,   6,   6,   7,
      7,   7,   7,   8,   8,   8,   8,   9,   9,   9,  10,  10,  10,  10,  11,  11,
     11,  12,  12,  12,  13,  13,  13,  14,  14,  15,  15,  15,  16,  16,  17,  17,
     17,  18,  18,  19,  19,  20,  20,  21,  21,  22,  22,  23,  23,  24,  24,  25,
     25,  26,  26,  27,  28,  28,  29,  29,  30,  31,  31,  32,  32,  33,  34,  34,
     35,  36,  37,  37,  38,  39,  39,  40,  41,  42,  43,  43,  44,  45,  46,  47,
     47,  48,  49,  50,  51,  52,  53,  54,  54,  55,  56,  57,  58,  59,  60,  61,
     62,  63,  64,  65,  66,  67,  68,  70,  71,  72,  73,  74,  75,  76,  77,  79,
     80,  81,  82,  83,  85,  86,  87,  88,  90,  91,  92,  94,  95,  96,  98,  99,
    100, 102, 103, 105, 106, 108, 109, 110, 112, 113, 115, 116, 118, 120, 121, 123,
    124, 126, 128, 129, 131, 132, 134, 136, 138, 139, 141, 143, 145, 146, 148, 150,
    152, 154, 155, 157, 159, 161, 163, 165, 167, 169, 171, 173, 175, 177, 179, 181,
    183, 185, 187, 189, 191, 193, 196, 198, 200, 202, 204, 207, 209, 211, 214, 216,
    218, 220, 223, 225, 228, 230, 232, 235, 237, 240, 242, 245, 247, 250, 252, 255,
};

static uint8_t rex_notify_ease_in_out_sine(uint8_t t) {
    return sin8((uint8_t)(192U + (t >> 1)));
}

static uint8_t rex_notify_breath_asym(uint8_t phase) {
    if (phase < REX_NOTIFY_BREATH_INHALE) {
        return rex_notify_ease_in_out_sine((uint8_t)(((uint16_t)phase * 255U) / REX_NOTIFY_BREATH_INHALE));
    }
    if (phase < REX_NOTIFY_BREATH_HOLD) {
        return 255;
    }
    if (phase < REX_NOTIFY_BREATH_EXHALE) {
        uint8_t u = (uint8_t)(((uint16_t)(phase - REX_NOTIFY_BREATH_HOLD) * 255U) /
                              (REX_NOTIFY_BREATH_EXHALE - REX_NOTIFY_BREATH_HOLD));
        return (uint8_t)(255U - rex_notify_ease_in_out_sine(u));
    }
    return 0;
}

static void rex_notify_row_color(uint8_t row, uint8_t *r, uint8_t *g, uint8_t *b) {
    uint32_t elapsed   = timer_elapsed32(rex_notify_start);
    uint32_t row_delay = (uint32_t)row * REX_NOTIFY_ROW_DELAY_MS;
    uint8_t  level     = 0;

    if (elapsed > row_delay) {
        uint32_t t = elapsed - row_delay;
        if (t < REX_NOTIFY_SWELL_RISE_MS) {
            uint8_t u = (uint8_t)((t * 255UL) / REX_NOTIFY_SWELL_RISE_MS);
            level     = rex_notify_ease_in_out_sine(u);
        } else if (t < REX_NOTIFY_SWELL_RISE_MS + REX_NOTIFY_SWELL_HOLD_MS) {
            level = 255;
        } else {
            // Start the steady cycle at the exhale boundary so the swell hands off seamlessly.
            uint32_t after = t - (REX_NOTIFY_SWELL_RISE_MS + REX_NOTIFY_SWELL_HOLD_MS);
            uint8_t  phase = (uint8_t)(REX_NOTIFY_BREATH_HOLD +
                                       (((after % REX_NOTIFY_PERIOD_MS) * 256UL) / REX_NOTIFY_PERIOD_MS));
            uint8_t  wave  = rex_notify_breath_asym(phase);
            level          = REX_NOTIFY_MIN_LEVEL + scale8(wave, 255 - REX_NOTIFY_MIN_LEVEL);
        }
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

    uint8_t gamma_level = pgm_read_byte(&rex_notify_cie1931[level]);
    *r                  = scale8(rex_notify_r, gamma_level);
    *g                  = scale8(rex_notify_g, gamma_level);
    *b                  = scale8(rex_notify_b, gamma_level);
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
