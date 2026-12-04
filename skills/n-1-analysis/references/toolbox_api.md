# N1AnalysisToolbox 应用层 API

本文根据当前项目 src/n_1analysis/n_1_analysis_toolbox.py 的公开方法整理。以下划线开头的方法是内部实现，不应从应用脚本调用。

导入：

    from n_1analysis import N1AnalysisToolbox

`N1AnalysisToolbox(*, bus_rids=(), line_rids=(), transformer_rids=(), transformer_terminal_pins=None)` 通过指定的定义 RID 建立实例索引。每类可传一个 RID 字符串或列表、元组，线路和变压器索引用于选择退出目标。默认示例采用的官方定义见 [元件适用范围](../SKILL.md#能力边界)。

静态退出删除目标实例，须确认它代表整台待退设备。暂态切除内置官方双绕组和三绕组变压器的有序外部端子。适配其他变压器时，将 RID 映射到两个或三个已核实的不同绕组端，例如 `transformer_terminal_pins={rid: (pin1, pin2, pin3)}`，并核对实例接线。线路端子固定为 `0`、`1`。配置 RID 只建立索引，实际切除与量测的兼容性须按用途核实。

模型编辑方法先调用 `set_initial_conditions()` 获取编辑模型。`run_project`、`run_power_flow`、`remove_component`、`extract_power_flow_result` 显式接收模型，可用于独立副本。暂态分析使用 `emt_runner`，潮流提取必须显式传入 runner。

## 1. 初始化与模型

### set_config

更新 CloudPSS 连接、模型标识和图形连线处理方式。

| 参数 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| token | str 或 None | None | CloudPSS Token；设置后同步调用 cloudpss.setToken |
| api_url | str 或 None | None | CloudPSS API 地址；设置后写入 CLOUDPSS_API_URL |
| username | str 或 None | None | 模型所属用户名 |
| model | str 或 None | None | 算例名称，只传项目 key，不含 model/username 前缀 |
| delete_edges | bool 或 None | None | 初始化时是否将图形边转换为命名引脚连接 |

返回：None，配置写入 toolbox.config。

异常：字符串为空或类型不对时 ValueError；delete_edges 不是 bool 时 TypeError。

### set_initial_conditions

可选 `config_name: str | None = None`。拉取模型后解析唯一的参数方案名称，省略时沿用模型保存的当前方案。图形连线在选定方案下转换为命名引脚。初始化母线、线路、变压器、label 和通道索引，并清空三类 runner、`pf_result` 和 `post_pf_project`。返回 None。连接配置缺失时抛 RuntimeError，方案无效或指定名称不唯一时抛 ValueError。

`toolbox.config_name` 提供实际方案名，供前后潮流、暂态、量测和额定值分析使用。`toolbox.model_selection` 记录模型 RID、版本哈希、版本号、方案名、名称是否唯一及方案内容的 SHA-256。若模型保存的当前方案与其他方案同名，批量场景通过 `ScenarioSpec.initialize_toolbox()` 传入关键字 `expected_config_fingerprint`，按探查指纹复核原方案。

### create_canvas

| 参数 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| canvas | str | 必填 | 新画布 key |
| name | str | 必填 | 画布名称 |

返回：None。将画布加入当前模型并初始化自动布局。

异常：参数不是非空字符串时 ValueError。

### create_sa_canvas

无参数。确保 canvas_AutoSA_Fault（N-1 故障相关设置）和 canvas_AutoSA_ExtraOutput（N-1 分析所需输出通道）存在，并在故障画布中确保 model/CloudPSS/GND 元件存在。

返回：None。会编辑当前模型；需要先完成 set_initial_conditions。

## 2. 画布、元件与输出通道

### resolve_component_key

将用户提供的元件实例 key 或显示 label 统一解析为可用于模型操作的唯一 key。真实 key 优先；唯一 label 返回对应 key；重复 label 不替用户选择。

| 参数 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| component_key | str | 必需 | 元件实例 key 或用户可见的 label |

返回：str，已确认存在且唯一的元件 key。

异常：输入不是非空字符串或 label 对应多个 key 时抛出 `ValueError`；重复 label 的异常消息会列出全部候选 key，请用户选择后重新传入。输入既不是有效 key 也不是已知 label 时抛出 `KeyError`；项目尚未初始化时抛出 `RuntimeError`。

### new_line_position

| 参数 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| canvas | str | 必填 | 已初始化布局的画布 key |

返回：None。将自动布局游标移到下一行。画布未初始化时 ValueError。

### add_comp_in_canvas

| 参数 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| definition | str | 必填 | 元件 RID |
| canvas | str | 必填 | 所在画布 key |
| args | dict | None | 元件参数 |
| pins | dict | None | 引脚映射 |
| label | str | None | 元件标签 |
| d_x | int | 10 | 添加后的额外横向间距 |
| max_x | float | None | 超过后自动换行的横坐标上限 |

返回：tuple[str, str]，为 CloudPSS 元件 id 和使用的 label。

副作用：向当前模型新增元件并推进布局。

### add_channel

| 参数 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| pin_name | str | 必填 | 要量测的引脚名 |
| dim | int | 必填 | 通道维度，单值通常为 1 |
| channel_name | str | None | 通道显示名 |

返回通道元件 ID 和 label。相同 `pin_name` 复用通道，显式传入 `channel_name` 时更新通道名称与 label。

前置条件：create_sa_canvas 已初始化输出画布。

## 3. 计算方案与参数方案

### create_job

| 参数 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| stype | str | emtps | 支持 emtp、emtps、power-flow、powerFlow |
| name | str | None | 方案名称；不填则使用模板名称 |
| args | dict | None | 对内置模板 args 的增量覆盖 |

返回 None。每次调用都会追加方案。新建暂态方案时，若未在 `args` 传入 `end_time`，创建阶段省略该字段。含 N-1 切除的暂态任务在提交时可根据实际分闸时刻确定结束时间。 [结束时间校验](#resolve_transient_end_time)

异常：不支持的 stype 时 ValueError；args 非 dict 时 TypeError。

### create_config

| 参数 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| name | str | None | 参数方案名称 |
| args | dict | None | 参数配置增量覆盖 |
| pins | dict | None | 引脚配置增量覆盖 |

返回：None。方法不做同名判重。

### add_outputs

| 参数 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| job_name | str | 必填 | 已创建的 EMTP/EMTPS 方案 |
| channels | dict | 必填 | 按方案格式传入字符串键 `"0"` 至 `"4"`，依次对应图名、频率、图类型、图宽和通道 ID 列表 |

返回：int，本组配置在 output_channels 中的零基索引。

异常：方案不存在、不是 EMTP/EMTPS 或 channels 键数不是 5 时 ValueError；channels 非 dict 时 TypeError。

## 4. 量测

### add_component_output_measures

按指定的元件定义 RID 和参数输出键登记量测。工具箱接受自定义 RID。使用其输出进行判据计算前，须确认各实例的输出键可设置信号、物理量和单位与判据相符。母线电压需要有效值和对应的额定电压，机间功角需要共同参考的转子电角度，机组频率需要标幺转速和适用的额定频率。

添加量测前检查元件的 `props.enabled`，即使通过 `comp_list` 显式选择也会跳过禁用元件。缺少该字段时视为启用。启用状态表达式按 `config_name` 指定的参数方案求值，省略时沿用初始化时选定的方案。状态无法求值或结果不是布尔值时抛出 `ValueError`。

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| job_name | 必填 | 已存在且唯一的暂态计算方案 |
| comp_rid | 必填 | 待量测元件的完整定义 RID |
| measured_key | 必填 | 元件 args 中实际支持的量测输出接口键 |
| conditions | None | 参数筛选条件，可传字典或字典列表 |
| comp_list | None | 实例 key 或 label 列表，省略时筛选该 RID 下全部实例 |
| dim | 1 | 输出维度，须为正整数且与接口一致；三相向量通常为 3 |
| curve_name | None | 量测通道名称前缀，默认 N1M |
| plot_name | None | 默认使用 measured_key |
| freq | 200 | 正有限采样频率，单位赫兹 |
| config_name | None | 元件启用状态与筛选条件表达式使用的参数方案 |

登记表包含 `job_name`、`comp_rid`、`measured_key`、`dim`、`screenedComps`、`output_index` 和 `channels`。每条通道含 `component_key`、`signal` 和各维度的 `trace_names`。无匹配元件时两个清单为空，`output_index=None`。成功登记后清除旧 `emt_runner`，相同输出配置可复用。添加失败时恢复原模型和通道配置。

参数筛选按元件参数的实际值匹配，同一条条件中的 `Min`/`Max`/`Set` 使用同一次求值结果。例如 `Un={"source":"$base"}` 且指定方案的 `base=220` 时，`{"arg":"Un","Min":215,"Set":[220]}` 匹配，`Set=["$base"]` 不匹配。`Set` 支持数字、文本和布尔实际值，候选项作为常量，不进行表达式求值。仅有 `Set` 时，参数表达式使用 `{"source": ...}` 字典，普通文本保留为文本，普通数字字符串转为数值；有 `Min`/`Max` 时继续支持裸字符串表达式。`label` 使用文本集合匹配和 `float` 数值比较语义。缺失或空参数、非有限数值按不匹配处理；表达式未定义引用、循环引用或语法错误抛出 `ValueError`，包含元件标识、参数名和原始值。求值不回写元件参数。

仿真前配置量测并保留登记表，例如 `bus = toolbox.add_component_output_measures(job, "model/user/MyBus", "Vrms", config_name=config_name)`。仿真后调用 `toolbox.analyze_bus_voltage(bus, rated_voltage_key="Un", config_name=config_name)`。向量按接口传入 `dim`，原始分量归档到 HDF5 的 `outputs`。

## 5. 故障与运行

### get_transmission_keys

无参数。返回已配置线路、变压器 RID 对应的实例索引，包含停运设备。

返回：dict，键为 `acline_keys`（交流线路 key 列表）和 `trans_keys`（变压器 key 列表），均为内部列表的拷贝。需要先 set_initial_conditions。

### get_transmission_candidates

可选 `config_name: str | None = None`，默认使用工具箱初始化时选定的参数方案。返回 `config_name`、两类启用 key 列表 `acline_keys` 和 `trans_keys`，以及 `disabled` 和 `indeterminate` 两组明细。明细记录 `key`、`config_name` 和 `reason`。

`props.enabled` 缺省表示启用。直接布尔值和表达式均按布尔值判定，原始表达式保留在模型中。遇到表达式无效或结果并非布尔值时，将该设备记录到 `indeterminate`。以上清单仅含索引内实例。全扫描时，将探查发现但未纳入索引的线路、变压器另列为覆盖缺口。

### resolve_fault_target

必填 `identifier: str`，可选 `config_name: str | None = None`。根据实例 key 或唯一 label 定位设备，只检查该目标的类型和启用状态，返回唯一 key。无效 key 或 label、目标禁用或启用状态无法判定时抛出异常。批量运行时可传 `key_only=True` 复核计划中已解析的实例 key。

### normalize_cut_time

静态方法，无需创建实例或获取模型。输入 `cut_time` 为标量或一至三个数的列表，可选关键字 `fault_start_time`、`end_time`（仿真绝对秒数）和 `terminal_count`（绑定具体设备时用于校验逐端列表的长度）。逐端检查有限、非负及时间边界，列表保持输入顺序。

返回 float 或 list[float]。标量与单值列表返回 float，逐端时刻返回新的列表。格式错误、负数、非有限时刻、越界或端子数量不符时抛出 ValueError。

### parse_cut_time

静态方法，无需初始化。输入 `value` 为 JSON 文本，例如 `3.1` 或 `[3.15, 3.10, 3.12]`。调用 `normalize_cut_time` 统一校验。

返回 float 或 list[float]。文本无法解析、值类型或时间非法时 ValueError。

### resolve_transient_end_time

静态方法。输入 `cut_time`（标量或逐端列表）及可选 `end_time`（秒），返回实际暂态结束时间。`end_time` 省略时取 30 秒与最后一端切除时刻加 10 秒中的较大值。显式值须为有限正数，距最后一端分闸至少 5 秒，恰好 5 秒可用。间隔不足时抛出 `ValueError`。

### validate_n_1_fault

在编辑模型或提交求解前校验目标、已确认的电气端子、故障位置、接地类型与切除时刻。参数为 `trans_key`、`side`、`fault_start_time`、`cut_time`、`fault_type_index`，以及可选 `config_name` 和 `end_time`，语义同 `set_n_1_ground_fault`。

### set_n_1_ground_fault

| 参数 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| trans_key | str | 必填 | 线路或变压器的实例 key 或显示 label；label 重复时抛 ValueError 并列出候选 key |
| side | float | 0.0 | 0 第一端、1 第二端，(0,1) 为线路中间位置 |
| fault_start_time | float | 4.0 | 故障开始时间，必须 >= 0 |
| cut_time | float 或 list[float] | 4.06 | 切除绝对秒数。标量或单值列表表示同时切除。逐端列表按声明的端子顺序填写全部时刻 |
| fault_type_index | int | 7 | `0` 表示无接地故障的支路切除，`1–7` 对应 A、B、C、AB、BC、AC、ABC 接地 |
| other_breaker_paras | dict | None | 可覆盖断路器名称或量测等参数，保持生成的控制信号和初始闭合状态 |
| other_fault_paras | dict | None | 覆盖故障电阻 Init、chg、fct、I、V |
| config_name | str | None | 用于判断启用状态与求解线路长度。缺省使用初始化时选定的方案 |
| end_time | float 或 None | None | 仿真结束时刻，提供时检查支路完整退出后的观察窗口 |

返回字典，包含 `result`、解析后的 `transKey`、`side`、`fault_start_time`、`cut_time`、`fault_type` 和实际有序 `terminal_pins`。

各外部线路端或绕组端分别串入三相断路器。标量或单值列表共用一个阶跃信号，逐端列表按端子顺序分别设置信号。信号在该端的切除时刻从 1 变为 0。标准三绕组的 `0`、`1`、`2` 分别对应绕组 1、2、3。接地位置可选第一或第二端，最后一端分闸时整台退出。

线路中间位置按所选方案求值 `Length`，按长度比例拆线，两段的 `ModelType`、`Decoupled` 均置 0。类型为 `0` 时省去接地故障电阻，选择线路中间位置仍执行拆线。端点的比例容差为 `1e-10`。接地故障电阻的结束时刻 `fe` 默认 99999 s，可通过环境变量 `PSAT_FAULT_PERMANENT_END_TIME` 设置。接线异常时回滚本次编辑。每个场景从新读取的模型开始。

`side` 越界、变压器中间故障、时间非法、端子无法确认、目标禁用或无法判定、`Length` 无法解析为有限数值或 label 重复时抛出 `ValueError`。目标元件或拆分所需的 `Length` 键缺失时抛出 `KeyError`。

### clone_project

参数 project: Model | None = None；默认复制 toolbox.project。返回 copy.deepcopy 得到的独立内存模型，包含 revision、diagram cells、jobs、configs、context；不保存云端。尚未获取模型且未显式提供时抛 RuntimeError。

### remove_component

参数 project: Model、key: str 必填，key 是实例标识。调用 project.removeComponent，返回 bool，元件已不存在时为 False。project 不能为空，key 必须为非空字符串，否则 ValueError。不保存云端；传入编辑模型时刷新 label、母线/线路/变压器与通道索引；传入副本时不修改编辑模型索引。

post_pf_project: Model | None 保存故障后潮流副本，初始化及重新获取算例时为 None。应用流程在故障前潮流写回之后、set_n_1_ground_fault 之前将 clone_project 的返回值赋给 post_pf_project，再在其中删除原始故障支路。clone_project 本身仍只返回副本，不隐式赋值。暂态故障设置可能拆分线路，因此不能在设置故障后才复制并只删除原 key。

### run_power_flow

必填 project: Model、flow_job_name: str、flow_config_name: str。关键字参数 write_back: bool = True，stage: str = "pre_fault"（可选 "post_fault"）。stage 决定保存 pre_fault_pf_runner 或 post_fault_pf_runner，与 write_back 独立；故障前通常写回，故障后通常不写回。

返回执行摘要，含 `status`（success/failed/incomplete/error）、`stage`（configuration/execution/solver/initialization/completed）、`mode`（baseline/post_fault）、`convergence`（confirmed/unconfirmed）、`initialization`（applied/not_applied）和 `device_limit_check=not_evaluated`。取得任务后记录 `runner_id`，读取求解日志后记录 `warnings`。`message` 说明执行结果，`error_type` 仅在捕获异常并返回 `status="error"` 时出现。

无错误日志且含 Power flow case solved 成功消息时确认收敛。write_back=True 时先在独立副本上 powerFlowModify，成功后更新传入模型的内存状态，保留对象身份；失败不提交部分写回。不保存云端，不替换 toolbox.project。success 表示求解及所请求的写回完成，数据表有效性由 extract_power_flow_result 单独检查，不包含设备或电压越限校核。

### extract_power_flow_result

必填 `runner: Any` 和 `project: Model`，必须与该次潮流计算对应。先确认 `run_power_flow` 返回 success，再提取 `bus_result` 和 `acline_result`。表格格式、单位、数值或必需数据无效时抛 ValueError。是否要求支路表依据该次提交模型和参数方案的启用支路判断。无本工具箱提交记录时，可传 `config_name` 指定求值方案。

支路行按元件 key 与两端母线的组合判重，首末端互换仍视为同一端点对。同一元件 key 对应多行时，每行须有完整、不同的两端母线。三绕组变压器的等值支路各占一行。acline_result 保留原七列和平台给出的端点方向。

不执行计算、不写回、不更新缓存。故障前调用方应显式将执行摘要与本方法返回值合并后赋给 toolbox.pf_result，便于调用方读取故障前简化结果；故障后结果放在独立变量中，避免覆盖基准。

### run_project

必填 project、job_name、config_name；show_logs=False、api_url=None、websocket_error_time=None。关键字 power_flow_stage="pre_fault"（可选 "post_fault"），潮流用于选择 runner 属性，暂态按方案类型自动保存 emt_runner。只使用传入模型查询方案和执行，保留 toolbox.project。

返回任务 ID 表示等待流程结束，不能单凭它确认潮流收敛；潮流还须检查 run_power_flow 的日志判定及提取结果。status==-1 时，潮流直接返回 -1；暂态仅在设置 websocket_error_time 且第一条曲线缺失或早于 end_time-websocket_error_time 时重新提交，否则同样返回 -1。该容差只控制重试，不把失败状态转为成功。启动异常最多尝试 5 次，与上述递归重新提交次数分开；递归重试当前没有单独次数上限。每 10 秒检查状态；暂态输出仿真时间进度，曲线时间四舍五入到两位小数达到 end_time 时也会返回 ID。参数非法时抛 ValueError 或 TypeError，连续启动失败时抛 RuntimeError。重试保留传入模型和结果归属。

三个属性 pre_fault_pf_runner、post_fault_pf_runner、emt_runner 独立；重新执行仅替换该类别的 runner，启动前清除对应旧 runner，避免启动失败后误读旧结果。暂态分析按量测登记中的计算方案名，从当前模型读取 end_time 校验曲线覆盖范围。

提交含工具箱所设 N-1 切除的暂态任务时，按实际模型的分闸阶跃复核观察窗口。新建任务省略 `end_time` 时，用 `resolve_transient_end_time()` 确定并写入任务的实际结束时间。

### get_runner_logs

参数 runner: Any = None。显式传入故障前/后潮流 runner 时读取该次潮流日志；省略时读取 emt_runner。没有运行器时返回空列表，返回 list[dict[str, Any]]。优先使用消息历史以避免消费日志游标。

## 6. 结果、判据与文件

### plot_result

| 参数 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| result | Any 或 str | None | 结果对象或 runner/result id；None 使用 emt_runner.result |
| k | int | None | 结果图索引，None 等于 0 |
| html_path | str/PathLike | None | Plotly HTML 保存路径 |
| show | bool | True | 是否显示图形 |
| timestamp | str | None | 输出时间戳 |

返回：Plotly Figure 或 Matplotlib Axes；保存后路径写入 toolbox.last_plot_html_path。

### analyze_bus_voltage

`analyze_bus_voltage(measures, rated_voltage_key, *, config_name, timestamp=None, show_plots=True, save_path=None, run_id=None, low_ratio=0.7, duration=1.0)` 接收 `add_component_output_measures` 的一张登记表或同用途的登记表列表。`rated_voltage_key` 可传共用键或 `{RID: 额定电压键}`。按登记顺序合并所有非空组，读取标量电压有效值（kV），从 `toolbox.project` 逐母线解析额定电压，`config_name` 传入本次 `run_project` 使用的参数方案名。示例 workflow 的额定电压键为 `VBase`，其他母线按其接口填写。MiraScript 表达式可引用元件参数、模型参数及全局变量。所有登记均为空、缺少已登记 RID 的额定键映射、无效基值、重复实例或曲线及时间轴不一致均报错。

返回 `voltage_ok`、`analysis_scope`、`monitored_components`、`criterion`、`rated_voltage_kv`、`message`、`excluded_components`、`violations`、`series`、`plots`、`html_files` 及运行标识。`series["BusVoltage"]` 保存数据矩阵、时间轴和元件 key 列表。

从 `toolbox.fault_start_time` 前 1 s 窗口的首个样本起检查，属性为 `None` 时从仿真起点取窗。窗口电压中位数不超过 `1e-9 kV` 的母线记入 `excluded_components`，包括母线 key、窗口电压 kV 和 p.u.，排除原因写入 `message`。全部排除时 `voltage_ok=None`。每个低电压事件记录母线、起止与恢复时刻、持续时长、最低电压及阈值。归档时按实际接地故障时刻补充分段信息。

### analyze_synchronous_generator

`analyze_synchronous_generator(power_measures=None, angle_measures=None, speed_measures=None, *, config_name, rated_frequency_key=None, timestamp=None, show_plots=True, save_path=None, run_id=None)`。

- 按关键字传入 `angle_measures` 和 `speed_measures`，各接收单张登记表或登记表列表。仅处理非空且属于同一计算方案的登记。`config_name` 取本次仿真的参数方案。两组均为空时返回 `{}`。旧参数 `power_measures` 非空时发出 `DeprecationWarning`，忽略该登记。
- 同用途曲线须共用时间轴，在每个用途内校验实例和曲线唯一性。功角比较覆盖全部已登记机组对，包括跨 RID 组合。转子电角差折回主值后解卷绕，全时段最大绝对值超过 360° 时 `power_angle_ok=False`，记录机组对的首末越限时刻及峰值。单机时 `power_angle_ok=None`。
- 存在转速登记时须提供 `rated_frequency_key`，可传共用键或 `{RID: 额定频率键}`。额定参数缺失或为空时取 50 Hz，缺少 RID 映射、额定参数非法或组内额定频率不一致时抛出 `ValueError`。标幺转速乘以额定频率，任一样本超出 ±2% 时 `frequency_ok=False`，记录每台越限机组首次越限时刻、频率和方向。
- 返回实际登记项对应的 `power_angle_ok`、`angle`、`frequency_ok`、`frequency`，以及 `series`、`plots`、`html_files` 和运行标识。故障前后的越限证据在归档时生成。

### check_voltage

静态方法 `check_voltage(bus_voltage_data, *, sample_interval=0.005, fault_start_time=None, rated_voltage=None, low_ratio=0.7, duration=1.0)`。`bus_voltage_data` 为非空、有限、非负的二维数组（母线 × 采样点），一维输入按单母线处理。`rated_voltage` 展平后须与母线数一致，单位与输入电压相同。省略时以故障前 1 s 窗口的中位数为基准，`fault_start_time=None` 时取起始 1 s。

从窗口首个采样点起检查。严格低于基准 `low_ratio` 倍的连续样本累计达到 `duration` 秒时返回 `False`，否则返回 `True`。每个样本计一个采样周期。数据、基准、阈值或采样间隔非法，或窗口无样本、覆盖不足时抛出 `ValueError`。

### read_cut_times_hdf5

`read_cut_times_hdf5(source)` 接受文件路径或已打开的 `h5py.File`，返回 `cut_times` 中按端子排列的秒数元组。历史双端文件可省略端子属性。三端数据集须带有效的有序 `terminal_pins` 和 `unit="s"` 属性。数据缺失、格式非法、负数或非有限时刻会抛出 `ValueError`。包级同名函数为同一入口。

### save_power_flow_hdf5

必填 `snapshot: dict[str, Any] | None`、`analysis: dict[str, Any]`、`execution: dict[str, Any]`。关键字必填 `stage: str`（pre_fault/post_fault）、`job_name: str`、`config_name: str`；可选 timestamp=None、save_path=None、run_id=None。

每次静态分析完成后立即写入 `data/flow_result.h5`，不依赖暂态。阶段分组 pre_fault/post_fault 各自独立；重存单阶段不覆盖另一阶段。每组包含 context、execution、analysis、bus_tables、branch_tables、logs，指定时另含 shunt_convention。嵌套内容均为标量 UTF-8 JSON 数据集，encoding=json；原始表所有列、HTML、单位均保留。

snapshot=None 表示没有 runner，只保存来源、执行摘要和待复核报告，分组属性 has_result=False，不创建虚假的空结果。正常分组 has_result=True。context 补充/核对方案名称；execution 不重复保存简化表。故障前基准表保存在 pre_fault 分组。

返回 flow_url、stage、run_id、run_dir。非法 stage、空方案名称、快照方案不匹配或目标文件格式不兼容时抛出 ValueError。

### save_emt_hdf5

从 `set_n_1_ground_fault()` 返回值传入实际故障五元组。`transKey` 对应 `trans_id`，`fault_type` 对应 `fault_type_index`，`side`、`fault_start_time`、`cut_time` 同名传入。关键字 `job_name`、`config_name` 和 `analysis_results` 取本次运行的计算方案、参数方案及判据报告列表。`terminal_pins` 取故障设置的返回值，省略时沿用工具箱记录的实际端子。历史双端调用可省略端子，按 `0`、`1` 保存。可选 simulation、timestamp、save_path、run_id。返回 emt_url、run_id、run_dir。

写入 `data/emt_result.h5`。`initial_state` 保持故障五元组的顺序，`cut_times` 写入已接入端子的逐端绝对秒数，并记录有序 `terminal_pins` 和 `unit=s`。`context`、`analysis`、`logs` 为 UTF-8 JSON 数据集。`outputs/plot_*/trace_*` 保存原始曲线的 `x` 和 `y`，包括向量分量。

已量测项按元件 × 采样点保存矩阵。母线电压使用 `bus_voltage_data`、`time`、`component_keys`、`rated_voltage`。同步机使用 `power_angle_data`（rad）和 `frequency_data`（Hz），各有同前缀的 `_time` 与 `_component_keys`。文件属性 `analysis_scope` 标识量测范围，仅有母线电压时为 `monitored_bus_voltage_only`。归档至少需要一组量测，分析报告须匹配当前 `emt_runner`、计算方案和参数方案。

### save_analysis_result

必填 runner_id、cloudpss_model、fault、simulation、power_flow、artifacts；可选 timestamp=None、save_path=None、run_id=None。还须传入关键字 analysis_results（与暂态归档相同的报告列表），simulation 必须含 job_name、config_name，否则 ValueError。

power_flow 按 pre_fault/post_fault 组织，每阶段含 context、analysis、execution；artifacts 含 flow_url、emt_url 和可选 plots。只投影结论，不将输入字典整体写出。

返回内容与 `analysis_result.json` 一致，顶层含 `schema_version`（当前为 6）、`run_id`、`model`、`transient_analysis`、`static_analysis`，已知模型版本时写入 `model_revision`。

- `static_analysis` 含 `data_file`、`pre_fault` 和 `post_fault`。每阶段含 `job_name`、`config_name`、`result_id`、`status` 和 `checks`。异常项附 `message` 和相应证据，数据不足时可附 `data_issues`。损耗汇总完整时保留 `p_loss_mw`。孤岛或失负荷项只展开未通过或未评估的子项。
- `transient_analysis` 含 `job_name`、`config_name`、`result_id`、`fault`、`status`、`message`、`checks`、`data_file` 和 `plots`。`fault` 保留故障五元组及有序 `terminal_pins`，`checks` 按实际判据输出 `bus_voltage`、`angle`、`frequency`。
- 电压判据为 `failed` 时写入 `criterion` 和 `violations`。存在排除母线时附 `excluded_components` 和 `message`，包括 `passed` 或 `not_evaluated`。低电压事件的 `start_time_s`、`end_time_s` 为检查区间内的首末低压时刻，`recovery_time_s` 为恢复采样时刻，末帧仍低压时为 `null`。
- 频率越限记录 `time_s`、`frequency_hz` 和 `direction`。机间功角越限记录 `first_violation_time_s`、`last_violation_time_s`、`max_separation_deg` 和峰值时刻 `time_s`。
- 有接地故障且已知施加时刻时，归档为低电压事件附 `fault_relation`，为频率越限附 `first_before_fault` 和 `first_at_or_after_fault`，为功角越限附 `exceeded_before_fault` 和 `exceeded_at_or_after_fault`。
- 暂态状态优先取 `failed`。无失败且至少一项通过时取 `passed`，其余取 `not_evaluated`。

文件索引使用相对场景目录的路径。单场景保留静态和暂态各自的结论，批次索引的 overall_pass 汇总暂态布尔判据。场景脚本将摘要路径放入 saved_files.analysis_json。

## 7. 完整潮流数据与静态分析

两个提取方法读取指定潮流 runner 的完整结果，快照提取还校验本工具箱的提交记录。analyze_snapshot 使用快照中的完整表和日志，extract_power_flow_result 另提供故障前潮流的简化表。

### extract_power_flow_tables

参数 `runner: Any` 必填。返回独立副本：`bus_tables`、`branch_tables`、`logs`，保留完整列、HTML 标识和单位；同 key 的表取最后一次返回的内容，不同 key 的独立表全部保留，不消费日志游标。
没有可读取的 runner.result 时抛 ValueError；缺表及字段问题留给后续分析判断。不执行潮流、不写回、不缓存。

### extract_power_flow_snapshot

必填 `runner: Any`、`project: Model`、`flow_job_name: str`、`flow_config_name: str`。

| 关键字参数 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| scenario | str | baseline | baseline、current_model 或 post_contingency |
| outages | list[str] 或 None | None | 退出支路实例 key；故障后必须非空，基准/当前场景不允许退出支路 |
| shunt_convention | str 或 None | None | positive_consumption、positive_injection；省略时由分析推断 |

只读取本实例 run_project/run_power_flow 的当前潮流提交记录和对应结果，校验 runner 身份、project 对象及方案名称；不查询拓扑或元件定义，不重新执行潮流。
返回独立字典：`schema_version`、`context`、`bus_tables`、`branch_tables`、`logs`，指定时另含 `shunt_convention`。
context 包含 model_rid、model_name、saved_revision_hash、simulation_revision_hash、job_id、job_name、config_name、job、config、created_at、scenario、outages、contingency_order。
来源使用提交时记录，不受后续写回、编辑或 runner.args 修改影响；SDK 未提供实际任务参数时保留提交方案信息，simulation_revision_hash 可为 None。
没有本实例当前任务记录、模型或方案不匹配、场景或退出支路非法、并联约定非法时抛 ValueError。
故障后调用 `analyze_snapshot(..., baseline_snapshot=pre_fault_snapshot)`，传入完整的故障前快照。

### prepare_analysis_data

必填 `snapshot: dict[str, Any]`；关键字 `baseline_snapshot: dict[str, Any] | None = None`。
按列名解析母线表、支路表、场景和日志。故障前数据取自 baseline_snapshot。
返回 context、known_rows（按母线 key 索引）、branch_rows、branch_tables、outages、logs、issues、bus_issues、branch_issues、scenario_issues、baseline_rows、baseline_issues、baseline_logs、baseline_branch_tables、baseline_branch_rows、baseline_branch_issues。
故障前快照提供母线表、支路表和日志。缺失、重复或无效数据记入 issues。

### analyze_islands

必填 `data: dict[str, Any]`（prepare_analysis_data 的结果）。`zero_power_tolerance: float = 1e-6` 分别作为 MW/Mvar 的绝对判零容差。新增交流分区记为 needs_review。

返回 `(report, issues)`。完整 report 含 status、connectivity 和 load_loss。failed 优先，其次是 needs_review 或 not_evaluated（总体为 needs_review），其余为 passed。分区和失负荷证据各自保存在对应的子项中。

connectivity 含 status、message、pre_existing_partitions 和 splits。splits 每条含 before（原分区母线 key 列表）和 after（拆分后的各母线列表）。故障后有母线缺失时，额外记录 missing_bus_keys 和支路核对范围，按退出支路计算预计分区。故障后保留母线的支路须与故障前支路扣除声明退出元件的结果一致。缺故障前支路表时未评估。

`load_loss` 含 `status`、`message`、`comparison_performed`、`missing_loaded_buses`、`zeroed_loads`、`matched_isolation_bus_keys` 和 `quantification_status`。当前或基准数据校验有问题时优先返回 `needs_review` 并附 `reason`。否则，故障前有功或无功汇总需求大于判零容差、故障后母线缺失或负荷归零，且同一母线有新增明确隔离日志时，判为 `failed`。实际失供量为 `not_evaluated`。
missing_loaded_buses 记录 bus、pre_p_mw、pre_q_mvar。zeroed_loads 还记录 post_p_mw、post_q_mvar。原始求解日志存于潮流 HDF5 的 logs。
负荷使用母线 Pload/Qload 汇总，不能定位某个负荷元件或识别汇总掩盖的局部失负荷。非法容差抛 ValueError。

### analyze_voltage

参数 `data: dict[str, Any]` 必填。检查全部已有母线的 Vm/pu，静态合格闭区间为 STATIC_VOLTAGE_LIMITS；不根据疑似失负荷跳过母线。
返回 status、limits_pu、checked、violations、invalid、values。越限时 failed；无有效表、数值无效或表结构有问题且无明确越限时 needs_review。values 记录 bus、vm_pu、margin_pu；violations 另含 direction、violation_amount_pu。

### analyze_power_balance

必填 `bus_tables: list[dict[str, Any]]`、`branch_tables: list[dict[str, Any]]`（完整原始表）。关键字 `abs_tolerance: float = 0.5`（MW/Mvar）、`relative_tolerance: float = 0.001`、`shunt_convention: str | None = None`。
返回 `(report, issues)`，仅汇总全模型，不划分区域。

P/Q 残差 = 发电 − 负荷 ± 并联功率 − 支路两端流入功率之和；容差取绝对容差和相对容差乘全模型规模的较大值。
并联正值为消耗时减去，为注入时加上；未指定且存在非零并联功率时，用母线残差核实符号，不能唯一确认则 not_evaluated。
report 含 status、scope=whole_model、bus_count、branch_count、abs_tolerance、relative_tolerance、tolerance_basis、shunt_convention、shunt_convention_basis。
branch_count 统计支路结果行数，包含三绕组变压器各绕组的等值支路。
有效时另含 generation_p_mw、generation_q_mvar、load_p_mw、load_q_mvar、shunt_p_mw、shunt_q_mvar、branch_net_p_mw、branch_net_q_mvar、delta_p_mw、delta_q_mvar、tolerance_p_mw、tolerance_q_mvar、p_ok、q_ok；数据问题附 reason。
有功或无功不平衡时 failed；数据不足时 not_evaluated。空支路列表按无支路计算，不能证明平台没有遗漏结果。非法容差或并联约定抛 ValueError。

### analyze_losses

必填 `usable_branches: list[dict[str, Any]]`（按规范化列名解析并校验端点和功率的支路行）、`balance: dict[str, Any]`（全模型平衡报告）。关键字 `negative_loss_tolerance: float = 1e-6`。
返回 `(report, issues)`，含 status、negative_branches、negative_loss_tolerance、branches、aggregation_complete；汇总完整时另含 p_loss_mw、q_net_consumption_mvar。
negative_branches 列出存在负有功损耗的元件 key。branches 每条等值支路单独记录，含 branch、frombus、tobus、p_loss_mw、q_net_consumption_mvar。
Pij+Pji 为有功损耗，Qij+Qji 为净无功消耗（可为负），并核对可选 Ploss/Qloss 列。负有功损耗导致 failed；字段不一致为 needs_review；汇总不完整为 not_evaluated。
单独调用时由调用方保证输入行和阈值有效；analyze_snapshot 统一完成校验。

### analyze_convergence

参数 `logs: dict[str, Any]` 必填，使用 prepare_analysis_data 返回的日志诊断。
返回 status、solved、basis、errors、warnings；有 Power flow case solved 标志且无错误时 passed，否则 needs_review。

### analyze_snapshot

必填 `snapshot: dict[str, Any]`。关键字参数包括 `baseline_snapshot: dict[str, Any] | None = None`、`zero_power_tolerance: float = 1e-6`、`abs_tolerance: float = 0.5`、`relative_tolerance: float = 0.001`、`negative_loss_tolerance: float = 1e-6`。
组织数据、收敛检查、疑似孤岛/失负荷、电压、全模型功率平衡和损耗检查；不改输入、不访问 CloudPSS。
故障后分区比较和失负荷筛查使用完整的 baseline_snapshot。
返回 schema_version、context、analysis_scope、conclusion_scope、status、executed_checks_pass、not_evaluated、data_check、convergence_check、voltage_check、island_check、balance_check、loss_check。
明确失败优先。数据不足或存在未评估检查时为 needs_review，其余情况为 passed。以上三种状态的 executed_checks_pass 分别为 False、None、True。
not_evaluated 列出 line_overload、transformer_overload、generator_pq_limits、dynamic_stability、exact_island_topology、lost_load_quantification。
无效阈值或并联约定抛 ValueError。本报告对应当前潮流阶段的静态结论。
