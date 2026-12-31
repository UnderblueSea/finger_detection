"""Display timed cues while recording real samples and cue times."""

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime
import json
from pathlib import Path
from time import monotonic

from PyQt6 import QtCore, QtWidgets as Qt

from .experiment import CsvRecorder
from .monitor import SerialThread
from .protocol import DeviceConfig, Sample


@dataclass(frozen=True, slots=True)
class Cue:
    key: str
    title: str
    instruction: str
    seconds: float
    expected: str = "NONE"


def plan():
    cues = [Cue("baseline", "伸直，保持静止", "准备开始，接线保持不动。", 5)]
    for number in range(1, 4):
        cues.extend((
            Cue(f"bend_{number}", f"第 {number} 组 · 弯曲", "约半秒弯下，然后保持弯曲。", 3.5, "BEND"),
            Cue(f"extend_{number}", f"第 {number} 组 · 伸展", "约半秒伸直，然后保持静止。", 3.5, "EXTEND"),
        ))
    cues.extend((
        Cue("before_fast", "伸直，保持静止", "下一步是一次快速反向。", 4),
        Cue("fast_bend", "快速弯曲", "现在弯下。", 0.55, "BEND"),
        Cue("fast_extend", "立即伸展", "马上伸直，只做一次。", 1.25, "EXTEND"),
        Cue("after_fast", "伸直，保持静止", "动作已做完，等数据记录结束。", 5),
    ))
    return cues


def wall_time():
    return datetime.now().astimezone()


class Guided(Qt.QWidget):
    def __init__(self, port, path):
        super().__init__()
        self.setWindowTitle("水凝胶 · 定时动作实验")
        self.setMinimumSize(620, 320)
        self.setWindowFlag(QtCore.Qt.WindowType.WindowStaysOnTopHint)
        self.path = path
        self.port = port
        self.cues = plan()
        self.journal = []
        self.config = self.latest = self.recorder = None
        self.stage_index = -1
        self.stage_deadline = 0.0
        self.recorded_rows = 0
        self.bad_frames = 0
        self.status = "waiting"
        self.confirmation = "not_recorded"

        layout = Qt.QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        align = QtCore.Qt.AlignmentFlag.AlignCenter
        self.title = Qt.QLabel("准备好后点开始")
        self.title.setAlignment(align)
        self.title.setStyleSheet("font-size: 34px; font-weight: 600")
        self.instruction = Qt.QLabel("手指伸直，接线保持不动。每条动作只执行一次。")
        self.instruction.setAlignment(align)
        self.instruction.setWordWrap(True)
        self.instruction.setStyleSheet("font-size: 18px")
        self.countdown = Qt.QLabel("正在连接串口…")
        self.countdown.setAlignment(align)
        self.countdown.setStyleSheet("font-size: 22px")
        for widget in (self.title, self.instruction, self.countdown):
            layout.addWidget(widget, 1)
        self.start = Qt.QPushButton("开始")
        self.start.setMinimumHeight(48)
        self.start.setEnabled(False)
        self.start.clicked.connect(self.begin)
        layout.addWidget(self.start)
        self.buttons = Qt.QWidget()
        confirmation = Qt.QHBoxLayout(self.buttons)
        for text, key in (("全部按提示完成", "as_cued"), ("有偏差或不确定", "deviation_or_unsure")):
            button = Qt.QPushButton(text)
            button.setMinimumHeight(40)
            button.clicked.connect(lambda checked, value=key: self.report_confirmation(value))
            confirmation.addWidget(button)
        self.buttons.hide()
        layout.addWidget(self.buttons)

        self.worker = SerialThread(port, self)
        self.worker.frames.connect(self.ingest)
        self.worker.failed.connect(self.failed)
        self.worker.start()
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(20)

    def ingest(self, frames, bad_frames):
        self.bad_frames = bad_frames
        received = wall_time()
        for frame in frames:
            if isinstance(frame, DeviceConfig):
                self.config = frame
            elif isinstance(frame, Sample):
                self.latest = frame
                if self.recorder:
                    self.recorder.append(frame, received)
                    self.recorded_rows += 1
        if self.status == "waiting" and self.config and self.latest:
            self.countdown.setText("串口已连接，可以开始")
            self.start.setEnabled(True)

    def begin(self):
        try:
            self.recorder = CsvRecorder(self.path)
        except OSError as error:
            self.failed(str(error))
            return
        self.status = "recording"
        self.start.hide()
        self.stage_deadline = monotonic()
        self.tick()

    def tick(self):
        if self.status != "recording":
            return
        now = monotonic()
        if now >= self.stage_deadline:
            self.stage_index += 1
            if self.stage_index == len(self.cues):
                self.finish("complete")
                return
            cue = self.cues[self.stage_index]
            self.stage_deadline += cue.seconds
            self.journal.append({**asdict(cue), "host_time_iso": wall_time().isoformat(timespec="milliseconds"),
                                 "last_received_device_ms": self.latest.timestamp_ms})
            self.title.setText(cue.title)
            self.instruction.setText(cue.instruction)
        self.countdown.setText(f"{self.stage_deadline - now:.1f} s")

    def failed(self, message):
        if self.status == "recording":
            self.finish("serial_error")
        self.start.setEnabled(False)
        self.countdown.setText(message)

    def finish(self, result):
        self.status = result
        if self.recorder:
            self.recorder.close()
            self.recorder = None
        self.worker.requestInterruption()
        self.end_time = wall_time().isoformat(timespec="milliseconds")
        self.write_metadata()
        self.title.setText("记录完成" if result == "complete" else "记录已提前结束")
        self.instruction.setText("请确认刚才是否全部按提示完成。")
        self.countdown.setText(self.path.name)
        self.buttons.show()
        print(f"{self.path}: {self.recorded_rows} live rows, {result}", flush=True)

    def write_metadata(self):
        metadata = {
            "source": "hardware", "capture": self.status, "operator_confirmation": self.confirmation,
            "port": self.port, "rows": self.recorded_rows, "bad_frames": self.bad_frames,
            "device_config": asdict(self.config) if self.config else None,
            "cue_timing_note": "Host display cues, not independent measurements of finger motion.",
            "cues": self.journal, "end_host_time_iso": self.end_time,
        }
        self.path.with_suffix(".json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    def report_confirmation(self, value):
        self.confirmation = value
        self.write_metadata()
        self.buttons.setEnabled(False)
        self.instruction.setText("已保存动作确认，可以关闭窗口。")
        print(f"operator_confirmation={value}", flush=True)

    def closeEvent(self, event):
        if self.status == "recording":
            self.finish("interrupted")
        self.worker.requestInterruption()
        if not self.worker.wait(1000):
            event.ignore()
            return
        event.accept()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if args.out.suffix.lower() != ".csv" or args.out.exists() or args.out.with_suffix(".json").exists():
        parser.error("请使用未存在的 .csv 输出路径")
    app = Qt.QApplication([])
    window = Guided(args.port, args.out)
    window.show()
    window.raise_()
    window.activateWindow()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
