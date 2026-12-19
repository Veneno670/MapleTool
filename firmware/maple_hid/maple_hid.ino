// MapleTool 硬件输入固件（ESP32-S3，固件 4）。
//
// COM 口（板载 CH343，UART0）收指令，原生 USB 口枚举成标准双接口复合 HID 设备（见 usb_hid_dual.c）：
//   - Interface 0 (MI_00): Boot Keyboard，仅 Interrupt IN (EP 0x81, 8B, 2ms)，无 Report ID；
//   - Interface 1 (MI_01): Boot Relative Mouse，仅 Interrupt IN (EP 0x82, 8B, 1ms)，无 Report ID。
//
// 帧固定 7 字节：A5 cmd d0 d1 d2 d3 xor，xor 为 cmd..d3 的异或。
//   01 按键     d0=HID Usage  d1=1按下/0松开
//   02 全部松开
//   03 握手     d0=随机数；回 A5 83 版本 随机数 状态 看门狗次数 xor
//               状态：bit0 USB 已枚举，bit1 有键按着，bit2~7 USB 报告发送失败次数（6 位回绕）
//   07 鼠标移动 d0d1=dx d2d3=dy（小端，有符号 16 位，相对位移）
//               固件 4 改进：
//               - 自适应指令帧周期（SPREAD_MAX_MS=42ms，覆盖双机 ~32fps 帧周期，消除帧尾静默空洞）；
//               - X/Y 轴独立随机相位 DDA（取消人为 180° 错相，允许斜向移动自然同包输出 (dx, dy)）；
//               - 1ms 固定步进相位时钟 + 非阻塞端点提交，消除 SendReport 阻塞导致的 1ms/2ms 节拍漂移。
//   05 鼠标按键 d0=键位掩码 d1=1按下/0松开
//   06 心跳
// 有键按住时，超过 WATCHDOG_MS 收不到任何帧就松开全部按键，防止上位机崩溃后卡键。
//
// 编译参数见 firmware/README.md。

#include "USB.h"
#include "tusb.h"
#include "usb_identity.h"
#include "usb_hid_dual.h"

static const uint8_t FW_VERSION = 4;    // 4：双接口 HID + 自适应无空洞 DDA + 独立轴相位 + 非阻塞 1ms 节拍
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
static const uint8_t MOUSE_BUTTONS_MASK = 0x1F;  // 左/右/中/后退/前进 5 键

static bool keyDown[256];
static uint16_t keysHeld = 0;
static hid_keyboard_report_t keyReport = {};

// 键盘非阻塞发送队列：避免快速连按/松开在同一 1ms 内丢包，同时绝不阻塞 loop() 或干扰鼠标 1ms 节拍
static const size_t KBD_QUEUE_CAP = 16;
static hid_keyboard_report_t kbdQueue[KBD_QUEUE_CAP];
static size_t kbdQueueHead = 0;
static size_t kbdQueueTail = 0;
static size_t kbdQueueCount = 0;
static uint32_t lastKbdSendUs = 0;      // 键盘端点 2ms 轮询保护，防止未就绪时微秒级忙重试刷爆失败计数

static uint8_t buttonsHeld = 0;
static bool mouseButtonDirty = false;
static int32_t pendingX = 0;            // 还没送出的相对位移
static int32_t pendingY = 0;
static uint32_t slotsLeft = 1;          // 本次指令剩余可摊分的 1ms 槽位数
static uint32_t phaseX = 0;             // X 轴定点数相位累加器 [0, PHASE_ONE)
static uint32_t phaseY = 0;             // Y 轴独立定点数相位累加器 [0, PHASE_ONE)
static uint32_t rngState = 0x9E3779B9u;
static uint32_t lastMoveCmdMs = 0;
static uint32_t cmdGapQ4 = 16u << 4;    // 连续指令间隔的 Q4 定点平滑估计（初始 16ms）
static uint32_t nextMouseTickUs = 0;    // 1ms 固定步进相位时钟
static const uint32_t SPREAD_MAX_MS = 42;  // 覆盖双机 ~32fps（~31ms）乃至 25fps，消除帧尾静默空洞
static const uint32_t PAUSE_GAP_MS = 65;   // 超过此间隔视为短微停后再起步（沿用近期帧周期防恢复首帧空洞）
static const uint32_t LONG_IDLE_MS = 1200; // 超过此间隔视为长空闲新起一段，重置平滑帧周期估计
static const uint32_t PHASE_ONE = 1024;
static uint8_t reportFails = 0;
static uint32_t lastFrameMs = 0;
static uint8_t watchdogCount = 0;

static uint8_t frame[FRAME_LEN];
static size_t frameLen = 0;

static bool holding() {
  return keysHeld > 0 || buttonsHeld != 0;
}

static void enqueueKeyReport() {
  maple_hid_set_kbd_state(&keyReport, sizeof(keyReport));
  if (kbdQueueCount == KBD_QUEUE_CAP) {
    // 队列满时淘汰最早的一份并计数，确保最新按键状态一定送出
    kbdQueueHead = (kbdQueueHead + 1) % KBD_QUEUE_CAP;
    kbdQueueCount--;
    reportFails++;
  }
  kbdQueue[kbdQueueTail] = keyReport;
  kbdQueueTail = (kbdQueueTail + 1) % KBD_QUEUE_CAP;
  kbdQueueCount++;
}

static void flushKeyboard() {
  if (kbdQueueCount == 0) {
    return;
  }
  uint32_t now = micros();
  if ((uint32_t)(now - lastKbdSendUs) < 2000u || !maple_hid_kbd_ready()) {
    return;
  }
  lastKbdSendUs = now;
  if (maple_hid_kbd_send(&kbdQueue[kbdQueueHead], sizeof(hid_keyboard_report_t))) {
    kbdQueueHead = (kbdQueueHead + 1) % KBD_QUEUE_CAP;
    kbdQueueCount--;
  } else {
    reportFails++;
  }
}

static uint32_t nextRand() {
  uint32_t x = rngState;
  x ^= x << 13;
  x ^= x >> 17;
  x ^= x << 5;
  rngState = x ? x : 0x9E3779B9u;
  return rngState;
}

// 在剩余 slots 毫秒内按定点数 DDA 均匀吐出整数像素（保留残余相位、总位移 100% 精确守恒）。
static int8_t stepAxis(int32_t &pending, uint32_t &phase, uint32_t slots) {
  if (pending == 0) {
    return 0;
  }
  if (slots <= 1) {
    int8_t step = (int8_t)constrain(pending, -127, 127);
    pending -= step;
    if (pending == 0) {
      phase = nextRand() & 511u;
    }
    return step;
  }
  uint32_t mag = (uint32_t)(pending > 0 ? pending : -pending);
  // 轻微 ±6% 均匀相位步进微扰，打破匀速段机械等距感
  uint32_t jitter = 960u + (nextRand() & 127u);   // [960, 1087] / 1024 ≈ [0.94, 1.06]
  uint32_t inc = (uint32_t)(((uint64_t)mag * jitter) / slots);
  if (inc == 0) {
    inc = 1;
  }
  phase += inc;
  if (phase < PHASE_ONE) {
    return 0;
  }
  uint32_t emit = phase / PHASE_ONE;
  phase -= emit * PHASE_ONE;
  if (emit > mag) {
    emit = mag;
  }
  if (emit > 127u) {
    emit = 127u;
  }
  int8_t step = pending > 0 ? (int8_t)emit : (int8_t)(-(int32_t)emit);
  pending -= step;
  return step;
}

// loop 里按 1ms 固定步进相位时钟推进双轴独立 DDA；按钮变化也非阻塞可靠送出
static void flushMouse() {
  if (pendingX == 0 && pendingY == 0) {
    slotsLeft = 1;
    if (mouseButtonDirty && maple_hid_mouse_send(buttonsHeld, 0, 0, 0)) {
      mouseButtonDirty = false;
    }
    return;
  }
  uint32_t now = micros();
  if ((int32_t)(now - nextMouseTickUs) < 0) {
    if (mouseButtonDirty && maple_hid_mouse_send(buttonsHeld, 0, 0, 0)) {
      mouseButtonDirty = false;
    }
    return;
  }
  if (!maple_hid_mouse_ready()) {
    return;
  }
  nextMouseTickUs += 1000u;
  if ((int32_t)(now - nextMouseTickUs) > 3000) {
    nextMouseTickUs = now + 1000u;
  }
  uint32_t slots = slotsLeft > 0 ? slotsLeft : 1;
  int8_t dx = stepAxis(pendingX, phaseX, slots);
  int8_t dy = stepAxis(pendingY, phaseY, slots);
  if (dx != 0 || dy != 0 || mouseButtonDirty) {
    if (maple_hid_mouse_send(buttonsHeld, dx, dy, 0)) {
      mouseButtonDirty = false;
    } else {
      // 罕见发送失败：把位移加回去，保证总位移守恒
      pendingX += dx;
      pendingY += dy;
      reportFails++;
    }
  }
  if (slotsLeft > 1) {
    slotsLeft--;
  }
}

// 改键盘报告里的一个键：E0~E7 是修饰键位，其余占 6 个键位之一。
static bool applyUsage(uint8_t usage, bool down) {
  if (usage >= 0xE0 && usage < 0xE8) {
    uint8_t bit = 1u << (usage - 0xE0);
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
  enqueueKeyReport();
  flushKeyboard();
  if (buttonsHeld != 0) {
    buttonsHeld = 0;
    maple_hid_set_mouse_buttons(0);
    mouseButtonDirty = true;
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
  enqueueKeyReport();
  flushKeyboard();
}

static void setButtons(uint8_t mask, bool down) {
  mask &= MOUSE_BUTTONS_MASK;
  uint8_t next = down ? (buttonsHeld | mask) : (buttonsHeld & ~mask);
  if (next != buttonsHeld) {
    buttonsHeld = next;
    maple_hid_set_mouse_buttons(buttonsHeld);
    mouseButtonDirty = true;
  }
}

static void moveMouse(int16_t dx, int16_t dy) {
  uint32_t now = millis();
  uint32_t gap = lastMoveCmdMs == 0 ? 16u : (now - lastMoveCmdMs);
  lastMoveCmdMs = now;
  rngState ^= micros();
  bool wasIdle = (pendingX == 0 && pendingY == 0);
  bool idleX = (pendingX == 0);
  bool idleY = (pendingY == 0);
  int32_t prevX = pendingX;
  int32_t prevY = pendingY;
  pendingX += dx;
  pendingY += dy;
  // 某轴发生反向时重设该轴相位，避免沿旧相位提前吐出反向 1px
  if (prevX != 0 && pendingX != 0 && ((prevX > 0) != (pendingX > 0))) {
    phaseX = nextRand() & 255u;
  }
  if (prevY != 0 && pendingY != 0 && ((prevY > 0) != (pendingY > 0))) {
    phaseY = nextRand() & 255u;
  }
  uint32_t spread;
  if (gap > LONG_IDLE_MS) {
    // 长空闲后新起一段：用 12~18ms 顺滑起速，X/Y 各自独立随机相位（不人为 180° 错相）
    spread = 12u + (nextRand() % 7u);
    phaseX = nextRand() & (PHASE_ONE - 1u);
    phaseY = nextRand() & (PHASE_ONE - 1u);
    cmdGapQ4 = 18u << 4;
  } else if (gap > PAUSE_GAP_MS) {
    // 短微停（如测谎 65~180ms 真人停顿）后恢复：沿用近期估计帧周期而非重置为 18ms，消除恢复前 1~2 帧尾空洞
    int32_t est = (int32_t)((cmdGapQ4 + 8u) >> 4);
    int32_t jitter = (int32_t)(nextRand() % 5u) - 2;  // -2 ~ +2ms 轻微起步扰动
    spread = (uint32_t)constrain(est + jitter, (int32_t)12, (int32_t)SPREAD_MAX_MS);
    phaseX = nextRand() & (PHASE_ONE - 1u);
    phaseY = nextRand() & (PHASE_ONE - 1u);
  } else {
    // 连续追踪：平滑估计帧间隔并摊分至 SPREAD_MAX_MS（42ms），覆盖双机 ~32fps，消除帧尾静默
    uint32_t g = constrain(gap, (uint32_t)1, SPREAD_MAX_MS);
    cmdGapQ4 = (cmdGapQ4 * 3u + (g << 4) + 2u) >> 2;
    uint32_t est = (cmdGapQ4 + 8u) >> 4;
    spread = constrain(est, (uint32_t)1, SPREAD_MAX_MS);
    if (idleX && pendingX != 0) {
      phaseX = nextRand() & (PHASE_ONE - 1u);
    }
    if (idleY && pendingY != 0) {
      phaseY = nextRand() & (PHASE_ONE - 1u);
    }
  }
  slotsLeft = spread;
  if (wasIdle && (pendingX != 0 || pendingY != 0)) {
    nextMouseTickUs = micros();
  }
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

void setup() {
  Serial.setRxBufferSize(1024);
  Serial.begin(BAUD);
  rngState ^= esp_random();
  phaseX = nextRand() & (PHASE_ONE - 1u);
  phaseY = nextRand() & (PHASE_ONE - 1u);
  // 保持核心内部配置字段一致；实际枚举使用的是 usb_hid_dual.c 自定义的双接口描述符
  USB.VID(MAPLE_USB_VID);
  USB.PID(MAPLE_USB_PID);
  USB.firmwareVersion(MAPLE_USB_BCD_DEVICE);
  USB.manufacturerName(MAPLE_USB_MANUFACTURER);
  USB.productName(MAPLE_USB_PRODUCT);
  USB.serialNumber(MAPLE_USB_PRODUCT);  // 不会发出去（iSerialNumber=0）；非空才不去读芯片 MAC
  USB.usbClass(0x00);
  USB.usbSubClass(0x00);
  USB.usbProtocol(0x00);
  USB.usbAttributes(TUSB_DESC_CONFIG_ATT_REMOTE_WAKEUP);
  USB.usbPower(MAPLE_USB_POWER_MA);
  USB.begin();
}

void loop() {
  while (Serial.available() > 0) {
    feed((uint8_t)Serial.read());
  }
  flushKeyboard();
  flushMouse();
  if (holding() && millis() - lastFrameMs > WATCHDOG_MS) {
    releaseEverything();
    watchdogCount++;
  }
}
