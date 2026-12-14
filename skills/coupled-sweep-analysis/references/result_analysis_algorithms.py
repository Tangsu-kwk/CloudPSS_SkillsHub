# -*- coding: utf-8 -*-
"""结果判据算法副本（正负序耦合阻抗扫频）。

本文件是 ``src/coupledsweep/report_core.py`` 中判据与数据质量函数的忠实镜像
（AST 按行提取，代码逐字保留），由 ``tools/check_skill_sync.py`` 校验一致性；
与源码不一致时以源码为准，修改实际行为必须改源码并重建 wheel。

仅供用户明确要求理解、审查或修改判据算法时阅读；普通分析直接调用
``CoupledSweepToolbox.build_conclusions()``（内部即 report_core），不要把本文件
代码复制进生成脚本。

镜像集合：数据质量检查（quality_check）、奈奎斯特绕数族（winding_number /
winding_reliable / winding_cell / winding_phrase）、结论判定（verdict_of /
verdict_note / evaluate_stability）、幅频交点与相角裕度
（find_crossover_and_margin），以及它们依赖的频段判据工具（get_bands /
turbine_name / r_min_list / r_min_of / active_bands）与角度格式化
（wrap180 / fmt）。编排型函数（read_data_full、build_results 等）不进镜像，
其编排逻辑见 references/toolbox_api.md。

依赖说明：函数引用的模块级常量（机组类型、分频段 R_min、质量检查阈值等）已
在下方原样列出；``apply_config()`` 会按 scan_config.yml 的 Report 段覆盖其中
部分常量（该配置逻辑不在镜像内）。
"""
import numpy as np

# ======================== 模块级常量（原样拷贝） ========================

TURBINE_TYPE = 'FULL_POWER'

USE_BAND_RMIN = True

NYQUIST_R_MIN = 0.15

BANDS_DFIG = [(2.5, 20, 0.25), (20, 100, 0.20), (100, 1000, 0.15)]

BANDS_FULL_POWER = [(2.5, 100, 0.20), (100, 300, 0.20), (300, 1000, 0.15)]

FREQ_EXCLUDE = [(49.0, 51.0), (99.0, 101.0)]

QC_FREEZE_RUN = 3

QC_JUMP_RATIO = 10.0

QC_HEAD_MULT = 5.0

QC_F_MAX_EXPECT = 2000.0


def get_bands():
    return BANDS_DFIG if TURBINE_TYPE == 'DFIG' else BANDS_FULL_POWER

def turbine_name():
    return '双馈变速风电机组' if TURBINE_TYPE == 'DFIG' else '全功率变频风电机组'

def rmin_basis_text():
    """报告中安全裕度判据的配置化说明。"""
    if USE_BAND_RMIN:
        return f'NB/T 10651-2021 表 3（{turbine_name()}）分频段 R_min'
    return f'项目配置的全频段统一 R_min={fmt(NYQUIST_R_MIN, 2)}'

def r_min_list():
    return [(PLOT_FREQ_MIN, PLOT_FREQ_MAX, NYQUIST_R_MIN)]

def active_bands():
    return get_bands() if USE_BAND_RMIN else r_min_list()

def wrap180(x):
    """角度归一化到 (-180, 180]"""
    return (np.asarray(x, dtype=float) + 180.0) % 360.0 - 180.0

def fmt(v, nd=3):
    try:
        f = float(v)
    except Exception:
        return '—'
    if not np.isfinite(f):
        return '—'
    return f'{f:.{nd}f}'

def quality_check(d):
    """数据质量自检，返回 [(级别, 说明), ...]，级别 ∈ 错误/警告/提示"""
    q = []
    F, Yg, Yw = d['F'], d['Yg'], d['Yw']
    Zg, Zwf, Tm = d['Zg'], d['Zwf'], d['Tm']

    # 1) NaN / Inf
    hit = []
    for name, arr in [('Yg', Yg), ('Yw', Yw)]:
        for k in Y_KEYS:
            if np.any(~np.isfinite(arr[k])):
                hit.append(f'{name}.Y{k}')
    for name, a in [('Z_g', Zg), ('Z_wf', Zwf), ('T_m', Tm)]:
        if np.any(~np.isfinite(a)):
            hit.append(name)
    if hit:
        q.append(('错误', f'计算结果含 NaN/Inf：{", ".join(hit)}'
                          f'（共 {int(np.sum(~np.isfinite(Tm)))} 个频点），稳定性结论不可信'))

    # 2) 冻结
    for tag, Y in [('网侧', Yg), ('场站侧', Yw)]:
        a = np.abs(Y['11'])
        run, worst, worst_f = 1, 1, None
        for i in range(1, len(a)):
            if a[i] == a[i - 1]:
                run += 1
                if run > worst:
                    worst, worst_f = run, F[i]
            else:
                run = 1
        if worst >= QC_FREEZE_RUN:
            q.append(('警告', f'{tag} Y11 存在连续 {worst} 个频点数值完全相同'
                              f'（约 {fmt(worst_f, 1)} Hz 附近），疑似测量冻结/输出未刷新'))

    # 3) 相邻频点突变
    for tag, Y in [('网侧', Yg), ('场站侧', Yw)]:
        a = np.abs(Y['11'])
        with np.errstate(divide='ignore', invalid='ignore'):
            ratio = a[1:] / np.maximum(a[:-1], 1e-30)
        bad = np.where((ratio > QC_JUMP_RATIO) | (ratio < 1.0 / QC_JUMP_RATIO))[0]
        if len(bad):
            fs = ', '.join(f'{F[i + 1]:.0f}' for i in bad[:6])
            q.append(('警告', f'{tag} Y11 在 {len(bad)} 处相邻频点幅值跳变超过 '
                              f'{QC_JUMP_RATIO:g} 倍（{fs} Hz 等）'))

    # 4) 首点异常
    for tag, Y in [('网侧', Yg), ('场站侧', Yw)]:
        a = np.abs(Y['11'])
        if len(a) > 5:
            ref = np.median(a[1:6])
            if ref > 0 and a[0] > QC_HEAD_MULT * ref:
                q.append(('警告', f'{tag} 首个频点（{fmt(F[0], 1)} Hz）幅值 {fmt(a[0], 4)} '
                                  f'远大于后续中位数 {fmt(ref, 4)}，疑似启动暂态未衰减'))

    # 5) 覆盖度
    if d['f_kept_range'][1] < QC_F_MAX_EXPECT * 0.95:
        q.append(('警告', f'实际扫频上限 {fmt(d["f_kept_range"][1], 0)} Hz，低于期望的 '
                          f'{QC_F_MAX_EXPECT:g} Hz，高频段缺失'))
    if d['f_kept_range'][0] > 2.5:
        q.append(('提示', f'评估起始频率 {fmt(d["f_kept_range"][0], 1)} Hz，'
                          f'高于表 3 I 段下限 2.5 Hz，I 段仅部分覆盖'))

    # # 6) 50 Hz 奇数倍（已知 dq 折叠偏差来源）
    # odd = []
    # for f in F:
    #     r = f / 50.0
    #     if abs(r - round(r)) < 1e-6 and int(round(r)) % 2 == 1 and int(round(r)) >= 3:
    #         odd.append(f)
    # if odd:
    #     q.append(('提示', f'含 {len(odd)} 个 50 Hz 奇数倍频点（如 '
    #                       f'{", ".join(f"{x:.0f}" for x in odd[:5])} Hz），'
    #                       f'历史上该处存在约 +34% 的 dq 折叠测量偏差，结论需谨慎'))

    # 7) 频率分辨率
    if len(F) > 2:
        dfs = np.diff(F)
        if np.max(dfs) / max(np.min(dfs), 1e-9) > 20:
            q.append(('提示', '频率步长跨越较大（分段扫频），高频段分辨率较低'))

    if not q:
        q.append(('提示', '未发现明显数据质量问题'))
    return q

def winding_number(Tm, center=-1.0 + 0.0j):
    """T_m 轨迹对 (-1, j0) 的绕数（正频段 + 共轭镜像补全闭合围线）。辅助判据。"""
    z = np.asarray(Tm, dtype=complex) - center
    z = z[np.isfinite(z)]
    if len(z) < 3:
        return 0.0
    full = np.concatenate([z, np.conj(z[::-1])])
    d = np.diff(np.angle(full))
    d = (d + np.pi) % (2 * np.pi) - np.pi
    return float(d.sum() / (2 * np.pi))

def winding_reliable(Tm, max_step_deg=90.0, center=-1.0 + 0.0j):
    """绕数是否可信。

    轨迹在相邻频点间的转角过大（> max_step_deg）时，无法判断这一段是"绕过去"还是
    "跳过去"，此时绕数没有意义，报告应显示"不可靠"而不是给出一个非整数。
    """
    z = np.asarray(Tm, dtype=complex) - center
    z = z[np.isfinite(z)]
    if len(z) < 3:
        return False
    d = np.diff(np.angle(z))
    d = (d + np.pi) % (2 * np.pi) - np.pi
    return bool(np.max(np.abs(d)) <= np.deg2rad(max_step_deg))

def winding_cell(ev):
    """总览表「绕数」单元格（短文本）。"""
    if not ev.get('n_reliable', False):
        return '不可靠'
    return fmt(ev.get('n_worst', 0.0), 2)

def winding_phrase(ev):
    """正文/提示中的绕数完整表述。不可靠时明确说明并声明不采用该判据。"""
    n = ev.get('n_worst', 0.0)
    if not ev.get('n_reliable', False):
        return ('绕数 N 不可靠（相邻频点间 T_m 相角跃变超过 90°，频点过疏，'
                '无法判定轨迹是绕过还是跳过临界点），本次不作为判据；'
                '稳定性结论以 |T_m+1| 裕度判据为准')
    if abs(n) > 0.5:
        return f'绕数 N = {fmt(n, 2)}（非 0，提示轨迹包围临界点）'
    return f'绕数 N = {fmt(n, 2)}（为 0，未包围临界点）'

def verdict_of(ev):
    """统一结论判定（Word / HTML 共用，避免两版说法漂移）。

    返回 (短文本, 等级)：
      ok      = 满足要求（①绕数已验且为 0 ②裕度达标）
      risk    = 存在风险（裕度不足，或绕数判据判包围）
      warn    = 裕度满足但绕数未验（频点过疏，①无法验证，不得写「满足要求」）
      invalid = 数据异常（NaN/Inf，不得判稳）
    """
    if not ev.get('valid', False):
        return ('数据异常', 'invalid')
    if ev.get('nyquist_violation', False):
        return ('存在风险·包围临界点', 'risk')
    if ev.get('has_risk', False):
        return ('存在风险·裕度不足', 'risk')
    if not ev.get('n_checked', False):
        return ('裕度满足·绕数未验', 'warn')
    return ('满足要求', 'ok')

def verdict_note(ev):
    """结论的完整说明（正文用），解释判定所依据的两条要求。"""
    if not ev.get('valid', False):
        return ('数据含 NaN/Inf，无法给出稳定性结论，请检查扫频结果与频率轴对齐情况。')
    if ev.get('nyquist_violation', False):
        return ('违反要求 ①：T_m 轨迹包围 (−1, j0)（绕数非 0），不满足奈奎斯特稳定判据，'
                '系统存在振荡失稳风险。此时即使距离裕度达标也不能判为稳定。')
    if ev.get('has_risk', False):
        return (f'违反要求 ②：至少一个频段的最小 |T_m+1| 小于{rmin_basis_text()}，'
                '安全裕度不足，存在谐振/振荡风险。')
    if not ev.get('n_checked', False):
        return ('仅验证了要求 ②（安全裕度）：各频段最小 |T_m+1| 均不小于 R_min。'
                '要求 ①（奈奎斯特稳定判据，绕数 N=0）因相邻频点相角跃变过大而无法验证 —— '
                '这可能是扫频频点过疏所致，建议按 NB/T 10651-2021 附录 A.3/B.3 加密频点'
                '（2.5~10 Hz 步长 0.1 Hz）后重扫，再下最终结论。')
    return ('同时满足要求 ①（绕数 N=0，未包围临界点）与要求 ②（各频段最小 '
            '|T_m+1| ≥ R_min），阻抗特性满足 NB/T 10651-2021 6.3.1 的要求。')

def evaluate_stability(F, Tm):
    """分频段判稳。返回 dict：valid / has_risk / bands / min_d / f_worst /
      n_worst / n_reliable / n_checked / nyquist_violation
      bands: [(频段描述, R_min, 最小距离, 最差点频率, 是否合格, 点数), ...]

    NB/T 10651-2021 6.3.1 d) 原文：
      「风电场阻抗 Z_wf 与电网阻抗 Z_g 需要满足奈奎斯特稳定判据，并留有安全裕度 R_min」
    这是两个**并列**要求，必须同时满足：
      ① 满足奈奎斯特稳定判据 —— T_m 轨迹不包围 (−1, j0)，即绕数 N = 0
      ② 留有安全裕度 R_min   —— min |T_m+1| ≥ R_min（按当前配置的统一阈值或表 3 分频段阈值）
    二者不可互相替代：
      · 距离远不代表不包围（以 (−1,j0) 为心、半径 10 的大圆距离 10 却 N=1）
      · 因此绕数可靠时必须单独判 ①，绕数不可靠时 ① 无法验证（n_checked=False）

    注意：含 NaN/Inf 时 valid=False 且 has_risk=True —— 不得报「安全」。
    """
    dist = np.abs(np.asarray(Tm, dtype=complex) + 1.0)
    finite = np.isfinite(dist)
    res = {'valid': bool(np.any(finite)), 'has_risk': False, 'bands': [],
           'min_d': float('nan'), 'f_worst': float('nan'),
           'n_worst': 0.0, 'n_reliable': False,
           'n_checked': False, 'nyquist_violation': False}

    if not np.any(finite):
        res['valid'] = False
        res['has_risk'] = True
        return res

    i_all = int(np.argmin(np.where(finite, dist, np.inf)))
    res['min_d'] = float(dist[i_all])
    res['f_worst'] = float(np.asarray(F)[i_all])
    res['n_worst'] = winding_number(Tm)
    res['n_reliable'] = winding_reliable(Tm)
    # 绕数是否已被验证（频点足够密时才可信）
    res['n_checked'] = bool(res['n_reliable'])

    if not np.all(finite):
        res['has_risk'] = True

    # 要求 ①：绕数判据。绕数可信且非 0 ⇒ 轨迹包围 (−1, j0) ⇒ 失稳
    if res['n_checked'] and abs(res['n_worst']) > 0.5:
        res['nyquist_violation'] = True
        res['has_risk'] = True

    for lo, hi, r in active_bands():
        mask = (F >= lo) & (F < hi) & finite
        n = int(np.sum(mask))
        if n == 0:
            continue
        d = dist[mask]
        f_b = np.asarray(F)[mask]
        i = int(np.argmin(d))
        ok = bool(d[i] >= r)
        if not ok:
            res['has_risk'] = True
        res['bands'].append((f'{lo:g}~{hi:g}', r, float(d[i]), float(f_b[i]), ok, n))
    return res

def find_crossover_and_margin(F, Zg, Zwf):
    """|Z_g| 与 |Z_wf| 幅频交点及相角裕度（按裕度升序）。

    修复：① 相角差做 ±360° 归一化；② 交点在对数频率轴上插值；
          ③ 只认真实变号（d1*d2<0），排除 np.sign(0)=0 造成的伪交点。
    """
    F = np.asarray(F, dtype=float)
    Zg_dB = 20 * np.log10(np.maximum(np.abs(Zg), 1e-12))
    Zw_dB = 20 * np.log10(np.maximum(np.abs(Zwf), 1e-12))
    ph_g = np.rad2deg(np.angle(Zg))
    ph_w = np.rad2deg(np.angle(Zwf))
    diff = Zg_dB - Zw_dB
    ok = np.isfinite(diff)
    diff = np.where(ok, diff, 0.0)

    lf = np.log10(np.maximum(F, 1e-9))
    results = []
    for i in range(len(diff) - 1):
        d1, d2 = diff[i], diff[i + 1]
        if d1 * d2 >= 0 or not (ok[i] and ok[i + 1]):
            continue
        t = (0.0 - d1) / (d2 - d1)
        f_cross = float(10 ** (lf[i] + t * (lf[i + 1] - lf[i])))
        pg = ph_g[i] + t * wrap180(ph_g[i + 1] - ph_g[i])
        pw = ph_w[i] + t * wrap180(ph_w[i + 1] - ph_w[i])
        phase_diff = float(wrap180(pg - pw))
        margin = 180.0 - abs(phase_diff)
        results.append((f_cross, phase_diff, margin, margin < 30.0))
    results.sort(key=lambda x: x[2])
    return results
