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
