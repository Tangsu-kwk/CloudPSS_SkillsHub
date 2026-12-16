"""Optional non-model checkpoint bound to a specific workspace version."""
import argparse
import json
import os
from pathlib import Path

from configure_cloudpss import configure_cloudpss, current_endpoint
from workspace import atomic_write, read, writer

FIELDS = {"objective", "permissions", "restrictions", "completed", "ruled_out",
          "pending", "job_id", "acceptance", "next_step", "saved_rid"}


def checkpoint(root, updates=None, *, config=None):
    with writer(root):
        state = read(root / "state.json")
        endpoint = state.get("endpoint")
        if endpoint:
            configure_cloudpss(config)
            if endpoint != current_endpoint():
                raise ValueError("Check the original workspace site before resuming")
        path = root / "task_state.json"
        previous = read(path) if path.exists() else {}
        if previous and (previous["endpoint"], previous["source_rid"]) != (endpoint, state["source_rid"]):
            raise ValueError("Task belongs to another source")
        version = state["version"]
        stale = previous.get("version") != version
        if updates is None:
            return {"task": previous, "current_version": version, "review_required": stale,
                    "save_attempts": [read(item) for item in root.glob("save-*.json")]}
        if not isinstance(updates, dict) or set(updates) - FIELDS:
            raise ValueError("Only named task summary fields may be stored")
        if any(not isinstance(value, str) for value in updates.values()):
            raise ValueError("Use concise text values only")
        for key in ("CLOUDPSS_TOKEN", "CLOUDPSS_LOGIN_TOKEN", "SIMSTUDIO_TOKEN"):
            secret = os.getenv(key)
            if secret and any(secret in text for text in updates.values()):
                raise ValueError("Credential found in task summary")
        if previous and stale and "pending" not in updates:
            raise ValueError("Work version changed; reconcile and explicitly update pending actions")
        task = {**previous, **updates, "endpoint": endpoint, "source_rid": state["source_rid"],
                "version": version, "baseline_revision": state["baseline_revision"]}
        atomic_write(path, task)
        return task


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("--update", type=Path)
    parser.add_argument("--config-file", type=Path)
    args = parser.parse_args()
    print(json.dumps(checkpoint(args.workspace, read(args.update) if args.update else None, config=args.config_file),
                     ensure_ascii=False))
