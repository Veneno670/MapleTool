// 双接口标准复合 USB HID 驱动（纯 C 编译，避免 Arduino .ino 原型生成器破坏回调签名）。
//
// - Interface 0 (MI_00): Boot Keyboard，EP 0x81 IN（8B，2ms / 500Hz），无 Report ID，由 TinyUSB 内置 hidd 承接；
// - Interface 1 (MI_01): Boot Relative Mouse，EP 0x82 IN（8B，1ms / 1000Hz），无 Report ID，由本文件轻量应用类驱动承接。
// 两个接口无冗余 Interrupt OUT 端点，LED 输出走标准 EP0 SET_REPORT；提交均非阻塞，互不阻塞对方与主循环。

#include "usb_hid_dual.h"
#include "usb_identity.h"

#include <string.h>
#include "tusb.h"
#include "device/usbd_pvt.h"

enum {
  ITF_KBD = 0,
  ITF_MOUSE = 1,
  ITF_TOTAL = 2,
};

#define EP_KBD_IN   0x81
#define EP_MOUSE_IN 0x82

// 标准 8 字节 Boot Keyboard 报告描述符（无 Report ID）
static const uint8_t kKbdReportDesc[] = {
  TUD_HID_REPORT_DESC_KEYBOARD()
};

// 标准 4 字节相对鼠标报告描述符（5 键 + X + Y + 垂直滚轮，无 Report ID，前 3 字节兼容 Boot Protocol）
static const uint8_t kMouseReportDesc[] = {
  HID_USAGE_PAGE(HID_USAGE_PAGE_DESKTOP),
  HID_USAGE(HID_USAGE_DESKTOP_MOUSE),
  HID_COLLECTION(HID_COLLECTION_APPLICATION),
    HID_USAGE(HID_USAGE_DESKTOP_POINTER),
    HID_COLLECTION(HID_COLLECTION_PHYSICAL),
      HID_USAGE_PAGE(HID_USAGE_PAGE_BUTTON),
        HID_USAGE_MIN(1),
        HID_USAGE_MAX(5),
        HID_LOGICAL_MIN(0),
        HID_LOGICAL_MAX(1),
        HID_REPORT_COUNT(5),
        HID_REPORT_SIZE(1),
        HID_INPUT(HID_DATA | HID_VARIABLE | HID_ABSOLUTE),
        HID_REPORT_COUNT(1),
        HID_REPORT_SIZE(3),
        HID_INPUT(HID_CONSTANT),
      HID_USAGE_PAGE(HID_USAGE_PAGE_DESKTOP),
        HID_USAGE(HID_USAGE_DESKTOP_X),
        HID_USAGE(HID_USAGE_DESKTOP_Y),
        HID_USAGE(HID_USAGE_DESKTOP_WHEEL),
        HID_LOGICAL_MIN(0x81),
        HID_LOGICAL_MAX(0x7F),
        HID_REPORT_COUNT(3),
        HID_REPORT_SIZE(8),
        HID_INPUT(HID_DATA | HID_VARIABLE | HID_RELATIVE),
    HID_COLLECTION_END,
  HID_COLLECTION_END
};

#define CONFIG_TOTAL_LEN (TUD_CONFIG_DESC_LEN + TUD_HID_DESC_LEN + TUD_HID_DESC_LEN)

static const uint8_t kConfigDescriptor[] = {
  // 配置 1：2 个接口、iConfiguration=0、总线供电 + 远程唤醒、100mA
  TUD_CONFIG_DESCRIPTOR(1, ITF_TOTAL, 0, CONFIG_TOTAL_LEN, TUSB_DESC_CONFIG_ATT_REMOTE_WAKEUP, MAPLE_USB_POWER_MA),
  // Interface 0：Boot Keyboard，仅 IN 端点 0x81，8 字节，2ms（500Hz），iInterface=0
  TUD_HID_DESCRIPTOR(ITF_KBD, 0, HID_ITF_PROTOCOL_KEYBOARD, sizeof(kKbdReportDesc), EP_KBD_IN, 8, 2),
  // Interface 1：Boot Mouse，仅 IN 端点 0x82，8 字节，1ms（1000Hz），iInterface=0
  TUD_HID_DESCRIPTOR(ITF_MOUSE, 0, HID_ITF_PROTOCOL_MOUSE, sizeof(kMouseReportDesc), EP_MOUSE_IN, 8, 1),
};

static const tusb_desc_device_t kDeviceDescriptor = {
  .bLength = sizeof(tusb_desc_device_t),
  .bDescriptorType = TUSB_DESC_DEVICE,
  .bcdUSB = 0x0200,
  .bDeviceClass = 0x00,
  .bDeviceSubClass = 0x00,
  .bDeviceProtocol = 0x00,
  .bMaxPacketSize0 = CFG_TUD_ENDPOINT0_SIZE,
  .idVendor = MAPLE_USB_VID,
  .idProduct = MAPLE_USB_PID,
  .bcdDevice = MAPLE_USB_BCD_DEVICE,
  .iManufacturer = 0x01,
  .iProduct = 0x02,
  .iSerialNumber = 0x00,
  .bNumConfigurations = 0x01,
};

// ---- 键盘状态（Interface 0）----
static uint8_t kbdStateBuf[8];
static volatile uint8_t kbdLeds = 0;

// ---- 鼠标状态与轻量应用类驱动（Interface 1）----
static uint8_t mouseEpIn = 0;
static uint8_t mouseProtocol = HID_PROTOCOL_REPORT;
static uint8_t mouseIdleRate = 0;
static volatile uint8_t mouseButtonsState = 0;
static const uint8_t *mouseHidDesc = NULL;

CFG_TUSB_MEM_SECTION CFG_TUSB_MEM_ALIGN static uint8_t mouseTxBuf[8];
CFG_TUSB_MEM_SECTION CFG_TUSB_MEM_ALIGN static uint8_t mouseCtrlBuf[8];

static void mouse_hid_init(void) {
  mouseEpIn = 0;
  mouseProtocol = HID_PROTOCOL_REPORT;
  mouseIdleRate = 0;
  mouseHidDesc = NULL;
}

static bool mouse_hid_deinit(void) {
  mouse_hid_init();
  return true;
}

static void mouse_hid_reset(uint8_t rhport) {
  (void)rhport;
  mouse_hid_init();
}

static uint16_t mouse_hid_open(uint8_t rhport, tusb_desc_interface_t const *desc_intf, uint16_t max_len) {
  if (desc_intf->bInterfaceClass != TUSB_CLASS_HID || desc_intf->bInterfaceNumber != ITF_MOUSE) {
    return 0;
  }
  const uint16_t drv_len = (uint16_t)(sizeof(tusb_desc_interface_t)
                                      + sizeof(tusb_hid_descriptor_hid_t)
                                      + sizeof(tusb_desc_endpoint_t));
  if (max_len < drv_len) {
    return 0;
  }
  const uint8_t *p_desc = tu_desc_next(desc_intf);
  if (tu_desc_type(p_desc) != HID_DESC_TYPE_HID) {
    return 0;
  }
  const uint8_t *hid_desc = p_desc;
  p_desc = tu_desc_next(p_desc);
  if (tu_desc_type(p_desc) != TUSB_DESC_ENDPOINT) {
    return 0;
  }
  const tusb_desc_endpoint_t *desc_ep = (const tusb_desc_endpoint_t *)p_desc;
  if (!usbd_edpt_open(rhport, desc_ep)) {
    return 0;
  }
  mouseHidDesc = hid_desc;
  mouseEpIn = desc_ep->bEndpointAddress;
  mouseProtocol = HID_PROTOCOL_REPORT;
  mouseIdleRate = 0;
  return drv_len;
}

static bool mouse_hid_control_xfer_cb(uint8_t rhport, uint8_t stage, tusb_control_request_t const *request) {
  if (stage != CONTROL_STAGE_SETUP) {
    return true;
  }
  if (request->bmRequestType_bit.type == TUSB_REQ_TYPE_STANDARD) {
    if (request->bRequest == TUSB_REQ_GET_DESCRIPTOR) {
      const uint8_t desc_type = tu_u16_high(request->wValue);
      if (desc_type == HID_DESC_TYPE_HID && mouseHidDesc != NULL) {
        return tud_control_xfer(rhport, request, (void *)(uintptr_t)mouseHidDesc, sizeof(tusb_hid_descriptor_hid_t));
      }
      if (desc_type == HID_DESC_TYPE_REPORT) {
        return tud_control_xfer(rhport, request, (void *)(uintptr_t)kMouseReportDesc, sizeof(kMouseReportDesc));
      }
    }
    return false;
  }
  if (request->bmRequestType_bit.type == TUSB_REQ_TYPE_CLASS) {
    switch (request->bRequest) {
      case HID_REQ_CONTROL_GET_REPORT: {
        mouseCtrlBuf[0] = mouseButtonsState;
        mouseCtrlBuf[1] = 0;
        mouseCtrlBuf[2] = 0;
        mouseCtrlBuf[3] = 0;
        const uint16_t len = (mouseProtocol == HID_PROTOCOL_BOOT) ? 3u : 4u;
        return tud_control_xfer(rhport, request, mouseCtrlBuf, len);
      }
      case HID_REQ_CONTROL_GET_IDLE:
        mouseCtrlBuf[0] = mouseIdleRate;
        return tud_control_xfer(rhport, request, mouseCtrlBuf, 1);
      case HID_REQ_CONTROL_SET_IDLE:
        mouseIdleRate = tu_u16_high(request->wValue);
        return tud_control_status(rhport, request);
      case HID_REQ_CONTROL_GET_PROTOCOL:
        mouseCtrlBuf[0] = mouseProtocol;
        return tud_control_xfer(rhport, request, mouseCtrlBuf, 1);
      case HID_REQ_CONTROL_SET_PROTOCOL:
        mouseProtocol = (uint8_t)request->wValue;
        return tud_control_status(rhport, request);
      default:
        return false;
    }
  }
  return false;
}

static bool mouse_hid_xfer_cb(uint8_t rhport, uint8_t ep_addr, xfer_result_t result, uint32_t xferred_bytes) {
  (void)rhport;
  (void)ep_addr;
  (void)result;
  (void)xferred_bytes;
  return true;
}

static const usbd_class_driver_t kMouseHidDriver = {
  .name = "HID_MOUSE",
  .init = mouse_hid_init,
  .deinit = mouse_hid_deinit,
  .reset = mouse_hid_reset,
  .open = mouse_hid_open,
  .control_xfer_cb = mouse_hid_control_xfer_cb,
  .xfer_cb = mouse_hid_xfer_cb,
  .xfer_isr = NULL,
  .sof = NULL,
};

usbd_class_driver_t const *usbd_app_driver_get_cb(uint8_t *driver_count) {
  *driver_count = 1;
  return &kMouseHidDriver;
}

// ---- TinyUSB 设备/配置/字符串与内置 HID（Interface 0 键盘）回调 ----
uint8_t const *tud_descriptor_device_cb(void) {
  return (uint8_t const *)&kDeviceDescriptor;
}

uint8_t const *tud_descriptor_configuration_cb(uint8_t index) {
  (void)index;
  return kConfigDescriptor;
}

uint16_t const *tud_descriptor_string_cb(uint8_t index, uint16_t langid) {
  (void)langid;
  static uint16_t desc[64];
  uint8_t count = 0;
  if (index == 0) {
    desc[1] = 0x0409;  // 英语（美国）
    count = 1;
  } else if (index == 1 || index == 2) {
    const char *s = (index == 1) ? MAPLE_USB_MANUFACTURER : MAPLE_USB_PRODUCT;
    size_t len = strlen(s);
    if (len > 63u) {
      len = 63u;
    }
    count = (uint8_t)len;
    for (uint8_t i = 0; i < count; i++) {
      desc[1 + i] = (uint8_t)s[i];
    }
  } else {
    return NULL;  // iSerialNumber/iConfiguration/iInterface 均为 0，未定义索引按规范 STALL
  }
  desc[0] = (uint16_t)((TUSB_DESC_STRING << 8) | (2u * count + 2u));
  return desc;
}

uint8_t const *tud_hid_descriptor_report_cb(uint8_t instance) {
  (void)instance;
  return kKbdReportDesc;
}

uint16_t tud_hid_get_report_cb(uint8_t instance, uint8_t report_id, hid_report_type_t report_type,
                               uint8_t *buffer, uint16_t reqlen) {
  (void)instance;
  (void)report_id;
  if (report_type == HID_REPORT_TYPE_INPUT && reqlen >= sizeof(kbdStateBuf)) {
    memcpy(buffer, kbdStateBuf, sizeof(kbdStateBuf));
    return sizeof(kbdStateBuf);
  }
  return 0;
}

void tud_hid_set_report_cb(uint8_t instance, uint8_t report_id, hid_report_type_t report_type,
                           uint8_t const *buffer, uint16_t bufsize) {
  (void)instance;
  (void)report_id;
  if (report_type == HID_REPORT_TYPE_OUTPUT && bufsize >= 1) {
    kbdLeds = buffer[0];
  }
}

// ---- 给 maple_hid.ino 调用的非阻塞接口 ----
bool maple_hid_kbd_ready(void) {
  return tud_mounted() && tud_hid_n_ready(0);
}

bool maple_hid_kbd_send(const void *report, uint16_t len) {
  if (!maple_hid_kbd_ready()) {
    return false;
  }
  return tud_hid_n_report(0, 0, report, len);
}

void maple_hid_set_kbd_state(const void *report, uint16_t len) {
  if (len > sizeof(kbdStateBuf)) {
    len = sizeof(kbdStateBuf);
  }
  memcpy(kbdStateBuf, report, len);
}

uint8_t maple_hid_kbd_leds(void) {
  return kbdLeds;
}

bool maple_hid_mouse_ready(void) {
  return mouseEpIn != 0 && tud_mounted() && usbd_edpt_ready(0, mouseEpIn);
}

bool maple_hid_mouse_send(uint8_t buttons, int8_t dx, int8_t dy, int8_t wheel) {
  if (!maple_hid_mouse_ready()) {
    return false;
  }
  if (!usbd_edpt_claim(0, mouseEpIn)) {
    return false;
  }
  mouseTxBuf[0] = buttons;
  mouseTxBuf[1] = (uint8_t)dx;
  mouseTxBuf[2] = (uint8_t)dy;
  mouseTxBuf[3] = (uint8_t)wheel;
  const uint16_t len = (mouseProtocol == HID_PROTOCOL_BOOT) ? 3u : 4u;
  if (!usbd_edpt_xfer(0, mouseEpIn, mouseTxBuf, len, false)) {
    usbd_edpt_release(0, mouseEpIn);
    return false;
  }
  return true;
}

void maple_hid_set_mouse_buttons(uint8_t buttons) {
  mouseButtonsState = buttons;
}
