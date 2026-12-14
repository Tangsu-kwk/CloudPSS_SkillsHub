# -*- coding: utf-8 -*-
"""正负序耦合阻抗扫频 · 完整案例（编排结构的单一事实来源）。

本脚本展示一次完整分析的调用顺序与参数默认值。改写为其他工程的分析脚本时，
复制本案例的编排结构，替换场景与参数；参数默认值只以本文件为准，
SKILL.md 不复制代码块。

运行前提：已安装 coupledsweep wheel（见 SKILL.md 资源使用），且环境中已设置
CLOUDPSS_TOKEN / CLOUDPSS_API_URL（可选 CLOUDPSS_USERNAME）。用户在对话中直接
提供过 API 地址或用户名时，改写脚本把这两个值固化为 set_config 的显式参数
（优先于环境变量；Token 非敏感值以外的凭据仍只从环境变量读取，不硬编码）。
"""
from __future__ import annotations

import os
import sys
import time

from coupledsweep import CoupledSweepToolbox

# 完成标记：与 SKILL.md、tools/check_skill_sync.py 三处一致，不得改动
COMPLETION_MARKER = '=== 耦合扫频流程完成 ==='

SCENARIO_KEYS = ('场景', '网侧算例号', '网侧CompKey', '场站侧算例号', '场站侧CompKey')

# ---------------------------------------------------------------------------
# 探查结论固化：以下是本案例两个算例的探查结果（注入点 key 来自
# fetch_injection_points 的真实返回）。**这是案例特定值，不是跨算例通用默认值**，
# 换模型/算例前必须重新探查（fetch_cases 检索算例 + fetch_injection_points
# 确认注入点），不得直接沿用。
# 算例号一律写纯 key（用户给完整算例名 model/用户名/算例key 时，探查阶段拆分：
# 算例 key 核对存在、用户名固化进连接配置）；CompKey 一律写探查确认的元件 key
# （用户给 label 时，按注入点清单的 key/label/vm 匹配确认）——与场景 Excel 的
# 落盘形式一致。
# ---------------------------------------------------------------------------
EXAMPLE_SCENARIOS = [
    {
        '场景': '示例场景',
        '网侧算例号': 'fre-grid-002',
        '网侧CompKey': 'component_new_ac_voltage_source_3_p_1',
        '场站侧算例号': 'FreScan-wind-single2',
        '场站侧CompKey': 'component_new_ac_voltage_source_3_p_2',
    },
]


def _read_connection() -> dict:
    """连接信息只从环境变量读取（Token 兼容 SIMSTUDIO_TOKEN）。"""
    token = os.environ.get('CLOUDPSS_TOKEN', '').strip() \
        or os.environ.get('SIMSTUDIO_TOKEN', '').strip()
    api_url = os.environ.get('CLOUDPSS_API_URL', '').strip()
    username = os.environ.get('CLOUDPSS_USERNAME', '').strip()
    missing = [n for n, v in (('CLOUDPSS_TOKEN', token), ('CLOUDPSS_API_URL', api_url)) if not v]
    if missing:
        raise SystemExit('[凭据] 缺少环境变量：' + ', '.join(missing)
                         + '。请设置后重试（Token 兼容 SIMSTUDIO_TOKEN）。')
    return {'token': token, 'api_url': api_url, 'username': username}


def _validate_inputs(scenarios: list, preset: str) -> None:
    """业务输入校验：场景行结构、预设名。"""
    if not scenarios:
        raise ValueError('场景清单为空：至少提供一个场景（场景名 + 两侧算例号与 CompKey）')
    for i, row in enumerate(scenarios, 1):
        for key in SCENARIO_KEYS:
            if not str(row.get(key, '') or '').strip():
                raise ValueError(f'第 {i} 个场景缺少字段「{key}」')
    if preset not in ('standard', 'fast', 'wide'):
        raise ValueError(f'未知预设 {preset!r}：只允许 standard / fast / wide')


def _validate_probe(toolbox: CoupledSweepToolbox, scenarios: list) -> None:
    """提交前的探查校验：算例可达、注入点 CompKey 真实存在、注入元件可解析。

    CompKey 不在注入点清单中时列出候选并终止 —— 不按名字猜测、不静默替代。
    耦合注入元件缺失时上传随包定义到操作者自己的个人库（仅补缺，不覆盖已有）。
    """
    cases = toolbox.fetch_cases()
    known_keys = {str(r.get('key') or '') for r in cases['rows']}
    for row in scenarios:
        name = row['场景']
        for side_case, side_comp, side_label in (
                (row['网侧算例号'], row['网侧CompKey'], '网侧'),
                (row['场站侧算例号'], row['场站侧CompKey'], '场站侧')):
            if side_case not in known_keys:
                raise ValueError(f'{name}：{side_label}算例 {side_case} 不在可访问算例清单中')
            inj = toolbox.fetch_injection_points(side_case)
            if inj['error']:
                raise RuntimeError(f'{name}：读取 {side_label}算例 {side_case} 注入点失败：{inj["error"]}')
            keys = {str(r.get('key') or '') for r in inj['rows']}
            if side_comp not in keys:
                cands = '、'.join(sorted(keys)[:10]) or '(无)'
                raise ValueError(f'{name}：{side_label}CompKey {side_comp} 不在该算例注入点清单中，'
                                 f'候选：{cands}')

    elem = toolbox.check_injection_element()
    if elem['exists']:
        print(f"[元件] 主元件及 FFT0904、calculateY 已齐全：{elem['rid']}")
    else:
        print(f"[元件] 主元件或依赖未齐全，按依赖顺序补传随包定义（仅补缺，不覆盖已有）……")
        up = toolbox.upload_injection_element()
        if not up['ok']:
            raise SystemExit(f"[元件] 上传失败：{up['error']}"
                             f"（探查错误信息：{elem['error']}）")
        print(f"[元件] 主元件及依赖已补齐并回读验证：{up['rid']}（{up['name']}）")


def _wait_pipeline(toolbox: CoupledSweepToolbox, poll_seconds: float = 15.0) -> dict:
    """轮询流水线直至结束，逐次打印进度（stdout 已行缓冲，适合重定向跟踪）。"""
    last_log_line = ''
    while True:
        time.sleep(poll_seconds)
        ps = toolbox.pipeline_status()
        st = ps['state']
        prog = st.get('progress') or {}
        stages = ' / '.join(f"{s['key']}:{s['status']}" for s in st.get('stages', []) if s.get('selected'))
        log = toolbox.read_log(1)['lines']
        last_log_line = log[-1] if log else last_log_line
        print(f"[{time.strftime('%H:%M:%S')}] 运行 {st.get('run_id', '')} · {stages} · "
              f"已扫频 {prog.get('scanned', '?')}/{prog.get('total', '?')} · "
              f"已提取 {prog.get('extracted', '?')} · {last_log_line}")
        if not ps['running']:
            return st


def main(scenarios: list, preset: str = 'standard', config_overrides: dict | None = None,
         skip_done: bool = False, workspace: str | None = None,
         poll_seconds: float = 15.0) -> dict:
    """执行一次完整的正负序耦合阻抗扫频分析。

    参数：
        scenarios: 场景行列表，每行含 5 个字段（场景 / 网侧算例号 / 网侧CompKey /
            场站侧算例号 / 场站侧CompKey）
        preset: 频率预设（standard / fast / wide，默认 standard）
        config_overrides: 对 scan_config.yml 顶层段的覆盖项（只传已确认的键）
        skip_done: 断点续跑（默认 False）
        workspace: 工作区目录（缺省当前目录）
        poll_seconds: 流水线进度轮询间隔（秒，默认 15.0）

    返回 ``{'conclusions', 'report_path', 'run_id', 'state'}``。
    """
    # 后台运行 / 输出重定向场景下必须行缓冲，否则日志长时间不落盘
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(line_buffering=True)  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass

    _validate_inputs(scenarios, preset)
    conn = _read_connection()

    toolbox = CoupledSweepToolbox(workspace=workspace)
    info = toolbox.set_config(api_url=conn['api_url'], token=conn['token'],
                              username=conn['username'])
    print(f"[工作区] {info['workspace']}")
    print(f"[平台] {info['api_url']} · 用户 {info['username'] or '(未提供)'}")

    vr = toolbox.verify_connection()
    if not vr['ok']:
        raise SystemExit(f"[连接] 平台验证失败：{vr['error']}")
    print(f"[连接] 平台连接正常（名下算例 {vr['count_owner']} 个）")

    print('[探查] 校验场景算例与注入点（只读）……')
    _validate_probe(toolbox, scenarios)

    cfg = toolbox.apply_preset(preset)
    for section, values in (config_overrides or {}).items():
        if isinstance(values, dict) and isinstance(cfg.get(section), dict):
            cfg[section].update(values)
        else:
            cfg[section] = values
    vc = toolbox.validate_config(cfg)
    for level, msg in vc['items']:
        print(f'[校验·配置][{level}] {msg}')
    if vc['blocking']:
        raise SystemExit('[校验] 配置存在「错误」级问题，已终止（修正后重试）')

    sv = toolbox.save_scenarios(scenarios)
    if sv['reset_sides']:
        print(f"[场景] 以下侧的算例/注入点已变化，既有结果被清空需重跑：{'；'.join(sv['reset_sides'])}")
    vs = toolbox.validate_scenarios()
    for level, msg in vs['items']:
        print(f'[校验·场景][{level}] {msg}')
    if vs['blocking']:
        raise SystemExit('[校验] 场景清单存在「错误」级问题，已终止（修正后重试）')

    toolbox.save_config(cfg)
    print(f"[配置] 预设 {preset} · 场景 {vs['summary'].get('total')} 个已写入")

    est = toolbox.estimate_runtime()
    print(f"[估算] 频点 {est['total_points']} · 任务 {est['tasks']} · "
          f"并行 {est['workers']} 路 × {est['waves']} 波 · 墙钟估算 {est['wall']:g} s（经验值）")

    run = toolbox.run_pipeline(skip_done=skip_done)
    if not run['ok']:
        raise SystemExit(f"[流水线] 启动失败：{run['message']}")
    print(f"[流水线] 已启动（运行编号 {run['run_id']}），日志见 .coupled_sweep/run.log")

    state = _wait_pipeline(toolbox, poll_seconds=poll_seconds)
    if state.get('status') != 'done':
        tail = toolbox.read_log(20)['lines']
        for line in tail:
            print(f'[日志] {line}')
        raise SystemExit(f"[流水线] 运行结束但状态为 {state.get('status')}，详见日志")

    conc = toolbox.build_conclusions()
    print(f"[结论] 场景 {len(conc['results'])} 个：")
    for r in conc['results']:
        if r['ok']:
            print(f"  - {r['scenario']}：{r['verdict']}（最小裕度 |T_m+1|="
                  f"{r['min_d']:.4f} @ {r['f_worst']:.1f} Hz · 绕数 {r['winding']} · "
                  f"质量 警告{r['quality_warnings']}/错误{r['quality_errors']}）")
        else:
            print(f"  - {r['scenario']}：{r['verdict']}（{r['err']}）")

    report_path = toolbox.latest_report_path()
    print(f'[报告] {report_path}')

    print(COMPLETION_MARKER)
    return {'conclusions': conc, 'report_path': report_path,
            'run_id': state.get('run_id', ''), 'state': state}


def _parse_args(argv=None):
    import argparse

    parser = argparse.ArgumentParser(description='正负序耦合阻抗扫频分析 · 完整案例')
    parser.add_argument('--scenario', action='append', required=True,
                        metavar='NAME|GRID_CASE|GRID_COMP|STA_CASE|STA_COMP',
                        help='场景行，可重复提供；如 "弱电网工况|fre-grid-002|comp_1|FreScan-wind-single2|comp_2"')
    parser.add_argument('--preset', default='standard', choices=('standard', 'fast', 'wide'),
                        help='频率预设（默认 standard，NB/T 10651 附录 A.3）')
    parser.add_argument('--workspace', default=None, help='工作区目录（默认当前目录）')
    parser.add_argument('--skip-done', action='store_true', help='断点续跑：跳过已完成的场景/侧')
    parser.add_argument('--poll-seconds', type=float, default=15.0, help='进度轮询间隔（秒）')
    return parser.parse_args(argv)


if __name__ == '__main__':
    _args = _parse_args()
    _rows = []
    for _spec in _args.scenario:
        _parts = [p.strip() for p in _spec.split('|')]
        if len(_parts) != 5:
            raise SystemExit(f'--scenario 格式应为 NAME|GRID_CASE|GRID_COMP|STA_CASE|STA_COMP：{_spec!r}')
        _rows.append(dict(zip(SCENARIO_KEYS, _parts)))
    main(_rows, preset=_args.preset, skip_done=_args.skip_done,
         workspace=_args.workspace, poll_seconds=_args.poll_seconds)
