"""对单次正负序耦合阻抗扫频编排脚本执行静态检查。

使用方法：本文件由 build-analysis-skill 标准的校验器模板生成（模板位于
skill-builder/build-analysis-skill/references/validator_template.py），
只修改了下方"填参区"常量，正文逻辑与模板一致。

校验器自动识别两种脚本：调用 run_pipeline（填参区 RUN_TRIGGER_METHOD）
的全流程分析脚本，以及只解读/复判已有结果的分析型脚本。
只解析源代码，不导入项目、不读取凭据、不提交远程仿真。
环境变量采用白名单策略（只允许连接变量），比黑名单更严格。
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

# ============================== 填参区 ==============================
# 目标工具箱类名（导入名）。
REQUIRED_IMPORTS = {"CoupledSweepToolbox"}
# 全流程脚本的必查方法（= DECLARED_METHODS 中编排必需的子集，
# = workflow 实际调用的方法）。
REQUIRED_CALLS = {
    "set_config",
    "verify_connection",
    "fetch_cases",
    "fetch_injection_points",
    "check_injection_element",
    "upload_injection_element",
    "apply_preset",
    "validate_config",
    "save_config",
    "save_scenarios",
    "validate_scenarios",
    "estimate_runtime",
    "run_pipeline",
    "pipeline_status",
    "read_log",
    "build_conclusions",
    "latest_report_path",
}
# 判定"全流程模式"的触发方法（脚本调用了它即按全流程检查）。
RUN_TRIGGER_METHOD = "run_pipeline"
# 分析型脚本的特征：调用了任一离线判据方法，或引用了已保存结果文件名。
# 注：本 skill 已不提供独立复判入口（generate_report 已删除，build_conclusions
# 仅作为完整链路的结论步骤）；此处保留 build_conclusions 以兼容模板的双模式逻辑。
ANALYSIS_CALLS = {"build_conclusions"}
ANALYSIS_RESULT_FILE = "HarmFreCoupling_"
# 全流程模式 main() 必须包含的显式业务输入参数名。
REQUIRED_BUSINESS_INPUT = "scenarios"
# 环境变量白名单：只允许连接信息。
ALLOWED_ENVIRONMENT_VARIABLES = {
    "SIMSTUDIO_TOKEN",
    "CLOUDPSS_TOKEN",
    "CLOUDPSS_API_URL",
    "CLOUDPSS_USERNAME",
    # 部署环境预注入的连接变量（令牌 / 平台地址），与上面四个同属连接信息。
    "CLOUDPSS_LOGIN_TOKEN",
    "CLOUDPSS_LOGIN_URL",
}
# ============================ 填参区结束 ============================


def validate(path: Path) -> list[str]:
    """返回目标脚本中发现的静态检查错误。"""
    errors: list[str] = []
    try:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
    except (OSError, SyntaxError) as error:
        return [f"无法解析 {path}: {error}"]

    imported_names = {
        alias.name.split(".")[-1]
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    }
    if REQUIRED_IMPORTS - imported_names:
        errors.append("缺少工具箱导入: " + "、".join(sorted(REQUIRED_IMPORTS)))

    called_methods = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    # 调用触发方法的是全流程脚本；否则按只读的分析型脚本检查。
    is_analysis_script = RUN_TRIGGER_METHOD not in called_methods
    if is_analysis_script:
        if not (called_methods & ANALYSIS_CALLS) and ANALYSIS_RESULT_FILE not in source:
            errors.append(
                "分析型脚本应调用任一离线判据方法或读取已保存结果文件 "
                f"{ANALYSIS_RESULT_FILE!r}"
            )
    elif missing := REQUIRED_CALLS - called_methods:
        errors.append("缺少关键工具箱调用: " + "、".join(sorted(missing)))

    if re.search(
        r"(?:SIMSTUDIO_TOKEN|CLOUDPSS_TOKEN|CLOUDPSS_LOGIN_TOKEN)\s*=\s*['\"][^'\"]{20,}['\"]",
        source,
    ):
        errors.append("可能存在硬编码的 CloudPSS 令牌")

    environment_variables = set(
        re.findall(
            r"""(?:getenv|environ\.get)\(\s*['"]([A-Z][A-Z0-9_]*)['"]""",
            source,
        )
    )
    disallowed_environment_variables = (
        environment_variables - ALLOWED_ENVIRONMENT_VARIABLES
    )
    if disallowed_environment_variables:
        errors.append(
            "只允许从环境变量读取连接信息，发现业务变量: "
            + "、".join(sorted(disallowed_environment_variables))
        )

    if "line_buffering" not in source and "flush=True" not in source:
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
        errors.append("脚本应定义 main() 函数")
    elif not is_analysis_script:
        args = functions[0].args
        names = {
            argument.arg
            for argument in (*args.posonlyargs, *args.args, *args.kwonlyargs)
        }
        if REQUIRED_BUSINESS_INPUT not in names:
            errors.append(
                f"main() 缺少显式业务输入 {REQUIRED_BUSINESS_INPUT}"
            )

    return errors


def main(argv: list[str] | None = None) -> int:
    """运行命令行校验器并返回进程退出码。"""
    # Windows 下输出被管道捕获时默认使用本地编码，统一切到 UTF-8 避免乱码。
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass

    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("用法: validate_<分析>_script.py <脚本路径>", file=sys.stderr)
        return 2
    script_path = Path(args[0])
    errors = validate(script_path)
    if errors:
        for error in errors:
            print(f"错误: {error}")
        return 1

    mode = (
        "分析型"
        if RUN_TRIGGER_METHOD not in script_path.read_text(encoding="utf-8")
        else "全流程"
    )
    print(f"通过: 编排脚本静态检查无误（{mode}模式）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
