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
