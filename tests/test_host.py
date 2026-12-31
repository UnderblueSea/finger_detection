from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

from host.experiment import CsvRecorder, analyze, analyze_cues
from host.protocol import DeviceConfig, FrameStream, Sample, config_command

ROW = b"1040,850,520408,515000,-58000,BEND,BEND,BEND,1,1830,OK,52,515000,573000,1040,1000,50000,20000,0"
INVALID = b"1060,1690,,,,UNKNOWN,NONE,BEND,0,3800,ADC_RANGE,53,,,1040,1000,50000,20000,0"


class WireTests(unittest.TestCase):
    def test_split_and_multiple_frames(self):
        decoder = FrameStream()
        self.assertEqual(list(decoder.feed(b"random boot line\r\n" + ROW[:20])), [])
        sample, invalid, config = list(decoder.feed(
            ROW[20:] + b"\r\n" + INVALID + b"\n#CONFIG,1,50000,20000,1000,0,4,1500000,3300,6\r\n"
        ))
        self.assertIsInstance(sample, Sample)
        self.assertEqual((sample.event, sample.delta_1s_ohm), ("BEND", -58000))
        self.assertEqual((invalid.valid, invalid.adc_mv, invalid.resistance_raw_ohm),
                         (0, 1690, None))
        self.assertIsInstance(config, DeviceConfig)
        self.assertEqual(config.atten_db, 6)
        self.assertEqual(decoder.bad_frames, 0)

    def test_bad_frames_do_not_hide_next_sample(self):
        decoder = FrameStream()
        self.assertEqual(list(decoder.feed(b"x" * 650)), [])
        frames = list(decoder.feed(b"\n3,4\n\xff\n" + ROW + b"\n"))
        self.assertEqual(len(frames), 1)
        self.assertEqual(decoder.bad_frames, 3)

    def test_parameter_validation(self):
        self.assertEqual(config_command(5, 50000, 20000, 1200), b"SET,5,50000,20000,1200\n")
        for values in ((20000, 20000, 1000), (50000, 1000, 99), (50000, -1, 1000)):
            with self.assertRaises(ValueError):
                config_command(1, *values)

    def test_round_trip_and_report(self):
        first, second = list(FrameStream().feed(ROW + b"\n" + INVALID + b"\n"))
        third = replace(first, timestamp_ms=1100, seq=55, window_ms=1200, event="NONE")
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "simulated.csv"
            time = datetime.now(timezone.utc)
            with CsvRecorder(path) as recorder:
                for sample in (first, second, third):
                    recorder.append(sample, time)
            report = analyze(path, 500000)
            self.assertEqual(report["rows"], 3)
            self.assertEqual(report["valid"], 2)
            self.assertEqual(report["device_hz"], 50)
            self.assertEqual(report["rx_missing_rows"], 1)
            self.assertEqual(report["events"], {"BEND": 1})
            self.assertEqual(report["max_1s_span_ohm"], 58000)
            self.assertEqual(report["mean_error_pct"], 4.082)

    def test_guided_phase_assignment(self):
        bend, invalid = list(FrameStream().feed(ROW + b"\n" + INVALID + b"\n"))
        time = datetime.now(timezone.utc).replace(microsecond=0)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "samples.csv"
            with CsvRecorder(path) as recorder:
                recorder.append(bend, time + timedelta(milliseconds=200))
                recorder.append(invalid, time + timedelta(seconds=1))
            metadata = path.with_suffix(".json")
            metadata.write_text(json.dumps({
                "operator_confirmation": "as_cued",
                "cues": [{"key": "bend_1", "expected": "BEND", "host_time_iso": time.isoformat()},
                         {"key": "hold", "expected": "NONE",
                          "host_time_iso": (time + timedelta(seconds=1)).isoformat()}],
                "end_host_time_iso": (time + timedelta(seconds=2)).isoformat(),
            }))
            report = analyze_cues(path, metadata)
            first, second = report["phases"]
            self.assertEqual(first["events"], [{"event": "BEND", "after_cue_s": 0.2}])
            self.assertTrue(first["matches_cue"])
            self.assertEqual(second["invalid"], 1)
            self.assertEqual(second["events"], [])


if __name__ == "__main__":
    unittest.main()
