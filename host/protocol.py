"""USB CSV frames and the device's small configuration protocol."""

from dataclasses import dataclass, fields

import serial

BAUD = 115200
MAX_LINE = 512
MOTIONS = frozenset(("UNKNOWN", "STILL", "BEND", "EXTEND"))
ACTIONS = frozenset(("BEND", "EXTEND"))
REASONS = frozenset(("OK", "ADC_READ", "ADC_CAL", "ADC_LOW", "ADC_HIGH", "ADC_RANGE", "DIVIDER"))


@dataclass(frozen=True, slots=True)
class Sample:
    timestamp_ms: int
    adc_mv: int | None
    resistance_raw_ohm: int | None
    resistance_filtered_ohm: int | None
    delta_1s_ohm: int | None
    motion: str
    event: str
    last_action: str
    valid: int
    adc_raw: int | None
    reason: str
    seq: int
    window_min_ohm: int | None
    window_max_ohm: int | None
    last_action_ms: int | None
    window_ms: int
    trigger_ohm: int
    reset_ohm: int
    config_seq: int


COLUMNS = tuple(field.name for field in fields(Sample))


@dataclass(frozen=True, slots=True)
class DeviceConfig:
    request_id: int
    trigger_ohm: int
    reset_ohm: int
    window_ms: int
    revision: int
    adc_gpio: int
    r_ref_ohm: int
    vcc_mv: int
    atten_db: int


@dataclass(frozen=True, slots=True)
class DeviceError:
    request_id: int
    reason: str


def optional_int(text):
    return int(text) if text else None


def parse_sample(row):
    (timestamp, mv, raw_r, filtered, delta, motion, event, action, valid,
     adc_raw, reason, seq, low, high, action_ms, window, trigger, reset, revision) = row

    if (motion not in MOTIONS or event not in ACTIONS | {"NONE"}
            or action not in ACTIONS | {"UNKNOWN"} or valid not in ("0", "1")
            or reason not in REASONS or (valid == "1") != (reason == "OK")):
        raise ValueError("invalid sample status")

    sample = Sample(int(timestamp), optional_int(mv), optional_int(raw_r),
                    optional_int(filtered), optional_int(delta), motion, event, action,
                    int(valid), optional_int(adc_raw), reason, int(seq), optional_int(low),
                    optional_int(high), optional_int(action_ms), int(window), int(trigger),
                    int(reset), int(revision))
    if (sample.timestamp_ms < 0 or sample.seq < 1 or sample.config_seq < 0
            or not config_valid(sample.trigger_ohm, sample.reset_ohm, sample.window_ms)
            or (sample.valid and (sample.adc_mv is None or sample.resistance_raw_ohm is None))
            or (not sample.valid and (sample.event != "NONE" or sample.motion != "UNKNOWN"))
            or (sample.last_action == "UNKNOWN") != (sample.last_action_ms is None)
            or (sample.last_action_ms is not None and not 0 <= sample.last_action_ms <= sample.timestamp_ms)):
        raise ValueError("inconsistent sample")
    return sample


def config_valid(trigger, reset, window):
    return 0 < trigger <= 5_000_000 and 0 <= reset < trigger and 100 <= window <= 3000


def config_command(request_id, trigger, reset, window):
    if not config_valid(trigger, reset, window):
        raise ValueError("需要 0 ≤ 复位阈值 < 动作阈值 ≤ 5000000 Ω，窗口 100～3000 ms")
    return f"SET,{request_id},{trigger},{reset},{window}\n".encode("ascii")


def parse_line(line):
    text = line.decode("ascii").rstrip("\r")
    if text.startswith("#CONFIG,"):
        config = DeviceConfig(*map(int, text.split(",")[1:]))
        if not config_valid(config.trigger_ohm, config.reset_ohm, config.window_ms):
            raise ValueError("invalid device config")
        return config
    if text.startswith("#ERROR,"):
        _, request_id, reason = text.split(",")
        return DeviceError(int(request_id), reason)
    if "," in text and text.partition(",")[0].isdigit():
        return parse_sample(text.split(","))
    return None


class FrameStream:
    """Preserve incomplete frames across reads and discard oversized lines."""

    def __init__(self):
        self.partial = bytearray()
        self.discarding = False
        self.bad_frames = 0

    def feed(self, chunk):
        incoming = chunk.split(b"\n")
        for index, part in enumerate(incoming):
            complete = index < len(incoming) - 1
            if not self.discarding:
                if len(self.partial) + len(part) > MAX_LINE:
                    self.partial.clear()
                    self.discarding = True
                    self.bad_frames += 1
                else:
                    self.partial.extend(part)
            if complete:
                if self.discarding:
                    self.discarding = False
                    continue
                try:
                    frame = parse_line(self.partial)
                except (ValueError, TypeError):
                    self.bad_frames += 1
                else:
                    if frame is not None:
                        yield frame
                finally:
                    self.partial.clear()


def open_serial(port):
    connection = serial.Serial(baudrate=BAUD, timeout=0.06, write_timeout=0.3, exclusive=True)
    connection.port = port
    connection.dtr = False
    connection.rts = False
    connection.open()
    return connection


def read_frames(connection, decoder):
    return decoder.feed(connection.read(min(4096, max(connection.in_waiting, 1))))
