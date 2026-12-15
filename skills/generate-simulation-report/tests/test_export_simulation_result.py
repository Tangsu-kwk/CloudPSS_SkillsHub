import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).parents[1] / "scripts" / "export-simulation-result.py"
SPEC = importlib.util.spec_from_file_location("export_simulation_result", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class FakeJob:
    def __init__(self, result):
        self.result = result


class FakePowerFlowResult:
    def waitFor(self, timeout):
        self.timeout = timeout

    def getBuses(self):
        return [{"data": {"columns": [
            {"name": "Bus", "data": ["bus-1", "bus-2"]},
            {"name": "V / pu", "data": [1.0, 0.98]},
        ]}}]

    def getBranches(self):
        return [{"data": {"columns": [
            {"name": "Branch", "data": ["line-1"]},
            {"name": "P / MW", "data": [12.5]},
        ]}}]


class FakeEMTResult:
    def waitFor(self, timeout):
        self.timeout = timeout

    def getPlots(self):
        return [{"data": {"title": "转速"}}]

    def getPlotChannelNames(self, index):
        return ["wr1", "wr2"]

    def getPlotChannelData(self, index, name):
        return {
            "name": name,
            "x": [0.0, 0.1],
            "y": [1.0, 1.1] if name == "wr1" else [1.0, 0.9],
        }


class UnsupportedResult:
    def waitFor(self, timeout):
        self.timeout = timeout


class ExportSimulationResultTests(unittest.TestCase):
    def export(self, result, result_rid="result-123"):
        workspace = Path(tempfile.mkdtemp())
        with patch.object(MODULE.Job, "fetch", return_value=FakeJob(result)):
            summary = MODULE.export_result(result_rid, "secret-token", workspace)
        return workspace, summary

    def test_exports_powerflow_tables(self):
        workspace, summary = self.export(FakePowerFlowResult())
        output = workspace / "simulation-results" / "result-123"
        manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))

        self.assertEqual(summary["simulation_type"], "powerflow")
        self.assertEqual(manifest["simulation_type"], "powerflow")
        self.assertEqual((output / "buses.csv").read_text(encoding="utf-8").splitlines()[1], "bus-1,1.0")
        self.assertTrue(str(output).startswith(str(workspace.resolve())))

    def test_exports_emt_waveforms(self):
        workspace, summary = self.export(FakeEMTResult())
        output = workspace / "simulation-results" / "result-123"
        manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
        lines = (output / "plot_000.csv").read_text(encoding="utf-8").splitlines()

        self.assertEqual(summary["simulation_type"], "emt")
        self.assertEqual(manifest["files"][0]["channels"], ["wr1", "wr2"])
        self.assertEqual(lines, ["time,wr1,wr2", "0.0,1.0,1.0", "0.1,1.1,0.9"])

    def test_rejects_result_rid_that_can_escape_workspace(self):
        with self.assertRaises(ValueError):
            MODULE.output_directory(Path(tempfile.mkdtemp()), "../../outside")

    def test_token_is_not_written_to_output(self):
        workspace, _ = self.export(FakeEMTResult())
        for path in workspace.rglob("*"):
            if path.is_file():
                self.assertNotIn("secret-token", path.read_text(encoding="utf-8"))

    def test_rejects_unsupported_result_type(self):
        with self.assertRaises(TypeError):
            self.export(UnsupportedResult())

    def test_cli_uses_login_environment(self):
        env = {"CLOUDPSS_LOGIN_URL": "http://localhost:8080", "CLOUDPSS_LOGIN_TOKEN": "fake"}
        with patch.dict(os.environ, env, clear=True), patch.object(sys, "argv", ["export", "--result-rid", "result-123"]):
            self.assertEqual(MODULE.parse_args().token, "fake")
            MODULE.configure_endpoint()
            self.assertEqual(os.environ["CLOUDPSS_API_URL"], "http://localhost:8080/")

    def test_cli_requires_token_argument(self):
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "--result-rid",
                "result-123",
            ],
            env={key: value for key, value in os.environ.items()
                 if key not in {"CLOUDPSS_LOGIN_TOKEN", "CLOUDPSS_TOKEN"}},
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--token", result.stderr)


if __name__ == "__main__":
    unittest.main()
