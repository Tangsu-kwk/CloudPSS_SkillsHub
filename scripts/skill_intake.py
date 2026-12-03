"""Validate and review changed Skill packages without executing candidate files."""
import argparse
import ast
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import subprocess
from urllib.parse import unquote, urlsplit

import yaml

MAX_TEXT_BYTES = 240_000
SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
LINK = re.compile(r"\]\(([^\s)]+)(?:\s+[^)]*)?\)")
FENCE = re.compile(r"^ {0,3}(?P<fence>```+|~{3,})")


def git(*args):
    return subprocess.check_output(["git", *args])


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
        return {"skill": name, "status": "removed", "files": {}, "assets": [], "errors": []}
    files, assets, errors = {}, [], []
    if not SKILL_NAME.fullmatch(name):
        errors.append("目录名需使用小写字母、数字及连字符")
    for path, (mode, oid) in entries.items():
        if mode not in {"100644", "100755"}:
            errors.append(f"{path} 不是普通文件，无法在 Skill 包内审查")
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
            errors.append(f"{entry} 缺少有效的 YAML frontmatter")
        elif metadata.get("name") != name or not isinstance(metadata.get("description"), str) or not metadata["description"].strip():
            errors.append(f"{entry} 的 name 需与目录一致，description 需为非空字符串")
    except (ValueError, yaml.YAMLError) as exc:
        errors.append(f"{entry} frontmatter 无法解析 ({type(exc).__name__})")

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

    return {"skill": name, "status": "checked", "files": files, "assets": assets, "errors": errors}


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
    return result


def review(package, rules):
    key = os.environ.get("SKILL_REVIEW_API_KEY")
    model = os.environ.get("SKILL_REVIEW_MODEL")
    url = os.environ.get("SKILL_REVIEW_BASE_URL") or None
    if key or model or url:
        if not key or not model:
            raise RuntimeError("Incomplete reviewer model configuration")
    else:
        key = os.environ.get("GITHUB_MODELS_TOKEN")
        model = "openai/gpt-4.1"
        url = "https://models.github.ai/inference"
    if not key:
        raise RuntimeError("Missing reviewer model credentials")

    from openhands.sdk import LLM
    from openhands.sdk.llm import Message, TextContent
    from pydantic import SecretStr

    files = package["files"]
    # Preserve the entry point, instructions and source. Report anything omitted.
    paths = sorted(files, key=lambda p: (not p.endswith("/SKILL.md"), PurePosixPath(p).suffix not in {".py", ".md"}, p))
    selected, omitted = {}, []
    budget = 20_000 if url == "https://models.github.ai/inference" else MAX_TEXT_BYTES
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
    llm = LLM(model=model, api_key=SecretStr(key), base_url=url, usage_id="skills-intake",
              timeout=120, num_retries=1)
    response = llm.completion([
        Message(role="system", content=[TextContent(text=rules)]),
        Message(role="user", content=[TextContent(text=json.dumps(payload, ensure_ascii=False))]),
    ])
    raw = "".join(part.text for part in response.message.content if isinstance(part, TextContent)).strip()
    if "\n" in raw and raw.startswith("```") and raw.endswith("```"):
        raw = raw.split("\n", 1)[1].rsplit("```", 1)[0].strip()
    result = parse_review(raw, selected)
    if package["assets"] or omitted:
        result["unverified"].extend(asset["path"] for asset in package["assets"])
        result["unverified"].extend(omitted)
        if result["verdict"] == "pass":
            result["verdict"] = "needs_evidence"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base")
    parser.add_argument("head")
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--review", type=Path, metavar="RULES")
    args = parser.parse_args()
    if any(not re.fullmatch(r"[0-9a-f]{40}", rev) for rev in (args.base, args.head)):
        parser.error("base 和 head 必须是完整的 Git SHA")
    reports = []
    for name in changed_skills(args.base, args.head):
        package = inspect(args.head, name)
        item = {k: v for k, v in package.items() if k != "files"}
        if args.review and item["status"] == "checked" and not item["errors"]:
            try:
                item["review"] = review(package, args.review.read_text(encoding="utf-8"))
            except Exception as exc:
                # Provider exceptions may include request details. Record only the type.
                item["review"] = {"verdict": "needs_evidence", "error": type(exc).__name__}
        reports.append(item)
    args.report.write_text(json.dumps({"base": args.base, "head": args.head, "skills": reports},
                                      ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Reviewed scope: {len(reports)} Skill(s), head {args.head}")
    return int(any(item["errors"] or item.get("review", {}).get("error") or item.get("review", {}).get("verdict") == "changes_requested" for item in reports))


if __name__ == "__main__":
    raise SystemExit(main())
