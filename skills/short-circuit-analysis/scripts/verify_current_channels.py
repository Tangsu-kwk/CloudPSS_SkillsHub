"""Offline checks for the current-signal selection used by run and resume."""

import unittest
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from short_circuit import runtime

from short_circuit.runtime import _select_declared_current_traces


class Result:
    def __init__(self, *plots):
        self.plots = plots

    def getPlots(self):
        return [{"title": f"Plot {index}"} for index in range(len(self.plots))]

    def getPlotChannelNames(self, index):
        return self.plots[index]

    def getPlotChannelData(self, index, name):
        return {"x": [0, 1], "y": [0, 2]}


class CurrentChannelTests(unittest.TestCase):
    def channels(self, result, dimension=None, limit=3):
        source = {"channel": "#I", "current_unit": {"signal_dimension": dimension}}
        return [row["channel"] for row in _select_declared_current_traces(result, limit, [source])]

    def test_wrong_trace(self):
        result = Result(["#I"])
        with patch.object(result, "getPlotChannelData", return_value={"name": "wrong", "x": [0], "y": [1]}):
            with self.assertRaises(ValueError):
                runtime._read_channel(result, 0, "#I")

    def test_memory_handoff_omits_model(self):
        rid = "model/example/demo"
        row = {"4": ["rec"]}
        cells = {"rec": {"definition": "model/CloudPSS/_newChannel", "canvas": "c",
                         "pins": {"0": "#I"}, "args": {"Name": "#I", "Dim": 1}},
                 "fault": {"canvas": "c", "args": {"I": "#I"}}}
        for key, cell in cells.items():
            cell.update(id=key, shape="diagram-component")
        job_rid = "function/CloudPSS/emtp"
        doc = {"rid": rid, "context": {}, "configs": [{"name": "C"}],
               "jobs": [{"rid": job_rid, "name": "J", "args": {"output_channels": [row]}}],
               "revision": {"hash": "base", "version": 5,
                            "implements": {"diagram": {"cells": cells, "canvas": []}}}}
        binding = dict(component="fault", recorder="rec", signal_arg="I", signal="#I", dimension=1,
                       job_index=0, config_index=0, job_name="J", config_name="C", job_rid=job_rid, output_row=row)
        digest = hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        record = dict(source_rid=rid, endpoint="https://new.invalid", baseline_revision="base",
                      digest=digest, binding=binding)
        snapshot = {"components": {"sensitive": "forbidden-marker"}, "model_json": doc,
                    "target_fault": {}, "declared_current_sources": [], "faults": {"active": [{}]}}
        env = {"CLOUDPSS_LOGIN_URL": record["endpoint"], "CLOUDPSS_LOGIN_TOKEN": "test-token",
               "CLOUDPSS_TOKEN": "obsolete", "CLOUDPSS_API_URL": "https://old.invalid"}
        with TemporaryDirectory() as work, patch.dict(os.environ, env), patch.multiple(
                runtime, inspect_model=lambda *a, **kw: snapshot,
                select_emt_schemes=lambda *a: dict(config_index=0, job_index=0),
                _simulation_window=lambda *a: [0, 4], _active_fault_window=lambda *a: [1, 2],
                _merge_analysis_config=lambda *a: {"analysis": {}},
                _validate_analysis_channel_prerequisites=lambda *a: None,
                run_emt=lambda *a, **kw: SimpleNamespace(id="example")), patch.object(
                runtime, "write_analysis_artifacts") as artifacts:
            runtime.analyze_model_from_source(rid, output_dir=work,
                memory_handoff=(SimpleNamespace(toJSON=lambda: doc), record))
            self.assertEqual(os.getenv("CLOUDPSS_TOKEN"), "test-token")
            self.assertNotIn("model_json", artifacts.call_args.args[3])
            for path in Path(work).rglob("*.json"):
                content = path.read_text(encoding="utf8")
                for forbidden in ("forbidden-marker", "model_json", "test-token", "implements"):
                    self.assertNotIn(forbidden, content)

    def test_scalar_formats(self):
        for name in ("#I", "#I:0"):
            with self.subTest(name=name):
                self.assertEqual(self.channels(Result([name]), 1), [name])

    def test_order_and_limit(self):
        result = Result(["#I:2", "#Other:1", "#I:0"], ["#I:1"])
        self.assertEqual(self.channels(result, 3, limit=2), ["#I:0", "#I:1"])

    def test_incomplete_vectors(self):
        for names, dimension in [(["#I:0", "#I:2"], None), (["#I:0", "#I:1"], 3)]:
            with self.subTest(names=names, dimension=dimension):
                with self.assertRaisesRegex(ValueError, "expected.*contiguous"):
                    self.channels(Result(names), dimension, limit=1)

    def test_duplicate_and_mixed_encodings(self):
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            self.channels(Result(["#I:0"], ["#I:0"]), 1)
        with self.assertRaisesRegex(ValueError, "Inconsistent"):
            self.channels(Result(["#I", "#I:0"]), 1)


if __name__ == "__main__":
    unittest.main()
