// MapleTool 硬件输入固件（ESP32-S3）。
//
// COM 口（板载 CH343，UART0）收指令，原生 USB 口枚举成键盘 + 绝对坐标鼠标。
// 帧固定 7 字节：A5 cmd d0 d1 d2 d3 xor，xor 为 cmd..d3 的异或。
//   01 按键     d0=HID Usage  d1=1按下/0松开
//   02 全部松开
//   03 握手     d0=随机数；回 A5 83 版本 随机数 状态 看门狗次数 xor
//               状态：bit0 USB 已枚举，bit1 有键按着，bit2~7 USB 报告发送失败次数（6 位回绕）
//   04 鼠标移动 d0d1=x d2d3=y（小端，0~32767）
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

static const uint8_t FW_VERSION = 2;
static const uint32_t BAUD = 921600;
static const uint32_t WATCHDOG_MS = 300;

static const uint8_t SYNC = 0xA5;
static const size_t FRAME_LEN = 7;
enum Cmd : uint8_t {
  CMD_KEY = 0x01,
  CMD_ALL_UP = 0x02,
  CMD_PING = 0x03,
  CMD_MOVE = 0x04,
  CMD_BUTTON = 0x05,
  CMD_HEARTBEAT = 0x06,
  CMD_PONG = 0x83,
};

static const uint8_t STATUS_USB_MOUNTED = 0x01;
static const uint8_t STATUS_HOLDING = 0x02;

USBHIDKeyboard keyboard;      // 只用来登记键盘报告描述符
USBHIDAbsoluteMouse mouse;    // 登记鼠标描述符，报告经它的 sendReport 发出
USBHID hid;                   // 键盘报告从这里发；必须在 keyboard 之后构造

static bool keyDown[256];
static uint16_t keysHeld = 0;
static hid_keyboard_report_t keyReport = {};
static uint8_t buttonsHeld = 0;
static int16_t mouseX = 0;
static int16_t mouseY = 0;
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

static void sendMouse() {
  hid_abs_mouse_report_t report = {};
  report.buttons = buttonsHeld;
  report.x = mouseX;
  report.y = mouseY;
  if (!mouse.sendReport(report)) {
    reportFails++;
  }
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

static void moveMouse(int16_t x, int16_t y) {
  mouseX = x;
  mouseY = y;
  sendMouse();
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
    case CMD_MOVE:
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

void setup() {
  Serial.setRxBufferSize(1024);
  Serial.begin(BAUD);
  keyboard.begin();
  mouse.begin();
  USB.begin();
}

void loop() {
  while (Serial.available() > 0) {
    feed((uint8_t)Serial.read());
  }
  if (holding() && millis() - lastFrameMs > WATCHDOG_MS) {
    releaseEverything();
    watchdogCount++;
  }
}
