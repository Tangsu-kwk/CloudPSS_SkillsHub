"""Validate and review changed Skill packages without executing candidate files."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import ast
import html
import http.client
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import yaml

MAX_TEXT_BYTES = 240_000
REVIEW_VERSION = "workflow-v6"
SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
LINK = re.compile(r"\]\(([^\s)]+)(?:\s+[^)]*)?\)")
FENCE = re.compile(r"^ {0,3}(?P<fence>```+|~{3,})")
SCRIPT_PATH = re.compile(r"(?<![\w./-])(?:scripts/)?[\w.-]+\.py\b")
RETRY_DELAYS = (0, 1, 2)
TRANSIENT_HTTP = {429, 500, 502, 503, 504}
TRANSIENT_ERRORS = (URLError, TimeoutError, ConnectionError, http.client.HTTPException)


def git(*args, input_data=None):
    # Keep git's stderr out of the caller's stream. Progress and hint lines are not
    # review findings, and a supervisor that merges stderr would read them as errors.
    return subprocess.check_output(["git", *args], input=input_data, stderr=subprocess.PIPE)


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


def change_inventory(base, head):
    ancestor = git("merge-base", base, head).decode().strip()
    before, after = tree(ancestor, "skills/"), tree(head, "skills/")
    changes = {}
    for path in sorted(before.keys() | after.keys()):
        parts = path.split("/")
        if len(parts) < 3 or before.get(path) == after.get(path):
            continue
        kind = "added" if path not in before else "deleted" if path not in after else "modified"
        changes.setdefault(parts[1], {})[path] = kind
    return ancestor, before, after, changes


def changed_skills(base, head):
    return sorted(change_inventory(base, head)[3])


def read_blobs(entries):
    """Use one Git process for a batch and never open files from the checkout."""
    if not entries:
        return
    stream = git("cat-file", "--batch", input_data="".join(oid + "\n" for oid in entries.values()).encode())
    offset = 0
    for path in entries:
        end = stream.index(b"\n", offset)
        size = int(stream[offset:end].split()[-1])
        offset = end + 1
        yield path, stream[offset:offset + size]
        offset += size + 1


def migration_evidence(ancestor, head, changes):
    moves = []
    if not any("deleted" in files.values() for files in changes.values()):
        return moves
    fields = iter(git("diff", "--name-status", "-z", "-M", ancestor, head, "--", "skills/").decode().split("\0"))
    for status in fields:
        if not status:
            break
        old = next(fields)
        if status.startswith("R"):
            new = next(fields)
            if old.split("/")[1] != new.split("/")[1]:
                moves.append({"old": old, "new": new, "similarity": int(status[1:])})
    return moves


def change_context(name, ancestor, head, before, after, files, moves):
    prefix = f"skills/{name}/"
    old = any(path.startswith(prefix) for path in before)
    current = any(path.startswith(prefix) for path in after)
    kind = "updated" if old else "added"
    if not current:
        kind = "removed"
    elif old and all(path.lower().endswith(".md") for path in files):
        kind = "documentation"
    transfers = [m for m in moves if m["old"].startswith(prefix) or m["new"].startswith(prefix)]
    sources = {m["old"].split("/")[1] for m in transfers}
    sources.add(name)
    retired = sorted(n for n in sources if not any(p.startswith(f"skills/{n}/") for p in after))
    references = []
    for target in retired:
        if not SKILL_NAME.fullmatch(target):
            continue
        matches = subprocess.run(["git", "grep", "-I", "-n", "-F", "-e", target, head, "--", "skills/"],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if matches.returncode not in (0, 1):
            raise RuntimeError("Cannot inspect references")
        for line in matches.stdout.decode(errors="replace").splitlines():
            location = line.removeprefix(head + ":").split(":", 2)
            if len(location) == 3:
                references.append(":".join(location[:2]))
    if current and any(n != name for n in retired):
        kind = "merge" if old else "migration"
    return {"type": kind, "files": files, "moves": transfers, "retired": retired,
            "references": sorted(set(references)), "ancestor": ancestor}


def comparison(context, name, head):
    """Bound old material separately so workflow source retains its full budget."""
    ancestor = context["ancestor"]
    previous = {}
    for source in sorted(set(context["retired"]) | {name}):
        path = f"skills/{source}/SKILL.md"
        entry = tree(ancestor, path).get(path)
        if entry and entry[0] in {"100644", "100755"}:
            previous[path] = git("cat-file", "blob", entry[1]).decode(errors="replace")[:4000]
    patch = git("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "-U2", ancestor, head,
                "--", ":(literal)skills/" + name + "/").decode(errors="replace")
    return {**context, "previous_entries": previous, "patch": patch[:12000],
            "patch_truncated": len(patch) > 12000}


def inspect(head, name):
    prefix = f"skills/{name}/"
    entries = tree(head, prefix)
    if not entries:
        return {"skill": name, "status": "removed", "files": {}, "assets": [],
                "errors": [], "blocking_errors": []}
    files, assets, errors, blocking_errors = {}, [], [], []
    if not SKILL_NAME.fullmatch(name):
        blocking_errors.append("目录名需使用小写字母、数字及连字符")
    candidates = {}
    sizes = git("cat-file", "--batch-check=%(objectsize)", input_data="".join(
        oid + "\n" for mode, oid in entries.values() if mode in {"100644", "100755"}).encode())
    sizes = iter(sizes.splitlines())
    for path, (mode, oid) in entries.items():
        if mode not in {"100644", "100755"}:
            errors.append(f"{path} 不是普通文件，无法在 Skill 包内审查")
            if path == prefix + "SKILL.md":
                blocking_errors.append(f"{path} 不是可审查的普通文件")
            continue
        size = int(next(sizes))
        if size > MAX_TEXT_BYTES or PurePosixPath(path).suffix.lower() in {".whl", ".zip", ".png", ".jpg", ".pdf"}:
            assets.append({"path": path, "bytes": size, "git_blob": oid})
            continue
        candidates[path] = oid
    for path, data in read_blobs(candidates):
        oid, size = candidates[path], len(data)
        try:
            files[path] = data.decode("utf-8")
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


def parse_review(raw, files, stage="workflows"):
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
    workflows = result.get("workflows")
    if not isinstance(workflows, list) or (not workflows and stage == "workflows"):
        raise ValueError("缺少工作流覆盖说明")
    for workflow in workflows:
        if (not isinstance(workflow, dict)
                or not all(isinstance(workflow.get(key), str) and workflow[key].strip()
                           for key in ("task", "assessment"))
                or not isinstance(workflow.get("steps"), list) or not workflow["steps"]
                or any(not isinstance(step, str) or not step.strip() for step in workflow["steps"])
                or not isinstance(workflow.get("path"), list) or not workflow["path"]
                or any(not isinstance(path, str) or path not in files for path in workflow["path"])):
            raise ValueError("工作流路径必须指向本轮可见文件")
    for finding in result["findings"]:
        if not isinstance(finding, dict) or not all(isinstance(finding.get(k), str) and finding[k].strip()
                                                   for k in ("title", "path", "scenario", "impact", "evidence",
                                                             "entrypoint", "recommendation")):
            raise ValueError("审查发现字段无效")
        if finding.get("scope") not in {"workflow", "conditional", "package"}:
            raise ValueError("审查发现缺少有效的适用范围")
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
    deadline = time.monotonic() + 260
    last_error = None
    for attempt, delay in enumerate(RETRY_DELAYS):
        if delay:
            time.sleep(delay)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Review request exceeded its retry budget")
        try:
            with build_opener(NoRedirect()).open(request, timeout=min(240, remaining)) as response:
                result = json.load(response)
            break
        except HTTPError as exc:
            with exc:
                if exc.code in TRANSIENT_HTTP and attempt + 1 < len(RETRY_DELAYS):
                    last_error = ModelHTTPError(exc.code)
                    continue
                raise ModelHTTPError(exc.code) from None
        except TRANSIENT_ERRORS as exc:
            last_error = exc
    else:
        raise last_error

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


def review_material(package, head):
    files = package["files"]
    prefix = f"skills/{package['skill']}/"
    entry = prefix + "SKILL.md"
    # Traverse explicit documentation references before filling the budget with
    # other package files. Resolve a cross-Skill script only if it has a unique match.
    scripts = {}
    for path, (mode, oid) in tree(head, "skills/").items():
        if mode in {"100644", "100755"} and path.endswith(".py"):
            scripts.setdefault(PurePosixPath(path).name, []).append((path, oid))
    related = {}
    routes = {entry: []} if entry in files else {}
    queue = list(routes)
    for path in queue:
        if not path.endswith(".md"):
            continue
        content = files[path]
        targets = []
        for value in markdown_links(content):
            try:
                url = urlsplit(value.strip("<>"))
            except ValueError:
                continue
            if not url.scheme and not url.netloc and url.path:
                target = posixpath.normpath(posixpath.join(posixpath.dirname(path), unquote(url.path)))
                if target in files:
                    targets.append(target)
        for name in SCRIPT_PATH.findall(content):
            target = prefix + (name if name.startswith("scripts/") else "scripts/" + name)
            if target in files:
                targets.append(target)
            elif name.startswith("scripts/"):
                matches = scripts.get(PurePosixPath(name).name, [])
                if len(matches) == 1:
                    target, oid = matches[0]
                    if target.endswith("/" + name) and int(git("cat-file", "-s", oid)) <= MAX_TEXT_BYTES:
                        try:
                            related[target] = git("cat-file", "blob", oid).decode("utf-8")
                        except UnicodeDecodeError:
                            continue
                        targets.append(target)
                        # A cross-Skill CLI can be a thin wrapper around a
                        # sibling entrypoint. Read direct local imports as evidence.
                        try:
                            module = ast.parse(related[target])
                        except SyntaxError:
                            continue
                        for node in module.body:
                            if not isinstance(node, ast.ImportFrom) or node.level or not node.module:
                                continue
                            sibling = posixpath.join(posixpath.dirname(target), node.module.replace(".", "/") + ".py")
                            for sibling_path, sibling_oid in scripts.get(PurePosixPath(sibling).name, []):
                                if sibling_path == sibling and int(git("cat-file", "-s", sibling_oid)) <= MAX_TEXT_BYTES:
                                    try:
                                        related[sibling] = git("cat-file", "blob", sibling_oid).decode("utf-8")
                                    except UnicodeDecodeError:
                                        continue
                                    if sibling not in routes:
                                        routes[sibling] = [*routes[path], path, target]
        for target in targets:
            if target not in routes:
                routes[target] = [*routes[path], path]
                queue.append(target)
    material = {**files, **related}
    changed = package.get("change", {}).get("files", {})
    priority = [p for p in files if p in changed and p.endswith((".py", ".md"))]
    paths = list(routes)
    paths.extend(p for p in priority if p not in routes)
    paths.extend(sorted(files.keys() - set(paths),
                        key=lambda p: (PurePosixPath(p).suffix not in {".py", ".md"}, p)))
    selected, omitted = {}, []
    budget = MAX_TEXT_BYTES
    for path in paths:
        size = len(material[path].encode("utf-8"))
        if size <= budget:
            selected[path] = material[path]
            budget -= size
        else:
            omitted.append(path)
    return selected, omitted, routes, related


def review(package, rules, head):
    selected, omitted, routes, related = review_material(package, head)
    package["comparison"] = comparison(package["change"], package["skill"], head)
    # Give omitted source and documents their own pass. Keep the Skill entry
    # as context so auxiliary code is judged against the declared workflow.
    material = {**package["files"], **related}
    entry = f"skills/{package['skill']}/SKILL.md"
    supplemental = {entry: material[entry]} if entry in material else {}
    budget = MAX_TEXT_BYTES - sum(len(text.encode("utf-8")) for text in supplemental.values())
    for path in omitted:
        size = len(material[path].encode("utf-8"))
        if size <= budget and posixpath.splitext(path)[1] in {".py", ".md", ".sh", ".ps1", ".js", ".ts"}:
            supplemental[path] = material[path]
            budget -= size
    remaining = [path for path in omitted if path not in supplemental]
    with ThreadPoolExecutor(max_workers=2) as pool:
        primary = pool.submit(review_batch, package, rules, selected, omitted, routes, related, "workflows")
        extra = None
        if supplemental.keys() - {entry}:
            extra = pool.submit(review_batch, package, rules, supplemental, remaining, routes, related, "supplement")
        result = primary.result()
    if extra:
        supplement = extra.result()
        for key in ("checks", "unverified"):
            result[key].extend(item for item in supplement[key] if item not in result[key])
        locations = {(f["path"], f["line"]) for f in result["findings"]}
        result["findings"].extend(f for f in supplement["findings"] if (f["path"], f["line"]) not in locations)
        if not result["findings"] and supplement["verdict"] == "needs_evidence":
            result["verdict"] = "needs_evidence"
    result["unreviewed_files"] = [asset["path"] for asset in package["assets"]] + remaining
    if result["findings"]:
        result["verdict"] = "changes_requested"
    elif result["verdict"] == "pass" and (package["assets"] or remaining or result["unverified"]):
        result["verdict"] = "needs_evidence"
    result["material"] = {"workflow_files": list(selected),
                          "supplemental_files": [path for path in supplemental if path != entry],
                          "omitted_files": remaining}
    result["omitted_workflow_files"] = [path for path in remaining if path in routes]
    return result


def validate_origin(finding, change):
    origin = finding.get("origin")
    if not isinstance(origin, str) or origin not in ORIGINS:
        raise ValueError("缺少变更归因 origin")
    path = finding["path"]
    status = change["files"].get(path)
    moved = next((move for move in change["moves"] if move["new"] == path), None)
    if moved:
        finding["previous_path"] = moved["old"]
    if origin == "introduced" and (status is None or (moved and moved["similarity"] == 100)):
        finding["origin"] = "uncertain"
    if origin == "existing" and status == "added" and not moved:
        finding["origin"] = "uncertain"


def review_batch(package, rules, selected, omitted, routes, related, stage):
    payload = {"change": package["comparison"], "skill": package["skill"], "assets": package["assets"], "omitted": omitted,
               "stage": stage, "document_references": routes,
               "related_skill_files": list(related),
               "files": {p: [f"{i}: {line}" for i, line in enumerate(content.splitlines(), 1)]
                         for p, content in selected.items()}}
    # Strict validation keeps invented evidence out of the report, but a single
    # off-by-one line number from the model rejected the whole review. Retry once
    # on a format violation and keep the concrete reason so the log is actionable.
    last_error = None
    for attempt in range(2):
        if last_error is not None:
            payload["previous_validation_error"] = str(last_error)
        raw = request_review(rules, payload)
        if "\n" in raw and raw.startswith("```") and raw.endswith("```"):
            raw = raw.split("\n", 1)[1].rsplit("```", 1)[0].strip()
        try:
            result = parse_review(raw, selected, stage)
            if stage == "workflows":
                for key in ("summary", "compatibility", "verification"):
                    if not isinstance(result.get(key), str) or not result[key].strip():
                        raise ValueError(f"缺少变更分析字段 {key}")
            for finding in result["findings"]:
                validate_origin(finding, package["change"])
            break
        except (ValueError, json.JSONDecodeError) as exc:
            last_error = exc
            if attempt:
                raise ValueError(f"{exc}（已重试一次）") from None
    else:  # pragma: no cover - loop always breaks or raises
        raise ValueError(str(last_error))
    return result


def report_text(value):
    """Escape untrusted text before inserting it into report Markdown."""
    parts = re.split(r"(?<!\x60)(\x60[A-Za-z0-9_./:-]+\x60)(?!\x60)",
                     " ".join(value.splitlines()))
    for index in range(0, len(parts), 2):
        escaped = html.escape(parts[index], quote=False)
        escaped = re.sub(r"([\\*_{}\[\]()#!|~.$:+-])", r"\\\1", escaped)
        parts[index] = escaped.replace(chr(96), "&#96;").replace("@", "&#64;")
    return "".join(parts)


ORIGINS = {"introduced": "本次引入", "interaction": "与本次改动交互", "existing": "存量问题",
           "uncertain": "待核实"}


def render_change(change, review):
    labels = {"merge": "疑似合并", "migration": "疑似迁移", "added": "新增", "updated": "更新", "removed": "移除", "documentation": "文档变更"}
    lines = [f"**{labels[change['type']]}**　涉及 {len(change['files'])} 个文件。", ""]
    for key, label in (("summary", "本次变化"), ("compatibility", "调用兼容性"), ("verification", "回归证据")):
        if review.get(key):
            lines.extend([f"**{label}**　{report_text(review[key])}", ""])
    if change["moves"] and change["type"] == "removed":
        destinations = sorted({m["new"].split("/")[1] for m in change["moves"]})
        lines.append("文件迁往 " + "、".join(report_text(n) for n in destinations) + "。")
    if change["moves"] and change["type"] != "removed":
        lines.extend(["<details><summary>跨 Skill 文件迁移线索（Git 相似度）</summary>", ""])
        for move in change["moves"]:
            lines.append(f"- {report_text(move['old'])} → {report_text(move['new'])} ({move['similarity']}%)")
        lines.extend(["", "</details>", ""])
    if change["retired"]:
        paths = "、".join(report_text(name) for name in change["retired"])
        lines.append(f"已移除 {paths}。请核对依赖旧路径的调用方。")
        if not change["references"]:
            lines.append("候选 skills/ 文本中未检出旧名称，外部调用方仍需核对。")
        lines.extend(f"- 引用线索　{report_text(ref)}" for ref in change["references"])
        lines.append("")
    return lines


def render_markdown(report):
    lines = ["# Skill 入库审查报告", "",
             f"- 基线提交：{report['base']}", f"- 待审提交：{report['head']}"]
    if report.get("review_version"):
        lines.append(f"- 内容审查规则：{report['review_version']}")
        lines.extend(["", "本次只检查了代码和文档，业务用例未运行。"])
    if not report["skills"]:
        lines.extend(["", "未检测到 Skill 目录变更。"])
    for item in report["skills"]:
        lines.extend(["", f"## {report_text(item['skill'])}", ""])
        change = item.get("change")
        if change:
            lines.extend(render_change(change, item.get("review") or {}))
        if item["status"] == "removed":
            lines.append("入库建议：请维护者确认下线范围和替代入口。")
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
            lines.extend(f"- {report_text(error)}" for error in item["blocking_errors"])
        else:
            lines.append("必要结构：通过。")
            if errors:
                lines.extend(["", "需要处理的结构问题（不影响入库判定）："])
                lines.extend(f"- {report_text(error)}" for error in errors)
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
            if review.get("detail"):
                lines.append(f"- 错误详情：{report_text(review['detail'])}")
        scopes = {"workflow": "正式工作流", "conditional": "条件入口", "package": "随包内容"}
        findings = review.get("findings", [])
        if findings:
            lines.extend(["", "### 改进建议"])
            for origin, label in ORIGINS.items():
                count = sum(f.get("origin") == origin for f in findings)
                if count:
                    lines.append(f"- {label} {count} 项")
        index = 0
        for scope, title in scopes.items():
            group = [finding for finding in findings if finding["scope"] == scope]
            if not group:
                continue
            lines.extend(["", f"#### {title}（{len(group)} 项）", ""])
            for finding in sorted(group, key=lambda row: row["risk"] != "high"):
                index += 1
                risk = "【高危风险，需核实】" if finding["risk"] == "high" else ""
                entrypoint = finding["entrypoint"].strip().strip(chr(96))
                path = finding["path"]
                location = report_text(path) + f":{finding['line']}"
                if finding.get("previous_path"):
                    location += f" · 迁移前 {report_text(finding['previous_path'])}"
                if not (path == entrypoint or path.endswith("/" + entrypoint)):
                    location += f" · {report_text(finding['entrypoint'])}"
                lines.extend([f"**{index}. {risk}{report_text(finding['title'])}**", "",
                              f"- **归因**　{ORIGINS.get(finding.get('origin'), '待核实')}",
                              f"- **问题**　{report_text(finding['scenario'])}",
                              f"- **影响**　{report_text(finding['impact'])}",
                              f"- **建议**　{report_text(finding['recommendation'])}",
                              f"- **位置**　{location}", "",
                              f"> {report_text(finding['evidence'])}", ""])
        lines.extend(render_review_details(item, review))
    return "\n".join(lines) + "\n"


def render_review_details(item, review):
    workflows = review.get("workflows", [])
    omitted = review.get("omitted_workflow_files", [])
    unreviewed = review.get("unreviewed_files")
    if unreviewed is None:
        unreviewed = [asset["path"] for asset in item.get("assets", [])]
        unreviewed.extend(review.get("material", {}).get("omitted_files", []))
    unreviewed = list(dict.fromkeys([*omitted, *unreviewed]))
    followups = [entry for entry in review.get("unverified", []) if entry not in unreviewed]
    checks = review.get("checks", [])
    if not (workflows or checks or followups or unreviewed):
        return []
    label = f"展开工作流与核对明细（{len(workflows)} 条工作流）" if workflows else "展开核对明细"
    lines = ["", "<details>", f"<summary>{label}</summary>", ""]
    if workflows:
        lines.extend(["### 工作流介绍与审查结论", ""])
        for index, workflow in enumerate(workflows, 1):
            lines.extend([f"#### {index}. {report_text(workflow['task'])}", ""])
            lines.extend(f"{number}. {report_text(step)}"
                         for number, step in enumerate(workflow["steps"], 1))
            route = " → ".join(report_text(PurePosixPath(path).name) for path in workflow["path"])
            lines.extend(["", f"**审查结论**　{report_text(workflow['assessment'])}",
                          "", f"**参考文件**　{route}", ""])
    for title, entries in (("已核对", checks), ("待验证", followups), ("未读取的文件", unreviewed)):
        if entries:
            lines.extend([f"### {title}", ""])
            lines.extend(f"- {report_text(entry)}" + ("（工作流引用）" if entry in omitted else "")
                         for entry in entries)
            lines.append("")
    return [*lines, "</details>", ""]


def build_report(base, head, rules=None):
    reports = []
    ancestor, before, after, changes = change_inventory(base, head)
    moves = migration_evidence(ancestor, head, changes)
    for name in sorted(changes):
        package = inspect(head, name)
        package["change"] = change_context(name, ancestor, head, before, after, changes[name], moves)
        item = {k: v for k, v in package.items() if k != "files"}
        if rules and package["files"]:
            try:
                item["review"] = review(package, rules, head)
            except Exception as exc:
                # Provider exceptions may include request details. Record only the type
                # plus, for validation failures, the reason that the reviewer can act on.
                item["review"] = {"verdict": "needs_evidence", "error": type(exc).__name__}
                if isinstance(exc, ModelHTTPError):
                    item["review"]["http_status"] = exc.status
                elif isinstance(exc, ValueError) and str(exc):
                    item["review"]["detail"] = str(exc)[:200]
        reports.append(item)
    report = {"base": base, "head": head, "skills": reports}
    if rules:
        report["review_version"] = REVIEW_VERSION
    return report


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
