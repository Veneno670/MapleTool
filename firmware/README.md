# ESP32-S3 硬件输入固件

`maple_hid` 把 ESP32-S3 变成一套标准双接口复合 USB 键盘 + 相对坐标鼠标（类似普通 2.4G 无线键鼠套装接收器）。指令协议写在 `maple_hid/maple_hid.ino` 开头。

## 接线

两个口都接电脑：

- `COM` 口（板载 CH343）：烧录，并收发指令，波特率 921600。
- `USB` 口（原生 USB）：枚举成标准双接口复合 HID 键盘 + 鼠标（`MI_00` 键盘 + `MI_01` 鼠标）。

打开串口时要先把 DTR、RTS 设为 False，否则板子的自动复位电路可能重启芯片。

## 编译与烧录

需要 `arduino-cli` 和 `esp32:esp32` 核心 3.3.12。把 `COM4` 换成实际的 COM 口：

```bash
arduino-cli compile -b esp32:esp32:esp32s3:USBMode=default,CDCOnBoot=default,PSRAM=disabled,FlashSize=8M,PartitionScheme=default_8MB,UploadMode=default,CPUFreq=240 firmware/maple_hid
```

```bash
arduino-cli upload -b esp32:esp32:esp32s3:USBMode=default,CDCOnBoot=default,PSRAM=disabled,FlashSize=8M,PartitionScheme=default_8MB,UploadMode=default,CPUFreq=240 -p COM4 firmware/maple_hid
```

## USB 身份与双接口结构（固件 4，12-04）

原生 USB 口枚举出来的身份写在 `maple_hid/usb_identity.h`：

- VID/PID `0x062A/0x4101`（常见 OEM 2.4G 无线键鼠套装接收器），厂商 `MOSART Semi.`，产品 `2.4G Keyboard Mouse`；
- 不带序列号（`iSerialNumber=0`），`iConfiguration=0`、`iInterface=0`，设备类 0/0/0，总线供电 100mA + 远程唤醒；
- **双独立 HID 接口**：
  - `Interface 0 (MI_00)`：标准 Boot Keyboard，8 字节报告（无 Report ID），仅 Interrupt IN 端点 `0x81`（2ms）；
  - `Interface 1 (MI_01)`：标准 Boot Relative Mouse，4 字节报告（5 键 + X/Y + 滚轮，无 Report ID），仅 Interrupt IN 端点 `0x82`（1ms）；
  - 彻底移除旧版 Arduino `USBHID` 单接口硬拼键鼠及冗余 64B Interrupt OUT 端点。

改 VID/PID 后，`config/default.yaml` 的 `input.esp32.usb_id` 需要同步修改（`tests/core/test_esp32_hid.py` 会检查固件头文件与配置一致）。

重烧后在接原生 USB 口的电脑上核对（双机时是 PC2）：

```powershell
Get-PnpDevice -PresentOnly | Where-Object { $_.InstanceId -match 'VID_062A' } | Format-List FriendlyName, Class, InstanceId
```

Windows 会记住接过的设备：以前以 `VID_303A`（乐鑫默认）或 `VID_1209`（旧测试 ID）接过的记录在拔掉后仍留在设备列表里。在 PC2 的**管理员 PowerShell** 中可以清理已拔出的历史残留记录：

```powershell
Get-PnpDevice | Where-Object { $_.Status -eq 'Unknown' -and $_.InstanceId -match 'VID_303A|VID_1209' } | ForEach-Object { pnputil /remove-device $_.InstanceId }
```

## 相对坐标鼠标与 DDA 时序（固件 3 → 固件 4）

- 固件 2 是绝对坐标鼠标：游戏用 Raw Input 读鼠标时，每个事件都带「绝对移动」标志，普通鼠标没有。
- 固件 3 换成普通相对鼠标，指令为 `07`（有符号 16 位相对位移），按定点数 DDA 摊开。
- **固件 4（12-04）进一步改进**：
  - **自适应帧间隔摊分**：`SPREAD_MAX_MS` 放宽至 `42ms`（`PAUSE_GAP_MS=65ms`）并用 Q4 EWMA 平滑跟踪指令周期，完整覆盖双机 ~32fps（~31ms/帧）视觉周期，消除原先 22ms 清尾造成的每帧尾 ~9ms 周期静默空洞；
  - **独立双轴相位**：取消人为 180° 错相，X/Y 轴各自独立随机相位累加，斜向移动时自然产生单轴与同包 `(dx, dy)` 混合报告；
  - **非阻塞 1ms 固定步进时钟**：独立键盘队列（`EP 0x81`）与独立鼠标非阻塞提交（`EP 0x82`），配合 `nextMouseTickUs += 1000` 消除原先 `SendReport` 阻塞造成的 1ms/2ms 节拍漂移。

上位机按握手报告的版本自动选模式：2 = 绝对坐标，3 / 4 = 相对坐标。想退回去，烧回旧固件即可，不用改配置。

相对移动要和像素 1:1，PC2 上须：

- 鼠标属性 → 指针选项：取消「提高指针精确度」，速度滑块放正中间；
- 没有给所有鼠标加速的软件（`HKLM\...\Class\{4d36e96f-...}` 的 UpperFilters 只有 `mouclass`）。

双机时 PC1 读不到 PC2 光标，只靠「上一次发出的位置」记账（存在 `.runtime/mouse_position.json`），
并在采集画面里核对：平时每次挪完鼠标、测谎开局等反应的那一下（光标是绿色准星）各一次，偏了就改用看到的位置。
光标模板在 `data/templates/cursor/`（手套、准星）。

烧录后、正式运行前先标定一次（工具主程序须关掉，PC2 游戏开着）：

```bash
.venv\Scripts\python.exe scripts\diagnostics\mouse_calibrate.py
```

几组已知位移和两段平滑路径的误差都 ≤ 2px 才算通过。
