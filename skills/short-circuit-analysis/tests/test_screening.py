import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from screening import screen_result


class ScreeningTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "analysis_result.json"
        self.metrics = {"method": "direct_current_channel", "fault_rms_current": 8}
        self.result = {
            "task_id": "test",
            "analysis": {"fault_window": [0.1, 0.2]},
            "channels": [{"kind": "current", "channel": "Ia", "analysis": self.metrics,
                          "unit": {"normalized_unit": "kA"}}],
        }

    def screen(self, **options):
        rule = {"id": "r", "metric": "fault_rms_current", "max": 10,
                "unit": "kA", "limit_source": "test", **options}
        self.path.write_text(json.dumps(self.result), encoding="utf-8")
        return list(screen_result(self.path, [rule]))

    def test_limits(self):
        for key in ("min", "max"):
            self.assertEqual(self.screen(**{key: -1})[0]["reason"], "invalid_threshold")
        self.assertEqual(self.screen(max=0)[0]["status"], "above_limit")
        self.assertEqual(self.screen(max=8)[0]["status"], "within_limits")
        self.assertEqual(self.screen(max=8, max_inclusive=False)[0]["status"], "above_limit")

    def test_sample_evidence(self):
        self.assertEqual(self.screen()[0]["status"], "within_limits")
        self.metrics["fault_window_start"] = 0.10025
        self.assertEqual(self.screen()[0]["reason"], "invalid_sample_window")
        self.metrics["fault_window_end"] = 0.20000000001
        self.assertEqual(self.screen()[0]["status"], "within_limits")
        self.metrics.update(fault_window_start=0.3, fault_window_end=0.4)
        self.assertEqual(self.screen()[0]["reason"], "sample_window_mismatch")

    def test_channel_coverage(self):
        self.result["summary"] = {"channel_count": 2}
        rows = self.screen(all_channels=True)
        self.assertEqual(rows[0]["reason"], "channel_count_mismatch")
        self.assertEqual(rows[0]["status"], "undetermined")
        self.assertEqual(rows[1]["status"], "within_limits")
        self.result["channels"].append({"kind": "current"})
        self.assertEqual(self.screen(all_channels=True)[0]["reason"], "invalid_channel_record")
        self.result["channels"][1] = {"kind": "equivalent_current"}
        self.assertEqual(len(self.screen(all_channels=True)), 1)
