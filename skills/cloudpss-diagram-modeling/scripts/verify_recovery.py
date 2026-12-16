"""Offline regression tests for both deployed SDK combinations."""
from contextlib import chdir, redirect_stdout
from copy import deepcopy
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from configure_cloudpss import configure_cloudpss
from memory_session import MemorySession
from model_diff import fingerprint, readback_report
from result_metrics import bind_channel, channel_index, in_window
from task_state import checkpoint
from verify_connections import model
from workspace import map_port, open_workspace, read
import checked_save
import run_selected


class Recovery(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"CLOUDPSS_LOGIN_URL": "https://new.invalid",
                                     "CLOUDPSS_LOGIN_TOKEN": "new",
                                     "CLOUDPSS_TOKEN": "old",
                                     "CLOUDPSS_API_URL": "https://old.invalid"})
        env.start()
        self.addCleanup(env.stop)
        self.source = model()
        self.source.getAllComponents()["a"].args["VBase"] = 500
        self.doc = self.source.toJSON()

    def test_official_checker(self):
        from auto_modeling.project_session import build_project_model
        from official_model_check import check_official
        report = check_official(build_project_model(), definitions={})
        self.assertEqual(report["status"], "checked", report)
        self.assertEqual(report["coverage"], ["expressions", "connectivity"])

    def test_login(self):
        configure_cloudpss("ignored.yaml")
        self.assertEqual(os.environ["CLOUDPSS_API_URL"], "https://new.invalid/")
        self.assertEqual(os.environ["CLOUDPSS_TOKEN"], "new")
        del os.environ["CLOUDPSS_LOGIN_TOKEN"]
        with self.assertRaises(ValueError):
            configure_cloudpss()

    def test_memory_edit(self):
        request = {"operation": "update_parameters", "component": "a",
                   "values": {"VBase": 220}, "units": {"VBase": "kV"}}
        fields = [{"items": [{"key": "VBase", "type": "real", "value": 500, "input": "constant", "unit": "kV"}]}]

        def definition(rid):
            return {"rid": rid, "parameters": fields}

        path = ("revision", "implements", "diagram", "cells", "a", "args", "VBase")
        with patch("memory_session.open_project", return_value=self.source), TemporaryDirectory() as work:
            with chdir(work):
                session = MemorySession(self.source.rid)
                with self.assertRaises(ValueError):
                    session.preview(request, allowed=[], resolve=definition)
                preview = session.preview(request, allowed=[path], resolve=definition)
                session.apply(preview["preview_id"])
                with self.assertRaises(ValueError):
                    session.apply(preview["preview_id"])
                self.assertEqual(session.inspect()["revision"]["implements"]["diagram"]["cells"]["a"]["args"]["VBase"], 220)
                self.assertEqual(self.source.getAllComponents()["a"].args["VBase"], 500)
                self.assertEqual(session.preview(request, allowed=[path], resolve=definition)["status"], "unchanged")
                self.assertEqual(list(Path(work).iterdir()), [])
                os.environ["CLOUDPSS_LOGIN_TOKEN"] = "switched"
                with self.assertRaises(ValueError):
                    session.validate()

    def test_save_request_and_readback(self):
        from auto_modeling.diagram_aux import model_from_document
        self.source.name = "sample"
        expected = deepcopy(self.source.toJSON())
        target = "model/example/new"
        revision_hash = "a" * 64

        def send(query, variables, **kwargs):
            if "resource(input:" in query:
                return {"data": {"resource": None}}
            payload = variables["input"]
            if "createModelRevision(" in query:
                expected["revision"].update({k: v for k, v in payload.items() if k != "parent"})
                expected["revision"]["hash"] = revision_hash
                return {"data": {"revision": {"hash": revision_hash}}}
            self.assertIn("createModel(", query)
            expected.update({k: v for k, v in payload.items() if k != "revision"})
            return {"data": {"resource": {"rid": target}}}

        receipts = []
        with patch("checked_save.project_exists", return_value=False), patch(
                "checked_save.open_project", side_effect=lambda rid: model_from_document(expected)), patch(
                "checked_save.graphql_request", side_effect=send), patch(
                "auto_modeling.project_persistence._current_user_name", return_value="example"):
            report, _ = checked_save.checked_save(self.source, target, record=receipts.append)
        self.assertTrue(report["readback_verified"], report)
        self.assertEqual([item["status"] for item in receipts], ["save_started", "saved"])

    def test_save_conflict(self):
        digest = fingerprint(self.doc)
        remote = model()
        with patch("checked_save.project_exists", return_value=True), patch(
                "checked_save.open_project", return_value=remote), patch(
                "checked_save.ProjectSession.save_project") as save:
            with self.assertRaises(ValueError):
                checked_save.checked_save(self.source, self.source.rid, baseline=digest)
            save.assert_not_called()

    def test_no_change_no_submit(self):
        with patch("checked_save.project_exists", return_value=True), patch(
                "checked_save.open_project", return_value=self.source), patch(
                "checked_save.ProjectSession.save_project") as save:
            receipt, _ = checked_save.checked_save(
                self.source, self.source.rid, baseline=fingerprint(self.doc))
            self.assertEqual(receipt["status"], "unchanged")
            save.assert_not_called()

    def test_readback(self):
        other = deepcopy(self.doc)
        other["updatedAt"] = "new"
        self.assertTrue(readback_report(self.doc, other)["readback_verified"])
        other["configs"][0]["name"] = "changed"
        self.assertFalse(readback_report(self.doc, other)["readback_verified"])

    def test_memory_run_reuses_job(self):
        with patch("memory_session.open_project", return_value=self.source), patch(
                "project_task.prepare_run_job", return_value={}), patch(
                "project_task.require_calculable"), patch.object(MemorySession, "validate"), patch(
                "project_task.submit_job_plan", return_value="job1") as submit:
            session = MemorySession(self.source.rid)
            self.assertEqual(session.run(0, 0), "job1")
            self.assertEqual(session.run(0, 0), "job1")
            submit.assert_called_once()

    def test_wrong_saved_hash(self):
        other = deepcopy(self.doc)
        other["revision"]["hash"] = "unexpected"
        self.assertFalse(readback_report(self.doc, other)["readback_verified"])

    def test_dynamic_pin_identity(self):
        from auto_modeling.dynamic_pins import check_pin_definitions
        definition = {"rid": "model/CloudPSS/_ChannelMerge"}
        args = {"In": [{"ɵid": "42", "0": "Uref", "3": 1, "4": 1}]}
        for key in ("id-42", "ɵid-42"):
            pins = check_pin_definitions(definition, args, {key: ""})
            self.assertEqual(pins[1]["key"], key)
        with self.assertRaises(ValueError):
            check_pin_definitions(definition, args, {"id-42": "", "ɵid-42": ""})

    def test_port(self):
        expected = {"name": "Uref", "connection": "input", "dim": [1, 1]}
        pins = [dict(expected, key="ɵid-42")]
        self.assertEqual(map_port(pins, expected), "ɵid-42")
        with self.assertRaises(ValueError):
            map_port(pins * 2, expected)

    def test_archive_entry(self):
        from result_metrics import main
        trace = {"name": "A", "x": [0, 1], "y": [3, 4]}
        record = {"key": "job", "job": {"id": "job", "status": "COMPLETED"},
                  "status": "completed", "stream_completeness": "normal_close",
                  "messages": [{"type": "plot", "verb": "create", "key": "p",
                                "data": {"traces": [trace], "layout": {}}}]}
        with TemporaryDirectory() as work, redirect_stdout(io.StringIO()):
            root = Path(work)
            archive, spec = root / "archive.json", root / "spec.json"
            archive.write_text(json.dumps(record))
            spec.write_text(json.dumps({"metrics": [{"channel": "A"}, {"channel": "missing"}]}))
            code = main(["--offline", "--job-id", "job", "--records", str(archive),
                         "--metrics", str(spec), "--out", str(root / "result")])
            result = read(root / "result/result.json")
            self.assertEqual(code, 2)
            self.assertEqual(result["invalid_metrics"], ["missing"])
            self.assertEqual(float(result["metrics"][0]["value"]), 4)

    def test_waveform(self):
        trace = {"name": "A", "x": [0, 1], "y": [1, 2]}
        idx = channel_index({"one": {"data": [trace]}, "two": {"data": [trace]}})
        self.assertIsNone(bind_channel(idx, "B", None)[0])
        self.assertIsNone(bind_channel(idx, "A", None)[0])
        self.assertIsNotNone(bind_channel(idx, "A", "one")[0])
        for x, y in [([0, 1], [1, float("nan")]), ([0, 0], [1, 2]), ([0, 0.5], [1, 2])]:
            with self.assertRaises(ValueError):
                in_window(x, y, {"start": 0, "end": 1})
        self.assertEqual(in_window([0, 1], [3, 4], {"start": 1}), [(1, 4)])

    def test_checkpoint_rejects_secret(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            doc = root / "original.json"
            doc.write_text(json.dumps(self.doc))
            open_workspace(root, document=doc)
            with self.assertRaises(ValueError):
                checkpoint(root, {"pending": "credential=" + os.environ["CLOUDPSS_LOGIN_TOKEN"]})
            self.assertFalse((root / "task_state.json").exists())

    def test_workspace_site_switch(self):
        with TemporaryDirectory() as work, patch("workspace.open_project", return_value=self.source):
            root = Path(work)
            configure_cloudpss()
            open_workspace(root, source=self.source.rid)
            os.environ["CLOUDPSS_LOGIN_URL"] = "https://other.invalid"
            with self.assertRaises(ValueError):
                checkpoint(root)

    def test_checkpoint(self):
        with TemporaryDirectory() as work:
            root = Path(work)
            doc = root / "original.json"
            doc.write_text(json.dumps(self.doc))
            open_workspace(root, document=doc)
            checkpoint(root, {"permissions": "read", "pending": "inspect"})
            self.assertFalse(checkpoint(root)["review_required"])
            state = read(root / "state.json")
            state["version"] = "changed"
            (root / "state.json").write_text(json.dumps(state))
            self.assertTrue(checkpoint(root)["review_required"])
            with self.assertRaises(ValueError):
                checkpoint(root, {"permissions": "run"})

    def test_submitted_id_survives_timeout(self):
        checks = {"preflight": {"status": "ok"}, "layout": {}, "official_check": {"status": "ok"}}
        selection = ({"index": 0, "name": "base"}, None)
        with TemporaryDirectory() as work, patch.multiple(
                run_selected, open_project=lambda rid: self.source, list_jobs=lambda m: [],
                list_configs=lambda m: [], resolve=lambda *a: selection,
                prepare_run_job=lambda *a: {"job_input_without_revision": {"args": {}}},
                check_model=lambda *a, **kw: checks), patch(
                "run_selected.submit_job_plan", return_value="job-1") as submit, patch(
                "run_selected.fetch_job_info", side_effect=TimeoutError), redirect_stdout(io.StringIO()):
            argv = ["--rid", self.source.rid, "--config", "base", "--job", "base", "--out", work]
            self.assertEqual(run_selected.main(argv), 2)
            self.assertEqual(read(Path(work) / "receipt.json")["job_id"], "job-1")
            with self.assertRaises(ValueError):
                run_selected.main(argv)
            submit.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
