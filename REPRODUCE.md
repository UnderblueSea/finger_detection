# 复现实验与开发环境

以 Ubuntu 24.04 x86_64、Python 3.12 和 ESP32-S3 N16R8 为已验证环境。把 ZIP 解压到路径中没有空格的目录。以下命令从包含 `README.md` 和 `CMakeLists.txt` 的工程根目录执行。首次安装软件依赖需要网络。

## 1. 无需开发板，先跑分析和自动测试

在 Ubuntu 安装 Python 虚拟环境和 C 编译器。已有工具时可直接开始创建虚拟环境。

```bash
sudo apt-get update
sudo apt-get install python3-venv build-essential
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-repro.txt
```

`requirements-repro.txt` 固定了此次验证的 Python 包版本。若在其他平台遇到指定 Qt 或 NumPy 轮子不可用，可以用 `requirements.txt` 安装兼容版本。

```bash
bash tests/run_motion.sh
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m host.experiment analyze reports/hydrogel-still-settled-10nf-12db.csv
.venv/bin/python -m host.experiment analyze reports/hydrogel-guided-motion.csv \
  --cues reports/hydrogel-guided-motion.json
```

用 [硬件报告](reports/HARDWARE.md) 和对应的 `*-summary.json` 核对统计。定时复测应得到 1841 行有效点、50 Hz、无缺帧、15 次 BEND 和 17 次 EXTEND。CSV 是硬件实测，自动测试是模拟。最后一次快速动作实际多做了一次，此事在报告及随附统计中有操作者补注；提示时间分析可用命令重新生成。

## 2. 接板与烧录预编译固件

请确认板卡是 **ESP32-S3、16 MB Flash**。按 [接线与上电说明](README.md#接线与上电) 核对 3V3、GND、1.5 MΩ 参考电阻、GPIO4 和可选电容。烧录会重启开发板；若不能确认 GPIO4 满足上电电压要求，先留开分压点至 GPIO4 的信号线，待启动后接回已共地的信号。烧录会覆盖板上的引导程序、分区表和应用，需保留旧数据时先备份。

1. 插入数据 USB 线并查询串口。在 Linux 优先使用新增的 `/dev/serial/by-id/` 链接；如果没有，选当前的 `/dev/ttyACM*`。Windows 从串口列表或设备管理器选实际 COM 号。
2. 关闭占用这一串口的终端或监测程序。Linux 若提示权限不足，查看设备所属组；Ubuntu 通常需要账号加入 `dialout`，修改后重新登录。
3. 复现原型末轮实测使用 **12 dB + 103（10 nF）**。先验初始配置则使用 **6 dB** 固件。每套目录内有独立的引导程序、分区表和应用，应整套烧录。

```bash
.venv/bin/python -m pip install esptool==4.14.0
.venv/bin/python -m serial.tools.list_ports -v
ls -l /dev/serial/by-id/
PORT=/dev/ttyACM0  # 改成接收方开发板的实际路径
(
  cd firmware_bin/12db
  ../../.venv/bin/python -m esptool --chip esp32s3 --port "$PORT" \
    --before usb_reset --after watchdog_reset write_flash "@flash_args"
)
```

复现 6 dB 时，将上述目录换为 `firmware_bin/6db`。自动进入下载模式失败时，按住 BOOT，点按 EN 后松开 BOOT；确认串口路径，再把命令的 `--before usb_reset` 换成 `--before no_reset`。本原型用原生 USB Serial/JTAG 烧录和传输。烧录完成后重新检查串口，系统编号可能变化。

Windows 接收方可在 PowerShell 中用以下命令运行电脑端及烧录，`COM5` 是示例。整套复现验收是在 Ubuntu 上完成的。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-repro.txt "esptool==4.14.0"
.\.venv\Scripts\python.exe -m serial.tools.list_ports -v
$Port = "COM5"
Push-Location firmware_bin/12db
..\..\.venv\Scripts\python.exe -m esptool --chip esp32s3 --port $Port --before usb_reset --after watchdog_reset write_flash "@flash_args"
Pop-Location
.\.venv\Scripts\python.exe -m host.monitor --port $Port
```

[乐鑫烧录指南](https://docs.espressif.com/projects/esptool/en/release-v4/esp32s3/esptool/flashing-firmware.html) · [ESP32-S3 ADC 上电要求](https://documentation.espressif.com/projects/esp-hardware-design-guidelines/en/latest/esp32s3/schematic-checklist.html#adc)

## 3. 打开监测窗口与记录新数据

```bash
.venv/bin/python -m host.monitor
```

如果系统没有图形桌面，先在带桌面的会话里启动监测窗口。Ubuntu 上遇到 Qt 的 `xcb` 依赖错误时，可检查 `libxcb-cursor0`、`libxkbcommon-x11-0`、`libgl1` 和 `libegl1` 是否已安装。[Qt X11 依赖](https://doc.qt.io/qt-6/linux-requirements.html)

选择串口并连接。界面应读取到 GPIO4、Rref 1500000 Ω、Vcc 3300 mV、115200 和实际衰减。正常连接时可查看波形、频率、动作及最近一次事件。选「开始记录」生成 CSV，停止后可导出。做定时动作验证时先断开监测窗口，串口由提示程序独占。

```bash
mkdir -p recordings
.venv/bin/python -m host.guided --port "$PORT" --out recordings/guided.csv
.venv/bin/python -m host.experiment analyze recordings/guided.csv --cues recordings/guided.json
```

换线、重新上电或改变硬件后，先做至少 30 秒静止测试。详细接线、实验顺序和合格判断见 [项目说明](README.md)。

## 4. 从源码重新编译

安装官方 **ESP-IDF v5.5.6**。Linux 可以使用以下方式，也可从官方发布页下载该版本的完整发布 ZIP。首次克隆或解压到路径中没有空格的目录。

```bash
sudo apt-get install git wget flex bison gperf python3-pip python3-venv cmake ninja-build ccache libffi-dev libssl-dev dfu-util libusb-1.0-0
ESP_IDF_DIR=~/esp/esp-idf-v5.5.6
mkdir -p "$(dirname "$ESP_IDF_DIR")"
git clone --depth 1 --recurse-submodules --shallow-submodules --branch v5.5.6 \
  https://github.com/espressif/esp-idf.git "$ESP_IDF_DIR"
(cd "$ESP_IDF_DIR" && ./install.sh esp32s3)
source "$ESP_IDF_DIR/export.sh"
idf.py --version
```

同一个终端回到本资料根目录。默认源码档为 6 dB，另有显式 12 dB 配置。分别生成配置文件，避免上次编译的生成配置覆盖这次想选的衰减档。

```bash
mkdir -p build/6db build/12db
IDF_PY_BUILD_JOBS=2 idf.py -B build/6db -D SDKCONFIG="$PWD/build/6db/sdkconfig" \
  -D SDKCONFIG_DEFAULTS=sdkconfig.defaults build

IDF_PY_BUILD_JOBS=2 idf.py -B build/12db -D SDKCONFIG="$PWD/build/12db/sdkconfig" \
  -D 'SDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.12db.defaults' build
```

各档生成的同名 `hydrogel_monitor.bin`、`bootloader/bootloader.bin`、`partition_table/partition-table.bin` 和 `flash_args` 均在相应构建目录。需要校准电阻、电压或修改 ADC 引脚时，将同一条命令末尾的 `build` 换成 `menuconfig`，选择「Hydrogel single-channel monitor」。修改后用原构建命令重新编译。预编译包中的 `sdkconfig.reference` 记录了原始参数。新的构建会写入新的构建时间。

例如，烧录自己编出的 12 dB 版：

```bash
(
  cd build/12db
  python -m esptool --chip esp32s3 --port "$PORT" \
    --before usb_reset --after watchdog_reset write_flash "@flash_args"
)
```

VS Code 也可打开解压后的工程根目录，安装乐鑫 ESP-IDF 扩展并选择接收方已安装的 v5.5.6 和当前串口。默认工程设置为两个编译任务，12 dB 配置沿用上述独立构建命令。

[乐鑫 v5.5.6 安装指南](https://docs.espressif.com/projects/esp-idf/en/v5.5.6/esp32s3/get-started/linux-macos-setup.html) · [完整发布包](https://github.com/espressif/esp-idf/releases/tag/v5.5.6)
