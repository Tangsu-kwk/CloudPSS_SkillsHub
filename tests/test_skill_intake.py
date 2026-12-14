"""Run with python -m unittest discover -s tests from the repository root."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import skill_intake as intake
import skill_intake_pr as worker


class IntakeTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(temp.name)
        self.git("init", "-q")
        self.skill("old")
        self.skill("common")
        self.write("old/scripts/edit.py", "def edit(): return 1")
        self.base = self.commit()

    def git(self, *args):
        return subprocess.check_output(["git", *args], stderr=subprocess.PIPE).decode().strip()

    def write(self, path, text):
        target = Path("skills", path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf8")

    def skill(self, name):
        self.write(name + "/SKILL.md", f"---\nname: {name}\ndescription: example\n---\nDo work.")

    def commit(self):
        self.git("add", "-A")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.org",
                 "commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def test_merge_and_remaining_reference(self):
        self.git("mv", "skills/old/scripts", "skills/common/scripts")
        self.git("rm", "-q", "skills/old/SKILL.md")
        self.write("common/guide.md", "Use skills/old/scripts/edit.py")
        report = intake.build_report(self.base, self.commit())
        common, old = report["skills"]
        self.assertEqual(old["status"], "removed")
        self.assertEqual(common["change"]["type"], "merge")
        self.assertEqual(common["change"]["moves"][0]["similarity"], 100)
        self.assertIn("skills/common/guide.md:1", common["change"]["references"])
        self.assertIn("旧路径", intake.render_markdown(report))

    def test_branch_divergence(self):
        self.skill("upstream")
        base = self.commit()
        self.git("checkout", "-q", "--detach", self.base)
        self.write("old/notes.md", "change")
        report = intake.build_report(base, self.commit())
        self.assertEqual([s["skill"] for s in report["skills"]], ["old"])
        self.assertEqual(report["skills"][0]["change"]["type"], "documentation")

    def test_binary_and_invalid_entry(self):
        self.write("broken/data", "test")
        Path("skills/broken/data").write_bytes(bytes([255]))
        item = intake.build_report(self.base, self.commit())["skills"][0]
        self.assertTrue(item["blocking_errors"])
        self.assertEqual(item["assets"][0]["bytes"], 1)

    def test_delete_only(self):
        self.git("rm", "-qr", "skills/old")
        with patch.object(intake, "request_review") as api:
            report = intake.build_report(self.base, self.commit(), "rules")
            api.assert_not_called()
        self.assertEqual(report["skills"][0]["change"]["retired"], ["old"])

    def test_outside_skill(self):
        Path("README.md").write_text("hello")
        self.assertEqual(intake.build_report(self.base, self.commit())["skills"], [])

    def test_comparison_and_retry(self):
        self.write("old/scripts/edit.py", "def edit(): return 2")
        response = dict(verdict="pass", workflows=[dict(task="edit", steps=["run"],
                        path=["skills/old/SKILL.md"], assessment="ok")],
                        findings=[], checks=[], unverified=[], summary="updated",
                        compatibility="same", verification="pending")
        with patch.object(intake, "request_review", side_effect=["{}", json.dumps(response)]) as api:
            report = intake.build_report(self.base, self.commit(), "rules")
        self.assertEqual(api.call_count, 2)
        change = api.call_args.args[1]["change"]
        self.assertIn("-def edit(): return 1", change["patch"])
        self.assertIn("skills/old/SKILL.md", change["previous_entries"])
        self.assertIn("workflow-v6", worker.report_comment(report, "owner"))
        self.assertIn("调用兼容性", intake.render_markdown(report))

    def test_timeout_and_no_candidate_execution(self):
        self.skill("fresh")
        self.write("fresh/run.py", "raise SystemExit(42)")
        with patch.object(intake, "request_review", side_effect=TimeoutError):
            item = intake.build_report(self.base, self.commit(), "rules")["skills"][0]
        self.assertEqual(item["change"]["type"], "added")
        self.assertEqual(item["review"]["error"], "TimeoutError")

    def test_origin_guard(self):
        change = {"files": {"new": "added", "moved": "added"},
                  "moves": [{"old": "old", "new": "moved", "similarity": 100}]}
        for path, origin in (("untouched", "introduced"), ("moved", "introduced"), ("new", "existing")):
            finding = {"path": path, "origin": origin}
            intake.validate_origin(finding, change)
            self.assertEqual(finding["origin"], "uncertain")
        with self.assertRaises(ValueError):
            intake.validate_origin({"path": "new"}, change)

    def test_rename(self):
        self.git("mv", "skills/old", "skills/new")
        self.skill("new")
        new, old = intake.build_report(self.base, self.commit())["skills"]
        self.assertEqual(new["change"]["type"], "migration")
        self.assertEqual(old["change"]["type"], "removed")

    def test_existing_v5_comment_prevents_automatic_republication(self):
        pr = {"number": 1, "state": "open", "base": {"ref": worker.TARGET, "sha": self.base},
              "head": {"sha": self.base}}
        marker = f"<!-- cloudpss-skill-intake:{self.base}:{self.base}:workflow-v5 -->"
        comments = [{"user": {"login": "owner"}, "body": marker}]
        with patch.object(worker, "pages", return_value=comments), patch.object(worker, "build_report") as build:
            worker.process(pr, Path("."), "owner", "owner", True)
            build.assert_not_called()
