#pragma once

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

bool maple_hid_kbd_ready(void);
bool maple_hid_kbd_send(const void *report, uint16_t len);
void maple_hid_set_kbd_state(const void *report, uint16_t len);
uint8_t maple_hid_kbd_leds(void);

bool maple_hid_mouse_ready(void);
bool maple_hid_mouse_send(uint8_t buttons, int8_t dx, int8_t dy, int8_t wheel);
void maple_hid_set_mouse_buttons(uint8_t buttons);

#ifdef __cplusplus
}
#endif
