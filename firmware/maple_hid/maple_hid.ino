// MapleTool 硬件输入固件（ESP32-S3）。
//
// COM 口（板载 CH343，UART0）收指令，原生 USB 口枚举成键盘 + 普通（相对坐标）鼠标。
// 帧固定 7 字节：A5 cmd d0 d1 d2 d3 xor，xor 为 cmd..d3 的异或。
//   01 按键     d0=HID Usage  d1=1按下/0松开
//   02 全部松开
//   03 握手     d0=随机数；回 A5 83 版本 随机数 状态 看门狗次数 xor
//               状态：bit0 USB 已枚举，bit1 有键按着，bit2~7 USB 报告发送失败次数（6 位回绕）
//   07 鼠标移动 d0d1=dx d2d3=dy（小端，有符号 16 位，相对位移）
//               版本 3 起改用相对鼠标（版本 2 是 04 绝对坐标）：位移先攒着，每 1ms 发一份报告，
//               按两次移动指令的间隔（最多 16ms）摊开，像 1000Hz 的普通鼠标那样连续送出，不是一大步。
//   05 鼠标按键 d0=键位掩码 d1=1按下/0松开
//   06 心跳
// 有键按住时，超过 WATCHDOG_MS 收不到任何帧就松开全部按键，防止上位机崩溃后卡键。
// 键盘、鼠标报告都由本文件自己拼好再发，才能拿到发送结果并计数（库里的 press/release 不返回结果）。
// 发送失败只计数、不重发：报告每次都带全部按键状态，下一份报告会自然纠正。
//
// 编译参数见 firmware/README.md。

#include "USB.h"
#include "USBHIDKeyboard.h"
#include "USBHIDMouse.h"
#include "usb_identity.h"

static const uint8_t FW_VERSION = 3;   // 3：相对坐标鼠标（11-26）
static const uint32_t BAUD = 921600;
static const uint32_t WATCHDOG_MS = 300;

static const uint8_t SYNC = 0xA5;
static const size_t FRAME_LEN = 7;
enum Cmd : uint8_t {
  CMD_KEY = 0x01,
  CMD_ALL_UP = 0x02,
  CMD_PING = 0x03,
  CMD_BUTTON = 0x05,
  CMD_HEARTBEAT = 0x06,
  CMD_MOVE_REL = 0x07,
  CMD_PONG = 0x83,
};

static const uint8_t STATUS_USB_MOUNTED = 0x01;
static const uint8_t STATUS_HOLDING = 0x02;

USBHIDKeyboard keyboard;      // 只用来登记键盘报告描述符
USBHIDRelativeMouse mouse;    // 登记鼠标描述符（普通相对鼠标），报告经它的 sendReport 发出
USBHID hid;                   // 键盘报告从这里发；必须在 keyboard 之后构造

static bool keyDown[256];
static uint16_t keysHeld = 0;
static hid_keyboard_report_t keyReport = {};
static uint8_t buttonsHeld = 0;
static int32_t pendingX = 0;          // 还没送出的相对位移
static int32_t pendingY = 0;
static uint32_t spreadLeft = 1;       // 剩下的位移打算再分几份（每份 1ms）
static uint32_t lastMoveCmdMs = 0;
static uint32_t lastMouseReportUs = 0;
static const uint32_t SPREAD_MAX_MS = 16;
static uint8_t reportFails = 0;
static uint32_t lastFrameMs = 0;
static uint8_t watchdogCount = 0;

static uint8_t frame[FRAME_LEN];
static size_t frameLen = 0;

static bool holding() {
  return keysHeld > 0 || buttonsHeld != 0;
}

static void sendKeys() {
  if (!hid.SendReport(HID_REPORT_ID_KEYBOARD, &keyReport, sizeof(keyReport))) {
    reportFails++;
  }
}

static void sendMouse(int8_t dx = 0, int8_t dy = 0) {
  hid_mouse_report_t report = {};
  report.buttons = buttonsHeld;
  report.x = dx;
  report.y = dy;
  if (!mouse.sendReport(report)) {
    reportFails++;
  }
}

// 这一毫秒送多少：剩余位移平均分到剩下的份数里；不足一份时先送 1（小位移不拖到后面）
static int8_t chunk(int32_t pending, uint32_t parts) {
  int32_t c = pending / (int32_t)parts;
  if (c == 0 && pending != 0) {
    c = pending > 0 ? 1 : -1;
  }
  return (int8_t)constrain(c, -127, 127);
}

// loop 里每 1ms 至多送一份相对位移报告（USB 轮询间隔 1ms）
static void flushMouse() {
  if (pendingX == 0 && pendingY == 0) {
    return;
  }
  uint32_t now = micros();
  if (now - lastMouseReportUs < 1000) {
    return;
  }
  uint32_t parts = spreadLeft > 0 ? spreadLeft : 1;
  int8_t dx = chunk(pendingX, parts);
  int8_t dy = chunk(pendingY, parts);
  sendMouse(dx, dy);
  pendingX -= dx;
  pendingY -= dy;
  if (spreadLeft > 1) {
    spreadLeft--;
  }
  lastMouseReportUs = now;
}

// 改键盘报告里的一个键：E0~E7 是修饰键位，其余占 6 个键位之一（与库里 pressRaw/releaseRaw 相同）。
static bool applyUsage(uint8_t usage, bool down) {
  if (usage >= 0xE0 && usage < 0xE8) {
    uint8_t bit = 1 << (usage - 0xE0);
    keyReport.modifier = down ? (keyReport.modifier | bit) : (keyReport.modifier & ~bit);
    return true;
  }
  if (usage >= 0xA5) {
    return false;
  }
  if (!down) {
    for (size_t i = 0; i < 6; i++) {
      if (keyReport.keycode[i] == usage) {
        keyReport.keycode[i] = 0;
      }
    }
    return true;
  }
  for (size_t i = 0; i < 6; i++) {
    if (keyReport.keycode[i] == usage) {
      return true;
    }
  }
  for (size_t i = 0; i < 6; i++) {
    if (keyReport.keycode[i] == 0) {
      keyReport.keycode[i] = usage;
      return true;
    }
  }
  return false;
}

static void releaseEverything() {
  memset(&keyReport, 0, sizeof(keyReport));
  sendKeys();
  if (buttonsHeld != 0) {
    buttonsHeld = 0;
    sendMouse();
  }
  memset(keyDown, 0, sizeof(keyDown));
  keysHeld = 0;
}

static void setKey(uint8_t usage, bool down) {
  if (usage == 0 || keyDown[usage] == down) {
    return;
  }
  if (!applyUsage(usage, down)) {
    reportFails++;   // 不支持的键或 6 个键位已满：这一下没法送到电脑
    return;
  }
  keyDown[usage] = down;
  keysHeld += down ? 1 : -1;
  sendKeys();
}

static void setButtons(uint8_t mask, bool down) {
  mask &= MOUSE_ALL;
  uint8_t next = down ? (buttonsHeld | mask) : (buttonsHeld & ~mask);
  if (next != buttonsHeld) {
    buttonsHeld = next;
    sendMouse();
  }
}

static void moveMouse(int16_t dx, int16_t dy) {
  uint32_t now = millis();
  uint32_t gap = now - lastMoveCmdMs;
  lastMoveCmdMs = now;
  pendingX += dx;
  pendingY += dy;
  spreadLeft = constrain(gap, (uint32_t)1, SPREAD_MAX_MS);
}

static void sendPong(uint8_t nonce) {
  uint8_t status = (USB ? STATUS_USB_MOUNTED : 0) | (holding() ? STATUS_HOLDING : 0) | (uint8_t)(reportFails << 2);
  uint8_t reply[FRAME_LEN] = {SYNC, CMD_PONG, FW_VERSION, nonce, status, watchdogCount, 0};
  for (size_t i = 1; i < FRAME_LEN - 1; i++) {
    reply[FRAME_LEN - 1] ^= reply[i];
  }
  Serial.write(reply, FRAME_LEN);
}

static void handleFrame(const uint8_t *f) {
  lastFrameMs = millis();
  switch (f[1]) {
    case CMD_KEY:
      setKey(f[2], f[3] != 0);
      break;
    case CMD_ALL_UP:
      releaseEverything();
      break;
    case CMD_PING:
      sendPong(f[2]);
      break;
    case CMD_MOVE_REL:
      moveMouse((int16_t)(f[2] | (f[3] << 8)), (int16_t)(f[4] | (f[5] << 8)));
      break;
    case CMD_BUTTON:
      setButtons(f[2], f[3] != 0);
      break;
    case CMD_HEARTBEAT:
    default:
      break;
  }
}

static bool frameValid() {
  uint8_t x = 0;
  for (size_t i = 1; i < FRAME_LEN - 1; i++) {
    x ^= frame[i];
  }
  return x == frame[FRAME_LEN - 1];
}

// 校验失败时丢掉当前帧头，从缓冲里的下一个 SYNC 重新对齐。
static void resync() {
  size_t next = 1;
  while (next < frameLen && frame[next] != SYNC) {
    next++;
  }
  frameLen -= next;
  memmove(frame, frame + next, frameLen);
}

static void feed(uint8_t b) {
  if (frameLen == 0 && b != SYNC) {
    return;
  }
  frame[frameLen++] = b;
  if (frameLen == FRAME_LEN) {
    if (frameValid()) {
      handleFrame(frame);
      frameLen = 0;
    } else {
      resync();
    }
  }
}

// ---- USB 身份（见 usb_identity.h）----
// 设备描述符和字符串描述符都在核心里是弱符号，这里整份换掉：
// - 设备描述符：设备类 0/0/0（核心默认 0xEF 复合设备），不带序列号（核心传空串时会退回用芯片 MAC）；
// - 字符串：核心把配置名、接口名写死成 "TinyUSB Device"/"TinyUSB HID"，没有接口可改，统一回产品名。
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

// 写成 extern "C" { } 块：Arduino 自动生成函数原型时会把 "extern \"C\" uint8_t const *" 拼坏
extern "C" {
const uint8_t *tud_descriptor_device_cb(void) {
  return (const uint8_t *)&kDeviceDescriptor;
}

const uint16_t *tud_descriptor_string_cb(uint8_t index, uint16_t langid) {
  (void)langid;
  static uint16_t desc[64];
  uint8_t count;
  if (index == 0) {
    desc[1] = 0x0409;  // 英语（美国）
    count = 1;
  } else {
    const char *s = index == 1 ? MAPLE_USB_MANUFACTURER : MAPLE_USB_PRODUCT;
    count = (uint8_t)min(strlen(s), sizeof(desc) / sizeof(desc[0]) - 1);
    for (uint8_t i = 0; i < count; i++) {
      desc[1 + i] = (uint8_t)s[i];
    }
  }
  desc[0] = (uint16_t)((TUSB_DESC_STRING << 8) | (2 * count + 2));
  return desc;
}
}  // extern "C"

void setup() {
  Serial.setRxBufferSize(1024);
  Serial.begin(BAUD);
  // 设备描述符已整份换掉；这几项仍要设：核心用它们拼配置描述符（供电方式、电流），名字也保持一致
  USB.VID(MAPLE_USB_VID);
  USB.PID(MAPLE_USB_PID);
  USB.firmwareVersion(MAPLE_USB_BCD_DEVICE);
  USB.manufacturerName(MAPLE_USB_MANUFACTURER);
  USB.productName(MAPLE_USB_PRODUCT);
  USB.serialNumber(MAPLE_USB_PRODUCT);  // 不会发出去（iSerialNumber=0）；非空才不去读 MAC
  USB.usbClass(0x00);
  USB.usbSubClass(0x00);
  USB.usbProtocol(0x00);
  USB.usbAttributes(TUSB_DESC_CONFIG_ATT_REMOTE_WAKEUP);  // 总线供电 + 远程唤醒，和普通键盘一样
  USB.usbPower(MAPLE_USB_POWER_MA);
  keyboard.begin();
  mouse.begin();
  USB.begin();
}

void loop() {
  while (Serial.available() > 0) {
    feed((uint8_t)Serial.read());
  }
  flushMouse();
  if (holding() && millis() - lastFrameMs > WATCHDOG_MS) {
    releaseEverything();
    watchdogCount++;
  }
}
