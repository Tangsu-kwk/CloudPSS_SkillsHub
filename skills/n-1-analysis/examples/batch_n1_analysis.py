"""当前项目 N1AnalysisToolbox 的批量 N-1 编排示例。

故障前后潮流静态检查及暂态母线与同步发电机分析封装为 ``run_scenario()`` 函数（与单次示例同形状，
量测 RID 等模型约定按探查结果调整后可各自适配），批量编排交给
``n_1analysis.batch`` 的 ``build_scenarios()`` 与 ``run_batch()``；
导入不会拉取模型或提交仿真。Token/API 地址仍从环境读取。

三种批量模式：
- random：随机生成 count 组故障参数依次仿真
- keys：遍历 trans_keys 元件列表（key 或 label 字符串）
- all：遍历当前算例全部交流线路与变压器

keys 模式下每个元件需要不同故障类型/时间等特殊要求时，请直接调用
build_scenarios 传入逐项覆盖字典（形如 {"trans_key": ..., "cut_time":
...}）构建迭代项，再交给 run_batch 执行；本示例 CLI 只接收平面
key 列表，--cut-time 可设置全批次统一时刻或逐端时刻；main() 还支持逐项覆盖字典。
批次 CSV 的 overall_pass 汇总实际执行的暂态判据，pre_fault_* 和 post_fault_*
分别记录两阶段静态结果。各场景的 data/flow_result.h5 保存潮流明细。
"""

from __future__ import annotations

import argparse
import math
import os
import sys
import time
from pathlib import Path
from random import Random
from typing import Annotated, Any
from pydantic import Field

if __package__:
    from .fault_sampling import sample_fault_params, select_fault_target
else:
    from fault_sampling import sample_fault_params, select_fault_target

from n_1analysis import N1AnalysisToolbox
from n_1analysis.batch import ScenarioSpec, build_scenarios, run_batch

TRANSIENT_JOB_NAME = "SA_电磁暂态仿真"
POWER_FLOW_JOB_NAME = "SA_潮流计算"

# 此 workflow 使用的元件定义和量测接口，按目标模型修改。
STANDARD_BUS_RID = "model/CloudPSS/_newBus_3p"
STANDARD_BUS_VOLTAGE_KEY = "Vrms"
STANDARD_BUS_RATED_VOLTAGE_KEY = "VBase"
SYNCHRONOUS_GENERATOR_RID = "model/CloudPSS/SyncGeneratorRouter"
GENERATOR_ANGLE_KEY = "theta_o"
GENERATOR_SPEED_KEY = "wr_o"
GENERATOR_FREQUENCY_KEY = "freq"

TRANSMISSION_LINE_RID = "model/CloudPSS/TransmissionLine"
TRANSMISSION_LINE_ROUTER_RID = "model/CloudPSS/TranssmissionLineRouter"
TRANSMISSION_LINE_RIDS = (TRANSMISSION_LINE_RID, TRANSMISSION_LINE_ROUTER_RID)
TRANSFORMER_3P2W_RID = "model/CloudPSS/_newTransformer_3p2w"
TRANSFORMER_3P3W_RID = "model/CloudPSS/_newTransformer_3p3w"
TRANSFORMER_RIDS = (TRANSFORMER_3P2W_RID, TRANSFORMER_3P3W_RID)

# 每个 (RID, 用途) 配置一行。不同 RID 可以使用不同的输出键和额定参数键。
BUS_RATED_VOLTAGE_KEYS = {STANDARD_BUS_RID: STANDARD_BUS_RATED_VOLTAGE_KEY}
GENERATOR_FREQUENCY_KEYS = {SYNCHRONOUS_GENERATOR_RID: GENERATOR_FREQUENCY_KEY}
MEASUREMENTS = (
    ("bus", STANDARD_BUS_RID, STANDARD_BUS_VOLTAGE_KEY, "BusVoltage"),
    ("angle", SYNCHRONOUS_GENERATOR_RID, GENERATOR_ANGLE_KEY, "GeneratorAngle"),
    ("speed", SYNCHRONOUS_GENERATOR_RID, GENERATOR_SPEED_KEY, "GeneratorSpeed"),
)


def _resolve_save_path(
    configured: str | os.PathLike[str] | None = None,
) -> Path:
    """解析本示例的结果目录，默认使用脚本同级的 results。"""
    value = configured or os.getenv("N1_SAVE_PATH")
    path = Path(value).expanduser() if value else Path("results")
    if not path.is_absolute():
        path = Path(__file__).resolve().parent / path
    return path.resolve()


def _validate_inputs(
    cloudpss_model: str,
    end_time: float | None,
    step_time: float,
    sample_freq: int,
    n_cpu: int,
) -> tuple[str, str]:
    """校验模型路径与运行参数，返回拆分后的用户名和项目 key。"""
    if not cloudpss_model:
        raise ValueError("cloudpss_model 不能为空")
    parts = cloudpss_model.strip("/").split("/")
    if len(parts) != 3 or parts[0] != "model":
        raise ValueError("cloudpss_model 必须使用 model/用户名/模型标识 格式")
    if end_time is not None and (isinstance(end_time, bool) or not math.isfinite(end_time) or end_time <= 0):
        raise ValueError("end_time 必须是有限正数")
    if step_time <= 0 or sample_freq <= 0 or n_cpu <= 0:
        raise ValueError("step_time、sample_freq 和 n_cpu 必须大于 0")
    _, username, project_key = parts
    return username, project_key


def run_scenario(
    cloudpss_model: Annotated[str, Field(description='CloudPSS 完整模型路径，格式为 model/用户名/模型标识')],
    scenario: Annotated[ScenarioSpec, Field(description='本次 N-1 场景的故障设定；未指定的故障字段按场景规则生成')],
    *,
    token: Annotated[str | None, Field(description='CloudPSS 访问令牌；未指定时从连接环境变量读取，不得输出令牌')] = None,
    api_url: Annotated[str | None, Field(description='CloudPSS 服务接口地址；未指定时沿用连接配置或读取环境变量')] = None,
    config_name: Annotated[str | None, Field(description='模型中唯一的参数方案名称；未指定时使用模型保存的当前方案')] = None,
    run_id: Annotated[str | None, Field(description='本次场景的唯一运行标识；未指定时自动生成，批量执行时由批次标识和场景编号派生')] = None,
    save_path: Annotated[str | os.PathLike[str] | None, Field(description='本地结果根目录；相对路径及默认目录按调用入口的结果目录约定解析')] = None,
    seed: Annotated[int | None, Field(description='随机故障场景种子；指定后使用可复现的随机序列，不用于修改潮流出力')] = None,
    end_time: Annotated[float | None, Field(description='电磁暂态仿真结束时刻，单位秒；省略时按最后一端切除时刻自动确定')] = None,
    step_time: Annotated[float, Field(description='电磁暂态求解步长，单位秒；须为正数，与量测输出采样间隔分别设置')] = 5e-05,
    sample_freq: Annotated[int, Field(description='各组暂态量测的输出采样频率，单位赫兹；须为正数')] = 200,
    n_cpu: Annotated[int, Field(description='计算任务使用的处理器数量；须为正整数')] = 1,
    solver_option: Annotated[int, Field(description='CloudPSS 电磁暂态求解器选项，使用平台约定的整数取值')] = 0,
    show_logs: Annotated[bool, Field(description='是否在等待任务结束时输出运行进度')] = True,
    show_plots: Annotated[bool, Field(description='是否显示已登记量测的结果图；关闭显示仍保存图形文件')] = False,
) -> dict[str, Any]:
    """执行单个 N-1 场景：每次调用新建工具箱实例（场景隔离不变量）。

    ``scenario`` 中为 None 的故障字段随机回退并打印告知；token 未提供
    时从环境读取。本函数即 ``run_batch(scenario_runner=...)`` 的场景
    函数，批量时 run_batch 会传入 token/run_id（{batch_id}__{场景号}）/
    save_path/seed 以及 runner_kwargs 的仿真参数。
    返回 static_analysis（pre_fault/post_fault）及 post_fault_power_flow_result；
    静态快照和报告分别归档，静态失败或待复核仍继续暂态分析。
    批次记录的 overall_pass 汇总暂态布尔判据，静态结论按潮流阶段报告。
    """
    configured_groups = set()
    for role, rid, _, _ in MEASUREMENTS:
        if (rid, role) in configured_groups:
            raise ValueError(f"量测配置重复：RID={rid}，用途={role}")
        configured_groups.add((rid, role))

    started = time.time()
    timestamp = time.strftime("%Y_%m_%d_%H_%M_%S")
    save_path = _resolve_save_path(save_path)
    username, project_key = _validate_inputs(
        cloudpss_model,
        end_time,
        step_time,
        sample_freq,
        n_cpu,
    )
    actual_token = (
        token or os.getenv("SIMSTUDIO_TOKEN") or os.getenv("CLOUDPSS_TOKEN", "")
    )
    if not actual_token:
        raise RuntimeError("缺少 SIMSTUDIO_TOKEN 或 CLOUDPSS_TOKEN")
    actual_api_url = api_url or os.getenv("CLOUDPSS_API_URL", "https://cloudpss.net/")

    # 已指定的切除时刻先校验，避免非法输入触发远程计算。
    if scenario.cut_time is not None:
        cut_time = N1AnalysisToolbox.normalize_cut_time(
            scenario.cut_time,
            fault_start_time=scenario.fault_start_time,
        )
        if end_time is not None:
            N1AnalysisToolbox.resolve_transient_end_time(cut_time, end_time)

    prefix = f"[N-1][{scenario.scenario_id}]"
    print(f"{prefix} 初始化工具箱（模型 {cloudpss_model}）...", flush=True)
    toolbox = N1AnalysisToolbox(
        bus_rids=tuple(BUS_RATED_VOLTAGE_KEYS),
        line_rids=TRANSMISSION_LINE_RIDS,
        transformer_rids=TRANSFORMER_RIDS,
    )
    toolbox.set_config(
        token=actual_token,
        api_url=actual_api_url,
        username=username,
        model=project_key,
        delete_edges=True,
    )
    scenario.initialize_toolbox(toolbox, config_name=config_name)
    config_name = toolbox.config_name
    model_selection = toolbox.model_selection
    print(f"{prefix} 模型版本 {model_selection['revision_hash']}，参数方案 {config_name}", flush=True)

    rng = Random(seed)
    fault_key = select_fault_target(toolbox, scenario, rng)
    fault_params = sample_fault_params(fault_key, scenario, rng)
    # 故障字段补齐后按本场景的最后一端切除时刻确定实际结束时间。
    end_time = N1AnalysisToolbox.resolve_transient_end_time(fault_params["cut_time"], end_time)
    toolbox.validate_n_1_fault(
        fault_key, fault_params["side"], fault_params["fault_start_time"],
        fault_params["cut_time"], fault_params["fault_type"],
        config_name=config_name, end_time=end_time,
    )
    print(f"{prefix} 暂态仿真结束时间 {end_time:g} s", flush=True)
    print(f"{prefix} N-1 场景参数: {fault_params}", flush=True)
    toolbox.create_sa_canvas()

    # 计算方案：查询已有避免重名；暂态方案参数整体覆盖并重置量测通道，
    # 防止量测跨场景堆叠。
    print(f"{prefix} 创建/更新计算方案...", flush=True)
    transient_args = {
        "end_time": end_time,
        "step_time": step_time,
        "n_cpu": n_cpu,
        "solver_option": solver_option,
        "output_channels": [],
    }
    if not toolbox.project.getModelJob(TRANSIENT_JOB_NAME):
        toolbox.create_job("emtps", TRANSIENT_JOB_NAME, args=transient_args)
    else:
        toolbox.project.getModelJob(TRANSIENT_JOB_NAME)[0]["args"].update(
            transient_args
        )
    if not toolbox.project.getModelJob(POWER_FLOW_JOB_NAME):
        toolbox.create_job("power-flow", POWER_FLOW_JOB_NAME)

    print(f"{prefix} 原工况潮流求解...", flush=True)
    power_flow_result = toolbox.run_power_flow(
        toolbox.project,
        POWER_FLOW_JOB_NAME,
        config_name,
        write_back=True,
        stage="pre_fault",
    )
    pre_fault_snapshot = toolbox.extract_power_flow_snapshot(
        toolbox.pre_fault_pf_runner, toolbox.project,
        POWER_FLOW_JOB_NAME, config_name, scenario="baseline",
    ) if toolbox.pre_fault_pf_runner is not None else None
    pre_fault_static = toolbox.analyze_snapshot(pre_fault_snapshot) if pre_fault_snapshot is not None else {
        "status": "needs_review", "executed_checks_pass": None,
        "execution": power_flow_result,
    }
    flow_files = toolbox.save_power_flow_hdf5(
        pre_fault_snapshot, pre_fault_static, power_flow_result,
        stage="pre_fault", job_name=POWER_FLOW_JOB_NAME, config_name=config_name,
        timestamp=timestamp, save_path=save_path, run_id=run_id,
    )
    run_id = flow_files["run_id"]
    if power_flow_result.get("status") != "success":
        raise RuntimeError(f"基准潮流未完成，详情已保存至 {flow_files['flow_url']}: {power_flow_result}")
    power_flow_result.update(toolbox.extract_power_flow_result(
        toolbox.pre_fault_pf_runner, toolbox.project,
    ))
    toolbox.pf_result = power_flow_result

    # 暂态故障可能拆分原线路，须先保留故障后潮流的独立模型。
    toolbox.post_pf_project = toolbox.clone_project(toolbox.project)
    if not toolbox.remove_component(toolbox.post_pf_project, fault_params["transKey"]):
        raise RuntimeError(f"故障后潮流模型中未找到支路: {fault_params['transKey']}")

    print(f"{prefix} 故障后潮流求解与静态检查...", flush=True)
    post_fault_power_flow_result = toolbox.run_power_flow(
        toolbox.post_pf_project, POWER_FLOW_JOB_NAME, config_name,
        write_back=False, stage="post_fault",
    )
    post_fault_snapshot = None
    if toolbox.post_fault_pf_runner is not None:
        # 未收敛的潮流也保留完整结果，交由静态分析报告缺失数据及平台错误。
        post_fault_snapshot = toolbox.extract_power_flow_snapshot(
            toolbox.post_fault_pf_runner, toolbox.post_pf_project,
            POWER_FLOW_JOB_NAME, config_name, scenario="post_contingency",
            outages=[fault_params["transKey"]],
        )
        post_fault_static = toolbox.analyze_snapshot(post_fault_snapshot, baseline_snapshot=pre_fault_snapshot)
    else:
        post_fault_static = {
            "status": "needs_review", "executed_checks_pass": None,
            "message": "故障后潮流未返回运行器，静态检查未执行",
            "execution": post_fault_power_flow_result,
        }
    flow_files = toolbox.save_power_flow_hdf5(
        post_fault_snapshot, post_fault_static, post_fault_power_flow_result,
        stage="post_fault", job_name=POWER_FLOW_JOB_NAME, config_name=config_name,
        timestamp=timestamp, save_path=save_path, run_id=run_id,
    )
    static_analysis = {"pre_fault": pre_fault_static, "post_fault": post_fault_static}
    print(f"{prefix} 静态检查:",
          {stage: report["status"] for stage, report in static_analysis.items()}, flush=True)

    fault_result = toolbox.set_n_1_ground_fault(
        trans_key=str(fault_params["transKey"]),
        side=float(fault_params["side"]),
        fault_start_time=float(fault_params["fault_start_time"]),
        cut_time=fault_params["cut_time"],
        fault_type_index=int(fault_params["fault_type"]),
        config_name=config_name,
        end_time=end_time,
    )
    fault_params.update(
        {
            "transKey": fault_result["transKey"],
            "side": fault_result["side"],
            "fault_start_time": fault_result["fault_start_time"],
            "cut_time": fault_result["cut_time"],
            "fault_type": fault_result["fault_type"],
            "terminal_pins": fault_result["terminal_pins"],
        }
    )

    registrations_by_role: dict[str, list[dict]] = {}
    for role, comp_rid, measured_key, plot_name in MEASUREMENTS:
        registration = toolbox.add_component_output_measures(
            TRANSIENT_JOB_NAME, comp_rid=comp_rid, measured_key=measured_key,
            plot_name=plot_name, freq=sample_freq, config_name=config_name,
        )
        if registration["channels"]:
            registrations_by_role.setdefault(role, []).append(registration)
    if not registrations_by_role:
        raise RuntimeError("未找到任何已配置的暂态量测元件")

    print(f"{prefix} 提交电磁暂态仿真...", flush=True)
    runner_id = toolbox.run_project(
        toolbox.project, TRANSIENT_JOB_NAME, config_name, show_logs=show_logs
    )
    if runner_id == -1:
        raise RuntimeError("N-1 电磁暂态仿真运行失败")

    analysis_results = []
    options = dict(config_name=config_name, timestamp=timestamp, show_plots=show_plots, save_path=save_path, run_id=run_id)
    if "bus" in registrations_by_role:
        analysis_results.append(toolbox.analyze_bus_voltage(
            registrations_by_role["bus"], rated_voltage_key=BUS_RATED_VOLTAGE_KEYS, **options))
    if "angle" in registrations_by_role or "speed" in registrations_by_role:
        analysis_results.append(toolbox.analyze_synchronous_generator(
            angle_measures=registrations_by_role.get("angle"),
            speed_measures=registrations_by_role.get("speed"), rated_frequency_key=GENERATOR_FREQUENCY_KEYS, **options))
    saved = toolbox.save_emt_hdf5(
        analysis_results=analysis_results,
        trans_id=str(fault_params["transKey"]),
        side=float(fault_params["side"]),
        fault_start_time=float(fault_params["fault_start_time"]),
        cut_time=fault_params["cut_time"],
        fault_type_index=int(fault_params["fault_type"]),
        timestamp=timestamp,
        save_path=save_path,
        run_id=run_id,
        job_name=TRANSIENT_JOB_NAME,
        config_name=config_name,
        terminal_pins=fault_params["terminal_pins"],
        simulation={"end_time": end_time, "step_time": step_time, "sample_freq": sample_freq,
                    "n_cpu": n_cpu, "solver_option": solver_option},
    )
    saved["flow_url"] = flow_files["flow_url"]
    saved["plots"] = {name: path for report in analysis_results for name, path in report["html_files"].items()}
    toolbox.save_analysis_result(
        analysis_results=analysis_results,
        runner_id=runner_id,
        cloudpss_model=cloudpss_model,
        fault={
            **fault_params,
            "fault_result": fault_result,
        },
        simulation={
            "job_name": TRANSIENT_JOB_NAME,
            "config_name": config_name,
            "end_time": end_time,
            "step_time": step_time,
            "sample_freq": sample_freq,
            "n_cpu": n_cpu,
            "solver_option": solver_option,
        },
        power_flow={
            "pre_fault": {"context": {**(pre_fault_snapshot or {}).get("context", {}),
                                      "job_name": POWER_FLOW_JOB_NAME, "config_name": config_name},
                          "analysis": pre_fault_static, "execution": power_flow_result},
            "post_fault": {"context": {**(post_fault_snapshot or {}).get("context", {}),
                                       "job_name": POWER_FLOW_JOB_NAME, "config_name": config_name},
                           "analysis": post_fault_static, "execution": post_fault_power_flow_result},
        },
        artifacts=saved,
        timestamp=timestamp,
        save_path=save_path,
        run_id=run_id,
    )
    saved["analysis_json"] = str(Path(saved["run_dir"]) / "analysis_result.json")
    stability = {key: value for report in analysis_results for key, value in report.items()
                 if key not in {"plots", "html_files", "series"}}
    series_names = [name for report in analysis_results for name in report["series"]]
    if series_names != ["BusVoltage"]:
        stability["analysis_scope"] = series_names
    stability["plots"] = [figure for report in analysis_results for figure in report["plots"]]
    stability["html_files"] = saved["plots"]
    verdicts = {key: value for key, value in stability.items() if key.endswith("_ok")}
    elapsed = round(time.time() - started, 1)
    print(f"{prefix} 暂态检查: {verdicts}，结果目录 {saved['run_dir']}", flush=True)
    return {
        "scenario_id": scenario.scenario_id,
        "runner_id": str(runner_id),
        "timestamp": timestamp,
        "power_flow_result": power_flow_result,
        "post_fault_power_flow_result": post_fault_power_flow_result,
        "static_analysis": static_analysis,
        "fault_params": fault_params,
        "fault_result": fault_result,
        # 保留旧调用者按用途读取单张登记表的方式，多 RID 时返回该用途的全部登记。
        "measurement_results": {role: groups[0] if len(groups) == 1 else groups
                                for role, groups in registrations_by_role.items()},
        "stability_result": stability,
        "saved_files": saved,
        "run_id": saved["run_id"],
        "run_dir": saved["run_dir"],
        "elapsed_seconds": elapsed,
        "config_name": config_name,
        "model_selection": model_selection,
    }


def _probe_toolbox(
    cloudpss_model: str, *, api_url: str | None = None, config_name: str | None = None
) -> N1AnalysisToolbox:
    """只读探查：delete_edges=False，仅构建元件索引，不修改模型。"""
    token = os.getenv("SIMSTUDIO_TOKEN") or os.getenv("CLOUDPSS_TOKEN", "")
    actual_api_url = api_url or os.getenv("CLOUDPSS_API_URL", "https://cloudpss.net/")
    if not token:
        raise RuntimeError("缺少 SIMSTUDIO_TOKEN 或 CLOUDPSS_TOKEN")
    parts = cloudpss_model.strip("/").split("/")
    if len(parts) != 3 or parts[0] != "model":
        raise ValueError("cloudpss_model 必须使用 model/用户名/模型标识 格式")
    toolbox = N1AnalysisToolbox(
        bus_rids=tuple(BUS_RATED_VOLTAGE_KEYS),
        line_rids=TRANSMISSION_LINE_RIDS,
        transformer_rids=TRANSFORMER_RIDS,
    )
    toolbox.set_config(
        token=token,
        api_url=actual_api_url,
        username=parts[1],
        model=parts[2],
        delete_edges=False,
    )
    toolbox.set_initial_conditions(config_name=config_name)
    return toolbox


def main(
    cloudpss_model: Annotated[str, Field(description='CloudPSS 完整模型路径，格式为 model/用户名/模型标识')],
    *,
    config_name: Annotated[str | None, Field(description='模型中唯一的参数方案名称；未指定时使用模型保存的当前方案')] = None,
    mode: Annotated[str, Field(description='批量场景构建模式；random 为随机故障，keys 为指定元件，all 为全部线路和变压器')] = 'random',
    count: Annotated[int, Field(description='随机故障模式的场景数量；须不少于 1')] = 2,
    trans_keys: Annotated[list[str | dict[str, Any]] | None, Field(description='故障元件实例标识、显示名称或含逐项故障覆盖的字典清单')] = None,
    sample_faults: Annotated[bool, Field(description='遍历元件时按工作流策略逐项补齐故障参数')] = False,
    side: Annotated[float | None, Field(description='全批次共用的故障位置')] = None,
    fault_start_time: Annotated[float | None, Field(description='全批次共用的故障开始时刻（秒）')] = None,
    fault_type: Annotated[int | None, Field(description='全批次共用的故障类型编码')] = None,
    cut_time: Annotated[float | list[float] | None, Field(description='全批次共用切除绝对时刻（秒）；标量或按设备端子顺序排列的列表，逐项覆盖优先')] = None,
    seed: Annotated[int | None, Field(description='随机故障场景种子；指定后使用可复现的随机序列，不用于修改潮流出力')] = None,
    backend: Annotated[str | None, Field(description='批量执行后端；sequential 为顺序执行，ray 为并行执行，未指定时按接口地址选择')] = None,
    max_workers: Annotated[int, Field(description='并行后端的最大任务数；须为正整数')] = 6,
    stop_on_error: Annotated[bool, Field(description='是否在场景执行失败后保存已有汇总并终止批次；并行后端待已提交任务返回后检查')] = False,
    end_time: Annotated[float | None, Field(description='电磁暂态仿真结束时刻，单位秒；省略时按最后一端切除时刻自动确定')] = None,
    step_time: Annotated[float, Field(description='电磁暂态求解步长，单位秒；须为正数，与量测输出采样间隔分别设置')] = 5e-05,
    sample_freq: Annotated[int, Field(description='各组暂态量测的输出采样频率，单位赫兹；须为正数')] = 200,
    n_cpu: Annotated[int, Field(description='计算任务使用的处理器数量；须为正整数')] = 1,
    solver_option: Annotated[int, Field(description='CloudPSS 电磁暂态求解器选项，使用平台约定的整数取值')] = 0,
    show_logs: Annotated[bool, Field(description='是否在等待任务结束时输出运行进度')] = True,
    show_plots: Annotated[bool, Field(description='是否显示已登记量测的结果图；关闭显示仍保存图形文件')] = False,
    save_path: Annotated[str | os.PathLike[str] | None, Field(description='本地结果根目录；相对路径及默认目录按调用入口的结果目录约定解析')] = None,
) -> dict[str, Any]:
    """执行一次批量 N-1 分析；每个场景都修改内存模型并提交远程仿真，不回写原云端工作区模型，但会产生计算成本。"""
    # 后台运行（nohup、输出重定向）时保持行缓冲，日志才能实时写入文件。
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(line_buffering=True)
        except (AttributeError, OSError):
            pass

    api_url = os.getenv("CLOUDPSS_API_URL", "https://cloudpss.net/")
    # 只读探查实例仅用于场景构建，不复用于执行（场景隔离不变量）。
    probe = _probe_toolbox(cloudpss_model, api_url=api_url, config_name=config_name)
    scenarios = build_scenarios(
        mode,
        toolbox=probe,
        count=count,
        trans_keys=trans_keys,
        defaults={
            "side": side, "fault_start_time": fault_start_time, "fault_type": fault_type,
            "cut_time": N1AnalysisToolbox.normalize_cut_time(cut_time) if cut_time is not None else None,
        },
        sample_faults=sample_faults,
        seed=seed,
    )
    print(f"模型版本 {probe.model_selection['revision_hash']}，参数方案 {probe.config_name}")
    print(f"批量模式 {mode}，场景清单（{len(scenarios)} 个）:", [s.label for s in scenarios])
    del probe

    batch_result = run_batch(
        cloudpss_model,
        scenarios,
        scenario_runner=run_scenario,
        api_url=api_url,
        save_path=_resolve_save_path(save_path),
        runner_kwargs={
            "end_time": end_time,
            "step_time": step_time,
            "sample_freq": sample_freq,
            "n_cpu": n_cpu,
            "solver_option": solver_option,
            "show_logs": show_logs,
            "show_plots": show_plots,
        },
        backend=backend,
        max_workers=max_workers,
        stop_on_error=stop_on_error,
        seed=seed,
    )
    print("批量汇总:", batch_result["summary"])
    print("批次文件:", batch_result["artifacts"])
    print("=== N-1 批量分析流程完成 ===")
    return batch_result


def _parse_args() -> argparse.Namespace:
    """读取批量模式参数与共享运行参数。"""
    parser = argparse.ArgumentParser(description="执行 CloudPSS 批量 N-1 分析，检查故障前后潮流和电磁暂态结果")
    parser.add_argument("--cloudpss-model", required=True)
    parser.add_argument("--config-name", help="参数方案名称，缺省使用模型保存的当前方案")
    parser.add_argument("--mode", choices=["random", "keys", "all"], default="random")
    parser.add_argument("--count", type=int, default=2, help="random 模式的场景数")
    parser.add_argument("--trans-keys", help="keys 模式的元件列表，逗号分隔")
    parser.add_argument("--sample-faults", action="store_true", help="按当前元件逐项生成故障参数，适用于 all 和 keys")
    parser.add_argument("--side", type=float)
    parser.add_argument("--fault-start-time", type=float, help="故障开始时刻（秒）")
    parser.add_argument("--fault-type", type=int)
    parser.add_argument("--cut-time", type=float, nargs="+", help="全批次共用切除时刻（秒）。多个时刻按设备端子顺序填写")
    parser.add_argument(
        "--save-path",
        help="结果根目录；相对路径相对本脚本目录，缺省为脚本同级 results",
    )
    parser.add_argument("--seed", type=int)
    parser.add_argument("--backend", choices=["sequential", "ray"])
    parser.add_argument("--max-workers", type=int, default=6)
    parser.add_argument("--stop-on-error", action="store_true")
    parser.add_argument("--end-time", type=float, help="暂态仿真结束时刻（秒），省略时按切除时刻自动确定")
    parser.add_argument("--step-time", type=float, default=0.00005)
    parser.add_argument("--sample-freq", type=int, default=200)
    parser.add_argument("--n-cpu", type=int, default=1)
    parser.add_argument("--solver-option", type=int, default=0)
    return parser.parse_args()


if __name__ == "__main__":
    cli_args = _parse_args()
    main(
        cli_args.cloudpss_model,
        config_name=cli_args.config_name,
        mode=cli_args.mode,
        sample_faults=cli_args.sample_faults,
        side=cli_args.side,
        fault_start_time=cli_args.fault_start_time,
        fault_type=cli_args.fault_type,
        count=cli_args.count,
        trans_keys=(
            [item.strip() for item in cli_args.trans_keys.split(",") if item.strip()]
            if cli_args.trans_keys
            else None
        ),
        cut_time=N1AnalysisToolbox.normalize_cut_time(cli_args.cut_time) if cli_args.cut_time is not None else None,
        save_path=cli_args.save_path,
        seed=cli_args.seed,
        backend=cli_args.backend,
        max_workers=cli_args.max_workers,
        stop_on_error=cli_args.stop_on_error,
        end_time=cli_args.end_time,
        step_time=cli_args.step_time,
        sample_freq=cli_args.sample_freq,
        n_cpu=cli_args.n_cpu,
        solver_option=cli_args.solver_option,
    )
