"""Validate and review changed Skill packages without executing candidate files."""
import argparse
import ast
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import subprocess
from urllib.error import HTTPError
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import yaml

MAX_TEXT_BYTES = 240_000
SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
LINK = re.compile(r"\]\(([^\s)]+)(?:\s+[^)]*)?\)")
FENCE = re.compile(r"^ {0,3}(?P<fence>```+|~{3,})")


def git(*args):
    # Keep git's stderr out of the caller's stream. Progress and hint lines are not
    # review findings, and a supervisor that merges stderr would read them as errors.
    return subprocess.check_output(["git", *args], stderr=subprocess.PIPE)


def markdown_links(content):
    fence = ""
    for line in content.splitlines():
        match = FENCE.match(line)
        if match:
            run = match["fence"]
            if not fence:
                fence = run
            elif run.startswith(fence) and not line[match.end():].strip():
                fence = ""
        elif not fence:
            yield from LINK.findall(line)


def tree(revision, prefix):
    entries = {}
    for row in git("ls-tree", "-rz", revision, "--", ":(literal)" + prefix).split(b"\0"):
        if row:
            metadata, path = row.split(b"\t", 1)
            mode, _, oid = metadata.decode().split()
            entries[path.decode()] = (mode, oid)
    return entries


def changed_skills(base, head):
    ancestor = git("merge-base", base, head).decode().strip()
    names = git("diff", "--name-only", "--no-renames", "-z", ancestor, head, "--", "skills/")
    return sorted({parts[1] for path in names.decode().split("\0")
                   if len(parts := path.split("/")) >= 3})


def inspect(head, name):
    prefix = f"skills/{name}/"
    entries = tree(head, prefix)
    if not entries:
        return {"skill": name, "status": "removed", "files": {}, "assets": [],
                "errors": [], "blocking_errors": []}
    files, assets, errors, blocking_errors = {}, [], [], []
    if not SKILL_NAME.fullmatch(name):
        blocking_errors.append("目录名需使用小写字母、数字及连字符")
    for path, (mode, oid) in entries.items():
        if mode not in {"100644", "100755"}:
            errors.append(f"{path} 不是普通文件，无法在 Skill 包内审查")
            if path == prefix + "SKILL.md":
                blocking_errors.append(f"{path} 不是可审查的普通文件")
            continue
        size = int(git("cat-file", "-s", oid))
        if size > MAX_TEXT_BYTES or PurePosixPath(path).suffix.lower() in {".whl", ".zip", ".png", ".jpg", ".pdf"}:
            assets.append({"path": path, "bytes": size, "git_blob": oid})
            continue
        try:
            files[path] = git("cat-file", "blob", oid).decode("utf-8")
        except UnicodeDecodeError:
            assets.append({"path": path, "bytes": size, "git_blob": oid})
    entry = prefix + "SKILL.md"
    try:
        front = re.match(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|$)", files.get(entry, ""), re.S)
        metadata = yaml.safe_load(front.group(1)) if front else None
        if not isinstance(metadata, dict):
            blocking_errors.append(f"{entry} 缺少有效的 YAML frontmatter")
        elif metadata.get("name") != name or not isinstance(metadata.get("description"), str) or not metadata["description"].strip():
            blocking_errors.append(f"{entry} 的 name 需与目录一致，description 需为非空字符串")
    except (ValueError, yaml.YAMLError) as exc:
        blocking_errors.append(f"{entry} frontmatter 无法解析 ({type(exc).__name__})")

    for path, content in files.items():
        if path.endswith(".py"):
            try:
                ast.parse(content, filename=path)
            except (SyntaxError, ValueError) as exc:
                errors.append(f"{path}:{getattr(exc, 'lineno', 0)} Python 语法无效")
        if path.endswith(".md"):
            for value in markdown_links(content):
                try:
                    url = urlsplit(value.strip("<>"))
                except ValueError:
                    errors.append(f"{path} 包含无法解析的链接")
                    continue
                if url.scheme or url.netloc or not url.path or url.path.startswith("/"):
                    continue
                target = posixpath.normpath(posixpath.join(posixpath.dirname(path), unquote(url.path)))
                if target.startswith(prefix):
                    exists = target in entries or any(p.startswith(target + "/") for p in entries)
                else:
                    exists = bool(tree(head, target)) if not target.startswith("../") else False
                if not exists:
                    errors.append(f"{path} 引用不存在的路径 {target}")

    errors = blocking_errors + errors
    return {"skill": name, "status": "checked", "files": files, "assets": assets,
            "errors": errors, "blocking_errors": blocking_errors}


def parse_review(raw, files):
    result = json.loads(raw)
    if not isinstance(result, dict) or result.get("verdict") not in {"pass", "changes_requested", "needs_evidence"}:
        raise ValueError("审查结论无效")
    if any(not isinstance(result.get(k), list) for k in ("findings", "checks", "unverified")):
        raise ValueError("审查报告字段无效")
    if any(not isinstance(item, str) or not item.strip() for key in ("checks", "unverified") for item in result[key]):
        raise ValueError("审查说明无效")
    if result["verdict"] == "pass" and result["findings"]:
        raise ValueError("审查发现与结论不一致")
    if result["verdict"] == "changes_requested" and not result["findings"]:
        raise ValueError("缺少支撑退回结论的证据")
    for finding in result["findings"]:
        if not isinstance(finding, dict) or not all(isinstance(finding.get(k), str) and finding[k].strip()
                                                   for k in ("path", "scenario", "impact", "evidence")):
            raise ValueError("审查发现字段无效")
        content = files.get(finding["path"])
        line = finding.get("line")
        if not content or type(line) is not int or not 1 <= line <= len(content.splitlines()):
            raise ValueError("审查发现无法定位到候选文件")
        if finding["evidence"] not in content.splitlines()[line - 1]:
            raise ValueError("引用证据与候选文件不一致")
        if finding.get("risk") not in {"high", "normal"}:
            raise ValueError("审查发现缺少有效的风险等级")
    return result


class ModelHTTPError(RuntimeError):
    def __init__(self, status):
        super().__init__(f"Model API returned HTTP {status}")
        self.status = status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request_review(rules, payload):
    url = os.environ["SKILL_REVIEW_BASE_URL"].strip().rstrip("/")
    model = os.environ["SKILL_REVIEW_MODEL"].strip()
    model = model.removeprefix("openai/")  # Accept settings from older deployments.
    request = Request(
        f"{url}/responses",
        data=json.dumps({
            "model": model,
            "instructions": rules,
            "input": json.dumps(payload, ensure_ascii=False),
            "stream": False,
        }, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f'Bearer {os.environ["SKILL_REVIEW_API_KEY"].strip()}',
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with build_opener(NoRedirect()).open(request, timeout=120) as response:
            result = json.load(response)
    except HTTPError as exc:
        with exc:
            raise ModelHTTPError(exc.code) from None

    if result.get("status") not in (None, "completed"):
        raise ValueError("Model response did not complete")
    text = "".join(
        part["text"]
        for item in result.get("output", [])
        if item.get("type") == "message"
        for part in item.get("content", [])
        if part.get("type") == "output_text"
    ).strip()
    if not text:
        raise ValueError("Model response did not contain review text")
    return text


def review(package, rules):
    files = package["files"]
    # Preserve the entry point, instructions and source. Report anything omitted.
    paths = sorted(files, key=lambda p: (not p.endswith("/SKILL.md"), PurePosixPath(p).suffix not in {".py", ".md"}, p))
    selected, omitted = {}, []
    budget = MAX_TEXT_BYTES
    for path in paths:
        size = len(files[path].encode("utf-8"))
        if size <= budget:
            selected[path] = files[path]
            budget -= size
        else:
            omitted.append(path)
            if path.endswith("/SKILL.md") and budget:
                excerpt = files[path].encode("utf-8")[:budget].decode("utf-8", errors="ignore")
                selected[path] = excerpt.rsplit("\n", 1)[0]
                budget = 0
    payload = {"skill": package["skill"], "assets": package["assets"], "omitted": omitted,
               "files": {p: [f"{i}: {line}" for i, line in enumerate(content.splitlines(), 1)]
                         for p, content in selected.items()}}
    # Strict validation keeps invented evidence out of the report, but a single
    # off-by-one line number from the model rejected the whole review. Retry once
    # on a format violation and keep the concrete reason so the log is actionable.
    last_error = None
    for attempt in range(2):
        raw = request_review(rules, payload)
        if "\n" in raw and raw.startswith("```") and raw.endswith("```"):
            raw = raw.split("\n", 1)[1].rsplit("```", 1)[0].strip()
        try:
            result = parse_review(raw, selected)
            break
        except (ValueError, json.JSONDecodeError) as exc:
            last_error = exc
            if attempt:
                raise ValueError(f"{exc}（已重试一次）") from None
    else:  # pragma: no cover - loop always breaks or raises
        raise ValueError(str(last_error))
    if package["assets"] or omitted:
        result["unverified"].extend(asset["path"] for asset in package["assets"])
        result["unverified"].extend(omitted)
        if result["verdict"] == "pass":
            result["verdict"] = "needs_evidence"
    return result


def render_markdown(report):
    lines = ["# Skill 入库审查报告", "",
             f"- 基线提交：{report['base']}", f"- 待审提交：{report['head']}"]
    if not report["skills"]:
        lines.extend(["", "未检测到 Skill 目录变更。"])
    for item in report["skills"]:
        lines.extend(["", f"## {item['skill']}", ""])
        if item["status"] == "removed":
            lines.append("入库建议：不适用，该 Skill 已移除。")
            lines.append("该 Skill 在候选提交中已移除。")
            continue
        errors = item["errors"]
        review = item.get("review")
        high_risk = bool(review and any(f.get("risk") == "high" for f in review.get("findings", [])))
        if item.get("blocking_errors"):
            advice = "暂不入库，缺少 Skill 必要结构"
        elif review is None or review.get("error"):
            advice = "暂缓决定，内容审查尚未完成"
        elif high_risk:
            advice = "建议暂缓入库，请先核实报告中的高危风险"
        elif errors or review.get("findings"):
            advice = "可入库，附改进建议"
        elif review["verdict"] == "needs_evidence" or review.get("unverified"):
            advice = "可入库，部分内容尚未核实"
        else:
            advice = "可入库"
        lines.append(f"入库建议：{advice}。最终由维护者决定。")
        lines.append("")
        # "结构检查：未通过" next to "可入库" read as two contradictory signals. Only a
        # required-structure defect is a hard stop; a broken link is a report item.
        if item.get("blocking_errors"):
            lines.append("必要结构：不通过。缺少 Skill 必要入口结构，无法入库。")
            lines.extend(f"- {error}" for error in item["blocking_errors"])
        else:
            lines.append("必要结构：通过（具备 Skill 的必要入口结构）。")
            if errors:
                lines.extend(["", "需要处理的结构问题（不影响入库判定）："])
                lines.extend(f"- {error}" for error in errors)
        if review is None:
            lines.extend(["", "内容审查：未执行。"])
            continue
        labels = {"pass": "没发现需要修改的问题", "changes_requested": "发现问题，建议修改",
                  "needs_evidence": "有些内容还没核实"}
        result_label = "审查未完成" if review.get("error") else labels[review["verdict"]]
        lines.extend(["", f"审查结果：{result_label}。"])
        if review["verdict"] == "needs_evidence" and not review.get("error"):
            lines.append("缺少测试或有内容没核实，可以继续考虑入库；请维护者查看下方清单后决定。")
        if review.get("error"):
            detail = review["error"]
            if "http_status" in review:
                detail += f" (HTTP {review['http_status']})"
            lines.append(f"- 执行错误：{detail}")
        for finding in review.get("findings", []):
            risk = "高危风险，需核实" if finding.get("risk") == "high" else "改进建议"
            lines.extend(["", f"- {risk}：{finding['path']}:{finding['line']}",
                          f"  - 场景：{finding['scenario']}",
                          f"  - 影响：{finding['impact']}",
                          f"  - 证据：{finding['evidence']}"])
        for key, title in (("checks", "已核对"), ("unverified", "待验证")):
            if review.get(key):
                lines.extend(["", f"### {title}", ""])
                lines.extend(f"- {entry}" for entry in review[key])
        lines.extend(["", "以上内容审查为静态结论，业务用例结果需另行记录。"])
    return "\n".join(lines) + "\n"


def build_report(base, head, rules=None):
    reports = []
    for name in changed_skills(base, head):
        package = inspect(head, name)
        item = {k: v for k, v in package.items() if k != "files"}
        if rules and package["files"]:
            try:
                item["review"] = review(package, rules)
            except Exception as exc:
                # Provider exceptions may include request details. Record only the type
                # plus, for validation failures, the reason that the reviewer can act on.
                item["review"] = {"verdict": "needs_evidence", "error": type(exc).__name__}
                if isinstance(exc, ModelHTTPError):
                    item["review"]["http_status"] = exc.status
                elif isinstance(exc, ValueError) and str(exc):
                    item["review"]["detail"] = str(exc)[:200]
        reports.append(item)
    return {"base": base, "head": head, "skills": reports}


def write_report(report, path):
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    path.with_suffix(".md").write_text(render_markdown(report), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base")
    parser.add_argument("head")
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--review", type=Path, metavar="RULES")
    args = parser.parse_args()
    if args.report.suffix.lower() != ".json":
        parser.error("--report 须指向 .json 文件")
    if any(not re.fullmatch(r"[0-9a-f]{40}", rev) for rev in (args.base, args.head)):
        parser.error("base 和 head 必须是完整的 Git SHA")
    if args.review:
        missing = [name for name in ("SKILL_REVIEW_API_KEY", "SKILL_REVIEW_MODEL", "SKILL_REVIEW_BASE_URL")
                   if not os.environ.get(name, "").strip()]
        if missing:
            parser.error("缺少 Reviewer 配置: " + ", ".join(missing))
    report = build_report(args.base, args.head, args.review.read_text(encoding="utf-8") if args.review else None)
    write_report(report, args.report)
    reports = report["skills"]
    print(f"Reviewed scope: {len(reports)} Skill(s), head {args.head}")
    return int(any(item.get("blocking_errors") or item.get("review", {}).get("error") for item in reports))


if __name__ == "__main__":
    raise SystemExit(main())
