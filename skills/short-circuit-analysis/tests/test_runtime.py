import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import analyze
import screening
from short_circuit import runtime, task_recovery


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.task = str(uuid4())
        self.source = {"component_id": "f", "channel": "Ia", "signal_dimension": 3,
                       "current_unit": {"normalized_unit": "kA", "unit_scale_to_ka": 1}}
        self.bus = dict(self.source, component_id="b", channel="Ib")
        self.windows = dict(analysis_window=[0, 1], prefault_window=[0, 0.4],
                            fault_window=[0.4, 0.6], postfault_window=[0.6, 1])
        self.trace = {"x": [i / 1000 for i in range(1001)],
                      "y": [10 if i in (400, 600) else 0 for i in range(1001)]}
        self.result = Mock()
        self.result.getPlots.return_value = [{}]
        self.result.getPlotChannelNames.return_value = [
            f"{stem}:{i}" for stem in ("Ia", "Ib") for i in range(3)]
        self.result.getPlotChannelData.return_value = self.trace
        self.job = SimpleNamespace(id=self.task, result=self.result)
        self.model = SimpleNamespace(name="demo", rid="model/test/demo")
        self.config = {"analysis": dict(self.windows, fault_type="single_phase_fault",
                                        declared_current_sources=[self.source, self.bus])}

    def analyze(self, **channels):
        return runtime.run_short_circuit_analysis(
            self.model, dict(self.config, channels=channels), job=self.job)

    def test_doctor_missing_dependency(self):
        with patch.object(analyze.metadata, "version", side_effect=analyze.metadata.PackageNotFoundError):
            self.assertEqual(analyze.doctor()["status"], "issues")

    def test_source_selection(self):
        primary = self.analyze()
        self.assertEqual(len(primary["channels"]), 3)
        self.assertEqual(primary["channel_selection"]["skipped"][0]["reason"], "secondary_source")
        full = self.analyze(mode="all_declared")
        self.assertEqual(len(full["channels"]), 6)
        self.assertIsNone(screening.channel_inventory_error(full, full["channels"]))
        target = {"component_id": "b", "channel": "Ib"}
        selected = self.analyze(mode="explicit", targets=[target])
        self.assertEqual([c["channel"] for c in selected["channels"]], ["Ib:0", "Ib:1", "Ib:2"])
        with self.assertRaises(ValueError):
            self.analyze(mode="explicit", targets=[dict(target, channel="other")])

    def test_missing_waveform_coverage(self):
        self.result.getPlotChannelNames.return_value = ["Ia:0", "Ia:1", "Ia:2"]
        partial = self.analyze(mode="all_declared")
        self.assertEqual(screening.channel_inventory_error(partial, partial["channels"]),
                         "incomplete_channel_coverage")

    def test_boundaries_and_sparse_windows(self):
        metric = self.analyze()["channels"][0]["analysis"]
        self.assertEqual(metric["prefault_rms_current"], 0)
        self.assertAlmostEqual(metric["fault_rms_current"], (100 / 200) ** 0.5)
        self.assertAlmostEqual(metric["postfault_rms_current"], (100 / 401) ** 0.5)
        self.config["analysis"]["steady_fault_window"] = [0.45, 0.4501]
        sparse = self.analyze()
        self.assertIsNone(sparse["summary"]["max_steady_fault_rms_current"])
        self.assertEqual(sparse["channels"][0]["analysis"]["steady_fault_window_issue"],
                         "insufficient_samples")
        self.config["analysis"]["fault_window"] = [0.4001, 0.4009]
        with self.assertRaisesRegex(ValueError, "no samples"):
            self.analyze()

    def test_preflight(self):
        with self.assertRaisesRegex(ValueError, "overlap"):
            runtime._validate_window_order(dict(self.windows, prefault_window=[0, 0.5]), [0, 1])
        with self.assertRaisesRegex(ValueError, "inside"):
            runtime._validate_window_order(dict(self.windows, steady_fault_window=[0, 0.2]), [0, 1])

    def test_recovery_advice(self):
        with patch.object(task_recovery, "read_task") as status:
            for state, action in [("FAILED", "inspect_failure"), ("RUNNING", "resume"),
                                  ("COMPLETED", "resume")]:
                status.return_value = {"server_status": state}
                advice = runtime._recovery_advice(self.task, Path("demo"), TimeoutError())
                self.assertEqual(advice["next_action"], action)
            status.side_effect = TimeoutError()
            self.assertEqual(runtime._recovery_advice(self.task, Path("demo"), TimeoutError())
                             ["next_action"], "status")

    def test_empty_plots(self):
        model = Mock()
        job = model.runEMT.return_value
        job.status.return_value = 1
        job.result.getMessagesByType.return_value = []
        job.result.getPlots.return_value = []
        with self.assertRaisesRegex(RuntimeError, "no waveform"):
            runtime.run_emt(model)
        model.runEMT.assert_called_once()

    def test_recovery_publication(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            payload = json.dumps({"schema": 1, "resolved_config": self.config}).encode()
            receipt = {"source": self.model.rid, "task_id": self.task,
                       "analysis_context_sha256": hashlib.sha256(payload).hexdigest()}
            (root / "analysis-context.json").write_bytes(payload)
            (root / "submission.json").write_text(json.dumps(receipt))
            target = root / self.task
            target.mkdir()
            (target / "analysis_error.json").write_text("original")
            args = (self.model, self.job, self.config, {}, root, receipt)
            with patch.object(runtime, "_write_summary_csv", side_effect=OSError("interrupted")):
                with self.assertRaises(OSError):
                    runtime.write_analysis_artifacts(*args)
            self.assertFalse((target / "task.json").exists())
            runtime.write_analysis_artifacts(*args, recovered=True)
            self.assertTrue(runtime.complete_artifacts(target, self.task))
            with patch.object(task_recovery, "fetch_job_record_info") as remote:
                result = task_recovery.read_task(self.task, action="resume", output_dir=root)
                self.assertEqual(result["status"], "analysis_reused")
                remote.assert_not_called()
            self.assertEqual((target / "analysis_error.json").read_text(), "original")
            (target / "summary.csv").unlink()
            self.assertFalse(runtime.complete_artifacts(target, self.task))
            runtime.write_analysis_artifacts(*args, recovered=True)
            self.assertTrue(runtime.complete_artifacts(target, self.task))
