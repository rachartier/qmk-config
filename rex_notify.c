#include QMK_KEYBOARD_H
#include <lib/lib8tion/lib8tion.h>

#define REX_NOTIFY_VIA_CHANNEL  id_custom_channel
#define REX_NOTIFY_VIA_VALUE_ID 0x01

#define REX_NOTIFY_LED_ROW 0
#define REX_NOTIFY_LED_COL 0

#define REX_NOTIFY_COLOR_R   255
#define REX_NOTIFY_COLOR_G   105
#define REX_NOTIFY_COLOR_B   0
#define REX_NOTIFY_PERIOD_MS 1400UL

static bool     rex_notify_active = false;
static uint32_t rex_notify_start  = 0;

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

bool rgb_matrix_indicators_advanced_kb(uint8_t led_min, uint8_t led_max) {
    bool result = rgb_matrix_indicators_advanced_user(led_min, led_max);
    if (!rex_notify_active) {
        return result;
    }

    uint8_t led = g_led_config.matrix_co[REX_NOTIFY_LED_ROW][REX_NOTIFY_LED_COL];
    if (led == NO_LED) {
        return result;
    }

    uint32_t elapsed = timer_elapsed32(rex_notify_start);
    uint8_t  phase   = (uint8_t)(((elapsed % REX_NOTIFY_PERIOD_MS) * 256UL) / REX_NOTIFY_PERIOD_MS);
    // Offset by a quarter cycle so the pulse fades in from 0; quad ease-out keeps the breath bright.
    uint8_t wave  = sin8((uint8_t)(phase - 64));
    uint8_t inv   = 255 - wave;
    uint8_t level = 255 - scale8(inv, inv);

    RGB_MATRIX_INDICATOR_SET_COLOR(
        led,
        scale8(REX_NOTIFY_COLOR_R, level),
        scale8(REX_NOTIFY_COLOR_G, level),
        scale8(REX_NOTIFY_COLOR_B, level)
    );
    return result;
}
