"""只读探查 CloudPSS 顶层元件。默认输出 RID 目录，指定 --rid 后查询选中定义并写出实例索引。"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from collections.abc import Iterable, Sequence
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import cloudpss
from cloudpss.utils import graphql_request
from dotenv import load_dotenv


def _fetch_component_definition(
    rid: str, *, api_url: str, token: str, revision_fields: str = "",
) -> dict[str, Any]:
    if not isinstance(rid, str) or not rid.strip():
        raise ValueError("rid 必须是非空字符串")
    selection = f"revision {{ {revision_fields} }}" if revision_fields else ""
    query = f"""
    query t($rid: ResourceId!) {{
        model(input: {{rid: $rid}}) {{
            description name rid
            {selection}
        }}
    }}
    """
    with open(os.devnull, "w", encoding="utf-8") as quiet, redirect_stdout(quiet):
        response = graphql_request(query, {"rid": rid}, baseUrl=api_url, token=token)
    if not isinstance(response, dict) or response.get("errors"):
        raise RuntimeError(f"获取元件定义失败：{rid}（GraphQL 返回错误）")
    data = response.get("data")
    model = data.get("model") if isinstance(data, dict) else None
    if not isinstance(model, dict) or model.get("rid") != rid:
        raise RuntimeError(f"元件定义不可访问或数据不完整：{rid}")
    return model


def fetch_component_details_by_rid(
    rid: str, *, api_url: str, token: str, include_graphic: bool = True,
) -> dict[str, Any]:
    """只读查询元件定义，保留参数分组、生效条件、单位和引脚。"""
    fields = "hash parameters pins documentation"
    if include_graphic:
        fields += " graphic"
    model = _fetch_component_definition(rid, api_url=api_url, token=token, revision_fields=fields)
    revision = model.get("revision")
    if (
        not isinstance(revision, dict)
        or not isinstance(revision.get("parameters"), list)
        or not isinstance(revision.get("pins"), list)
    ):
        raise RuntimeError(f"元件定义不可访问或数据不完整：{rid}")
    return model


def _key_counts(members: Iterable[Any], field: str) -> dict[str, int]:
    """统计含有每个键的实例数，保留只在部分实例上出现的接口。"""
    counts: Counter[str] = Counter()
    for member in members:
        values = getattr(member, field, None)
        if isinstance(values, dict):
            counts.update(values.keys())
    return dict(counts)


def _write_probe_files(files: dict[Path, dict[str, Any]]) -> None:
    output_dir = next(iter(files)).parent
    output_dir.mkdir(parents=True, exist_ok=True)
    # 写完本次全部文件后再替换目标，定义报告最后发布。
    with TemporaryDirectory(dir=output_dir) as staging_dir:
        for path, payload in files.items():
            (Path(staging_dir) / path.name).write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8",
            )
        for path in files:
            (Path(staging_dir) / path.name).replace(path)


def main(
    cloudpss_model: str, *, output: str | Path | None = None,
    rids: Sequence[str] = (), include_graphic: bool = False,
    token_env: str = "SIMSTUDIO_TOKEN", api_url_env: str = "CLOUDPSS_API_URL",
) -> dict[str, Any]:
    """查询 RID 目录，或查询选中的定义并输出按 RID 分组的实例索引。"""
    parts = cloudpss_model.split("/")
    if len(parts) != 3 or parts[0] != "model" or not all(parts[1:]):
        raise ValueError("模型路径必须为 model/{username}/{project_key}")
    if isinstance(rids, str) or any(not isinstance(rid, str) or not rid.strip() for rid in rids):
        raise ValueError("rids 必须是非空 RID 字符串组成的序列")
    selected_rids = tuple(dict.fromkeys(rids))
    output_path = Path(output) if output is not None else None
    if selected_rids and output_path is None:
        raise ValueError("指定 --rid 时必须提供 --output，以便保存实例索引")
    if not selected_rids and include_graphic:
        raise ValueError("--include-graphic 需要与 --rid 一起使用")
    if output_path is not None and output_path.name.casefold() in {"instances_selected.json", "instances_other.json"}:
        raise ValueError("--output 文件名与实例索引冲突")

    script_dir = Path(__file__).resolve().parent
    env_dir = script_dir.parent if script_dir.name == "tools" else Path.cwd()
    load_dotenv(env_dir / ".env", override=False)
    token = os.getenv(token_env) or os.getenv("SIMSTUDIO_TOKEN") or os.getenv("CLOUDPSS_TOKEN")
    if not token:
        raise RuntimeError(f"缺少连接令牌，请检查 {token_env}、SIMSTUDIO_TOKEN 或 CLOUDPSS_TOKEN")
    api_url = os.getenv(api_url_env) or os.getenv("CLOUDPSS_API_URL") or "https://cloudpss.net/"
    # SDK 的 HTTP / GraphQL 错误路径会向 stdout 打印原始服务端响应。
    with open(os.devnull, "w", encoding="utf-8") as quiet, redirect_stdout(quiet):
        try:
            project = cloudpss.Model.fetch(cloudpss_model, baseUrl=api_url, token=token)
        except Exception as error:
            raise RuntimeError(f"获取模型 {cloudpss_model} 失败（{type(error).__name__}）") from None

    grouped: dict[str, dict[str, Any]] = {}
    for key, component in project.getAllComponents().items():
        rid = getattr(component, "definition", None)
        # 连接线等没有 definition 的图形对象不进入元件清单。
        if rid is None:
            continue
        if not isinstance(rid, str) or not rid.strip():
            raise ValueError(f"元件 {key} 的 definition 不是有效 RID")
        grouped.setdefault(rid, {})[key] = component

    missing_rids = [rid for rid in selected_rids if rid not in grouped]
    if missing_rids:
        raise ValueError(f"所选 RID 不在当前模型顶层图纸中：{', '.join(missing_rids)}")

    metadata = {
        "model": cloudpss_model,
        "model_revision": getattr(getattr(project, "revision", None), "hash", None),
        "config_names": [config["name"] for config in project.configs],
        "current_config_index": project.context.get("currentConfig"),
    }
    details: dict[str, dict[str, Any]] = {}
    errors: dict[str, str] = {}
    for rid in selected_rids or grouped:
        try:
            if selected_rids:
                details[rid] = fetch_component_details_by_rid(
                    rid, api_url=api_url, token=token, include_graphic=include_graphic,
                )
            else:
                details[rid] = _fetch_component_definition(rid, api_url=api_url, token=token)
        except Exception as error:
            # 定义查询失败时仍保留该 RID，供后续核实。
            errors[rid] = f"{type(error).__name__}: 定义获取失败，需进一步核实"

    if selected_rids and output_path is not None:
        type_summary = {}
        for rid in selected_rids:
            members = grouped[rid]
            type_summary[rid] = {
                "name": details.get(rid, {}).get("name"),
                "instance_count": len(members),
                "arg_key_counts": _key_counts(members.values(), "args"),
                "pin_key_counts": _key_counts(members.values(), "pins"),
            }

        selected_index, other_index = {}, {}
        for rid, members in grouped.items():
            index = selected_index if rid in type_summary else other_index
            index[rid] = [
                {"key": key, "label": getattr(component, "label", "")}
                for key, component in members.items()
            ]
        result = {**metadata, "definitions": details, "type_summary": type_summary, "definition_errors": errors}
        _write_probe_files({
            output_path.with_name("instances_selected.json"): {**metadata, "instances_by_rid": selected_index},
            output_path.with_name("instances_other.json"): {**metadata, "instances_by_rid": other_index},
            output_path: result,
        })
        message = f"查询了 {len(selected_rids)} 个选中 RID，已输出定义报告和两份实例索引"
    else:
        catalog = [{
            "rid": rid,
            "name": details.get(rid, {}).get("name"),
            "description": details.get(rid, {}).get("description"),
            "instance_count": len(members),
        } for rid, members in grouped.items()]
        result = {**metadata, "components": catalog, "definition_errors": errors}
        if output_path is None:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            _write_probe_files({output_path: result})
        message = f"探查到 {len(grouped)} 类、{sum(map(len, grouped.values()))} 个实例"

    print(f"{message}，{len(errors)} 项定义查询失败。", file=sys.stderr, flush=True)
    print("=== N-1 模型探查完成 ===", file=sys.stderr, flush=True)
    return result


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", line_buffering=True)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cloudpss-model", required=True)
    parser.add_argument("--output", help="本地 UTF-8 JSON 文件路径，指定 --rid 时必填")
    parser.add_argument("--rid", action="append", default=[], help="要查询定义的 RID，可重复指定")
    parser.add_argument("--include-graphic", action="store_true", help="同时查询选中定义的 graphic")
    parser.add_argument("--token-env", default="SIMSTUDIO_TOKEN", help="部署使用的令牌环境变量名")
    parser.add_argument("--api-url-env", default="CLOUDPSS_API_URL", help="部署使用的 API 地址环境变量名")
    args = parser.parse_args()
    try:
        main(
            args.cloudpss_model, output=args.output, rids=args.rid, include_graphic=args.include_graphic,
            token_env=args.token_env, api_url_env=args.api_url_env,
        )
    except ValueError as error:
        parser.error(str(error))
