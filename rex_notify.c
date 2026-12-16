#include QMK_KEYBOARD_H
#include <lib/lib8tion/lib8tion.h>

#define REX_NOTIFY_VIA_CHANNEL  id_custom_channel
#define REX_NOTIFY_VIA_VALUE_ID 0x01

#define REX_NOTIFY_LED_ROW 0
#define REX_NOTIFY_LED_COL 11

#define REX_NOTIFY_COLOR_R   255
#define REX_NOTIFY_COLOR_G   15
#define REX_NOTIFY_COLOR_B   0
#define REX_NOTIFY_PERIOD_MS 1400UL

static bool     rex_notify_active = false;
static uint32_t rex_notify_start  = 0;
static uint8_t  rex_notify_r      = REX_NOTIFY_COLOR_R;
static uint8_t  rex_notify_g      = REX_NOTIFY_COLOR_G;
static uint8_t  rex_notify_b      = REX_NOTIFY_COLOR_B;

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
        case id_custom_set_value:
            rex_notify_active = (value_data[0] != 0);
            if (length >= 7 && (value_data[1] | value_data[2] | value_data[3])) {
                rex_notify_r = value_data[1];
                rex_notify_g = value_data[2];
                rex_notify_b = value_data[3];
            }
            if (rex_notify_active) {
                rex_notify_start = timer_read32();
            }
            break;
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
    bool is_notify_key = keycode == KC_ESC ||
        (record->event.key.row == REX_NOTIFY_LED_ROW && record->event.key.col == REX_NOTIFY_LED_COL);
    if (is_notify_key && record->event.pressed && rex_notify_active) {
        rex_notify_active = false;
    }
    return process_record_user(keycode, record);
}

bool rex_notify_get_led_color(uint8_t led, uint8_t *r, uint8_t *g, uint8_t *b) {
    if (!rex_notify_active) {
        return false;
    }

    uint8_t target = g_led_config.matrix_co[REX_NOTIFY_LED_ROW][REX_NOTIFY_LED_COL];
    if (target == NO_LED || led != target) {
        return false;
    }

    uint32_t elapsed = timer_elapsed32(rex_notify_start);
    uint8_t  phase   = (uint8_t)(((elapsed % REX_NOTIFY_PERIOD_MS) * 256UL) / REX_NOTIFY_PERIOD_MS);
    // Offset by a quarter cycle so the pulse fades in from 0; quad ease-out keeps the breath bright.
    uint8_t wave  = sin8((uint8_t)(phase - 64));
    uint8_t inv   = 255 - wave;
    uint8_t level = 255 - scale8(inv, inv);

    *r = scale8(rex_notify_r, level);
    *g = scale8(rex_notify_g, level);
    *b = scale8(rex_notify_b, level);
    return true;
}

bool rgb_matrix_indicators_advanced_kb(uint8_t led_min, uint8_t led_max) {
    bool result = rgb_matrix_indicators_advanced_user(led_min, led_max);
    // PRESS_GLOW renders LED 0 in-order so Led_Flash_Busy resets cleanly at the last LED.
    if (rgb_matrix_get_mode() == RGB_MATRIX_CUSTOM_PRESS_GLOW) {
        return result;
    }

    uint8_t target = g_led_config.matrix_co[REX_NOTIFY_LED_ROW][REX_NOTIFY_LED_COL];
    uint8_t r, g, b;
    if (rex_notify_get_led_color(target, &r, &g, &b)) {
        RGB_MATRIX_INDICATOR_SET_COLOR(target, r, g, b);
    }
    return result;
}
