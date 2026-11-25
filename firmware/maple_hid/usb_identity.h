// 原生 USB 口枚举出来的身份（11-25）。不设置时 ESP32 核心 3.3.12 的默认值是：
//   VID/PID 0x303A/0x1001（乐鑫开发板）、厂商 "Espressif Systems"、产品名=板子名、
//   序列号=芯片 MAC 地址、配置名 "TinyUSB Device"、接口名 "TinyUSB HID"、
//   设备类 0xEF/02/01（带 IAD 的复合设备）、自供电、500mA。
// 这些在游戏那台电脑上都能直接枚举到。这里换成普通 USB 键盘常见的样子。
//
// VID 0x1209 是 pid.codes 的开源硬件厂商 ID；产品 ID 0x0001~0x0010 是它留给私用测试的。
// 改 VID 后上位机的 input.esp32.usb_vid（单机模式靠它在 Raw Input 里认出这块板子）要一起改。
#pragma once

#define MAPLE_USB_VID           0x1209
#define MAPLE_USB_PID           0x0001
#define MAPLE_USB_BCD_DEVICE    0x0110
#define MAPLE_USB_MANUFACTURER  "Generic"
#define MAPLE_USB_PRODUCT       "USB Keyboard"
#define MAPLE_USB_POWER_MA      100
