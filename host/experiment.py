"""Capture actual serial measurements and analyze recorded CSV files."""

import argparse
from bisect import bisect_right
from collections import Counter
import csv
from dataclasses import asdict
from datetime import datetime
import json
import math
from pathlib import Path
from time import monotonic

from .protocol import COLUMNS, DeviceConfig, FrameStream, Sample, open_serial, parse_sample, read_frames


class CsvRecorder:
    def __init__(self, path):
        self.path = Path(path)
        self.file = self.path.open("x", newline="", encoding="utf-8")
        self.writer = csv.writer(self.file)
        self.writer.writerow((*COLUMNS, "host_time_iso"))
        self.last_flush = monotonic()

    def append(self, sample, received_at):
        self.writer.writerow((*[getattr(sample, name) for name in COLUMNS], received_at.isoformat(
            timespec="milliseconds"
        )))
        if monotonic() - self.last_flush >= 1:
            self.file.flush()
            self.last_flush = monotonic()

    def close(self):
        self.file.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class Stats:
    def __init__(self):
        self.count = 0
        self.mean = 0.0
        self.m2 = 0.0
        self.low = None
        self.high = None

    def add(self, value):
        if value is None:
            return
        self.count += 1
        difference = value - self.mean
        self.mean += difference / self.count
        self.m2 += difference * (value - self.mean)
        self.low = value if self.low is None else min(self.low, value)
        self.high = value if self.high is None else max(self.high, value)

    def summary(self):
        if not self.count:
            return None
        return {"n": self.count, "min": self.low, "max": self.high,
                "p2p": self.high - self.low, "mean": round(self.mean, 3),
                "stddev": round(math.sqrt(max(0, self.m2) / self.count), 3)}


def analyze(path, reference_ohm=None):
    voltage, raw, filtered, intervals = Stats(), Stats(), Stats(), Stats()
    reasons, motions, events, windows = Counter(), Counter(), Counter(), Counter()
    first = previous = None
    rows = valid = gaps = discontinuities = elapsed = generated = 0
    max_delta = max_span = max_default_delta = max_default_span = None
    event_trace = []
    with Path(path).open(newline="", encoding="utf-8") as file:
        reader = csv.DictReader(file)
        if not set(COLUMNS).issubset(reader.fieldnames or ()):
            raise ValueError("CSV header is missing firmware columns")
        for index, row in enumerate(reader, start=2):
            try:
                sample = parse_sample([row[name] for name in COLUMNS])
            except (ValueError, TypeError) as error:
                raise ValueError(f"{path}:{index}: {error}") from error
            if first is None:
                first = sample.timestamp_ms
            if previous is not None:
                dt = sample.timestamp_ms - previous.timestamp_ms
                step = sample.seq - previous.seq
                if dt < 0 or step <= 0:
                    discontinuities += 1
                else:
                    elapsed += dt
                    generated += step
                    gaps += step - 1
                    if step == 1:
                        intervals.add(dt)
            previous = sample
            rows += 1
            valid += sample.valid
            reasons[sample.reason] += 1
            motions[sample.motion] += 1
            windows[sample.window_ms] += 1
            if sample.valid:
                voltage.add(sample.adc_mv)
                raw.add(sample.resistance_raw_ohm)
                filtered.add(sample.resistance_filtered_ohm)
            if sample.delta_1s_ohm is not None:
                absolute = abs(sample.delta_1s_ohm)
                max_delta = absolute if max_delta is None else max(max_delta, absolute)
                if sample.window_ms == 1000:
                    max_default_delta = (absolute if max_default_delta is None
                                         else max(max_default_delta, absolute))
            if sample.window_min_ohm is not None and sample.window_max_ohm is not None:
                span = sample.window_max_ohm - sample.window_min_ohm
                max_span = span if max_span is None else max(max_span, span)
                if sample.window_ms == 1000:
                    max_default_span = span if max_default_span is None else max(max_default_span, span)
            if sample.event != "NONE":
                events[sample.event] += 1
                if len(event_trace) < 100:
                    event_trace.append({"timestamp_ms": sample.timestamp_ms, "event": sample.event,
                                        "host_time_iso": row.get("host_time_iso"),
                                        "resistance_ohm": sample.resistance_filtered_ohm,
                                        "delta_ohm": sample.delta_1s_ohm})
    return {
        "rows": rows, "valid": valid, "elapsed_s": elapsed / 1000,
        "device_hz": round(1000 * generated / elapsed, 4) if elapsed else None,
        "rx_missing_rows": gaps, "discontinuities": discontinuities,
        "consecutive_interval_ms": intervals.summary(), "reasons": dict(reasons),
        "motions": dict(motions), "adc_mv": voltage.summary(),
        "resistance_raw_ohm": raw.summary(), "resistance_filtered_ohm": filtered.summary(),
        "window_ms_counts": dict(windows), "max_abs_window_delta_ohm": max_delta,
        "max_window_span_ohm": max_span, "max_abs_1s_delta_ohm": max_default_delta,
        "max_1s_span_ohm": max_default_span, "events": dict(events), "first_100_events": event_trace,
        "mean_error_pct": (round((raw.mean - reference_ohm) * 100 / reference_ohm, 3)
                           if reference_ohm and raw.count else None),
    }


def analyze_cues(path, metadata_path):
    with Path(metadata_path).open(encoding="utf-8") as stream:
        metadata = json.load(stream)
    cues = metadata["cues"]
    starts = [datetime.fromisoformat(cue["host_time_iso"]) for cue in cues]
    end = datetime.fromisoformat(metadata["end_host_time_iso"])
    stages = [{"cue": cue["key"], "expected": cue["expected"], "rows": 0, "invalid": 0,
               "events": [], "filtered_ohm": Stats()} for cue in cues]
    with Path(path).open(newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            time = datetime.fromisoformat(row["host_time_iso"])
            index = bisect_right(starts, time) - 1
            if index < 0 or time >= end:
                continue
            stage = stages[index]
            stage["rows"] += 1
            if row["valid"] == "0":
                stage["invalid"] += 1
            elif row["resistance_filtered_ohm"]:
                stage["filtered_ohm"].add(int(row["resistance_filtered_ohm"]))
            if row["event"] != "NONE":
                stage["events"].append({"event": row["event"],
                                        "after_cue_s": round((time - starts[index]).total_seconds(), 3)})

    for stage in stages:
        stage["filtered_ohm"] = stage["filtered_ohm"].summary()
        expected = [] if stage["expected"] == "NONE" else [stage["expected"]]
        stage["matches_cue"] = stage["filtered_ohm"] is not None and [
            e["event"] for e in stage["events"]
        ] == expected
    return {"operator_confirmation": metadata.get("operator_confirmation"),
            "timing_note": "Compared to display cues. Actual motion onset is not measured.",
            "phases": stages}


def capture(port, path, seconds, label, settle_seconds=0):
    """Keep a valid recording when stopped early and describe its actual extent."""
    config = first = last = None
    decoder = FrameStream()
    rows = 0
    started = monotonic()
    deadline = started + settle_seconds + seconds + 10
    with open_serial(port) as connection, CsvRecorder(path) as recorder:
        connection.write(b"GET,1\n")
        try:
            while monotonic() < deadline:
                for frame in read_frames(connection, decoder):
                    if isinstance(frame, DeviceConfig):
                        config = frame
                    if not isinstance(frame, Sample) or monotonic() - started < settle_seconds:
                        continue
                    received = datetime.now().astimezone()
                    recorder.append(frame, received)
                    rows += 1
                    if first is None:
                        first = frame.timestamp_ms
                        print(f"开始记录 {label}", flush=True)
                    last = frame.timestamp_ms
                    if last - first >= seconds * 1000:
                        break
                if last is not None and last - first >= seconds * 1000:
                    break
        except KeyboardInterrupt:
            pass
    complete = last is not None and last - first >= seconds * 1000
    metadata_path = Path(path).with_suffix(".json")
    with metadata_path.open("x", encoding="utf-8") as stream:
        json.dump({"source": "hardware", "label": label, "port": port, "rows": rows,
                   "requested_s": seconds, "board_elapsed_s": (last-first)/1000 if rows else 0,
                   "complete": complete, "bad_frames": decoder.bad_frames,
                   "device_config": asdict(config) if config else None}, stream, indent=2,
                  ensure_ascii=False)
        stream.write("\n")
    return complete


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    take = commands.add_parser("capture")
    take.add_argument("--port", required=True)
    take.add_argument("--out", required=True, type=Path)
    take.add_argument("--seconds", required=True, type=float)
    take.add_argument("--settle", default=0, type=float)
    take.add_argument("--label", required=True)
    stats = commands.add_parser("analyze")
    stats.add_argument("path", type=Path)
    stats.add_argument("--reference-ohm", type=float)
    stats.add_argument("--cues", type=Path, help="guided 实验保存的提示时间 JSON")
    args = parser.parse_args()
    if args.command == "capture":
        if (not math.isfinite(args.seconds) or args.seconds <= 0
                or not math.isfinite(args.settle) or args.settle < 0):
            parser.error("--seconds 必须大于 0，--settle 必须非负")
        if args.out.exists() or args.out.with_suffix(".json").exists():
            parser.error("请为新的记录指定不同的 CSV 路径")
        if args.out.suffix.lower() != ".csv":
            parser.error("--out 必须是 .csv 路径")
        if not capture(args.port, args.out, args.seconds, args.label, args.settle):
            parser.exit(1, "采样提前结束，已保留收到的 CSV 行。\n")
    else:
        if args.reference_ohm is not None and (
                not math.isfinite(args.reference_ohm) or args.reference_ohm <= 0):
            parser.error("--reference-ohm 必须大于 0")
        report = analyze(args.path, args.reference_ohm)
        if args.cues:
            report["guided_cues"] = analyze_cues(args.path, args.cues)
        print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
