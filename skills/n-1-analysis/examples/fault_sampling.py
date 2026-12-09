"""单次与批量工作流的默认故障采样策略，可按任务调整。"""

from random import Random
from typing import Any

from n_1analysis import N1AnalysisToolbox
from n_1analysis.batch import ScenarioSpec


def select_fault_target(toolbox: N1AnalysisToolbox, scenario: ScenarioSpec, rng: Random) -> str:
    """复核已选目标；仅在目标缺省时从当前方案的启用候选中抽取。"""
    key = scenario.trans_key
    if key is None:
        report = toolbox.get_transmission_candidates()
        candidates = [*report["acline_keys"], *report["trans_keys"]]
        if not candidates:
            raise RuntimeError(
                f"参数方案 {report['config_name']} 下没有可用于 N-1 的启用设备"
                f"（禁用 {len(report['disabled'])} 台，无法判定 {len(report['indeterminate'])} 台）"
            )
        key = rng.choice(candidates)
    return scenario.revalidate_target(toolbox, key)


def sample_fault_params(trans_key: str, scenario: ScenarioSpec, rng: Random) -> dict[str, Any]:
    """保留指定字段，按实际开始时刻和抽取的持续时间补齐切除时刻。"""
    start = 3.0 if scenario.fault_start_time is None else scenario.fault_start_time
    side = rng.choice([0, 1]) if scenario.side is None else scenario.side
    cut = scenario.cut_time
    if cut is None:
        duration = round(rng.uniform(0.08, 0.20), 2)
        cut = start + duration
    return {
        "transKey": trans_key,
        "side": side,
        "fault_start_time": start,
        "cut_time": cut,
        "fault_type": 7 if scenario.fault_type is None else scenario.fault_type,
    }
