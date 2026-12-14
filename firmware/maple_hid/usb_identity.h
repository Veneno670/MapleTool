// 原生 USB 口枚举出来的身份（固件 4，2026-12-04）。
//
// 固件 4 将键盘和相对鼠标拆成两个标准 HID 接口（MI_00 Boot Keyboard + MI_01 Boot Mouse），
// 电气与描述符规格为：USB 2.0 Full-Speed、总线供电 100mA、支持远程唤醒、无序列号、纯 Windows 内置 hidusb.sys 驱动。
//
// 选用常见 OEM 2.4G 无线键鼠套装接收器（MOSART Semi. 0x062A/0x4101）的身份配置：
// - 与双接口键鼠复合描述符完全自洽；
// - 纯标准 HID 类，不会触发厂商专用驱动安装或与主用电竞外设软件冲突；
// - 彻底告别 pid.codes 开源测试段（0x1209/0x0001）和乐鑫开发板默认身份（0x303A/0x1001）。
//
// 改 VID/PID 后，上位机 config/default.yaml 的 input.esp32.usb_id 与 src/input/raw_keyboard.py 的 ESP32_VID 要同步修改
// （tests/core/test_esp32_hid.py 会自动检查两边一致）。
#pragma once

#define MAPLE_USB_VID           0x062A
#define MAPLE_USB_PID           0x4101
#define MAPLE_USB_BCD_DEVICE    0x0102
#define MAPLE_USB_MANUFACTURER  "MOSART Semi."
#define MAPLE_USB_PRODUCT       "2.4G Keyboard Mouse"
#define MAPLE_USB_POWER_MA      100
