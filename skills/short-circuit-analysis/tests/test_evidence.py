import csv
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from short_circuit import runtime
from screening import screen_result


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "analysis_result.json"
        self.rule = dict(id="peak", metric="steady_fault_peak_current", unit="kA",
                         limit_source="test", max=10)
        self.trace = dict(x=[i / 1000 for i in range(301)],
                          y=[20 if i == 121 else 5 for i in range(301)])
        self.analysis = dict(
            fault_type="single_phase_fault", target_fault_id="fault1",
            analysis_window=[0, 0.3], prefault_window=[0, 0.1001],
            fault_window=[0.1001, 0.2041], postfault_window=[0.2041, 0.3],
            declared_current_sources=[dict(component_id="F", channel="I",
                                           current_unit=dict(unit_scale_to_ka=1, normalized_unit="kA"))])
        self.result = self.compute()
        self.metrics = self.result["channels"][0]["analysis"]

    def compute(self, **options):
        result = Mock()
        result.getPlots.return_value = [{}]
        result.getPlotChannelNames.return_value = ["I"]
        result.getPlotChannelData.return_value = self.trace
        return runtime.run_short_circuit_analysis(
            SimpleNamespace(rid="model/test/source", name="test"),
            {"analysis": {**self.analysis, **options}}, job=SimpleNamespace(id="job1", result=result))

    def row(self, **changes):
        self.path.write_text(json.dumps(self.result), encoding="utf-8")
        return next(screen_result(self.path, [{**self.rule, **changes}]))

    def test_h01_trim_before_sampling(self):
        bounds = [0.1209, 0.1833]
        for result in (self.result, self.compute(steady_fault_window=bounds)):
            self.result = result
            row = self.row(window=bounds)
            self.assertEqual(row["status"], "above_limit")
            self.assertEqual((row["value"], row["excess"]), (20, 10))
            self.assertEqual(row["actual_sample_window_s"], [0.121, 0.183])
            self.assertAlmostEqual(row["window_s"][0], bounds[0])
            self.assertAlmostEqual(result["channels"][0]["analysis"]["steady_fault_rms_current"],
                                   math.sqrt((400 + 62 * 25) / 63))
            report = self.root / "report.md"
            runtime._write_analysis_markdown(report, result)
            self.assertIn("0.121", report.read_text(encoding="utf-8"))

    def test_h08_exact_trim_boundary(self):
        self.trace["y"][120] = 30
        options = dict(fault_window=[.1, .2], prefault_window=[0, .1], postfault_window=[.2, .3])
        for window in (None, [.12, .18]):
            result = self.compute(**options, steady_fault_window=window)
            metrics = result["channels"][0]["analysis"]
            self.assertEqual(metrics["steady_fault_window_start"], .12)
            self.assertEqual(metrics["steady_fault_peak_current"], 30)

    def test_h02_boundaries(self):
        for side, status in [("min", "below_limit"), ("max", "above_limit")]:
            rule = {side: 20, "max": 20 if side == "max" else 30}
            self.assertEqual(self.row(**rule)["status"], "within_limits")
            row = self.row(**rule, **{side + "_inclusive": False})
            self.assertEqual((row["status"], row["excess"]), (status, 0))
        self.assertEqual(self.row(min=25, max=30)["excess"], 5)

    def test_h03_invalid_values(self):
        for value in [-1, None, float("nan"), float("inf"), -float("inf"), True]:
            self.assertEqual(self.row(max=value)["reason"], "invalid_threshold")
        for value in [-1, None, float("nan"), float("inf")]:
            self.metrics[self.rule["metric"]] = value
            self.assertEqual(self.row()["reason"], "missing_or_invalid_metric")
        del self.metrics[self.rule["metric"]]
        self.assertEqual(self.row()["status"], "undetermined")

    def test_h04_units_and_source(self):
        self.assertEqual(self.row(unit="A")["reason"], "unit_mismatch")
        self.assertEqual(self.row(limit_source=" ")["reason"], "missing_limit_source")
        self.assertEqual(self.row(metric="peak_current")["reason"], "unsupported_metric")

    def test_h05_identity(self):
        for key in ("task_id", "model_rid", "fault_id"):
            self.assertEqual(self.row(**{key: "different"})["reason"], "result_selector_mismatch")
        self.assertEqual(self.row(component_id="other")["reason"], "channel_not_found")
        self.result["submission"] = {"source": "model/test/other"}
        self.assertEqual(self.row()["reason"], "model_identity_conflict")
        self.result["submission"] = {"task_id": "different"}
        self.assertEqual(self.row()["reason"], "task_identity_conflict")

    def test_h06_windows(self):
        self.assertEqual(self.row(window=[0, .1])["reason"], "window_mismatch")
        self.metrics["steady_fault_window_end"] = .21
        self.assertEqual(self.row()["reason"], "sample_window_mismatch")
        self.metrics["steady_fault_requested_window_s"] = [0, .1]
        self.assertEqual(self.row()["reason"], "analysis_window_conflict")

    def test_h07_batch_cli(self):
        self.row()
        second = self.root / "second.json"
        self.result["task_id"] = "job2"
        self.result["analysis"]["target_fault_id"] = "fault2"
        self.result["channels"].append(dict(self.result["channels"][0], channel="Ib",
                                            source={"component_id": "B"}, analysis={"method": "direct_current_channel"}))
        self.result["summary"]["channel_count"] = 2
        second.write_text(json.dumps(self.result), encoding="utf-8")
        rules = self.root / "rules.json"
        rules.write_text(json.dumps({"rules": [dict(self.rule, all_channels=True)]}))
        output = self.root / "out"
        subprocess.run([sys.executable, "-B", str(SCRIPTS / "analyze.py"), "screen",
                        "--result", self.path, "--result", second, "--rules", rules,
                        "--output-dir", output], check=True, capture_output=True)
        report = json.loads((output / "screening.json").read_bytes())
        with (output / "screening.csv").open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), len(report["rows"]))
        self.assertEqual([r["status"] for r in rows], ["above_limit", "above_limit", "undetermined"])
        self.assertEqual([r["task_id"] for r in rows], ["job1", "job2", "job2"])
        self.assertEqual([r["fault_id"] for r in rows], ["fault1", "fault2", "fault2"])
        for csv_row, original in zip(rows, report["rows"]):
            for key, value in original.items():
                if isinstance(value, (list, dict)):
                    self.assertEqual(json.loads(csv_row[key]), value)
                else:
                    self.assertEqual(csv_row[key], "" if value is None else str(value))

    def test_thermal_integral(self):
        # 103 ms, 5 kA constant plus one interior 20 kA sample.
        self.assertAlmostEqual(self.metrics["sample_i2t_ka2_s"], 25 * .103 + 375 * .001)
        self.assertAlmostEqual(self.metrics["sample_thermal_equivalent_ka"], math.sqrt(2.95 / .103))
        self.assertAlmostEqual(self.metrics["fault_crest_factor"], 20 / self.metrics["fault_rms_current"])
        self.trace["x"][121] += .0002
        self.trace["y"][122] = 10
        expected = 2.95 + 75 * .0009
        self.assertAlmostEqual(self.compute()["channels"][0]["analysis"]["sample_i2t_ka2_s"], expected)
