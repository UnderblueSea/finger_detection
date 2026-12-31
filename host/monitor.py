"""Qt monitor for the single-channel hydrogel instrument."""

import argparse
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
from queue import Empty, Full, Queue
import shutil
from time import monotonic

import numpy as np
import pyqtgraph as pg
from PyQt6 import QtCore, QtWidgets as Qt
from serial.tools import list_ports

from .experiment import CsvRecorder
from .protocol import DeviceConfig, DeviceError, FrameStream, Sample, config_command, open_serial, read_frames

LABELS = {"UNKNOWN": "未知", "STILL": "静止", "BEND": "弯曲", "EXTEND": "伸展", "NONE": "—"}
EVENT_COLORS = {"BEND": "#f2ad62", "EXTEND": "#78deab"}
PLOT_CAPACITY = 1700


class SerialThread(QtCore.QThread):
    opened = QtCore.pyqtSignal()
    frames = QtCore.pyqtSignal(object, int)
    failed = QtCore.pyqtSignal(str)

    def __init__(self, port, parent=None):
        super().__init__(parent)
        self.port = port
        self.commands = Queue(maxsize=4)

    def run(self):
        decoder = FrameStream()
        try:
            with open_serial(self.port) as connection:
                self.opened.emit()
                connection.write(b"GET,1\n")
                while not self.isInterruptionRequested():
                    try:
                        command = self.commands.get_nowait()
                    except Empty:
                        pass
                    else:
                        connection.write(command)
                    frames = tuple(read_frames(connection, decoder))
                    if frames:
                        self.frames.emit(frames, decoder.bad_frames)
        except (OSError, ValueError) as error:
            self.failed.emit(str(error))


class Monitor(Qt.QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("水凝胶 · 单指弯折监测")
        self.resize(1020, 630)
        self.worker = None
        self.device = None
        self.last_error = ""
        self.latest = None
        self.last_frame_time = 0.0
        self.last_action_time = None
        self.action_key = None
        self.points = deque(maxlen=PLOT_CAPACITY)
        self.rates = deque(maxlen=251)
        self.bad_frames = 0
        self.missed = 0
        self.recorder = None
        self.recorded_path = None
        self.request_id = 1
        self.pending_command = None
        self.next_query_at = 0.0

        root = Qt.QWidget()
        self.setCentralWidget(root)
        layout = Qt.QVBoxLayout(root)

        connection = Qt.QHBoxLayout()
        self.ports = Qt.QComboBox()
        self.ports.setEditable(True)
        self.ports.setMinimumWidth(240)
        self.refresh_button = Qt.QPushButton("刷新串口")
        self.connect_button = Qt.QPushButton("连接")
        self.disconnect_button = Qt.QPushButton("断开")
        self.link_label = Qt.QLabel("未连接")
        for item in (Qt.QLabel("串口"), self.ports, self.refresh_button, self.connect_button,
                     self.disconnect_button, self.link_label):
            connection.addWidget(item)
        connection.addStretch()
        layout.addLayout(connection)

        metrics = Qt.QGridLayout()
        self.metrics = {}
        for index, (name, title) in enumerate((
            ("voltage", "ADC 电压"), ("resistance", "阻值（中值）"), ("delta", "窗口变化"),
            ("motion", "当前动作"), ("action", "最近动作"), ("rate", "采样 / 接收"),
        )):
            item = Qt.QLabel("—")
            item.setStyleSheet("font-weight: 600; font-size: 15px")
            self.metrics[name] = item
            metrics.addWidget(Qt.QLabel(title), 0, index)
            metrics.addWidget(item, 1, index)
            metrics.setColumnStretch(index, 1)
        layout.addLayout(metrics)
        self.measurement = Qt.QLabel("等待测量")
        layout.addWidget(self.measurement)

        self.plot = pg.PlotWidget(background="#14191c")
        self.plot.showGrid(x=True, y=True, alpha=0.2)
        self.plot.setLabel("left", "阻值", units="MΩ")
        self.plot.setLabel("bottom", "距最新样本的时间", units="s")
        self.plot.addLegend(offset=(-12, 12))
        self.curve = self.plot.plot(pen=pg.mkPen("#69cce6", width=2), name="5 点中值")
        self.markers = {}
        for action, symbol in (("BEND", "t"), ("EXTEND", "t1")):
            item = pg.ScatterPlotItem(symbol=symbol, size=10, brush=EVENT_COLORS[action],
                                      pen=None, name=LABELS[action])
            self.markers[action] = item
            self.plot.addItem(item)
        layout.addWidget(self.plot, 1)

        controls = Qt.QHBoxLayout()
        self.trigger = self.spin(1, 5_000_000, 50_000, 1000, " Ω")
        self.reset = self.spin(0, 4_999_999, 20_000, 1000, " Ω")
        self.window = self.spin(100, 3000, 1000, 20, " ms")
        self.apply_button = Qt.QPushButton("应用到设备")
        self.history = Qt.QComboBox()
        for seconds in (10, 20, 30):
            self.history.addItem(f"{seconds} s", seconds)
        self.history.setCurrentIndex(1)
        for item in (Qt.QLabel("动作阈值"), self.trigger, Qt.QLabel("复位阈值"), self.reset,
                     Qt.QLabel("检测窗口"), self.window, self.apply_button,
                     Qt.QLabel("曲线范围"), self.history):
            controls.addWidget(item)
        controls.addStretch()
        layout.addLayout(controls)
        self.config_label = Qt.QLabel("设备参数等待读取")
        layout.addWidget(self.config_label)

        record_controls = Qt.QHBoxLayout()
        self.start_record = Qt.QPushButton("开始记录")
        self.stop_record = Qt.QPushButton("停止记录")
        self.export_record = Qt.QPushButton("导出 CSV")
        self.record_label = Qt.QLabel("未记录")
        for item in (self.start_record, self.stop_record, self.export_record, self.record_label):
            record_controls.addWidget(item)
        record_controls.addStretch()
        layout.addLayout(record_controls)

        self.refresh_button.clicked.connect(self.refresh_ports)
        self.connect_button.clicked.connect(self.connect_port)
        self.disconnect_button.clicked.connect(self.disconnect_port)
        self.apply_button.clicked.connect(self.apply_config)
        self.start_record.clicked.connect(self.start_recording)
        self.stop_record.clicked.connect(self.stop_recording)
        self.export_record.clicked.connect(self.export_recording)
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.refresh_plot)
        self.timer.start(100)
        self.refresh_ports()
        self.sync_controls()

    @staticmethod
    def spin(low, high, value, step, suffix):
        control = Qt.QSpinBox()
        control.setRange(low, high)
        control.setValue(value)
        control.setSingleStep(step)
        control.setSuffix(suffix)
        return control

    def refresh_ports(self):
        current = self.ports.currentText()
        stable = sorted(Path("/dev/serial/by-id").glob("*"))
        paths = [str(path) for path in stable if path.is_char_device()]
        resolved = {str(Path(path).resolve()) for path in paths}
        paths.extend(info.device for info in list_ports.comports() if info.device not in resolved)
        self.ports.clear()
        self.ports.addItems(paths)
        if current:
            self.ports.setCurrentText(current)

    def sync_controls(self):
        connected = self.worker is not None
        self.ports.setEnabled(not connected)
        self.connect_button.setEnabled(not connected)
        self.refresh_button.setEnabled(not connected)
        self.disconnect_button.setEnabled(connected)
        parameters_ready = self.device is not None and connected and self.pending_command is None
        for widget in (self.apply_button, self.trigger, self.reset, self.window):
            widget.setEnabled(parameters_ready)
        self.start_record.setEnabled(connected and self.latest is not None and self.recorder is None)
        self.stop_record.setEnabled(self.recorder is not None)
        self.export_record.setEnabled(self.recorded_path is not None and self.recorder is None)

    def connect_port(self):
        port = self.ports.currentText().strip()
        if not port or self.worker is not None:
            return
        self.device = self.latest = self.pending_command = None
        self.last_error = ""
        self.last_frame_time = 0
        self.next_query_at = monotonic() + 2
        self.bad_frames = self.missed = 0
        self.reset_plot_history()
        self.link_label.setText("连接中")
        self.measurement.setText("等待测量")
        self.config_label.setText("设备参数等待读取")
        for item in self.metrics.values():
            item.setText("—")
        self.worker = SerialThread(port, self)
        self.worker.opened.connect(lambda: self.link_label.setText("已连接 · 等待数据"))
        self.worker.frames.connect(self.process_frames)
        self.worker.failed.connect(self.connection_error)
        self.worker.finished.connect(self.finish_disconnect)
        self.worker.start()
        self.sync_controls()

    def disconnect_port(self):
        if self.worker:
            self.link_label.setText("断开中")
            self.worker.requestInterruption()

    def connection_error(self, error):
        self.last_error = error

    def finish_disconnect(self):
        self.worker.deleteLater()
        self.worker = self.device = self.pending_command = None
        self.stop_recording()
        self.link_label.setText(f"串口错误 · {self.last_error}" if self.last_error else "已断开")
        self.sync_controls()

    def reset_plot_history(self):
        self.points.clear()
        self.rates.clear()
        self.action_key = self.last_action_time = None

    def process_frames(self, frames, bad_frames):
        self.bad_frames = bad_frames
        received = datetime.now().astimezone()
        for frame in frames:
            if isinstance(frame, DeviceConfig):
                self.read_device_config(frame)
            elif isinstance(frame, DeviceError):
                self.config_label.setText(f"参数未应用 · {frame.reason}")
                if self.pending_command and frame.request_id == self.pending_command[0]:
                    self.pending_command = None
            else:
                self.process_sample(frame, received)
        if self.latest is not None:
            self.display_latest()
        self.sync_controls()

    def read_device_config(self, config):
        self.device = config
        self.trigger.setValue(config.trigger_ohm)
        self.reset.setValue(config.reset_ohm)
        self.window.setValue(config.window_ms)
        if self.pending_command and config.request_id == self.pending_command[0]:
            self.pending_command = None
        self.config_label.setText(
            f"设备设置 · GPIO{config.adc_gpio} · {config.atten_db} dB · "
            f"Rref {config.r_ref_ohm:,} Ω · Vcc {config.vcc_mv} mV · 参数版本 {config.revision}"
        )

    def process_sample(self, sample, received):
        previous = self.latest
        if previous is not None and (sample.seq <= previous.seq or sample.timestamp_ms < previous.timestamp_ms):
            self.reset_plot_history()
            self.device = self.pending_command = None
            self.config_label.setText("设备重新启动，正在读取参数")
            self.next_query_at = 0.0
        elif previous is not None and sample.seq > previous.seq + 1:
            self.missed += sample.seq - previous.seq - 1
            self.points.append((previous.timestamp_ms + 1, np.nan, "NONE"))

        ohms = sample.resistance_filtered_ohm
        self.points.append((sample.timestamp_ms, ohms / 1_000_000 if ohms is not None else np.nan,
                            sample.event))
        self.rates.append((sample.timestamp_ms, sample.seq))
        key = (sample.last_action, sample.last_action_ms)
        if key != self.action_key:
            self.action_key = key
            self.last_action_time = (received - timedelta(milliseconds=sample.timestamp_ms - sample.last_action_ms)
                                     if sample.last_action_ms is not None else None)
        self.latest = sample
        self.last_frame_time = monotonic()
        if self.recorder:
            try:
                self.recorder.append(sample, received)
            except OSError as error:
                self.stop_recording()
                self.record_label.setText(f"记录失败 · {error}")

    def display_latest(self):
        sample = self.latest
        self.link_label.setText("已连接 · 115200")
        self.metrics["voltage"].setText(f"{sample.adc_mv} mV" if sample.adc_mv is not None else "—")
        raw = sample.resistance_raw_ohm
        filtered = sample.resistance_filtered_ohm
        delta = sample.delta_1s_ohm
        self.metrics["resistance"].setText(f"{filtered / 1_000_000:.4f} MΩ" if filtered is not None else "—")
        self.metrics["delta"].setText(f"{delta / 1000:+.1f} kΩ" if delta is not None else "—")
        self.metrics["motion"].setText(LABELS[sample.motion])
        shown_time = self.last_action_time.strftime("%H:%M:%S.%f")[:-3] if self.last_action_time else "—"
        self.metrics["action"].setText(f"{LABELS[sample.last_action]}  {shown_time}")
        oldest_ms, oldest_seq = self.rates[0]
        newest_ms, newest_seq = self.rates[-1]
        duration = (newest_ms - oldest_ms) / 1000
        if duration > 0:
            self.metrics["rate"].setText(f"{(newest_seq-oldest_seq)/duration:.1f} / "
                                         f"{(len(self.rates)-1)/duration:.1f} Hz")
        raw_text = f"{raw / 1_000_000:.4f} MΩ" if raw is not None else "—"
        validity = "有效" if sample.valid else f"无效 · {sample.reason}"
        self.measurement.setText(f"{validity} · 原始阻值 {raw_text} · 窗口 {sample.window_ms} ms · "
                                 f"缺帧 {self.missed} · 异常帧 {self.bad_frames}")

    def refresh_plot(self):
        now = monotonic()
        if (self.worker and self.device is None and self.last_frame_time
                and now >= self.next_query_at):
            try:
                self.worker.commands.put_nowait(b"GET,1\n")
            except Full:
                pass
            self.next_query_at = now + 2
        if self.pending_command and now >= self.pending_command[1]:
            self.pending_command = None
            self.config_label.setText("设备未确认参数，请重试或重新连接")
            self.sync_controls()
        if self.worker and self.last_frame_time and now - self.last_frame_time > 1.5:
            self.link_label.setText("串口已打开 · 暂无新数据")
        span = self.history.currentData()
        self.plot.setXRange(-span, 0, padding=0)
        recent = []
        if self.points:
            now = self.points[-1][0]
            recent = [((t - now) / 1000, value, event) for t, value, event in self.points
                      if now - t <= span * 1000]
        x = np.array([point[0] for point in recent], dtype=float)
        y = np.array([point[1] for point in recent], dtype=float)
        self.curve.setData(x, y, connect="finite")
        for action, item in self.markers.items():
            positions = [(t, value) for t, value, event in recent if event == action and np.isfinite(value)]
            item.setData(pos=positions)

    def apply_config(self):
        if self.worker is None:
            return
        request_id = self.request_id + 1
        try:
            command = config_command(request_id, self.trigger.value(), self.reset.value(), self.window.value())
            self.worker.commands.put_nowait(command)
        except ValueError as error:
            self.config_label.setText(str(error))
            return
        except Full:
            self.config_label.setText("发送队列忙，请重试")
            return
        self.request_id = request_id
        self.pending_command = (request_id, monotonic() + 2)
        self.config_label.setText("等待设备确认")
        self.sync_controls()

    def start_recording(self):
        base = Path("recordings")
        try:
            base.mkdir(exist_ok=True)
        except OSError as error:
            self.record_label.setText(f"无法创建记录目录 · {error}")
            return
        suggested = base / f"hydrogel-{datetime.now():%Y%m%d-%H%M%S}.csv"
        name, _ = Qt.QFileDialog.getSaveFileName(self, "选择记录文件", str(suggested), "CSV (*.csv)")
        if name:
            name = Path(name)
            try:
                self.recorder = CsvRecorder(name if name.suffix.lower() == ".csv" else name.with_suffix(".csv"))
            except OSError as error:
                self.record_label.setText(f"无法开始记录 · {error}")
                return
            self.recorded_path = self.recorder.path
            self.record_label.setText(f"正在记录 · {self.recorded_path.name}")
            self.sync_controls()

    def stop_recording(self):
        if self.recorder:
            recorder, self.recorder = self.recorder, None
            try:
                recorder.close()
                self.record_label.setText(f"已保存 · {recorder.path.name}")
            except OSError as error:
                self.record_label.setText(f"保存失败 · {error}")
            self.sync_controls()

    def export_recording(self):
        if self.recorded_path is None:
            return
        name, _ = Qt.QFileDialog.getSaveFileName(
            self, "导出记录副本", str(self.recorded_path.with_stem(self.recorded_path.stem + "-export")),
            "CSV (*.csv)"
        )
        if name:
            target = Path(name)
            if target.suffix.lower() != ".csv":
                target = target.with_suffix(".csv")
            try:
                shutil.copyfile(self.recorded_path, target)
                self.record_label.setText(f"已导出 · {target.name}")
            except OSError as error:
                self.record_label.setText(f"导出失败 · {error}")

    def closeEvent(self, event):
        self.stop_recording()
        if self.worker:
            self.worker.requestInterruption()
            if not self.worker.wait(1000):
                event.ignore()
                return
        event.accept()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", help="启动时连接到指定串口")
    args = parser.parse_args()
    application = Qt.QApplication([])
    monitor = Monitor()
    monitor.show()
    if args.port:
        monitor.ports.setCurrentText(args.port)
        QtCore.QTimer.singleShot(0, monitor.connect_port)
    return application.exec()


if __name__ == "__main__":
    raise SystemExit(main())
