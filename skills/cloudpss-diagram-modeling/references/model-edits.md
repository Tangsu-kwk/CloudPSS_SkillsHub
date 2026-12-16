# 既有模型查询与修改

禁止生成模型文件或需要恢复时先读[受限会话](controlled-session.md)。覆盖原项目必须提供编辑前的完整基线，见[保存与恢复](save-and-recovery.md)。

供“查询与修改既有模型”入口使用。工作对象是调用者持有的 SDK `Model`（会话工作副本）；所有写操作落在副本上，核对后接纳。按 [环境、依赖与鉴权](sdk-workflow.md#环境依赖与鉴权) 检查运行环境，再 [加载随包 SDK](sdk-workflow.md#直接调用-sdk-与能力边界)。从当前会话工作副本继续；已有本地文档时用 `diagram_aux.model_from_document(document)` 加载；已知项目 RID 时用 `project_session.open_project(rid)` 只读打开。

## 定位与查询

| 动作 | SDK 入口与核对依据 |
| --- | --- |
| 列画布 | `diagram_reads.list_diagram_canvases(model)`；画布 key 取实际返回值，不按显示名或顺序推断 |
| 找元件 | `diagram_batch.find_diagram_components(model, canvases=…, definitions=…, labels=…, args=…)`；筛选按精确匹配，可先不传条件列候选，再按接线或参数确认 |
| 读实例 | `component_args.get_diagram_components(model, ids)` 取公开九字段；`component_args.get_diagram_components_args(model, ids)` 取存储形式参数 |
| 查接线 | `diagram_batch.find_diagram_edges(model, terminals=[{"cell": cid}])`，需要时再传 `port`；沿边读另一端的实例、端口与定义。`diagram_batch.connected_diagram_components(model, ids, min_depth=…, max_depth=…)` 取相邻对象。命名连接同时核对两端 `pins`、信号类型与作用域 |
| 解析定义 | 云端用 `component_model.get_component_model(rid)` 作为 `resolve`；已有定义缓存时用本地解析函数给写接口与接线接口共用，缺项时指出缺少哪个 RID |

字段语义来自元件定义的 `parameters[].items[]`：按 key 读取含义、类型、单位与启用条件；实例省略或取空值时核对定义默认值；表达式保留源文本。遇到 `$变量名` 核对当前参数方案与画布变量作用域；复杂表达式求不出可靠有效值时返回原式和缺失依据。额定有功、控制给定与潮流结果按用户问的量分别取证，不把其中之一当作另一个。

## 修改参数

`scripts/stage_parameter_edits.py` 的 `stage_parameter_edits(model, patches, definition_resolver=resolve)` 在一次性副本上逐项写入，返回 `(candidate, receipt)`；成功为 `status=staged`。任一失败返回 `None` 与 `PARAMETER_EDIT_REJECTED` 回执（`patch_index`、`cell`、`field`、`error_type`、`message`、`hint`），整组不接纳。底层写入使用 `component_args.update_diagram_components_args(model, ids, args, definition_resolver=…)`。

- 把给定值换算到定义单位，并按定义核对启用条件、上下界与区间开闭。
- 实例引用共享变量时改成常量会解除该实例在各方案中的绑定；用户目标可能是调整整个工况时先说明两种作用范围。
- 相同有效值且用户只要求调整数值时保留原存储形式。
- 更新前记录原字段与模型状态；回读后核对目标外字段与方案，确认差异符合请求再令 `model = candidate`。
- SDK 写接口处理字段类型；工程范围、单位与表达式含义仍须依定义核对。
- 只改标签或引脚信号绑定分别用 `diagram_batch.update_diagram_cells(model, ids, label=…)` 与 `diagram_batch.update_diagram_components_pins(model, ids, pins)`，改完回读。

## 增删与改接

| 动作 | SDK 入口与核对依据 |
| --- | --- |
| 添加元件 | `diagram_edit.add_diagram_component(candidate, definition, position, canvas, args, pins, definition_resolver=resolve)`；位置形如 `{"x": x, "y": y}`；记录返回实例 ID，并回读定义、画布与参数 |
| 连接端口 | `diagram_edit.add_diagram_edge(candidate, source, target, definition_resolver=resolve)`，端点形如 `{"cell": cid, "port": pin_key}`；核对定义中的电气或信号类型、方向与维度。动态端口按当前实例参数确认后用 `add_dynamic_diagram_edge` |
| 改接已有边 | 先用 `diagram_edit.get_diagram_edges(model, [edge_id])` 读原始两端，再 `diagram_batch.update_diagram_edges(candidate, [edge_id], target=new_terminal, definition_resolver=resolve)`（改源端传 `source`）；回读改动端与保留端 |
| 删除对象 | `diagram_edit.delete_diagram_cells(candidate, ids)` 递归删除指向被删对象的关联边；查看回执并复查被删对象、受影响端点与保留支路。 随包 SDK 的 JSON 回读可能保留空值记录；按有效元件和边确认删除，再核对未涉及的存储字段。只断一根线时传该边 ID；命名引脚建立的连接应定位并修改相应绑定，而非只删图形线 |

一次添加并接线可在同一副本连续完成，用实际返回的 ID 组装后续调用；只在这些动作与回读都成功后接纳该副本。

## 参数方案

`configs.list_configs(model)` 列方案，`configs.get_config(model, index)` 读所选方案（省略 index 用当前方案）；字段定义在模型的 `revision.parameters`。修改共享字段前，查看哪些元件参数、表达式或画布变量引用它，列出已确认的使用者并说明未能解析的引用；作用域明确后在副本上 `configs.update_config(candidate, index, {key: value})` 并再次 `get_config` 读回。

## 隔离与失败

副本隔离用 `diagram_aux.model_from_document(model.toJSON())` 之类的独立内存副本，不用浅拷贝，也不依赖返回对象与原模型共享引用。写操作失败时保留上一个副本，说明哪些改动未确认；不通过补造默认值、删除差异字段或全局替换字符串让比对通过。独立副本与本地版本不等于前端撤销历史；`undo`／`redo`／历史记录与检查点恢复当前未实现，不要宣称可回退。

## 保存与读回

用户要求保存时，按 [保存、计算、恢复](sdk-workflow.md#本地检查后保存计算恢复) 的 SDK 保存路径执行。保存到新 RID 前只读检查占用，覆盖按用户授权执行。保存返回 RID 后，用该 RID 打开刚保存的版本，对照工作副本核对目标字段、接线、方案与必要元数据。

使用 `project_task.py save` 时，`saved` 表示已取得保存 RID，`saved_and_read_back` 表示已加载读回文档。验收还需结合退出状态、检查报告，比较 `submitted_model.json` 与 `model.json`，核对预期变化和实际缺项后才报告读回验证通过。写入结果不确定时先只读核对目标 RID。
