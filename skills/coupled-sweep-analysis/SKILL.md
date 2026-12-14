---
name: coupled-sweep-analysis
description: 当用户需要在 CloudPSS 上执行正负序耦合阻抗扫频（即宽频阻抗特性测量、频率扫描）时使用：包括为评估次同步振荡、宽频振荡或谐振风险而对风电场进行网侧/场站侧双端口扫频、配置扫频仿真参数、执行仿真并生成 NB/T 10651-2021 阻抗评估报告与稳定性结论。不用于修改底层工具箱，也不提供脱离完整扫频链路的单独结果复判。
---

# 正负序耦合阻抗扫频

在用户工作区中先探查算例与注入点，再生成一次耦合扫频分析的应用层脚本。脚本直接调用 `CoupledSweepToolbox` 完成连接验证、场景配置、三阶段流水线（提交扫频仿真 → 提取导纳矩阵 → 生成报告）和结论汇总，不复制工具箱实现。

## 资源使用

- 编写探查脚本或正式脚本前阅读 [CoupledSweepToolbox API](references/toolbox_api.md)，以其中的方法签名、默认值和返回值为准。
- 阅读 [完整案例](examples/coupled_sweep_example.py) 掌握编排结构。案例中的算例号与 CompKey 是特定算例的探查结果，不能当作其他算例的通用规则。
- 只有用户询问、校验或修改频率步长、驻留时间、注入幅值、并行、判据等专业参数时，才阅读 [扫频参数指南](references/sweep_parameters.md)。普通标准扫频直接使用本文的标准案例参数。
- 只有用户询问结论含义、判据阈值或报告内容时，才阅读 [结果判据与数据解读](references/result_criteria.md)。
- 普通分析不要读取 [结果分析算法副本](references/result_analysis_algorithms.py)，也不要把其中代码复制到生成脚本；直接调用 `build_conclusions()`。只有用户明确要求理解、审查或修改数据质量检查、绕数、稳定性判据或裕度算法时才读取该副本。

## Python 环境与依赖

编写探查或正式脚本前，先准备工作区 `.venv`（Python ≥ 3.12；Windows 解释器为 `.venv/Scripts/python.exe`，其他系统为 `.venv/bin/python`）。已有 `.venv` 仅在版本合格且能 `import coupledsweep` 时复用；否则先确认创建器版本 ≥ 3.12，再优先用其执行 `-m venv .venv`（如 `python3 -m venv .venv`）；失败时用 `uv venv .venv --python <Python ≥ 3.12>`。

动态定位本 skill `assets/` 中唯一的 `coupledsweep-*.whl`，只向 `.venv` 安装：优先用 `<虚拟环境解释器> -m pip install <wheel>`；无 pip 时先尝试 `-m ensurepip --upgrade`，或用 `uv pip install --python <虚拟环境解释器> <wheel>`。若 wheel 同目录有 `vendor/`，安装时先加 `--no-index --find-links <vendor 路径>`；缺依赖时按部署环境约定的索引源补齐。不得使用系统 pip、`--system` 或 `--break-system-packages`。

安装后用该解释器验证版本、`import coupledsweep` 并记录实际路径；后续探查、静态检查、校验器和正式脚本均显式使用它。环境创建、安装或导入仍失败时停止，在探查 CloudPSS 前报告解释器路径、版本、失败命令及完整错误摘要。

## 输入边界

连接信息：Token 只从环境变量读取，**绝不硬编码进脚本**。默认变量名 `CLOUDPSS_TOKEN`（兼容 `SIMSTUDIO_TOKEN`）；部署环境另有约定的连接变量名（令牌或 API 地址）时，以调用方指示为准，脚本运行时读取该变量并作为 `set_config(token=..., api_url=...)` 的显式参数传入，读不到时再回退默认变量名。API 地址与用户名（非敏感）默认读环境变量（`CLOUDPSS_API_URL` / `CLOUDPSS_USERNAME`），用户在对话中直接提供时固化为脚本里 `set_config(api_url=..., username=...)` 的显式参数（优先于环境变量）。用户名用于算例 RID 拼接与注入点 owner，环境变量里没有时，从用户给出的完整算例名中提取（见下表）——`fetch_injection_points` 与注入元件检查都依赖它，探查脚本与正式脚本的 `set_config` 必须拿到用户名。

生成可执行脚本或运行扫频时，用户必须明确提供以下业务输入；**用户的原始输入经探查阶段处理为 canonical 值后才进入正式脚本**：

| 输入 | 用户可给的形式 | 探查阶段的处理（产出 canonical 值） |
| --- | --- | --- |
| 场景清单 | 每行含 场景 名、网侧算例号、网侧CompKey、场站侧算例号、场站侧CompKey | — |
| 算例号 | 完整算例名 `model/用户名/算例key`（推荐，用户名可不在环境变量中），或纯算例 key | 拆分完整名：算例 key 经 `fetch_cases()` 清单核对真实存在（注意 meta.truncated），提取的用户名按上段固化；两侧算例须属同一用户名（流水线按单一用户名拉取算例，跨用户名须拆成多次运行） |
| CompKey | 注入点的元件 key，或元件 label（用户在平台 UI 看到的名称，如「三相交流电压源1」） | 用 `fetch_injection_points()` 返回行的 key / label / vm 语义匹配：唯一命中 → 向用户确认后取该元件 key；多个候选 → 按 label 语义与 vm 向用户说明并请其选择，不按名字猜测 |

正式脚本中的算例号一律写**纯算例 key**、CompKey 一律写**探查确认的元件 key**（与场景 Excel 的落盘形式一致），不写完整算例名或 label。

收集参数时，以下选择项（原前端的下拉/开关）**必须向用户列出选项、默认值与取舍影响，由用户决定**；用户无偏好时使用默认值并在汇总确认时声明。取值细节与依据见扫频参数指南：

| 选择项 | 选项 | 默认 | 向用户说明的要点 |
| --- | --- | --- | --- |
| 频率预设 | standard / fast / wide | standard | standard=标准预设（NB/T 10651 附录 A.3，正式评估用）；fast=快速预检（低频粗扫，绕数不可验、只能看趋势）；wide=宽频细扫（次同步加密，用于风险场景复扫） |
| 机组类型 | FULL_POWER / DFIG | FULL_POWER | FULL_POWER=全功率变频机组（直驱/半直驱永磁，电能全部经变流器并网）；DFIG=双馈变速机组（定子直接并网，约 30% 功率经变流器）。按风电场实际机型选择，两类机组的分频段 R_min 判据不同；不确定时向用户询问机组型号，不猜测 |
| 判据方式 | 全频段统一 / 按表 3 分频段 | 统一，R_min=0.2 | 机组类型明确时建议按分频段 |
| 注入幅值 | 额定电压的 1%~5% | 两侧各 1% | 标准要求区间；过小信噪比不足，过大越出小扰动假设 |
| 并行模式 | all / side | all | all=全并行（正/负序四类任务尽量并行）；side=分侧并行（同侧正负序串行、两侧并行）。并发上限受平台账号配额限制，配额不足时降 max_simulations |

其余可选项经 `config_overrides` 传递（只传已确认的键）；工作区目录默认当前目录，不得用环境变量传递业务参数。占位值禁止静默使用；算例号或 CompKey 缺失时先探查确认，不猜测。

## 已有结果的分析

本技能**不提供**「只对已有结果复判 / 重出报告」的独立入口——结论与报告只在完整链路（注入 → 仿真 → 提取 → 分析）内产生。用户询问历史结论时，以当次运行生成的 HTML 报告为准（`reports/` 按时间戳留存，报告内含完整判据与参数溯源）。

## 正式脚本前的场景探查

收到场景清单后，先在用户工作区创建并运行独立的临时探查脚本；探查完成前不编写正式扫频脚本。探查只读，不修改模型、不提交仿真：

1. `set_config()` 配置连接与工作区（用户在对话中提供过 API 地址或用户名时，作为显式参数传入并同样固化到正式脚本），`verify_connection()` 确认平台可达。
2. 用户给完整算例名 `model/用户名/算例key` 时先拆分：提取的用户名补进 `set_config`，算例 key 用 `fetch_cases()` 清单核对真实存在（注意 meta.truncated，必要时 refresh 重取）。
3. 对每个算例调用 `fetch_injection_points(case_key)`，把候选注入点（key / label / vm）结构化输出。CompKey 的语义判断标准：rid 必须是三相交流电压源；用户给 label 时按 key / label / vm 语义匹配——唯一命中向用户确认后取该 key，多个候选时按 label 语义与 vm（额定电压）向用户说明并请其选择，不按名字猜测。
4. `check_injection_element()` 只读检查 `FFT0904`、`calculateY` 和主元件 `Harmonic_continuous_injection_V_coupled` 是否在当前账号个人库齐全，主元件已存在也必须检查依赖。缺失时向用户说明，由正式脚本的探查阶段经 `upload_injection_element()` 按上述顺序补传随包定义：已有元件复用、缺失元件创建并回读，不覆盖已有版本；依赖失败停止后续创建。三个模板均在内存中绑定 `set_config` 配置的用户名并清空旧 revision.hash，包内文件保持只读。
5. 探查并规范化后，按场景比较两侧的（算例 key，CompKey）。仅当**算例和 CompKey 均相同**时，提示两侧指向同一算例的同一注入点，属于可疑的双端口配置；说明网侧与场站侧通常代表不同测量视角，请用户确认。确认前只保留探查结果，不生成可执行的正式扫频脚本；用户明确确认后才继续。不同算例的 CompKey 相同不视为同一注入点；同一算例但 CompKey 不同沿用现有的非阻断提示。
6. 用户确认的算例号（纯 key）与 CompKey（元件 key）固化为正式脚本的已验证配置（模块级常量 + 「案例特定」注释），运行前由 `_validate_probe` 再次校验；`_validate_probe` 之后的流程与脚本结构不因用户输入形式而变。

完成正式脚本后删除临时探查脚本；若用户要求保留，改为有意义的文件名并说明用途。仅概念咨询（不生成脚本）时跳过探查。

## 扫频注入与场景语义

每个场景从**两个端口**分别注入，各做正序 + 负序两次仿真，共 4 个 CloudPSS 任务：

| 侧 | 含义 | 产出 |
| --- | --- | --- |
| 网侧（grid） | 从电网侧看入的阻抗 Zg | Y11、Y21 / Y12、Y22（电网侧导纳矩阵） |
| 场站侧（station） | 从风电场/风机侧看入的阻抗 Zwf | 场站侧导纳矩阵 |

注入点固定为 rid `model/CloudPSS/_newACVoltageSource_3p` 的三相交流电压源；注入模块为**自定义元件** `Harmonic_continuous_injection_V_coupled`，需与 `FFT0904`、`calculateY` 一起存在于当前账号的云端个人元件库（缺失时正式脚本按依赖顺序补传随包定义，不覆盖已有）。注入模块串联到被测元件并网引脚，正序注入（Sequence=1）得 Y11、Y21，负序注入（Sequence=2）得 Y12、Y22。对算例的全部修改只存在于本次运行获取的内存副本，仿真结束不回写云端工作区。本分析**只支持电压扰动注入（Type_V）**；Type_I 电流扰动在当前元件库下不可用（无耦合版电流注入模块），仅作为配置占位保留，用户问及时如实说明，不要尝试电流型扫频。

## 标准案例参数

标准参数以完整案例为单一来源：`main()` 默认 `preset=standard`（2.5~10 Hz @0.1 Hz 步长 驻留12 s；10~100 @1 驻留2；100~2000 @10 驻留1）、`poll_seconds=15`；判据 `Use_Band_Rmin=false`、`Nyquist_R_Min=0.2`；注入幅值两侧各 1%（标准要求 1%~5%）。使用规则：复制案例的默认值 → 合并用户明确提供的覆盖项（`config_overrides`）→ `validate_config` 校验后写入。判定频段 2.5~1000 Hz 全覆盖；案例参数是编排基准，不代表对所有工程模型都最优，用户要求调整时再读参数指南。

## 参数所有权

- 用户输入：场景清单（算例可给完整算例名、注入点可给 key 或 label）、平台地址与用户名（对话直接提供时）、频率预设、`config_overrides` 覆盖项、工作区目录。
- 探查结果：算例号与 CompKey 的最终取值（纯算例 key + 元件 key 的 canonical 形式）——来自真实清单与用户确认，歧义时列出候选不猜测；正式脚本只使用 canonical 值。
- 流程基准：案例默认值（standard 预设、poll_seconds=15 等）。
- 派生参数：运行编号 run_id、各侧正/负序仿真编号（CloudPSS Job ID）、JSON 文件路径（`results/<算例号>/HarmFreCoupling_<正序JobID>_<负序JobID>.json`）、报告路径、结论字段（verdict / level / min_d / f_worst / winding）。派生参数由流程产生，不得作为用户输入或环境变量。

## 编排流程与不变量

前置事实：场景 Excel（`正负序扫频场景.xlsx`）既是输入也是**阶段间状态**——阶段 1 把 Job ID 写回、阶段 2 把 JSON 路径写回，因此运行期间不得手工编辑该文件；对算例的全部修改仅在内存副本；凭据只经环境变量注入子进程。

| # | 阶段 | 关键机制与不变量 | 阶段产物 |
| --- | --- | --- | --- |
| 1 | 连接与探查 | `set_config` + `verify_connection` + `fetch_cases` / `fetch_injection_points`（只读） | 已验证的场景配置 |
| 2 | 配置与校验 | `apply_preset` 合并覆盖项 → `validate_config`；存在「错误」级即终止 | 校验后的配置 dict |
| 3 | 写工作区 | `save_scenarios` → `validate_scenarios` → `save_config` | 场景 Excel + scan_config.yml |
| 4 | 耗时估算 | `estimate_runtime`，向用户汇报任务数与墙钟量级 | 估算 dict |
| 5 | **确认后启动** | 汇总场景/参数/估算请用户确认，确认后才 `run_pipeline` | 运行编号 run_id |
| 6 | 监控 | `pipeline_status` 轮询（进度来自 Excel 回读）+ `read_log` | 进度汇报 |
| 7 | 结论汇总 | `build_conclusions`（与报告同一判据内核） | 结构化结论 |
| 8 | 报告定位 | `latest_report_path` | reports/ 下 HTML |

阶段 2 可能在部分提取失败后仍返回退出码 0；应通过 `pipeline_status` 的 progress（extracted 数）与 `scenario_summary` 核实结果。需要中止时调用 `stop_pipeline`。

## 运行与日志跟踪

正式脚本运行时间长（标准参数下由场景数与平台配额决定，量级为数十分钟到数小时），必须后台运行并实时写日志：

- 完整案例在 `main()` 开头对 stdout/stderr 启用行缓冲（`reconfigure(line_buffering=True)`），生成脚本必须保留；等效做法是用 `<虚拟环境解释器> -u` 启动。不做此设置，重定向后日志长时间不落盘。
- 标准启动模式：

  ```bash
  cd <工作区> && nohup <虚拟环境解释器> <脚本>.py --scenario "弱电网工况|fre-grid-002|comp_1|FreScan-wind-single2|comp_2" \
    > sweep_<场景名>.log 2>&1 & echo "PID=$!"
  ```

- 启动后约 20 秒查看日志开头（`sleep 20; head -40 <日志>`）：缺 Token、算例不存在、CompKey 不在注入点清单等立即失败都会在前几行暴露。进度行每 15 s 输出一次阶段状态与已扫频/已提取计数；阶段细节另见 `<工作区>/.coupled_sweep/run.log`（`read_log`）。
- 正常结束以日志末尾出现「=== 耦合扫频流程完成 ===」标记为准，随后从日志读取各场景结论与报告路径；需要中止时 `kill <PID>`（或调用 `stop_pipeline`）。

## 输出、安全与验证

标准输出：场景 Excel（含结果列）、`results/` 下导纳矩阵 JSON、`reports/` 下自包含 HTML 报告、`.coupled_sweep/runs/<run_id>/` 运行快照，以及含 conclusions（verdict / level / min_d / f_worst / winding / 质量计数）、report_path、run_id 的结构化返回值。

- 不硬编码、打印或复制 Token，不读取 `.env` 内容；凭据只在环境变量与进程环境间传递。
- 探查阶段只读、不产生计算成本；正式脚本会在内存中修改获取的算例并提交远程仿真（不回写云端工作区）。用户仅要求生成脚本时，完成探查后只做静态验证，不运行。
- 流水线运行期间不手工编辑场景 Excel 与 scan_config.yml。
- 不修改底层工具箱、远程模型库或 wheel 安装内容，不用 `sys.path` 指向技能目录绕过依赖。
- 普通任务不得导入 `references/result_analysis_algorithms.py`；用户要求修改判据算法时，先读该副本识别依赖，再改 `src/coupledsweep/report_core.py` 并重建 wheel（同步镜像）。
- 算例、注入点无法可靠识别或结论数据异常时保留明确错误并向用户确认，不伪造结果。
- 向用户解释参数、判据与流程时使用业务语言：面向电网专业人员，用户可见回复里不暴露函数名、配置键、内部文件路径等技术标识（用户是开发人员或主动索要时除外）；先给直接答案，再补影响与约束。

完成后用 `compile()` 和 `scripts/validate_coupled_sweep_script.py` 静态检查；校验器规则与本文各节不变量一致，未通过先修复再重验。静态检查通过不保证平台、网络或指定算例一定可用。
