"""Review open Skill PRs and publish advisory reports to GitHub."""
import argparse
import html
import json
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.request import Request, build_opener

from skill_intake import NoRedirect, build_report, render_markdown, write_report

TARGET = "skills/extensions"
REPOSITORY = "Tangsu-kwk/CloudPSS_SkillsHub"
RULES = Path(__file__).with_name("skill_review_prompt.txt")


def github(path, data=None):
    request = Request(
        f"https://api.github.com/repos/{REPOSITORY}/{path}",
        data=json.dumps(data).encode() if data is not None else None,
        headers={
            "Authorization": f"Bearer {os.environ['SKILL_INTAKE_GITHUB_TOKEN']}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": "CloudPSS-Skill-Intake",
        },
    )
    with build_opener(NoRedirect()).open(request, timeout=30) as response:
        return json.load(response)


def pages(path):
    for page in range(1, 1001):
        separator = "&" if "?" in path else "?"
        rows = github(f"{path}{separator}per_page=100&page={page}")
        yield from rows
        if len(rows) < 100:
            return
    raise RuntimeError("GitHub pagination limit reached")


def report_comment(report, maintainer):
    # Keep model output literal, including Markdown, links and @-mentions.
    rendered = html.escape(render_markdown(report), quote=False).replace("@", "&#64;")
    if len(rendered) > 58000:
        rendered = rendered[:58000]
        rendered += "\n[评论已截断，完整报告见评审程序的输出目录。]"
    marker = f"<!-- cloudpss-skill-intake:{report['base']}:{report['head']} -->"
    return (
        f"{marker}\n@{maintainer} Skill 入库审查已完成。\n\n"
        "报告供维护者审核，合并由维护者操作。\n\n"
        f"<pre>{rendered}</pre>"
    )


def process(pr, out, maintainer, author, publish):
    number = pr["number"]
    if pr["state"] != "open" or pr["base"]["ref"] != TARGET:
        return
    base, head = pr["base"]["sha"], pr["head"]["sha"]
    if any(not re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (base, head)):
        raise ValueError("Invalid PR commit")
    marker = f"<!-- cloudpss-skill-intake:{base}:{head} -->"
    if publish and any(c["user"]["login"].casefold() == author.casefold()
                       and c["body"].startswith(marker)
                       for c in pages(f"issues/{number}/comments")):
        print(f"PR #{number} {head[:12]} already published", flush=True)
        return
    # Capture stdout/stderr so git's progress lines ("From https://github.com/...")
    # never reach the caller's stream. The supervisor merges the listener's stderr
    # into its log pipeline, and a bare progress line there reads as a crash.
    subprocess.run(
        ["git", "fetch", "--no-tags", "--quiet", f"https://github.com/{REPOSITORY}.git",
         f"refs/heads/{TARGET}", f"refs/pull/{number}/head"],
        check=True, timeout=60, capture_output=True, text=True,
    )
    report = build_report(base, head, RULES.read_text(encoding="utf-8"))
    if not report["skills"]:
        return
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"pr-{number}-{base[:12]}-{head[:12]}.json"
    write_report(report, path)
    print(f"PR #{number} {head[:12]} {path}", flush=True)
    if any(row.get("review", {}).get("error") for row in report["skills"]):
        raise RuntimeError("Content review failed; report saved for retry")
    if publish:
        latest = github(f"pulls/{number}")
        if (latest["state"], latest["base"]["ref"], latest["base"]["sha"], latest["head"]["sha"]) != (
            "open", TARGET, base, head,
        ):
            print(f"PR #{number} changed during review; report retained locally", flush=True)
            return
        result = github(f"issues/{number}/comments", {"body": report_comment(report, maintainer)})
        print(result["html_url"], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pr", type=int)
    parser.add_argument("--watch", type=int, metavar="SECONDS")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--maintainer", default="Tangsu-kwk")
    args = parser.parse_args()
    if args.watch is not None and (args.watch < 30 or args.pr or not args.publish):
        parser.error("--watch requires --publish, a period of at least 30 seconds, and no --pr")
    if args.pr is not None and args.pr < 1:
        parser.error("--pr must be positive")
    if not re.fullmatch(r"[A-Za-z0-9-]{1,39}", args.maintainer):
        parser.error("Invalid maintainer login")
    keys = ("SKILL_INTAKE_GITHUB_TOKEN", "SKILL_REVIEW_API_KEY",
            "SKILL_REVIEW_MODEL", "SKILL_REVIEW_BASE_URL")
    missing = [key for key in keys if not os.environ.get(key, "").strip()]
    if missing:
        parser.error("Missing settings: " + ", ".join(missing))
    author = None
    if args.publish:
        request = Request("https://api.github.com/user", headers={
            "Authorization": f"Bearer {os.environ['SKILL_INTAKE_GITHUB_TOKEN']}",
            "User-Agent": "CloudPSS-Skill-Intake",
        })
        with build_opener(NoRedirect()).open(request, timeout=30) as response:
            author = json.load(response)["login"]
    while True:
        failed = False
        try:
            prs = [github(f"pulls/{args.pr}")] if args.pr else pages("pulls?state=open&base=skills%2Fextensions")
            for pr in prs:
                try:
                    process(pr, args.output, args.maintainer, author, args.publish)
                except Exception as exc:
                    print(f"PR #{pr['number']}: {type(exc).__name__}", flush=True)
                    failed = True
        except Exception as exc:
            print(f"GitHub polling failed: {type(exc).__name__}", flush=True)
            failed = True
        if args.watch is None:
            return int(failed)
        time.sleep(args.watch)


if __name__ == "__main__":
    raise SystemExit(main())
