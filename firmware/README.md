# ESP32-S3 硬件输入固件

`maple_hid` 把 ESP32-S3 变成一套 USB 键盘 + 绝对坐标鼠标。指令协议写在 `maple_hid/maple_hid.ino` 开头。

## 接线

两个口都接电脑：

- `COM` 口（板载 CH343）：烧录，并收发指令，波特率 921600。
- `USB` 口（原生 USB）：枚举成键盘和鼠标。

打开串口时要先把 DTR、RTS 设为 False，否则板子的自动复位电路可能重启芯片。

## 编译与烧录

需要 `arduino-cli` 和 `esp32:esp32` 核心 3.3.12。把 `COM4` 换成实际的 COM 口：

```bash
arduino-cli compile -b esp32:esp32:esp32s3:USBMode=default,CDCOnBoot=default,PSRAM=disabled,FlashSize=8M,PartitionScheme=default_8MB,UploadMode=default,CPUFreq=240 firmware/maple_hid
```

```bash
arduino-cli upload -b esp32:esp32:esp32s3:USBMode=default,CDCOnBoot=default,PSRAM=disabled,FlashSize=8M,PartitionScheme=default_8MB,UploadMode=default,CPUFreq=240 -p COM4 firmware/maple_hid
```

## USB 身份

原生 USB 口枚举出来的厂商 ID、产品 ID 和名字写在 `maple_hid/usb_identity.h`（11-25 起）：

- VID/PID `0x1209/0x0001`（pid.codes 的开源硬件 ID，0x0001~0x0010 留给私用），厂商 `Generic`，产品 `USB Keyboard`；
- 不带序列号，设备类 0/0/0，总线供电 100mA。

不设置时 ESP32 核心的默认值是乐鑫开发板：`0x303A/0x1001`、`Espressif Systems`、序列号为芯片 MAC 地址，
配置名和接口名写死为 `TinyUSB Device`、`TinyUSB HID`。固件整份替换了设备描述符和字符串描述符回调来去掉这些。

改 VID/PID 后，`config/default.yaml` 的 `input.esp32.usb_id` 要一起改（单机模式靠它在 Raw Input 里认出 ESP32 键盘；
`tests/core/test_esp32_hid.py` 会检查两边一致）。

重烧后在接原生 USB 口的电脑上核对（双机时是 PC2）：

```powershell
Get-PnpDevice -PresentOnly | Where-Object { $_.InstanceId -match 'VID_1209|VID_303A' } | Format-List FriendlyName, Class, InstanceId
```

Windows 会记住接过的设备：以前以 `VID_303A` 接过的记录在拔掉后仍留在设备列表里（不加 `-PresentOnly` 能看到）。

## 相对坐标鼠标（固件 3，11-26）

固件 2 是绝对坐标鼠标：游戏用 Raw Input 读鼠标时，每个事件都带「绝对移动」标志，普通鼠标没有。
固件 3 换成普通的相对鼠标（标准 5 键 + 滚轮描述符），移动指令改为 `07`（相对位移，有符号 16 位）；
固件把位移攒着，每 1ms 发一份报告，按两次移动指令的间隔（最多 16ms）摊开，像 1000Hz 的鼠标连续送出。

上位机按握手报告的版本自动选模式：2 = 绝对坐标，3 = 相对坐标。想退回去，烧回固件 2 即可，不用改配置。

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
