#include QMK_KEYBOARD_H
#include <lib/lib8tion/lib8tion.h>

#define REX_NOTIFY_VIA_CHANNEL        id_custom_channel
#define REX_NOTIFY_VIA_SLOTS_VALUE_ID 0x02

#define REX_NOTIFY_LED_COL    11
#define REX_NOTIFY_SLOTS      4
#define REX_NOTIFY_JUMP_LAYER 3
#define REX_NOTIFY_ESC_ROW    1
#define REX_NOTIFY_ESC_COL    0

#define REX_NOTIFY_PERIOD_MS     1900UL
#define REX_NOTIFY_ROW_DELAY_MS  35UL
#define REX_NOTIFY_SWELL_RISE_MS 420UL
#define REX_NOTIFY_SWELL_HOLD_MS 90UL
#define REX_NOTIFY_SYNC_BLEND_MS 240UL
#define REX_NOTIFY_BREATH_INHALE 102U
#define REX_NOTIFY_BREATH_HOLD   136U
#define REX_NOTIFY_BREATH_EXHALE 246U
#define REX_NOTIFY_MIN_LEVEL     35
#define REX_NOTIFY_FADE_OUT_MS   250UL
#define REX_NOTIFY_DIM_AFTER_MS  (3UL * 60UL * 1000UL)
#define REX_NOTIFY_DIM_SCALE     90
#define REX_NOTIFY_TIMEOUT_MS    (15UL * 60UL * 1000UL)

_Static_assert(MATRIX_ROWS >= REX_NOTIFY_SLOTS, "Matrix must have at least REX_NOTIFY_SLOTS rows");

typedef struct {
    bool     active;
    bool     fading;
    uint32_t start;
    uint32_t activity_time;
    uint32_t fade_start;
    uint8_t  r;
    uint8_t  g;
    uint8_t  b;
} rex_notify_slot_t;

static rex_notify_slot_t rex_notify_slots[REX_NOTIFY_SLOTS];
static uint32_t          rex_notify_sync_start = 0;

static const uint8_t rex_notify_slot_keycodes[REX_NOTIFY_SLOTS] = {
    KC_F20,
    KC_F21,
    KC_F22,
    KC_F23,
};

static bool rex_notify_any_active(void) {
    for (uint8_t i = 0; i < REX_NOTIFY_SLOTS; i++) {
        if (rex_notify_slots[i].active) {
            return true;
        }
    }
    return false;
}

static void rex_notify_deactivate_slot(uint8_t slot_idx) {
    rex_notify_slot_t *slot = &rex_notify_slots[slot_idx];
    if (!slot->active) {
        return;
    }
    slot->active     = false;
    slot->fading     = true;
    slot->fade_start = timer_read32();
}

static void rex_notify_deactivate_all(void) {
    for (uint8_t i = 0; i < REX_NOTIFY_SLOTS; i++) {
        rex_notify_deactivate_slot(i);
    }
}

static void rex_notify_set_slot(uint8_t slot_idx, uint8_t r, uint8_t g, uint8_t b, uint32_t now) {
    rex_notify_slot_t *slot = &rex_notify_slots[slot_idx];
    if ((r | g | b) == 0) {
        rex_notify_deactivate_slot(slot_idx);
        return;
    }
    if (!rex_notify_any_active()) {
        rex_notify_sync_start = now;
    }
    if (!slot->active) {
        slot->start = now;
    }
    slot->r             = r;
    slot->g             = g;
    slot->b             = b;
    slot->activity_time = now;
    slot->active        = true;
    slot->fading        = false;
}

static bool rex_notify_slot_is_visible(uint8_t slot_idx) {
    rex_notify_slot_t *slot = &rex_notify_slots[slot_idx];
    if (slot->active && timer_elapsed32(slot->activity_time) >= REX_NOTIFY_TIMEOUT_MS) {
        rex_notify_deactivate_slot(slot_idx);
    }
    if (slot->fading && timer_elapsed32(slot->fade_start) >= REX_NOTIFY_FADE_OUT_MS) {
        slot->fading = false;
    }
    return slot->active || slot->fading;
}

static bool rex_notify_any_visible(void) {
    bool visible = false;
    for (uint8_t i = 0; i < REX_NOTIFY_SLOTS; i++) {
        if (rex_notify_slot_is_visible(i)) {
            visible = true;
        }
    }
    return visible;
}

void via_custom_value_command_kb(uint8_t *data, uint8_t length) {
    uint8_t *command_id = &(data[0]);
    uint8_t *channel_id = &(data[1]);
    uint8_t *value_id   = &(data[2]);
    uint8_t *value_data = &(data[3]);

    if (length < 4 || *channel_id != REX_NOTIFY_VIA_CHANNEL || *value_id != REX_NOTIFY_VIA_SLOTS_VALUE_ID) {
        *command_id = id_unhandled;
        return;
    }

    switch (*command_id) {
        case id_custom_set_value: {
            if (length < 3 + REX_NOTIFY_SLOTS * 3) {
                *command_id = id_unhandled;
                return;
            }
            uint32_t now = timer_read32();
            for (uint8_t i = 0; i < REX_NOTIFY_SLOTS; i++) {
                uint8_t offset = (uint8_t)(i * 3U);
                rex_notify_set_slot(i, value_data[offset], value_data[offset + 1U], value_data[offset + 2U], now);
            }
            break;
        }
        case id_custom_get_value: {
            uint8_t mask = 0;
            for (uint8_t i = 0; i < REX_NOTIFY_SLOTS; i++) {
                if (rex_notify_slots[i].active) {
                    mask |= (uint8_t)(1U << i);
                }
            }
            value_data[0] = mask;
            break;
        }
        case id_custom_save:
            break;
        default:
            *command_id = id_unhandled;
            break;
    }
}

bool process_record_kb(uint16_t keycode, keyrecord_t *record) {
    if (record->event.pressed && IS_LAYER_ON(REX_NOTIFY_JUMP_LAYER)) {
        if (record->event.key.col == REX_NOTIFY_LED_COL) {
            uint8_t row = record->event.key.row;
            if (row < REX_NOTIFY_SLOTS && rex_notify_slots[row].active) {
                tap_code(rex_notify_slot_keycodes[row]);
                return false;
            }
        }
        if (record->event.key.row == REX_NOTIFY_ESC_ROW &&
            record->event.key.col == REX_NOTIFY_ESC_COL &&
            rex_notify_any_active()) {
            rex_notify_deactivate_all();
            tap_code(KC_F19);
            return false;
        }
    }
    return process_record_user(keycode, record);
}

static int8_t rex_notify_led_row(uint8_t led) {
    for (uint8_t row = 0; row < REX_NOTIFY_SLOTS; row++) {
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

static uint8_t rex_notify_sync_wave_level(uint8_t row) {
    uint32_t sync_elapsed = timer_elapsed32(rex_notify_sync_start);
    uint32_t row_offset   = (uint32_t)row * REX_NOTIFY_ROW_DELAY_MS;
    uint32_t swell_total  = REX_NOTIFY_SWELL_RISE_MS + REX_NOTIFY_SWELL_HOLD_MS;
    uint32_t after        = sync_elapsed > (swell_total + row_offset)
                                ? sync_elapsed - (swell_total + row_offset)
                                : 0;
    uint8_t  phase        = (uint8_t)(REX_NOTIFY_BREATH_HOLD +
                                      (((after % REX_NOTIFY_PERIOD_MS) * 256UL) / REX_NOTIFY_PERIOD_MS));
    uint8_t  wave         = rex_notify_breath_asym(phase);
    return (uint8_t)(REX_NOTIFY_MIN_LEVEL + scale8(wave, 255 - REX_NOTIFY_MIN_LEVEL));
}

static void rex_notify_row_color(uint8_t row, uint8_t *r, uint8_t *g, uint8_t *b) {
    const rex_notify_slot_t *slot        = &rex_notify_slots[row];
    uint32_t                 elapsed     = timer_elapsed32(slot->start);
    uint32_t                 swell_total = REX_NOTIFY_SWELL_RISE_MS + REX_NOTIFY_SWELL_HOLD_MS;
    uint8_t                  level;

    if (elapsed < REX_NOTIFY_SWELL_RISE_MS) {
        uint8_t u = (uint8_t)((elapsed * 255UL) / REX_NOTIFY_SWELL_RISE_MS);
        level     = rex_notify_ease_in_out_sine(u);
    } else if (elapsed < swell_total) {
        level = 255;
    } else {
        uint8_t  sync_level = rex_notify_sync_wave_level(row);
        uint32_t blend_t    = elapsed - swell_total;
        if (blend_t < REX_NOTIFY_SYNC_BLEND_MS) {
            uint8_t u = (uint8_t)((blend_t * 255UL) / REX_NOTIFY_SYNC_BLEND_MS);
            level     = (uint8_t)(255U - scale8((uint8_t)(255U - sync_level), u));
        } else {
            level = sync_level;
        }
    }

    if (timer_elapsed32(slot->activity_time) >= REX_NOTIFY_DIM_AFTER_MS) {
        level = scale8(level, REX_NOTIFY_DIM_SCALE);
    }
    if (slot->fading) {
        uint32_t fade_elapsed = timer_elapsed32(slot->fade_start);
        uint8_t  fade_out     = fade_elapsed >= REX_NOTIFY_FADE_OUT_MS
                                    ? 0
                                    : (uint8_t)(255UL - (fade_elapsed * 255UL) / REX_NOTIFY_FADE_OUT_MS);
        level                 = scale8(level, fade_out);
    }

    uint8_t gamma_level = pgm_read_byte(&rex_notify_cie1931[level]);
    *r                  = scale8(slot->r, gamma_level);
    *g                  = scale8(slot->g, gamma_level);
    *b                  = scale8(slot->b, gamma_level);
}

bool rex_notify_get_led_color(uint8_t led, uint8_t *r, uint8_t *g, uint8_t *b) {
    int8_t row = rex_notify_led_row(led);
    if (row < 0 || !rex_notify_slot_is_visible((uint8_t)row)) {
        return false;
    }

    rex_notify_row_color((uint8_t)row, r, g, b);
    return true;
}

bool rgb_matrix_indicators_advanced_kb(uint8_t led_min, uint8_t led_max) {
    bool result = rgb_matrix_indicators_advanced_user(led_min, led_max);
    // PRESS_GLOW renders notify LEDs in-order so Led_Flash_Busy resets cleanly at the last LED.
    if (rgb_matrix_get_mode() == RGB_MATRIX_CUSTOM_PRESS_GLOW || !rex_notify_any_visible()) {
        return result;
    }

    for (uint8_t row = 0; row < REX_NOTIFY_SLOTS; row++) {
        if (!rex_notify_slot_is_visible(row)) {
            continue;
        }
        uint8_t target = g_led_config.matrix_co[row][REX_NOTIFY_LED_COL];
        if (target != NO_LED) {
            uint8_t r, g, b;
            rex_notify_row_color(row, &r, &g, &b);
            RGB_MATRIX_INDICATOR_SET_COLOR(target, r, g, b);
        }
    }
    return result;
}
