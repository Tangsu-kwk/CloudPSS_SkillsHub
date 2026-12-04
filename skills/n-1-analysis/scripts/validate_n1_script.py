"""对 N-1 编排脚本执行静态检查。

正式运行脚本的检查取决于其编排方式：

1. 全流程：调用 run_project 的单次脚本，必须内联所需的关键
   工具箱调用（11 阶段编排封装在场景函数中）。
2. 全流程批量：同时调用 run_project 与 run_batch 的批量脚本，在
   全流程要求之上还必须调用 build_scenarios 构建场景清单，并包含
   批量完成标记（复用场景函数而不内联 run_project 的批量脚本按
   "批量（复用场景函数）"检查后三项）。
3. 复用单场景函数：只调用 run_scenario 的脚本。
4. 仅生成工况：读取候选并输出参数；--sampling-only 按此交付范围检查，
   包括使用自定义采样函数的脚本。检查限于脚本中可识别的直接调用。

只解析源代码，不导入 CloudPSS，不读取凭据，也不会提交远程仿真。
环境变量采用白名单策略；调用方可用 --token-env / --api-url-env
重复声明已确认的自定义连接变量名，未声明的变量仍报错。
全流程额外检查显式 project/runner 参数与旧共享 runner 属性；不证明
任意脚本的数据流或运行时模型身份，仍须核对示例中的复制/删除顺序。
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from collections.abc import Sequence
from pathlib import Path

WORKFLOW_COMPONENT_INPUTS = {
    "STANDARD_BUS_RID", "STANDARD_BUS_VOLTAGE_KEY", "STANDARD_BUS_RATED_VOLTAGE_KEY",
    "SYNCHRONOUS_GENERATOR_RID", "GENERATOR_POWER_KEY", "GENERATOR_ANGLE_KEY", "GENERATOR_SPEED_KEY",
    "GENERATOR_FREQUENCY_KEY", "TRANSMISSION_LINE_RID", "TRANSMISSION_LINE_ROUTER_RID", "TRANSMISSION_LINE_RIDS",
    "TRANSFORMER_3P2W_RID", "TRANSFORMER_3P3W_RID",
    "TRANSFORMER_RIDS", "POWER_FLOW_BRANCH_RIDS",
}
REQUIRED_IMPORTS = {"N1AnalysisToolbox"}
ANALYSIS_IMPORTS = {"read_cut_times_hdf5"}
BATCH_IMPORTS = {
    "run_scenario",
    "run_batch",
    "build_scenarios",
    "save_batch_result",
    "ScenarioSpec",
    "RunOptions",
}
REQUIRED_CALLS = {
    "set_config",
    "set_initial_conditions",
    "create_sa_canvas",
    "create_job",
    "run_power_flow",
    "extract_power_flow_result",
    "extract_power_flow_snapshot",
    "analyze_snapshot",
    "clone_project",
    "remove_component",
    "set_n_1_ground_fault",
    "add_component_output_measures",
    "run_project",
    "save_power_flow_hdf5",
    "save_emt_hdf5",
    "save_analysis_result",
}
ANALYSIS_CALLS = {"check_voltage", "read_cut_times_hdf5", "analyze_snapshot",
                  "prepare_analysis_data", "analyze_islands", "analyze_voltage",
                  "analyze_power_balance", "analyze_losses", "analyze_convergence"}
ANALYSIS_RESULT_FILE = "analysis_result.json"
SAMPLING_TARGET_CALLS = {"select_fault_target", "get_transmission_candidates", "resolve_fault_target",
                         "revalidate_target", "build_scenarios"}
SAMPLING_INCOMPATIBLE_CALLS = {
    "run_scenario", "run_batch", "main_batch", "run_project", "run_power_flow",
    "set_n_1_ground_fault", "remove_component", "create_sa_canvas", "create_job",
    "add_comp_in_canvas", "add_component_output_measures", "save_power_flow_hdf5", "save_emt_hdf5",
    "n_1analysis.main", "demo_n1.main", "demo_batch_n1.main", "single_n1_analysis.main",
    "batch_n1_analysis.main", "project.run", "project.addComponent", "project.removeComponent",
}
BATCH_COMPLETION_MARKER = "=== N-1 批量分析流程完成 ==="
ALLOWED_ENVIRONMENT_VARIABLES = {
    "SIMSTUDIO_TOKEN",
    "CLOUDPSS_TOKEN",
    "CLOUDPSS_API_URL",
    "N1_SAVE_PATH",
    # 部署环境预注入的连接变量（令牌 / 平台地址），与上面的连接变量同类。
    "CLOUDPSS_LOGIN_TOKEN",
    "CLOUDPSS_LOGIN_URL",
}
TOKEN_ENVIRONMENT_VARIABLES = {
    "SIMSTUDIO_TOKEN",
    "CLOUDPSS_TOKEN",
    "CLOUDPSS_LOGIN_TOKEN",
}


def _connection_environment_names(names: Sequence[str], errors: list[str]) -> set[str]:
    """只接收变量名，不读取变量值或从待检查脚本中自动放宽白名单。"""
    if isinstance(names, str):
        names = (names,)
    valid_names = set()
    for name in names:
        if not isinstance(name, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]*", name):
            errors.append(f"自定义连接环境变量名非法：{name!r}")
        else:
            valid_names.add(name)
    return valid_names


def validate(
    path: Path,
    *,
    token_env: Sequence[str] = (),
    api_url_env: Sequence[str] = (),
    sampling_only: bool = False,
) -> tuple[list[str], str]:
    """返回检查错误和模式；额外连接变量名须由调用方显式声明。"""
    errors: list[str] = []
    try:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
    except (OSError, SyntaxError) as error:
        return [f"无法解析 {path}: {error}"], "未知"

    imports: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                imports[alias.asname or alias.name] = f"{node.module or ''}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                imports[alias.asname or root] = alias.name if alias.asname else root
    imported_names = {name.split(".")[-1] for name in imports.values()}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "n_1analysis.n_1_analysis_toolbox":
            for alias in node.names:
                if alias.name in WORKFLOW_COMPONENT_INPUTS:
                    errors.append(f"第 {node.lineno} 行的 {alias.name} 应由 workflow 定义；工具箱没有此导出")
    if not ((REQUIRED_IMPORTS | BATCH_IMPORTS | ANALYSIS_IMPORTS | {"fault_sampling", "sample_fault_params"}) & imported_names):
        errors.append(
            "缺少 N1AnalysisToolbox、n_1analysis.batch 编排函数或 HDF5 读取接口导入"
        )

    called_methods = set()
    called_functions = set()
    qualified_calls = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name):
            name = imports.get(node.func.id, node.func.id)
            called_functions.add(name.split(".")[-1])
        elif isinstance(node.func, ast.Attribute):
            root, dot, tail = ast.unparse(node.func).partition(".")
            name = imports.get(root, root) + dot + tail
            called_methods.add(node.func.attr)
        else:
            continue
        qualified_calls.add(".".join(name.split(".")[-2:]))
    if "ScenarioSpec" in imported_names and "initialize_toolbox" in called_methods:
        called_methods.add("set_initial_conditions")
    calls = called_methods | called_functions
    incompatible = (calls | qualified_calls) & SAMPLING_INCOMPATIBLE_CALLS

    # 调用 run_project 的是全流程脚本（11 阶段编排内联在场景函数中）；
    # 调用 run_batch 的是批量脚本（内联或复用场景函数），追加批量必查
    # 项；只复用 run_scenario 的按复用模式检查。
    if sampling_only:
        mode = "仅生成工况"
        if incompatible:
            errors.append("仅生成工况的脚本含有模型编辑或计算调用: " + "、".join(sorted(incompatible)))
        if not calls & SAMPLING_TARGET_CALLS:
            errors.append("请从当前算例取得候选或核实指定的故障目标")
    elif "run_batch" in called_functions:
        if "run_project" in called_methods:
            mode = "全流程批量"
            if missing := REQUIRED_CALLS - called_methods:
                errors.append("缺少关键工具箱调用: " + "、".join(sorted(missing)))
        else:
            mode = "批量（复用场景函数）"
        if "build_scenarios" not in called_functions:
            errors.append("批量脚本应先调用 build_scenarios 构建场景清单")
        if BATCH_COMPLETION_MARKER not in source:
            errors.append(f"批量脚本缺少完成标记: {BATCH_COMPLETION_MARKER}")
    elif "run_project" in called_methods:
        mode = "全流程"
        if missing := REQUIRED_CALLS - called_methods:
            errors.append("缺少关键工具箱调用: " + "、".join(sorted(missing)))
    elif "run_scenario" in called_functions:
        mode = "复用单场景函数"
    else:
        mode = "分析型"
        if not ((called_methods | called_functions) & ANALYSIS_CALLS) and ANALYSIS_RESULT_FILE not in source:
            errors.append(
                "未识别到可检查的判据调用或结果输入"
            )

    if mode in {"全流程", "全流程批量"}:
        if not called_methods & {"analyze_bus_voltage", "analyze_synchronous_generator"}:
            errors.append("缺少与量测对应的母线电压或同步发电机分析调用")
        _check_model_result_calls(tree, errors)

    token_names = TOKEN_ENVIRONMENT_VARIABLES | _connection_environment_names(token_env, errors)
    allowed_names = (
        ALLOWED_ENVIRONMENT_VARIABLES | token_names
        | _connection_environment_names(api_url_env, errors)
    )
    token_pattern = "|".join(re.escape(name) for name in sorted(token_names))
    if re.search(rf"\b(?:{token_pattern})\s*=\s*['\"][^'\"]{{20,}}['\"]", source):
        errors.append("可能存在硬编码的 CloudPSS 令牌")

    environment_variables = set(
        re.findall(
            r"""(?:getenv|environ\.get)\(\s*['"]([A-Z][A-Z0-9_]*)['"]""",
            source,
        )
    )
    disallowed_environment_variables = (
        environment_variables - allowed_names
    )
    if disallowed_environment_variables:
        errors.append(
            "只允许从环境变量读取连接信息，发现业务变量: "
            + "、".join(sorted(disallowed_environment_variables))
        )

    if mode != "仅生成工况" and "line_buffering" not in source and "flush=True" not in source:
        errors.append(
            "脚本未启用行缓冲输出；后台运行（nohup/重定向）时日志无法实时写入文件"
        )

    functions = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "main"
    ]
    if not functions:
        if mode != "仅生成工况":
            errors.append("脚本应定义 main() 函数")
    elif mode not in {"分析型", "仅生成工况"}:
        args = functions[0].args
        names = {
            argument.arg
            for argument in (*args.posonlyargs, *args.args, *args.kwonlyargs)
        }
        if "cloudpss_model" not in names:
            errors.append("main() 缺少显式 cloudpss_model 输入")

    return errors, mode


def main(argv: list[str] | None = None) -> int:
    """运行命令行校验器并返回进程退出码。"""
    # Windows 下输出被管道捕获时默认使用本地编码，统一切到 UTF-8 避免乱码。
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass

    parser = argparse.ArgumentParser(description="静态检查 N-1 编排脚本，不读取环境变量值或运行脚本")
    parser.add_argument("script", type=Path, help="待检查的脚本路径")
    parser.add_argument("--sampling-only", action="store_true", help="检查只读选元件、生成故障参数的脚本")
    parser.add_argument("--token-env", action="append", default=[], metavar="NAME",
                        help="已确认的自定义令牌环境变量名；可重复指定，只传名称")
    parser.add_argument("--api-url-env", action="append", default=[], metavar="NAME",
                        help="已确认的自定义 API 地址环境变量名；可重复指定，只传名称")
    try:
        args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    except SystemExit as error:
        return int(error.code)
    errors, mode = validate(args.script, token_env=args.token_env, api_url_env=args.api_url_env,
                            sampling_only=args.sampling_only)
    if errors:
        for error in errors:
            print(f"错误: {error}")
        return 1
    print(f"通过: N-1 编排脚本静态检查无误（{mode}模式）")
    return 0


# 显式模型接口检查，追加于基础校验逻辑；同步检查器也复用此检查。
def _check_model_result_calls(tree: ast.AST, errors: list[str]) -> None:
    """检查可静态确定的缺参和旧 runner 用法，不推断动态传参的数据流。"""
    required_arguments = {
        "run_project": ("project", "job_name", "config_name"),
        "run_power_flow": ("project", "flow_job_name", "flow_config_name"),
        "extract_power_flow_result": ("runner", "project"),
        "extract_power_flow_tables": ("runner",),
        "extract_power_flow_snapshot": ("runner", "project", "flow_job_name", "flow_config_name"),
        "save_power_flow_hdf5": ("snapshot", "analysis", "execution"),
        "save_emt_hdf5": ("trans_id", "side", "fault_start_time", "cut_time", "fault_type_index"),
        "remove_component": ("project", "key"),
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "runner":
            errors.append(f"第 {node.lineno} 行使用已移除的共享 runner 属性；应选择 pre_fault_pf_runner、post_fault_pf_runner 或 emt_runner")
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        removed_arguments = {
            "extract_power_flow_snapshot": {"baseline_topology"},
            "analyze_voltage": {"unserved_buses"},
        }
        for keyword in node.keywords:
            if keyword.arg in removed_arguments.get(node.func.attr, set()):
                errors.append(f"第 {node.lineno} 行 {node.func.attr} 使用已移除的参数: {keyword.arg}")
        names = required_arguments.get(node.func.attr)
        if names is None:
            continue
        # *args/**kwargs 无法在这里可靠展开，交由运行时签名校验。
        if any(isinstance(arg, ast.Starred) for arg in node.args) or any(
            keyword.arg is None for keyword in node.keywords
        ):
            continue
        supplied = set(names[:len(node.args)]) | {keyword.arg for keyword in node.keywords}
        missing = set(names) - supplied
        if node.func.attr in {"save_power_flow_hdf5", "save_emt_hdf5"}:
            required_keywords = {"job_name", "config_name"}
            if node.func.attr == "save_power_flow_hdf5":
                required_keywords.add("stage")
            missing |= required_keywords - {keyword.arg for keyword in node.keywords}
        if missing:
            errors.append(f"第 {node.lineno} 行 {node.func.attr} 缺少显式参数: " + "、".join(sorted(missing)))
        if node.args and node.func.attr in {"run_project", "run_power_flow"}:
            if isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                errors.append(f"第 {node.lineno} 行 {node.func.attr} 的首个参数应为 project 模型")


if __name__ == "__main__":
    raise SystemExit(main())
