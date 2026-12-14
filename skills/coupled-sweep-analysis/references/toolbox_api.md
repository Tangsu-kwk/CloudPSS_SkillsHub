# CoupledSweepToolbox API

本文档只记录本分析实际使用的方法（`DECLARED_METHODS`，与 `tools/check_skill_sync.py`
一致）；工具箱其余公开成员不属于本 skill 的 API 面。

初始化契约：除 `set_config` / `verify_connection`（可先显式传参）外，各方法均要求
先调用 `set_config()`（工作区与平台凭据就绪），否则抛出 `RuntimeError`。
模块级工具函数 `_require` 在参数为空时抛 `ValueError`。

## 1. 连接与探查

### set_config

配置平台连接与工作区（进程级）。凭据解析优先级：显式参数 > 环境变量
（Token：`CLOUDPSS_TOKEN`，兼容 `SIMSTUDIO_TOKEN`；API：`CLOUDPSS_API_URL`；
用户名：`CLOUDPSS_USERNAME`）。Token 或 API 地址缺一时抛 `ValueError`。

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| api_url | str \| None | None | CloudPSS API 地址（缺省读环境变量） |
| token | str \| None | None | 访问令牌（缺省读环境变量） |
| username | str \| None | None | 平台用户名（注入点 owner 与算例 RID 拼接用） |
| workspace | str \| None | None | 工作区目录（缺省当前目录；状态目录 `.coupled_sweep/` 建于此） |

返回：`{'api_url', 'username', 'token_masked', 'workspace', 'sources'}`。
`token_masked` 为掩码显示；`sources` 记录各凭据来源（`'explicit'` 或环境变量名），
不含明文凭据。

### verify_connection

测试平台连接（取 1 条算例探活）。

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| api_url | str \| None | None | 覆盖连接地址（缺省用已配置值） |
| token | str \| None | None | 覆盖令牌（缺省用已配置值） |
| username | str \| None | None | 覆盖用户名 |
| timeout | float | 60.0 | 探活超时（秒） |

返回：`{'ok', 'count_owner', 'error'}`；`ok=False` 时 `error` 含异常类型与信息。

### fetch_cases

可访问算例清单（内部自动翻页取全，24 h 磁盘缓存于工作区 `.coupled_sweep/cache/`）。

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| refresh | bool | False | True 时强制重新拉取（绕过缓存） |
| include_components | bool | False | 是否包含元件库条目（默认过滤） |
| timeout | float | 120.0 | 单页请求超时（秒） |

返回：`{'rows', 'meta'}`。每个 row：`rid / key / owner / name / description /
tags / updated_at / is_component`（`key` 即场景表的「算例号」）；
`meta.source ∈ cache / network / stale_cache / error`，另含 `fetched_at / error /
count / pages / truncated`（`truncated=True` 表示翻页达上限、清单可能不全）。

### fetch_injection_points

某算例内的注入点清单（rid 为 `model/CloudPSS/_newACVoltageSource_3p` 的三相
交流电压源）。`case_key` 为空抛 `ValueError`。

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| case_key | str | — | 算例号（fetch_cases 返回行的 key） |
| owner | str | '' | 算例所有者（缺省取当前连接用户名） |
| refresh | bool | False | True 时强制重新拉取 |
| timeout | float | 180.0 | 请求超时（秒） |

返回：`{'rows', 'error'}`。每个 row：`key`（即场景表 CompKey）、`label`（元件
显示名）、`vm`（额定电压参数 Vm）、`canvas`。`error` 非空表示拉取失败（rows 可能
为缓存回退值）。

### check_injection_element

只读检查当前账号个人库中的 `FFT0904`、`calculateY` 和主元件
`Harmonic_continuous_injection_V_coupled`，即使主元件已存在也会检查两个依赖。
无参。

返回：`{'exists', 'rid', 'error'}`；`rid` 为主元件 RID，只有三个元件均可读取
时 `exists=True`；否则 `error` 列出无法读取的元件 RID 及原因。

### upload_injection_element

按 `FFT0904 → calculateY → Harmonic_continuous_injection_V_coupled` 顺序补齐
当前账号个人库。三个 JSON 均随 wheel 分发；先加载全部模板，再逐个检查云端：
已有元件直接复用，缺失时通过 SDK `Model.create` 创建并回读验证，不调用会覆盖
已有元件的 `save`；依赖创建或回读失败立即停止，错误中包含失败的元件 RID。

三个模板统一在内存中绑定 `set_config` 配置的用户名（显式 `username` 或
`CLOUDPSS_USERNAME`），覆盖 RID、作者、内部元件引用与个人库订阅；包内模板
已移除原账号的导出审计记录与个人分类订阅。同时将每个旧 `revision.hash` 置为
`None`，让 `createModelRevision` 使用 `parent=null` 创建独立版本。
包内文件保持只读。无参。

返回：`{'ok', 'rid', 'name', 'error'}`；`rid/name` 对应主元件；包数据缺失、
创建或回读失败时 `ok=False`。

## 2. 场景清单

### load_scenarios

读取工作区场景 Excel（含历史结果列，用于断点续跑判断）。无参。

返回：`{'rows', 'summary'}`；每行 11 列（5 编辑列 + 6 结果列），`summary` 见
`scenario_summary`。

### save_scenarios

写回场景清单（写前自动备份到 `.coupled_sweep/backup/`，保留 12 份）。按场景名
合并旧结果列：场景名相同且某侧「算例号 + CompKey」未变时保留该侧既有仿真编号
与 JSON 路径；任一变化则清空该侧结果列（需重跑该侧）。

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| rows | list | — | 场景行列表，每行只需 5 个编辑列 |

返回：`{'excel_path', 'backup', 'summary', 'reset_sides'}`；`reset_sides` 列出
被清空结果的侧（`'场景名 · 网侧'` 形式）。

### scenario_summary

场景清单完成度统计。无参。

返回：`{'total', 'scanned', 'extracted', 'pending_scan'}`——`scanned` 为正负序
仿真编号齐备的场景数，`extracted` 为两侧 JSON 齐备且文件存在的场景数。

## 3. 扫频配置

### load_config

读取工作区 `scan_config.yml`（缺失时返回规范默认值并应用到判据内核）。无参。

返回：配置 dict，顶层段 `Type_V / Type_I / Mag_Ratio / Paths / Job_Config /
Parallel / Report`（结构见 sweep_parameters.md）。

### save_config

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| cfg | dict | — | 完整配置（内部先 normalize 补齐缺省） |

写回工作区 `scan_config.yml`（首次写回前把原文件备份到
`.coupled_sweep/scan_config.backup.yml`）。返回：`{'path'}`。

### apply_preset

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| preset | str | — | `standard` / `fast` / `wide` |
| cfg | dict \| None | None | 基准配置（缺省读工作区当前配置） |

套用频率预设（只改 `Type_V` 三段参数），**不写回**。返回套用后的完整配置。

### validate_config

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| cfg | dict \| None | None | 待校验配置（缺省读工作区当前配置） |

返回：`{'items', 'blocking'}`；`items` 为 `[(级别, 说明)]`，级别 ∈
错误 / 警告 / 提示 / 通过；`blocking=True` 表示存在「错误」级问题，不可提交。

### validate_scenarios

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| rows | list \| None | None | 场景行（缺省读工作区场景清单） |

校验每行的场景名唯一非空、两侧算例号与 CompKey 完整。返回结构与
`validate_config` 相同（`{'items', 'blocking'}`）。

### estimate_runtime

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| n_scenarios | int \| None | None | 场景数（缺省取当前场景清单） |

按当前配置估算耗时。返回：`{'n1', 'n2', 'n3', 'total_points', 'sim_end',
'single_wall', 'tasks', 'workers', 'waves', 'wall'}`——三段频点数、总频点数、
仿真模型结束时间（秒）、单任务墙钟（模型时间 × 0.6 经验系数）、任务数
（场景数 × 4）、有效并行数、波数、总墙钟估算（秒，仅供参考）。

## 4. 流水线

### run_pipeline

后台启动三阶段流水线（scan → extract → report），立即返回；进度用
`pipeline_status` 轮询。已在运行（本进程或跨进程）时 `ok=False`。

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| stages | tuple | ('scan','extract','report') | 要执行的阶段子集（保持顺序） |
| skip_done | bool | False | 断点续跑：已有编号/JSON 的场景与侧跳过 |
| snapshot | bool | True | 是否把配置与场景快照到 `.coupled_sweep/runs/<run_id>/` |

返回：`{'ok', 'message', 'run_id'}`。

### pipeline_status

流水线状态（跨进程可靠：以 `run_state.json` + 子进程 PID 判活）。无参。

返回：`{'state', 'summary', 'running'}`。`state` 含 `run_id / status
（idle|running|done|failed|stopped）/ started_at / finished_at / pid /
stages[]（key/name/script/selected/status/started_at/ended_at/returncode/
error/lines）/ progress{scanned,total,extracted}`；`summary` 同
`scenario_summary`；`running` 为当前是否仍在执行。

### stop_pipeline

中止当前流水线。优先终止本进程句柄，否则按状态文件中的子进程 PID 跨进程终止。

返回：`{'ok', 'message'}`；没有存活进程时 `ok=False`。

### read_log

| 参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| n | int | 80 | 读取日志尾部行数 |

读取 `.coupled_sweep/run.log` 尾部（每次运行截断重写）。返回：`{'lines'}`。

## 5. 结论与报告

### build_conclusions

完整链路的结论汇总步骤（流水线结束后调用；不访问平台）。先加载工作区
`scan_config.yml` 应用判据配置（R_min / 机组类型），再对场景清单中已有 JSON 的
行计算。无参。本方法不是独立的复判入口——本工具只提供完整扫频链路。

返回：`{'results', 'excel_path', 'config'}`。每个 result：`scenario / ok / err /
n_kept / n_raw / meta`（溯源：projectKey、Job ID 等），计算成功时另有
`verdict / level / min_d / f_worst / winding / quality_errors /
quality_warnings`——`verdict` ∈ 满足要求 / 存在风险·包围临界点 / 存在风险·裕度
不足 / 裕度满足·绕数未验 / 数据异常；`level ∈ ok / risk / warn / invalid`；
`min_d` 为最小 |T_m+1|；`f_worst` 为风险频率（Hz）；`winding` 为绕数判定。
JSON 缺失或字段不完整时该行 `ok=False`、`verdict='数据异常'`。

### latest_report_path

工作区 `reports/` 下最新的 HTML 报告路径（无则空串）。无参，返回 `str`。

## 附：工作区输出布局

```text
<工作区>/
├─ scan_config.yml                扫频/求解/并行/报告配置（save_config 写入）
├─ 正负序扫频场景.xlsx            场景清单 + 阶段间状态（save_scenarios 与阶段 1/2 写回）
├─ results/<算例号>/HarmFreCoupling_<正序JobID>_<负序JobID>.json
│                                 阶段 2 产出的 2×2 耦合导纳矩阵
├─ reports/正负序耦合阻抗分析报告_V1_<时间戳>.html
│                                 阶段 3 产出的完整分析报告（自包含单文件）
└─ .coupled_sweep/
   ├─ run_state.json              当前/最近一次运行状态（含子进程 PID）
   ├─ run.log                     流水线合并日志（每次运行截断）
   ├─ runs/<run_id>/              每次运行的配置与场景快照
   ├─ cache/                      算例与注入点缓存
   └─ backup/                     场景 Excel 自动备份（保留 12 份）
```
