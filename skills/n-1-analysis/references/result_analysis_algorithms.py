"""母线电压、同步机频率与机间功角判据、静态分析和暂态归档的源码参考。

仅供理解、审查或定制算法时按需读取，禁止应用脚本导入或复制本文件。
静态部分包括完整表格和日志解析、收敛、电压、交流分区与失负荷筛查、
全模型功率平衡、损耗、报告汇总及异常摘要。交流分区使用潮流支路端点。
两个暂态分析入口保留 self，以便对照量测提取、额定参数解析和报告生成。判据常量引用工具箱模块。
tools/check_skill_sync.py 核对函数 AST 和常量引用，正式调用仍使用工具箱。
暂态归档的公开接口见 toolbox_api.md。
"""

from __future__ import annotations
import os
from pathlib import Path
from typing import Any, Annotated, Iterable
from pydantic import Field
import numpy as np
import json
import copy
import html
import math
import re
import warnings
from n_1analysis import N1AnalysisToolbox
from n_1analysis.n_1_analysis_toolbox import (
    BRANCH_LOSS_TOLERANCE,
    DEFAULT_NOMINAL_FREQUENCY_HZ,
    DEFAULT_SAMPLE_INTERVAL_S,
    FREQUENCY_DEVIATION_LIMIT,
    LOW_VOLTAGE_DURATION_S,
    LOW_VOLTAGE_RATIO,
    POWER_BALANCE_ABS_TOLERANCE,
    POWER_BALANCE_REL_TOLERANCE,
    PREFAULT_VOLTAGE_ZERO_TOLERANCE,
    PREFAULT_WINDOW_S,
    ROTOR_ANGLE_LIMIT_DEG,
    SAMPLE_COUNT_TOLERANCE,
    SHUNT_RESIDUAL_MIN_SCALE,
    SHUNT_RESIDUAL_REL_TOLERANCE,
    STATIC_CHECK_FIELDS,
    STATIC_VOLTAGE_LIMITS,
    TIME_BOUNDARY_TOLERANCE_S,
    ZERO_LOAD_POWER_TOLERANCE,
)


def _prefault_window(times: np.ndarray, sample_interval: float,
                     fault_start_time: float | None) -> np.ndarray:
    """返回故障前稳态窗口掩码，并校验窗口存在且结果覆盖完整。"""
    window_end = PREFAULT_WINDOW_S if fault_start_time is None else float(fault_start_time)
    window = ((times >= N1AnalysisToolbox._fault_boundary(times, window_end - PREFAULT_WINDOW_S))
              & (times < N1AnalysisToolbox._fault_boundary(times, window_end)))
    if not window.any():
        raise ValueError("故障前稳态窗口内没有采样点，无法确定电压基准")
    if times[-1] + sample_interval < window_end - TIME_BOUNDARY_TOLERANCE_S:
        raise ValueError("电压结果没有覆盖完整故障前基准窗口")
    return window


def check_voltage(
    bus_voltage_data: Annotated[np.ndarray, Field(description="母线电压矩阵，形状 [母线数, 采样点数]；单位须与 rated_voltage 一致，未给定 rated_voltage 时千伏有名值或标幺值均可")],
    *,
    sample_interval: Annotated[float, Field(description="采样间隔（秒），即相邻数据点的时间差；默认按平台量测输出采样频率换算")] = DEFAULT_SAMPLE_INTERVAL_S,
    fault_start_time: Annotated[float | None, Field(description="故障开始时间（秒）；从故障前稳态窗口起点检查持续低电压，未给定额定电压时用窗口中位数作基准；缺省时从仿真起点取窗")] = None,
    rated_voltage: Annotated[np.ndarray | None, Field(description="各母线额定电压，长度等于母线数，单位与电压矩阵一致；给定时以额定电压为判据基准，缺省时回退为故障前窗口中位数")] = None,
    low_ratio: Annotated[float, Field(description="低电压阈值，为基准电压的比例，须在 0 到 1 之间")] = LOW_VOLTAGE_RATIO,
    duration: Annotated[float, Field(description="判定为持续低电压的连续时长，单位秒，须大于 0")] = LOW_VOLTAGE_DURATION_S,
) -> bool:
    """校验故障后不存在持续 ``duration`` 秒及以上的低电压。

    基准优先取各母线额定电压 ``rated_voltage``，与规程中按标幺值表述的
    判据一致；未给定时回退为故障前稳态窗口（``fault_start_time`` 之前，
    缺省时从仿真起点取相同长度的窗口）内电压的中位数，此时 kV 有名值与 p.u. 输
    入得到相同结论。从窗口起点开始，电压低于基准 ``low_ratio`` 倍的连续
    采样累计达到 ``duration`` 秒即判失败；故障前窗口中位数接近 0 的通道
    视为初始化无效，抛 ValueError，不能判为通过。

    Returns:
        bool：任一母线低电压持续达到 ``duration`` 秒时返回 ``False``，
        否则返回 ``True``。

    Raises:
        ValueError: 数据、``sample_interval``、``low_ratio``、``duration``
            或 ``rated_voltage`` 非法，或故障前稳态窗口内没有采样点。
    """
    data = np.atleast_2d(np.asarray(bus_voltage_data, dtype=float))
    if data.ndim != 2 or not data.size or not np.isfinite(data).all() or (data < 0).any():
        raise ValueError("电压数据必须为非空、有限且非负的二维数组")
    if not np.isfinite(sample_interval) or sample_interval <= 0:
        raise ValueError("sample_interval 必须大于 0")
    if not np.isfinite(low_ratio) or not 0 < low_ratio < 1:
        raise ValueError("low_ratio 必须在 0 到 1 之间")
    if not np.isfinite(duration) or duration <= 0:
        raise ValueError("duration 必须大于 0")
    times = np.arange(data.shape[1]) * sample_interval
    window = N1AnalysisToolbox._prefault_window(times, sample_interval, fault_start_time)
    prefault = np.median(data[:, window], axis=1)
    if rated_voltage is None:
        basis = prefault
    else:
        basis = np.asarray(rated_voltage, dtype=float).ravel()
        if basis.shape != (data.shape[0],) or not np.isfinite(basis).all() or (basis <= 0).any():
            raise ValueError("rated_voltage 必须是与母线数等长的正有限数组")
    start = int(np.argmax(window))
    required = int(np.ceil(duration / sample_interval - SAMPLE_COUNT_TOLERANCE))
    for voltage, base, initial in zip(data[:, start:], basis, prefault):
        if not np.isfinite(initial) or initial <= PREFAULT_VOLTAGE_ZERO_TOLERANCE:
            raise ValueError("故障前电压基准无效或接近零，不能判断")
        below = 0
        for value in voltage / base:
            below = below + 1 if value < low_ratio else 0
            if below >= required:
                return False
    return True


def analyze_bus_voltage(
    self,
    measures: Annotated[dict | list[dict], Field(description="母线电压有效值标量（kV）的单张登记表或多 RID 登记表列表")],
    rated_voltage_key: Annotated[str | dict[str, str], Field(description="共用的额定电压参数键，或按母线 RID 指定的键，单位千伏")],
    *,
    config_name: Annotated[str, Field(description="运行本次暂态仿真时传给 run_project 的参数方案名称")],
    timestamp: Annotated[str | None, Field(description='本次分析统一使用的文件时间戳；未指定时自动生成')] = None,
    show_plots: Annotated[bool, Field(description='是否显示母线电压结果图；关闭显示仍保存图形文件')] = True,
    save_path: Annotated[str | os.PathLike[str] | None, Field(description='本地结果根目录；相对路径及默认目录按调用入口的结果目录约定解析')] = None,
    run_id: Annotated[str | None, Field(description='本次场景的唯一运行标识；未指定时自动生成，批量执行时由批次标识和场景编号派生')] = None,
    low_ratio: Annotated[float, Field(description='低电压阈值，为额定电压的比例，须在 0 到 1 之间')] = LOW_VOLTAGE_RATIO,
    duration: Annotated[float, Field(description='判定为持续低电压的连续时长，单位秒，须大于 0')] = LOW_VOLTAGE_DURATION_S,
) -> dict[str, Any]:
    """从登记曲线提取电压，按本次仿真实际参数方案逐母线解析额定电压并检查。"""
    merged = self._merge_measurements(measures)
    if merged is None:
        raise ValueError("母线电压分析需要非空的标量量测登记表")
    data, axis, keys = self._measurement_data(merged)
    rated = self._rated_values(keys, rated_voltage_key, config_name)
    sample_interval = float(np.median(np.diff(axis)))
    fault_start_time = self.fault_start_time
    window = self._prefault_window(axis, sample_interval, fault_start_time)
    prefault = np.median(data[:, window], axis=1)
    valid = np.isfinite(prefault) & (prefault > PREFAULT_VOLTAGE_ZERO_TOLERANCE)
    excluded = [{"bus": key, "prefault_voltage_kv": float(value),
                 "prefault_voltage_pu": float(value / base)}
                for key, value, base, kept in zip(keys, prefault, rated, valid) if not kept]
    analyzed_keys = [key for key, kept in zip(keys, valid) if kept]
    verdict = (self.check_voltage(data[valid], sample_interval=sample_interval,
                                  fault_start_time=fault_start_time, rated_voltage=rated[valid],
                                  low_ratio=low_ratio, duration=duration)
               if analyzed_keys else None)
    message = None
    if excluded:
        subject = ("全部 %d 条受监测母线的故障前初始电压均低于预设阈值"
                   if not analyzed_keys else "%d 条母线的故障前初始电压低于预设阈值") % len(excluded)
        message = (f"{subject} {PREFAULT_VOLTAGE_ZERO_TOLERANCE:g} kV，已排除，未进行分析："
                   + "、".join(f"{item['bus']}（{item['prefault_voltage_kv']:.6g} kV，"
                               f"{item['prefault_voltage_pu']:.6g} p.u.）" for item in excluded)
                   + "。")
    violations = []
    if verdict is False:
        start = int(np.argmax(window))
        required = int(np.ceil(duration / sample_interval - SAMPLE_COUNT_TOLERANCE))
        for key, values, base in zip(analyzed_keys, data[valid], rated[valid]):
            below = values[start:] / base < low_ratio
            edges = np.diff(np.r_[False, below, False].astype(int))
            for first, stop in zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)):
                if stop - first < required:
                    continue
                segment = values[start + first:start + stop]
                violations.append({
                    "bus": key, "start_time_s": float(axis[start + first]),
                    "end_time_s": float(axis[start + stop - 1]),
                    "recovery_time_s": float(axis[start + stop]) if start + stop < axis.size else None,
                    "duration_s": float((stop - first) * sample_interval),
                    "min_voltage_kv": float(np.min(segment)),
                    "min_voltage_pu": float(np.min(segment) / base),
                    "threshold_pu": float(low_ratio), "required_duration_s": float(duration),
                })
    result = {"voltage_ok": verdict,
              "analysis_scope": "monitored_bus_voltage_only", "monitored_components": keys,
              "criterion": {"basis": "rated_voltage", "low_ratio": float(low_ratio),
                            "duration_s": float(duration), "prefault_window_s": PREFAULT_WINDOW_S},
              "rated_voltage_kv": dict(zip(keys, rated.tolist())),
              "message": message, "excluded_components": excluded,
              "violations": violations}
    return self._finish_transient_report(result, {"BusVoltage": (data, axis, keys)}, merged["job_name"], config_name,
                                         timestamp, show_plots, save_path, run_id)


def _first_frequency_violation(axis, values, low, high):
    """返回时段内首次越限采样的时间、频率及方向。"""
    outside = np.flatnonzero((values < low) | (values > high))
    if not outside.size:
        return None
    index = outside[0]
    return {"time_s": float(axis[index]), "frequency_hz": float(values[index]),
            "direction": "low" if values[index] < low else "high"}


def _angle_violations(angles, axis, keys, limit_deg):
    """按机组对记录全时段首末越限采样和最大绝对角差。"""
    violations = []
    for i, first in enumerate(angles):
        for j in range(i + 1, len(angles)):
            wrapped = np.angle(np.exp(1j * (first - angles[j])))
            separation = np.abs(np.rad2deg(np.unwrap(wrapped)))
            outside = np.flatnonzero(separation > limit_deg)
            if outside.size:
                peak = int(np.argmax(separation))
                violations.append({
                    "generators": [keys[i], keys[j]], "max_separation_deg": float(separation[peak]),
                    "time_s": float(axis[peak]), "first_violation_time_s": float(axis[outside[0]]),
                    "last_violation_time_s": float(axis[outside[-1]]),
                })
    return violations


def analyze_synchronous_generator(
    self,
    power_measures: Annotated[dict | list[dict] | None, Field(description="旧版兼容参数，有功登记表将被忽略，请省略")] = None,
    angle_measures: Annotated[dict | list[dict] | None, Field(description="机组转子电角度（弧度、共同参考）的单张登记表或多 RID 登记表列表，可省略")] = None,
    speed_measures: Annotated[dict | list[dict] | None, Field(description="机组标幺转速的单张登记表或多 RID 登记表列表，可省略")] = None,
    *,
    config_name: Annotated[str, Field(description="运行本次暂态仿真时传给 run_project 的参数方案名称")],
    rated_frequency_key: Annotated[str | dict[str, str] | None, Field(description="分析转速量测时共用的额定频率参数键，或按同步机 RID 指定的键，单位 Hz")] = None,
    timestamp: Annotated[str | None, Field(description="结果文件时间戳")] = None,
    show_plots: Annotated[bool, Field(description="是否显示发电机结果图")] = True,
    save_path: Annotated[str | os.PathLike[str] | None, Field(description="本地结果根目录")] = None,
    run_id: Annotated[str | None, Field(description="本次场景唯一运行标识")] = None,
) -> dict[str, Any]:
    """按登记的转子电角度检查机间功角，按登记的标幺转速换算并检查频率。"""
    if power_measures:
        warnings.warn("power_measures 已停用，有功登记表将被忽略。请移除有功量测行和该参数。",
                      DeprecationWarning, stacklevel=2)
    angle = self._merge_measurements(angle_measures)
    speed = self._merge_measurements(speed_measures)
    job_names = {group["job_name"] for group in (angle, speed) if group is not None}
    if not job_names:
        return {}
    if len(job_names) != 1:
        raise ValueError("同步发电机量测登记必须来自同一计算方案")
    job_name, = job_names
    series, report = {}, {}
    if angle is not None:
        angles, axis, keys = self._measurement_data(angle)
        series["GeneratorAngle"] = (angles, axis, keys)
        violations = _angle_violations(angles, axis, keys, ROTOR_ANGLE_LIMIT_DEG)
        report["power_angle_ok"] = not violations if len(keys) >= 2 else None
        report["angle"] = {"limit_deg": ROTOR_ANGLE_LIMIT_DEG, "component_keys": keys, "violations": violations}
    if speed is not None:
        if rated_frequency_key is None:
            raise ValueError("分析转速量测时须指定 rated_frequency_key")
        speeds, axis, keys = self._measurement_data(speed)
        nominal = self._rated_values(keys, rated_frequency_key, config_name, DEFAULT_NOMINAL_FREQUENCY_HZ)
        if not np.all(nominal == nominal[0]):
            raise ValueError("已登记同步发电机的额定频率不一致")
        frequency = speeds * nominal[:, None]
        if not np.isfinite(frequency).all():
            raise ValueError("机组频率换算结果超出有效数值范围")
        series["GeneratorFrequency"] = (frequency, axis, keys)
        low = nominal[0] * (1 - FREQUENCY_DEVIATION_LIMIT)
        high = nominal[0] * (1 + FREQUENCY_DEVIATION_LIMIT)
        violations = []
        for key, values in zip(keys, frequency):
            first = _first_frequency_violation(axis, values, low, high)
            if first is not None:
                violations.append({"generator": key, **first})
        report["frequency_ok"] = not violations
        report["frequency"] = {"nominal_hz": float(nominal[0]), "relative_limit": FREQUENCY_DEVIATION_LIMIT,
                               "component_keys": keys, "violations": violations}
    return self._finish_transient_report(report, series, job_name, config_name, timestamp, show_plots, save_path, run_id)


def _write_emt_hdf5(target: Path, initial_state: list[Any], series: dict, analysis: dict,
                    plots: list[dict[str, Any]], terminal_pins: list[str]) -> None:
    """保存实际分析的电压、转子角及频率，并保留平台各输出的原始时间轴。"""
    import h5py
    cut_time = N1AnalysisToolbox.normalize_cut_time(
        initial_state[3], fault_start_time=initial_state[2], terminal_count=len(terminal_pins),
    )
    state = [*initial_state]
    state[3] = json.dumps(cut_time) if isinstance(cut_time, list) else str(cut_time)
    cut_times = cut_time if isinstance(cut_time, list) else [cut_time] * len(terminal_pins)
    with h5py.File(target, "w") as handle:
        handle.attrs["schema_version"] = 6
        handle.attrs["analysis_scope"] = analysis["analysis_scope"]
        dtype = h5py.string_dtype("utf-8")
        handle.create_dataset("initial_state", data=np.asarray(state, dtype=str).astype(object), dtype=dtype)
        times = handle.create_dataset("cut_times", data=np.asarray(cut_times, dtype=float))
        times.attrs["unit"] = "s"
        times.attrs["terminal_pins"] = np.asarray(terminal_pins, dtype=object).astype(dtype)
        if "BusVoltage" in series:
            values, axis, keys = series["BusVoltage"]
            handle.attrs["voltage_unit"] = "kV"
            handle.create_dataset("bus_voltage_data", data=values)
            handle.create_dataset("time", data=axis)
            handle.create_dataset("component_keys", data=keys, dtype=dtype)
            handle.create_dataset("rated_voltage", data=[analysis["rated_voltage_kv"][key] for key in keys])
        for name, dataset in (("GeneratorAngle", "power_angle"), ("GeneratorFrequency", "frequency")):
            if name in series:
                values, axis, keys = series[name]
                handle.create_dataset(dataset + "_data", data=values)
                handle.create_dataset(dataset + "_time", data=axis)
                handle.create_dataset(dataset + "_component_keys", data=keys, dtype=dtype)
        outputs = handle.create_group("outputs")
        for plot_index, plot in enumerate(plots):
            plot_group = outputs.create_group(f"plot_{plot_index:04d}")
            plot_group.attrs["key"] = str(plot.get("key", ""))
            data = plot.get("data", {})
            plot_group.attrs["title"] = str(data.get("title", ""))
            for trace_index, trace in enumerate(data.get("traces", [])):
                x = np.asarray(trace["x"])
                y = np.asarray(trace["y"])
                if x.ndim != 1 or y.ndim != 1 or len(x) != len(y):
                    raise ValueError("输出曲线的时间轴与量测值须为等长一维数组")
                trace_group = plot_group.create_group(f"trace_{trace_index:04d}")
                trace_group.attrs["name"] = str(trace.get("name", ""))
                trace_group.create_dataset("x", data=x)
                trace_group.create_dataset("y", data=y)


def _static_key(value: Any) -> str:
    """把 CloudPSS 表格中的 HTML 链接或普通字符串统一成实例 key。"""
    value = html.unescape(str(value or ""))
    match = re.search(r"\bvalue\s*=\s*['\"]([^'\"]+)['\"]", value, re.I)
    return (match.group(1) if match else re.sub(r"<[^>]*>", "", value)).strip().lstrip("/")


def _static_column(value: Any) -> str:
    """去掉 HTML 标签和空白，便于匹配平台结果列名。"""
    return re.sub(r"\s+", "", html.unescape(re.sub(r"<[^>]*>", "", str(value)))).lower()


def _static_number(value: Any) -> float:
    """读取有限浮点数；布尔值、空值、NaN/Inf 都不能作为电气量。"""
    if isinstance(value, bool) or value is None:
        raise ValueError("缺少有效数值")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("数值不是有限数")
    return result


def _static_tables(tables: list[dict[str, Any]], identity: str) -> tuple[list[dict[str, Any]], list[str]]:
    """按列名读取全部结果表；保留缺列，交由对应检查报告未评估。"""
    rows, issues, seen = [], [], set()
    endpoints_by_branch = {}
    for table in tables:
        columns = table.get("data", {}).get("columns", [])
        names = [_static_column(c.get("name", "")) for c in columns]
        if not names or identity not in names or len(set(names)) != len(names):
            issues.append(f"{identity} 表缺少标识列或列名重复")
            continue
        if len({len(c.get("data", [])) for c in columns}) != 1:
            issues.append(f"{identity} 表列长度不一致")
            continue
        for values in zip(*(c.get("data", []) for c in columns)):
            row = dict(zip(names, values))
            for field in ("bus", "node", "branch", "frombus", "tobus"):
                if field in row:
                    row[field] = _static_key(row[field])
            key = row[identity]
            if not key:
                issues.append(f"{identity} 标识为空或重复: {key!r}")
                continue
            if identity == "branch":
                # 三绕组变压器的等值支路共用元件 key，由两端母线区分。
                first, second = row.get("frombus"), row.get("tobus")
                endpoints = tuple(sorted((first, second))) if first and second and first != second else ()
                seen_endpoints = endpoints_by_branch.setdefault(key, set())
                if seen_endpoints and (not endpoints or () in seen_endpoints):
                    issues.append(f"branch 元件的多行结果缺少可区分的端点: {key!r}")
                    continue
                if endpoints in seen_endpoints:
                    issues.append(f"branch 标识及端点对重复: {key!r} {endpoints!r}")
                    continue
                seen_endpoints.add(endpoints)
            else:
                if key in seen:
                    issues.append(f"{identity} 标识为空或重复: {key!r}")
                    continue
                seen.add(key)
            rows.append(row)
    return rows, issues


def _static_log_diagnostics(logs: list[dict[str, Any]]) -> dict[str, Any]:
    """提取 CloudPSS 日志中的错误、隔离提示和关联对象 key。"""
    result: dict[str, Any] = {"isolation_messages": [], "errors": [],
                              "warnings": [], "isolated_bus_keys": [], "is_solved": False}
    for message in logs:
        data = message.get("data", message)
        raw = str(data.get("content", ""))
        text = html.unescape(re.sub(r"<[^>]*>", "", raw))
        if str(data.get("level", "")).lower() in {"error", "fatal", "critical"}:
            result["errors"].append(text)
        if str(data.get("level", "")).lower() in {"warning", "warn"}:
            result["warnings"].append(text)
        if re.search(r"\bPower\s+flow\s+case\s+solved\b", text, re.I):
            result["is_solved"] = True
        if re.search(r"\bisolat\w*\b|\b(?:will be |is |are )?ignored\b|not connected|unconnected|孤岛|隔离|被忽略|未连接|未接入", text, re.I):
            result["isolation_messages"].append(text)
            with_keys = re.sub(r"<cwe-link\b[^>]*>.*?</cwe-link>",
                               lambda match: _static_key(match[0]), raw, flags=re.I | re.S)
            with_keys = html.unescape(re.sub(r"<[^>]*>", "", with_keys)).strip()
            subject = re.match(
                r"^(?:(?:AC\s+)?bus|node|交流母线|母线|节点)\s+(/?[\w./-]+)\s+"
                r"(?:is\s+(?:isolated\b|unconnected\b|not connected to any other bus\b)|"
                r"已隔离|未连接(?:到)?其他母线)", with_keys, re.I)
            if subject:
                result["isolated_bus_keys"].append(_static_key(subject[1]))
    return result


def _static_infer_shunt_convention(rows: list[dict[str, Any]], branches: list[dict[str, Any]],
                            explicit: str | None) -> tuple[str | None, str]:
    """确定并联功率正负号。

    非零并联量未显式指定时，分别试算“正值为消耗”和“正值为注入”，
    只有恰好一种约定能与母线残差闭合才接受；两者都不匹配则保持未确认。
    """
    if explicit in {"positive_consumption", "positive_injection"}:
        return explicit, "explicit"
    try:
        if all(_static_number(r[f"{axis}shunt/{unit}"]) == 0 for r in rows
               for axis, unit in (("p", "mw"), ("q", "mvar"))):
            return "positive_consumption", "all_shunts_zero"
        terminal: dict[tuple[str, str], list[float]] = {}
        for branch in branches:
            for bus_field, end in (("frombus", "ij"), ("tobus", "ji")):
                for axis, unit in (("p", "mw"), ("q", "mvar")):
                    terminal.setdefault((branch[bus_field], axis), []).append(_static_number(branch[f"{axis}{end}/{unit}"]))
        matches = []
        for convention, sign in (("positive_consumption", -1), ("positive_injection", 1)):
            good = True
            for row in rows:
                for axis, unit in (("p", "mw"), ("q", "mvar")):
                    gen, load, shunt, residual = [_static_number(row[f"{axis}{kind}/{unit}"])
                                                  for kind in ("gen", "load", "shunt", "res")]
                    computed = gen - load + sign * shunt - math.fsum(terminal.get((row["bus"], axis), []))
                    scale = max(abs(gen), abs(load), abs(shunt), SHUNT_RESIDUAL_MIN_SCALE)
                    good &= abs(computed - residual) <= SHUNT_RESIDUAL_REL_TOLERANCE * scale
            if good:
                matches.append(convention)
        if len(matches) == 1:
            return matches[0], "verified_against_bus_residuals"
    except (KeyError, TypeError, ValueError):
        pass
    return None, "unconfirmed"


def prepare_analysis_data(
    snapshot: Annotated[dict[str, Any], Field(description="包含完整潮流结果表、日志及场景信息的离线快照")],
    *,
    baseline_snapshot: Annotated[dict[str, Any] | None, Field(description="故障前完整潮流快照，用于比较交流分区及母线汇总负荷")] = None,
) -> dict[str, Any]:
    """按结果表准备静态判据数据，连通性使用支路表端点。

    故障前母线表、支路表和日志来自 baseline_snapshot。
    缺失、重复或无效数据保留为问题，不把缺失功率补成零。
    """
    context = copy.deepcopy(snapshot.get("context") or {})
    bus_rows, bus_issues = _static_tables(snapshot.get("bus_tables") or [], "bus")
    branch_rows, branch_issues = _static_tables(snapshot.get("branch_tables") or [], "branch")
    logs = _static_log_diagnostics(snapshot.get("logs") or [])
    scenario_issues = []
    if context.get("scenario") not in {"current_model", "baseline", "post_contingency"}:
        scenario_issues.append("缺少明确的 current_model/baseline/post_contingency 场景标识")
    raw_outages = context.get("outages", [])
    if not isinstance(raw_outages, (list, tuple)):
        scenario_issues.append("outages 必须为对象 key 列表")
        outages = []
    else:
        outages = [_static_key(key) for key in raw_outages if isinstance(key, str) and key.strip()]
        if len(outages) != len(raw_outages) or any(not key for key in outages):
            scenario_issues.append("outages 包含无效对象 key")
    if len(set(outages)) != len(outages):
        scenario_issues.append("outages 包含重复对象 key")
    if context.get("scenario") in {"current_model", "baseline"} and outages:
        scenario_issues.append("当前算例/基准场景不能声明脚本退出支路")
    if "contingency_order" in context and context["contingency_order"] != len(outages):
        scenario_issues.append("退出支路数量与 contingency_order 不一致")
    if context.get("saved_model_unchanged") is False:
        scenario_issues.append("云端原算例在运行期间发生变化，需复核版本")
    issues = [*bus_issues, *branch_issues, *scenario_issues]
    issues.extend(f"平台错误日志: {message}" for message in logs["errors"])
    if not logs["is_solved"]:
        issues.append("未确认潮流求解成功（缺少 Power flow case solved 日志）")
    if not bus_rows:
        issues.append("没有可用母线结果")
    baseline = baseline_snapshot or {}
    baseline_rows, baseline_issues = _static_tables(baseline.get("bus_tables") or [], "bus")
    baseline_logs = (_static_log_diagnostics(baseline.get("logs") or [])
                     if baseline_snapshot is not None else None)
    baseline_branch_tables = baseline.get("branch_tables") or []
    baseline_branch_rows, baseline_branch_issues = _static_tables(baseline_branch_tables, "branch")
    if baseline_snapshot is not None:
        baseline_context = baseline.get("context") or {}
        if baseline_context.get("scenario") == "post_contingency":
            baseline_issues.append("对比基准必须来自故障前潮流")
        for field in ("model_rid", "saved_revision_hash", "config_name"):
            if baseline_context.get(field) and context.get(field) and baseline_context[field] != context[field]:
                baseline_issues.append(f"前后潮流来源不一致: {field}")
        pre_config, post_config = baseline_context.get("config") or {}, context.get("config") or {}
        for field in ("args", "pins"):
            if field in pre_config and field in post_config and pre_config[field] != post_config[field]:
                baseline_issues.append(f"前后潮流参数方案不一致: config.{field}")
        if baseline_context.get("saved_model_unchanged") is False:
            baseline_issues.append("基准潮流运行期间云端原算例发生变化")
    return {
        "context": context, "known_rows": {row["bus"]: row for row in bus_rows},
        "branch_rows": branch_rows, "logs": logs, "issues": issues,
        "bus_issues": bus_issues, "branch_issues": branch_issues, "scenario_issues": scenario_issues,
        "baseline_rows": {row["bus"]: row for row in baseline_rows},
        "baseline_issues": baseline_issues, "baseline_logs": baseline_logs,
        "branch_tables": snapshot.get("branch_tables") or [],
        "baseline_branch_tables": baseline_branch_tables,
        "baseline_branch_rows": baseline_branch_rows, "baseline_branch_issues": baseline_branch_issues,
        "outages": outages,
    }


def analyze_islands(
    data: Annotated[dict[str, Any], Field(description="prepare_analysis_data 返回的结果表和日志诊断数据")],
    *,
    zero_power_tolerance: Annotated[float, Field(description="母线负荷 P/Q 判零的绝对容差，分别为 MW/Mvar")] = ZERO_LOAD_POWER_TOLERANCE,
) -> tuple[dict[str, Any], list[str]]:
    """分别比较交流支路连通性和筛查失负荷，返回（检查报告、数据问题）。"""
    _static_validate_thresholds(zero_power_tolerance=zero_power_tolerance)
    connectivity = _compare_ac_partitions(data)
    load_loss, issues = _analyze_load_loss(data, zero_power_tolerance)
    statuses = (connectivity["status"], load_loss["status"])
    status = ("failed" if "failed" in statuses else "needs_review"
              if any(s in {"needs_review", "not_evaluated"} for s in statuses) else "passed")
    return {"status": status, "connectivity": connectivity, "load_loss": load_loss}, issues


def _static_ac_edges(buses: dict, rows: list[dict], tables: list[dict]) -> set[tuple[str, str, str]]:
    """校验潮流表端点并生成可比较的无向支路集合。"""
    if not buses or not tables:
        raise ValueError("缺少母线或支路结果表")
    for table in tables:
        names = {_static_column(col.get("name", "")) for col in table.get("data", {}).get("columns", [])}
        if not {"branch", "frombus", "tobus"} <= names:
            raise ValueError("支路表缺少支路标识或端点列")
    edges = set()
    for row in rows:
        a, b = row.get("frombus"), row.get("tobus")
        if a == b or a not in buses or b not in buses:
            raise ValueError(f"支路端点不能映射到两个有效母线: {row['branch']}")
        first, second = sorted((a, b))
        edges.add((row["branch"], first, second))
    return edges



def _static_ac_partitions(buses: Iterable[str],
                          edges: set[tuple[str, str, str]]) -> list[list[str]]:
    """将能沿交流支路互相到达的母线归到同一组。"""
    adjacent = {bus: set() for bus in buses}
    for _, a, b in edges:
        adjacent[a].add(b)
        adjacent[b].add(a)
    partitions = []
    while adjacent:
        pending = [next(iter(adjacent))]
        part = []
        while pending:
            bus = pending.pop()
            neighbors = adjacent.pop(bus, None)
            if neighbors is not None:
                part.append(bus)
                pending.extend(neighbors)
        partitions.append(sorted(part))
    return sorted(partitions, key=lambda part: (-len(part), part))


def _compare_ac_partitions(data: dict) -> dict[str, Any]:
    """在可比较的潮流表上定位被切开的故障前分区。"""
    result = {"status": "needs_review", "pre_existing_partitions": [], "splits": []}
    post = data["context"].get("scenario") == "post_contingency"
    logs = data["logs"]
    if data["scenario_issues"]:
        return dict(result, message=f"交流分区待复核：{'；'.join(data['scenario_issues'])}。")
    if not logs["is_solved"] or logs["errors"] or data["bus_issues"] or data["branch_issues"]:
        return dict(result, message="当前潮流未确认求解成功或结果有数据问题，交流分区待复核。")
    if post and not data["baseline_branch_tables"]:
        return dict(result, status="not_evaluated", message="缺少故障前支路表，未比较交流分区。")
    try:
        observed = data["known_rows"]
        after_edges = _static_ac_edges(observed, data["branch_rows"], data["branch_tables"])
        if not post:
            observed_partitions = _static_ac_partitions(observed, after_edges)
            existing = observed_partitions if len(observed_partitions) > 1 else []
            return dict(result, status="passed", pre_existing_partitions=existing,
                        message=f"当前潮流表包含 {len(observed_partitions)} 个交流连通分区。")
        baseline_logs = data["baseline_logs"]
        if (baseline_logs is None or not baseline_logs["is_solved"] or baseline_logs["errors"]
                or data["baseline_issues"] or data["baseline_branch_issues"]):
            raise ValueError("故障前潮流未确认求解成功、来源不一致或表结构异常")
        baseline = data["baseline_rows"]
        unexpected_buses = observed.keys() - baseline.keys()
        if unexpected_buses:
            raise ValueError(f"故障后出现 {len(unexpected_buses)} 条新增母线，例如 {min(unexpected_buses)}")
        before_edges = _static_ac_edges(
            baseline, data["baseline_branch_rows"], data["baseline_branch_tables"])
        outages = set(data["outages"])
        if outages - {key for key, _, _ in before_edges}:
            raise ValueError("故障前支路表中找不到部分声明退出的元件")
        absent = baseline.keys() - observed.keys()
        virtual = set()
        for bus in absent & outages:
            incident = [(key, a, b) for key, a, b in before_edges if bus in (a, b)]
            if len(incident) >= 3 and all(key == bus for key, _, _ in incident):
                virtual.add(bus)
        expected_edges = {edge for edge in before_edges if edge[0] not in outages}
        observable_edges = {(key, a, b) for key, a, b in expected_edges if a in observed and b in observed}
        if after_edges != observable_edges:
            raise ValueError("实测支路变化与声明退出的元件及仍在潮流表中的母线不一致")
    except ValueError as exc:
        return dict(result, message=f"交流分区待复核：{exc}。")

    previous = _static_ac_partitions(baseline, before_edges)
    current = _static_ac_partitions(baseline.keys() - virtual, expected_edges)
    current_index = {bus: index for index, part in enumerate(current) for bus in part}
    for original in previous:
        before = [bus for bus in original if bus not in virtual]
        indices = sorted({current_index[bus] for bus in before})
        if len(indices) > 1:
            result["splits"].append({"before": before, "after": [current[index] for index in indices]})
        elif len(previous) > 1:
            result["pre_existing_partitions"].append(before)

    missing = sorted(absent - virtual)
    message = "按切除支路预计无新增交流分区。" if missing else "切除后未发现新增交流分区。"
    if result["splits"]:
        changes = []
        for split in result["splits"]:
            sizes = "、".join(str(len(part)) for part in split["after"])
            changes.append(f"{len(split['before'])} 条母线拆分为 {len(split['after'])} 组（各组母线数为 {sizes}）")
        prefix = "按切除支路预计，" if missing else "切除后，"
        message = f"{prefix}{'；'.join(changes)}。"
    if missing:
        result["missing_bus_keys"] = missing
        sample = missing[0] if len(missing) == 1 else f"例如 {missing[0]}"
        message = (f"{message}故障后潮流缺少 {len(missing)} 条母线（{sample}）的记录，"
                   "支路核对仅覆盖仍有记录的母线。")
    elif not result["splits"]:
        result["status"] = "passed"
    result["message"] = message
    return result


def _analyze_load_loss(data: dict, zero_power_tolerance: float) -> tuple[dict[str, Any], list[str]]:
    """用同一母线的结果变化和隔离日志筛查疑似失负荷。"""
    logs, rows = data["logs"], data["known_rows"]
    baseline = data["baseline_rows"]
    comparison_required = data["context"].get("scenario") == "post_contingency"
    issues = [*data["bus_issues"], *data["scenario_issues"]]
    result = {
        "status": "needs_review", "message": "数据不足，无法判断失负荷迹象。",
        "comparison_performed": False,
        "zeroed_loads": [], "missing_loaded_buses": [], "matched_isolation_bus_keys": [],
        "quantification_status": "not_evaluated",
    }
    if not logs["is_solved"] or logs["errors"]:
        issues.append("当前潮流未确认求解成功，不能根据结果缺失判定孤岛或失负荷")
    if not rows:
        issues.append("没有可用母线结果，无法检查孤岛或失负荷")
    baseline_logs = data["baseline_logs"]
    new_isolated_buses = set(logs["isolated_bus_keys"])
    new_loaded_isolation = False
    if baseline_logs is not None:
        new_isolated_buses.difference_update(baseline_logs["isolated_bus_keys"])
        issues.extend(f"基准结果: {issue}" for issue in data["baseline_issues"])
        if not baseline:
            issues.append("没有可用基准母线结果")
        if not baseline_logs["is_solved"] or baseline_logs["errors"]:
            issues.append("故障前潮流未确认求解成功，无法作为比较基准")
        for key in sorted(baseline):
            pre = baseline[key]
            try:
                pre_p = _static_number(pre["pload/mw"])
                pre_q = _static_number(pre["qload/mvar"])
            except (KeyError, TypeError, ValueError, OverflowError):
                issues.append(f"基准母线 {key} 的负荷 P/Q 缺失或无效")
                continue
            if max(pre_p, pre_q) <= zero_power_tolerance:
                continue
            new_loaded_isolation |= key in new_isolated_buses
            load = {"bus": key, "pre_p_mw": pre_p, "pre_q_mvar": pre_q}
            if key not in rows:
                result["missing_loaded_buses"].append(load)
                continue
            post = rows[key]
            try:
                post_p = _static_number(post["pload/mw"])
                post_q = _static_number(post["qload/mvar"])
            except (KeyError, TypeError, ValueError, OverflowError):
                issues.append(f"当前母线 {key} 的负荷 P/Q 缺失或无效")
                continue
            if max(abs(post_p), abs(post_q)) <= zero_power_tolerance:
                result["zeroed_loads"].append(dict(load, post_p_mw=post_p, post_q_mvar=post_q))
        result["comparison_performed"] = not issues
    elif comparison_required:
        issues.append("故障后场景缺少故障前母线结果，无法比较母线和负荷变化")
    changed_loads = {row["bus"]: row for row in (*result["missing_loaded_buses"], *result["zeroed_loads"])}
    matched = sorted(changed_loads.keys() & new_isolated_buses)
    result["matched_isolation_bus_keys"] = matched
    if issues:
        result["reason"] = "；".join(issues)
    elif matched:
        bus = matched[0]
        load = changed_loads[bus]
        evidence = "故障后日志确认隔离且潮流表缺少该母线" if bus not in rows else "隔离后母线负荷归零"
        message = (f"{bus} 故障前负荷为 {load['pre_p_mw']:.6g} MW、{load['pre_q_mvar']:.6g} Mvar，"
                   f"{evidence}，疑似失负荷。")
        if len(matched) > 1:
            message += f"共 {len(matched)} 条带负荷母线有同类证据。"
        result.update(status="failed", message=f"{message}实际失供量未评估。")
    elif changed_loads or new_loaded_isolation:
        result["message"] = "带负荷母线的结果变化和新增隔离日志未能相互印证，失负荷待复核。"
        issues.append("缺少同一带负荷母线的新增隔离日志或结果变化证据")
    elif comparison_required:
        result.update(status="passed", message="未发现带负荷母线缺失或负荷归零。")
    elif logs["isolation_messages"]:
        result["message"] = "当前潮流有隔离提示，需复核是否影响负荷。"
        issues.append(result["message"])
    else:
        result.update(status="passed", message="未发现提示失负荷的隔离日志。")
    return result, issues


def analyze_voltage(
    data: Annotated[dict[str, Any], Field(description="prepare_analysis_data 返回的潮流结果数据")],
) -> dict[str, Any]:
    """直接检查全部母线结果的电压，不根据疑似失供排除现有母线。"""
    known_rows = data["known_rows"]
    voltage: dict[str, Any] = {"status": "passed", "limits_pu": list(STATIC_VOLTAGE_LIMITS),
                              "checked": 0, "violations": [], "invalid": [],
                              "values": []}
    for key, row in known_rows.items():
        try:
            vm = _static_number(row.get("vm/pu"))
            if vm <= 0:
                raise ValueError("电压必须为正")
        except (TypeError, ValueError):
            voltage["invalid"].append(key)
            continue
        voltage["checked"] += 1
        margin = min(vm - STATIC_VOLTAGE_LIMITS[0], STATIC_VOLTAGE_LIMITS[1] - vm)
        voltage["values"].append({"bus": key, "vm_pu": vm, "margin_pu": margin})
        if margin < 0:
            voltage["violations"].append({"bus": key, "vm_pu": vm,
                                           "direction": "low" if vm < STATIC_VOLTAGE_LIMITS[0] else "high",
                                           "violation_amount_pu": -margin, "margin_pu": margin})
    if voltage["violations"]:
        voltage["status"] = "failed"
    elif voltage["invalid"] or data["bus_issues"] or not known_rows:
        voltage["status"] = "needs_review"
    return voltage


def _static_prepare_branches(data: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """按结果表校验支路端点及功率，不使用元件 RID 或重建拓扑。"""
    branch_rows, issues = data["branch_rows"], list(data["branch_issues"])
    usable_branches = []
    for row in branch_rows:
        key = row["branch"]
        a, b = row.get("frombus"), row.get("tobus")
        if not a or not b or a == b or a not in data["known_rows"] or b not in data["known_rows"]:
            issues.append(f"支路端点不能映射到两个有效母线结果: {key}")
            continue
        try:
            for name in ("pij/mw", "qij/mvar", "pji/mw", "qji/mvar"):
                _static_number(row[name])
        except (KeyError, TypeError, ValueError, OverflowError):
            issues.append(f"支路功率数据缺失或无效: {key}")
            continue
        usable_branches.append(row)
    return usable_branches, issues


def analyze_power_balance(
    bus_tables: Annotated[list[dict[str, Any]], Field(description="整个模型的完整潮流母线结果表，不按拓扑或区域筛选")],
    branch_tables: Annotated[list[dict[str, Any]], Field(description="整个模型的完整潮流支路结果表，不按元件 RID 或区域筛选")],
    *,
    abs_tolerance: Annotated[float, Field(description="功率平衡绝对经验容差，有功 MW、无功 Mvar")] = POWER_BALANCE_ABS_TOLERANCE,
    relative_tolerance: Annotated[float, Field(description="功率平衡相对经验容差")] = POWER_BALANCE_REL_TOLERANCE,
    shunt_convention: Annotated[str | None, Field(description="并联功率符号约定；省略时从数据推断")] = None,
) -> tuple[dict[str, Any], list[str]]:
    """根据全部潮流结果表检查全模型 P/Q 平衡，返回（平衡报告、数据问题）。

    delta = 发电 - 负荷 ± 并联功率 - 支路两端功率之和；
    tolerance = max(绝对容差, 相对容差 × 全模型功率规模)，单位为 MW/Mvar。
    不读取拓扑，不识别元件类型，不判断孤岛或失供。空支路表按无支路计算；
    仅校验提供的表格，无法据此证明平台未遗漏母线或支路。
    表格结构、必需功率字段或符号约定无法确认时不评估，不把缺失值当零。
    """
    _static_validate_thresholds(abs_tolerance=abs_tolerance, relative_tolerance=relative_tolerance)
    _static_validate_shunt_convention(shunt_convention)
    rows, issues = _static_tables(bus_tables, "bus")
    branches, branch_issues = _static_tables(branch_tables, "branch")
    issues.extend(branch_issues)
    if not rows:
        issues.append("没有可用母线结果，无法检查全模型功率平衡")
    # 空表同样校验必需功率列，不能因没有数据就掩盖格式错误。
    for identity, tables, fields in (
        ("bus", bus_tables, ("pgen/mw", "qgen/mvar", "pload/mw", "qload/mvar", "pshunt/mw", "qshunt/mvar")),
        ("branch", branch_tables, ("pij/mw", "qij/mvar", "pji/mw", "qji/mvar")),
    ):
        for table in tables:
            names = {_static_column(column.get("name", ""))
                     for column in table.get("data", {}).get("columns", [])}
            missing = set(fields) - names
            if missing:
                issues.append(f"{identity} 表缺少功率结果列: {', '.join(sorted(missing))}")
    for identity, values, fields in (
        ("bus", rows, ("pgen/mw", "qgen/mvar", "pload/mw", "qload/mvar", "pshunt/mw", "qshunt/mvar")),
        ("branch", branches, ("pij/mw", "qij/mvar", "pji/mw", "qji/mvar")),
    ):
        for row in values:
            for field in fields:
                try:
                    _static_number(row[field])
                except (KeyError, TypeError, ValueError, OverflowError):
                    issues.append(f"{identity} {row[identity]} 的功率结果缺失或无效: {field}")
    convention, convention_basis = _static_infer_shunt_convention(
        rows, branches, shunt_convention) if not issues else (shunt_convention, "not_evaluated")
    balance: dict[str, Any] = {"status": "not_evaluated", "scope": "whole_model",
                               "bus_count": len(rows), "branch_count": len(branches),
                               "abs_tolerance": abs_tolerance, "relative_tolerance": relative_tolerance,
                               "tolerance_basis": "engineering_screening",
                               "shunt_convention": convention, "shunt_convention_basis": convention_basis}
    if not issues and convention is None:
        issues.append("并联功率符号未确认，无法检查全模型功率平衡")
    if issues:
        balance["reason"] = "；".join(issues)
        return balance, issues
    sign = -1 if convention == "positive_consumption" else 1
    for axis, unit in (("p", "mw"), ("q", "mvar")):
        gen = [_static_number(row[f"{axis}gen/{unit}"]) for row in rows]
        load = [_static_number(row[f"{axis}load/{unit}"]) for row in rows]
        shunt = [_static_number(row[f"{axis}shunt/{unit}"]) for row in rows]
        net = math.fsum(_static_number(row[f"{axis}{end}/{unit}"])
                        for row in branches for end in ("ij", "ji"))
        delta = math.fsum([*gen, *(-value for value in load), *(sign * value for value in shunt), -net])
        scale = max(math.fsum(abs(value) for value in gen), math.fsum(abs(value) for value in load),
                    math.fsum(abs(value) for value in shunt))
        tolerance = max(abs_tolerance, relative_tolerance * scale)
        balance.update({f"generation_{axis}_{unit}": math.fsum(gen), f"load_{axis}_{unit}": math.fsum(load),
                        f"shunt_{axis}_{unit}": math.fsum(shunt), f"branch_net_{axis}_{unit}": net,
                        f"delta_{axis}_{unit}": delta, f"tolerance_{axis}_{unit}": tolerance,
                        f"{axis}_ok": abs(delta) <= tolerance})
    balance["status"] = "passed" if balance["p_ok"] and balance["q_ok"] else "failed"
    return balance, issues


def analyze_losses(
    usable_branches: Annotated[list[dict[str, Any]], Field(description="已校验且可用于损耗分析的支路结果行")],
    balance: Annotated[dict[str, Any], Field(description="analyze_power_balance 返回的全模型功率平衡报告")],
    *,
    negative_loss_tolerance: Annotated[float, Field(description="负有功损耗和损耗字段一致性检查的数值容差")] = BRANCH_LOSS_TOLERANCE,
) -> tuple[dict[str, Any], list[str]]:
    """检查损耗和字段一致性，返回（损耗报告、数据问题）。

    Pij/Pji 均以流入支路为正，相加得到有功损耗；Q 同理得到净无功消耗。
    Q 可因线路电容为负。汇总完整时报告全模型的支路有功损耗和净无功消耗。
    """
    issues: list[str] = []
    losses: dict[str, Any] = {"status": "passed", "negative_branches": [],
                              "negative_loss_tolerance": negative_loss_tolerance,
                              "branches": []}
    for row in usable_branches:
        p = math.fsum((_static_number(row["pij/mw"]), _static_number(row["pji/mw"])))
        q = math.fsum((_static_number(row["qij/mvar"]), _static_number(row["qji/mvar"])))
        losses["branches"].append({"branch": row["branch"], "frombus": row.get("frombus"),
                                   "tobus": row.get("tobus"), "p_loss_mw": p,
                                   "q_net_consumption_mvar": q})
        if p < -negative_loss_tolerance:
            losses["negative_branches"].append(row["branch"])
        for field, computed in (("ploss/mw", p), ("qloss/mvar", q)):
            if field in row:
                try:
                    if abs(_static_number(row[field]) - computed) > negative_loss_tolerance:
                        issues.append(f"支路损耗字段与两端功率不一致: {row['branch']} {field}")
                except (TypeError, ValueError):
                    issues.append(f"支路损耗字段无效: {row['branch']} {field}")

    # 适配全模型平衡报告；损耗逐支路检查仍使用已有的支路校验结果。
    complete = (balance["status"] in {"passed", "failed"}
                and len(usable_branches) == balance["branch_count"])
    losses["aggregation_complete"] = complete
    if complete:
        losses.update(p_loss_mw=balance["branch_net_p_mw"],
                      q_net_consumption_mvar=balance["branch_net_q_mvar"])
    if losses["negative_branches"]:
        losses["negative_branches"] = list(dict.fromkeys(losses["negative_branches"]))
        losses["status"] = "failed"
    elif issues:
        losses["status"] = "needs_review"
    elif not complete or balance["status"] == "not_evaluated":
        losses["status"] = "not_evaluated"
    return losses, issues


def _static_validate_thresholds(**thresholds: float) -> None:
    """各阈值必须是有限非负数；在提交潮流前也调用，避免无效配置浪费计算。"""
    for name, value in thresholds.items():
        if _static_number(value) < 0:
            raise ValueError(f"{name} 不能为负")


def _static_validate_shunt_convention(value: str | None) -> None:
    if value not in {None, "positive_consumption", "positive_injection"}:
        raise ValueError("shunt_convention 应为 None、positive_consumption 或 positive_injection")


def analyze_convergence(
    logs: Annotated[dict[str, Any], Field(description="静态日志诊断字典，包含求解成功标志及错误和告警")],
) -> dict[str, Any]:
    """根据平台日志确认潮流求解成功；缺少成功标志或存在错误日志时不判通过。"""
    solved = bool(logs.get("is_solved"))
    errors = list(logs.get("errors", []))
    status = "passed" if solved and not errors else "needs_review"
    return {"status": status, "solved": solved, "basis": "platform_solved_marker",
            "errors": errors, "warnings": list(logs.get("warnings", []))}


def analyze_snapshot(
    snapshot: Annotated[dict[str, Any], Field(description="包含完整潮流结果表、日志及场景信息的离线快照")],
    *,
    baseline_snapshot: Annotated[dict[str, Any] | None, Field(description="故障前完整潮流快照，用于比较交流分区及母线汇总负荷")] = None,
    zero_power_tolerance: Annotated[float, Field(description="负荷 P/Q 判零绝对容差，分别为 MW/Mvar")] = ZERO_LOAD_POWER_TOLERANCE,
    abs_tolerance: Annotated[float, Field(description="功率平衡绝对经验容差，有功 MW、无功 Mvar")] = POWER_BALANCE_ABS_TOLERANCE,
    relative_tolerance: Annotated[float, Field(description="功率平衡相对经验容差")] = POWER_BALANCE_REL_TOLERANCE,
    negative_loss_tolerance: Annotated[float, Field(description="负有功损耗和损耗字段一致性检查的数值容差")] = BRANCH_LOSS_TOLERANCE,
) -> dict[str, Any]:
    """协调各项静态检查并汇总报告；纯离线计算，不改动输入、不访问 CloudPSS。

    电压、孤岛/失供、全模型功率平衡、损耗分别由独立函数完成。
    仅用潮流支路表比较交流连通性，用母线负荷结果与日志筛查失负荷。
    不查询模型拓扑或元件定义，不统计实际失供量。
    总体通过仅覆盖这些项目，跳过项目仍列在 not_evaluated 中。
    """
    _static_validate_thresholds(abs_tolerance=abs_tolerance, relative_tolerance=relative_tolerance,
                         negative_loss_tolerance=negative_loss_tolerance,
                         zero_power_tolerance=zero_power_tolerance)
    _static_validate_shunt_convention(snapshot.get("shunt_convention"))
    data = prepare_analysis_data(snapshot, baseline_snapshot=baseline_snapshot)
    convergence = analyze_convergence(data["logs"])
    island_check, island_issues = analyze_islands(data, zero_power_tolerance=zero_power_tolerance)
    voltage = analyze_voltage(data)
    usable_branches, branch_issues = _static_prepare_branches(data)
    balance, balance_issues = analyze_power_balance(
        snapshot.get("bus_tables") or [], snapshot.get("branch_tables") or [], abs_tolerance=abs_tolerance,
        relative_tolerance=relative_tolerance, shunt_convention=snapshot.get("shunt_convention"))
    losses, loss_issues = analyze_losses(
        usable_branches, balance, negative_loss_tolerance=negative_loss_tolerance)
    voltage_issues = [f"母线电压结果无效: {key}" for key in voltage["invalid"]]
    issues = list(dict.fromkeys([*data["issues"], *island_issues, *branch_issues, *voltage_issues,
                                 *balance_issues, *loss_issues]))
    checks = [convergence["status"], voltage["status"], island_check["status"],
              balance["status"], losses["status"]]
    # 明确失败优先；没有失败但存在缺数据/未评估项时，整体结论为待复核。
    status = "failed" if "failed" in checks else "needs_review" if issues or any(
        x in {"needs_review", "not_evaluated"} for x in checks) else "passed"
    context = data["context"]
    return {"schema_version": 1, "context": context, "analysis_scope": "static_convergence_voltage_islands_balance_losses",
            "conclusion_scope": "已执行的静态检查；基准工况结果不能作为故障后结论，未评估项不代表通过",
            "status": status, "executed_checks_pass": True if status == "passed" else False if status == "failed" else None,
            "not_evaluated": ["line_overload", "transformer_overload", "generator_pq_limits", "dynamic_stability",
                              "exact_island_topology", "lost_load_quantification"],
            "data_check": {"status": "needs_review" if issues else "passed", "issues": issues},
            "convergence_check": convergence, "voltage_check": voltage,
            "island_check": island_check, "balance_check": balance, "loss_check": losses}


def _static_check_summary(report: dict[str, Any]) -> dict[str, Any]:
    """输出各项状态、汇总有功损耗及异常证据。"""
    messages = {
        "passed": "通过", "failed": "不通过", "needs_review": "待复核",
        "not_evaluated": "未评估", "warning": "通过，存在告警",
    }
    checks = {}
    for key, name in STATIC_CHECK_FIELDS:
        check = report.get(key) or {}
        status = check.get("status", "not_evaluated")
        entry = {"status": status}
        checks[name] = entry
        if name == "losses" and check.get("p_loss_mw") is not None:
            entry["p_loss_mw"] = check["p_loss_mw"]
        if status == "passed":
            continue
        if name == "island_or_load_loss":
            if status == "not_evaluated":
                continue
            connectivity = check["connectivity"]
            if connectivity["status"] != "passed":
                summary = {"status": connectivity["status"], "message": connectivity["message"]}
                if connectivity["pre_existing_partitions"]:
                    summary["pre_existing_partitions"] = [
                        _partition_summary(part) for part in connectivity["pre_existing_partitions"]]
                if connectivity["splits"]:
                    summary["splits"] = [
                        {"before": _partition_summary(split["before"]),
                         "after": [_partition_summary(part) for part in split["after"]]}
                        for split in connectivity["splits"]]
                entry["connectivity"] = summary
            load_loss = check["load_loss"]
            if load_loss["status"] != "passed":
                entry["load_loss"] = {
                    field: copy.deepcopy(load_loss[field]) for field in
                    ("status", "message", "missing_loaded_buses", "zeroed_loads", "reason") if load_loss.get(field)
                }
            continue
        default_messages = {
            "voltage": "母线电压越限" if check.get("violations") else "母线电压数据不足或无效",
            "convergence": "潮流未确认求解成功或存在错误日志",
            "power_balance": "全模型功率平衡检查未通过或无法评估",
            "losses": "支路损耗检查存在异常或无法完整评估",
        }
        entry["message"] = check.get("message") or check.get("reason") or default_messages.get(name, messages.get(status, "待复核"))
        fields = {
            "voltage": ("limits_pu", "violations", "invalid"),
            "convergence": ("errors", "warnings", "solved"),
            "power_balance": ("delta_p_mw", "delta_q_mvar", "tolerance_p_mw", "tolerance_q_mvar", "p_ok", "q_ok"),
            "losses": ("negative_branches", "aggregation_complete"),
        }
        for field in fields[name]:
            value = check.get(field)
            if value is not None and value != [] and value != "":
                entry[field] = copy.deepcopy(value)
        if name == "losses" and check.get("negative_branches"):
            negative_tolerance = check.get("negative_loss_tolerance")
            entry["branches"] = [copy.deepcopy(row) for row in check.get("branches", [])
                                 if row["branch"] in check["negative_branches"]
                                 and (negative_tolerance is None or row["p_loss_mw"] < -negative_tolerance)]
        if status in {"needs_review", "not_evaluated"} and not check.get("reason"):
            issues = (report.get("data_check") or {}).get("issues")
            if issues:
                entry["data_issues"] = list(issues)
    return checks


def _partition_summary(buses: list[str]) -> dict[str, Any]:
    """摘要列出分区规模，较小分区同时列出全部母线。"""
    summary = {"bus_count": len(buses)}
    if len(buses) <= 8:
        summary["bus_keys"] = buses
    return summary
