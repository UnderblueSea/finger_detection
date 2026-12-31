# finger_detection

ESP32-S3 水凝胶单通道弯折监测

[下载完整复现 ZIP](https://github.com/UnderblueSea/finger_detection/releases/tag/prototype-2026-12-31)

固件使用本机 ESP-IDF 5.5.6，目标为 ESP32-S3 N16R8。电脑端使用 Python 3.12、PySerial、PyQt6 和 PyQtGraph。

## 从这里开始

在 Ubuntu 24.04 x86_64、Python 3.12 和 ESP-IDF v5.5.6 上验证过。用板载原生 USB 串口。下文说明接线、协议和实验方法。首次复现请先读 [安装、烧录与复现步骤](REPRODUCE.md)，按接收方电脑上的实际串口操作。

| 路径 | 内容 |
| --- | --- |
| `main/`、`sdkconfig*.defaults` | 固件源码、ADC 配置和动作识别模块 |
| `host/`、`requirements*.txt` | 实时监测、定时动作提示、CSV 采集和分析 |
| `firmware_bin/6db/`、`firmware_bin/12db/` | 两套本次已烧录的预编译固件，含引导程序、分区表、应用、烧录参数及当时的完整配置参考 |
| `tests/` | C 算法测试和 Python 协议、记录与提示对齐测试 |
| `reports/` | 硬件报告、7 份原始实测 CSV、采集元数据、分析统计和测试回执 |

解压复现记录见 [转发包核验](reports/PACKAGE-CHECK.md)。

实测采样为 50 Hz。普通弯伸的阻值变化方向符合预期，事件可靠性仍未验收。0.5 MΩ 和 1 MΩ 固定负载实测尚未完成，模拟测试包含两个标称阻值的分压反算。

## 接线与上电

```text
ESP32-S3  3V3 ── 1.5 MΩ ──●── 水凝胶 ── GND
                          ├── GPIO4 (ADC1_CH3)
                          └── 10 nF（可选）── GND
```

- 上臂电阻由 1 MΩ 串联两个 1 MΩ 的并联组合得到。电容应靠近 GPIO4 与 GND，标记 103 表示 10 nF，104 表示 100 nF。
- 使用板上的原生 USB 口供电和通信，激励取板上的 **3V3**，与开发板共地。断电后改接分压电路。GPIO4 作为模拟输入，板上及外部接线均应留给本传感器。原生 USB 使用 GPIO19/20。
- 上电或复位时，CHIP_PU 升至 0.75 × VDD 后的前 5 ms，ADC 引脚应保持 **≤1.4 V 或 >2.0 V**。默认分压下，0.5、0.8、1 MΩ 的理想稳态电压分别约为 825、1148、1320 mV。对于真实水凝胶、开路、超过约 1.1 MΩ 的负载或不确定的接线，勿以稳态估值推出上电符合要求。台架上可先留开分压点至 GPIO4 的信号线，启动后再接入已共地的信号；烧录会触发复位，也应遵守此步骤。若需要每次自动上电，需实测上电波形，必要时使用延迟接入电路。
- 初始 6 dB 档按乐鑫标定有效范围 0～1600 mV 处理。超出范围或 ADC 码饱和时保留诊断数据，置 `valid=0`。结合分压点实测和接线排查后，确有需要时可切换 12 dB 档，按 0～2900 mV 重新校准和验证。衰减范围独立于上电要求。更换为 100 nF 能进一步降低噪声，但在高阻电路上也会减慢波形。
- 万用表在测量 MΩ 级分压时可能形成可观的并联负载。电阻用断电后脱离并联支路的值校准，电压报告应注明表计输入阻抗及是否在测量时接着表。

[乐鑫 ESP32-S3 ADC 硬件与上电说明](https://documentation.espressif.com/projects/esp-hardware-design-guidelines/en/latest/esp32s3/schematic-checklist.html#adc) · [ESP32-S3 ADC Oneshot](https://docs.espressif.com/projects/esp-idf/en/v5.5.6/esp32s3/api-reference/peripherals/adc_oneshot.html)

## 采样与动作判定

1. 20 ms 的 ESP 定时器唤醒 ADC 任务。12 bit ADC1 单次读取用 ESP32-S3 eFuse 曲线拟合换算 mV。分压反算使用整数 Ω，按 `Rref × Vadc / (Vcc − Vadc)` 四舍五入。ADC 读错、校准失败、原始码饱和、有效量程以外及无效分母都不会产生阻值或动作事件。
2. 5 个连续有效样本的尾随中值进入时间戳环形缓冲区。无效样本或超过 60 ms 的采样间断清空滤波及未完成的检测窗口，保留最近一次动作。5 点中值在 50 Hz 的正常单调段上约延迟两个点，约 40 ms。
3. 每个新点都与滚动窗口中的最早值、先前最高/最低值比较。默认窗口为 1000 ms，动作阈值为 50000 Ω，复位阈值为 20000 Ω。从先前局部峰值下降达到阈值判为 `BEND`，从先前局部谷值上升达到阈值判为 `EXTEND`。因此即使一次弯曲和伸展使首尾差回到零，也可以识别反向事件。反向事件的比较起点不得早于最近一次事件，避免重放旧极值。
4. 每次跨过动作阈值只发一次事件。方向性波动回落到复位阈值以内后，当前动作回到 `STILL` 并允许同方向再次触发。反向达到动作阈值可直接触发。初始化和不足整窗且未达到动作阈值时显示 `UNKNOWN`；若部分窗口已经有明确的阈值跨越，立即报告动作。最近一次确认动作单独保存，初始为 `UNKNOWN`。
5. 采样任务只向有界队列非阻塞投递。单独的 USB 任务发送 CSV，拥塞时允许丢遥测帧，`seq` 可检测缺帧。采样频率依据设备时间戳和序号计算，接收频率依据实际收到的帧数计算。

动作模块位于 [motion.c](main/motion.c)，每个 `motion_detector_t` 持有自己的历史和配置。分压计算与 5 点中值位于 [measure.c](main/measure.c)。

## CSV 协议

每行一个时间点，空白数字表示该项不可用。第一列是自 ESP32-S3 启动以来的毫秒数。

```text
timestamp_ms,adc_mv,resistance_raw_ohm,resistance_filtered_ohm,delta_1s_ohm,motion,event,last_action,valid,adc_raw,reason,seq,window_min_ohm,window_max_ohm,last_action_ms,window_ms,trigger_ohm,reset_ohm,config_seq
```

`delta_1s_ohm` 保留固定列名，内容为当前配置窗口最近值减最早值。默认正好为 1 s；改变窗口时以 `window_ms` 为准。`motion` 和 `last_action` 是不同状态，`event` 无新动作时为 `NONE`。`valid=1` 只表示本次 ADC 与分压计算有效，尚未满 5 点时滤波字段仍为空。无效行的 `adc_mv` 和 `adc_raw` 若有值，只用于诊断。电脑端 CSV 额外写入 `host_time_iso`，可用于与动作提示对照。

串口文本指令以 LF 或 CRLF 结束。`GET,id` 查询，`SET,id,trigger_ohm,reset_ohm,window_ms` 修改。响应是 `#CONFIG,id,trigger_ohm,reset_ohm,window_ms,config_seq,adc_gpio,r_ref_ohm,vcc_mv,atten_db`，错误响应以 `#ERROR` 开头。允许的窗口为 100～3000 ms，复位阈值须小于动作阈值。采样数据仍为逐行 CSV。

## 实验工具

```bash
tests/run_motion.sh
.venv/bin/python -m unittest discover -s tests -v

mkdir -p recordings
PORT="$(find /dev/serial/by-id -maxdepth 1 -name '*Espressif*' -print -quit)"
.venv/bin/python -m host.experiment capture --port "$PORT" \
  --seconds 32 --settle 2 --label '水凝胶静止' --out recordings/still.csv
.venv/bin/python -m host.experiment analyze recordings/still.csv
```

连续动作可用同一串口上的定时提示窗口。先关闭监测窗口，再运行下列命令。点「开始」后按提示完成三组普通弯伸和一次快速反向。CSV 记录设备数据，JSON 记录提示出现时刻与操作者确认；提示时间可对照事件，但没有独立测量手指实际动作的起始时刻。

```bash
.venv/bin/python -m host.guided --port "$PORT" --out recordings/guided.csv
.venv/bin/python -m host.experiment analyze recordings/guided.csv --cues recordings/guided.json
```

- **A 固定负载**：按两次换接 0.5 MΩ、1 MΩ 下臂，逐次记录 ADC 和反算值。有表计实测阻值时，在 `analyze` 中加 `--reference-ohm` 计算平均相对偏差；使用标称值时须注明。改变接线前断电。
- **B 静止**：记录至少 30 s，查看有效率、样本间隔、有效电压及阻值波动、1 s 最大首尾差、1 s 极值跨度和误触发次数。若两者接近阈值或明显超限，先核对 3V3、接触点、导线和输入电容、比较已知负载，再验动作。
- **C 单次**：保持伸直静止约 3 s，弯曲一次并保持约 3 s，再伸展一次并保持约 3 s，检查事件次序为 BEND、EXTEND，各一次。
- **D 连续**：先做三次常速弯伸，其间留开停顿，再做至少一次 1 s 内反向，记录实际做了几次和任何执行偏差，以实际事件逐项核对。人工记录的动作时刻可用于事件对照；没有同步真值时，记录只能说明事件序列，不能精确标定延迟。
- **E 模拟**：C 测试直接链接固件的测量和动作模块；Python 测试覆盖串口协议与 CSV 记录、分析。结果见 [自动测试输出](reports/automated-tests.txt)。硬件证据与状态见 [实测报告](reports/HARDWARE.md)。
