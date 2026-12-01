"""PostToolUse hook for cloudpss-skillshub.

When an agent edits short-circuit analysis artifacts, remind it to re-run the
independent verification script so metrics stay consistent with the receipt.

Compatibility:
- Claude Code passes the tool event as JSON on stdin (tool_input.file_path)
  and exposes the plugin directory via ${CLAUDE_PLUGIN_ROOT}.
- OpenHands exposes OPENHANDS_TOOL_NAME as an environment variable and uses
  the same hooks/hooks.json structure; the plugin root is passed via env or
  the hook's working directory depending on version.

The hook never blocks the agent: any failure exits 0.
"""

import json
import os
import sys

ARTIFACT_NAMES = {"analysis_result.json", "submission.json"}


def edited_path() -> str:
    try:
        payload = json.load(sys.stdin)
        return (payload.get("tool_input") or {}).get("file_path") or ""
    except Exception:
        return ""


def main() -> int:
    path = edited_path()
    if os.path.basename(path) in ARTIFACT_NAMES:
        print(
            "[cloudpss-skillshub] 分析产物已修改，请运行 "
            "scripts/verify_short_circuit_artifacts.py 重新校验该任务的"
            " task_id / selection / revision_hash 一致性后再继续下游步骤。"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
