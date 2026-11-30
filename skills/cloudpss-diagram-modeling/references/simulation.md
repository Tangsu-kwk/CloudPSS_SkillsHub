# 已有结果、指定方案运行与批量工况

依赖和鉴权见[环境、依赖与鉴权](sdk-workflow.md#环境依赖与鉴权)。已知任务身份时直接读结果。新任务按实际参数方案和计算方案准备，结果读取、保存项目与提交计算分别按用户意图执行。

- 已有任务的结果与指标：`scripts/result_metrics.py --job-id <ID> --metrics <定义.json> --out <目录>`。产物为 `result.json`、`metrics.csv`、`waveforms/<通道>.csv`。任务未成功、结果流未正常结束或未取得结果时只出诊断，指标表仅保留表头，不把该次读取计为成功。通道绑定按测点核对，缺失时该行留空并说明缺项；判据由用户给出，未给时结论为「未判定」。
- 指定方案单次运行：`scripts/run_selected.py --rid <RID> --config <名称> --job <名称> --out <目录>`。方案名无法唯一匹配时在提交前返回候选或不存在原因，不发出任何写请求；提交前核对适用的预检与官方检查，按图交付时另核对布局报告，回执记录方案名与索引、`revision_hash`、提交参数摘要和 `jobId`。
- 批量工况：`scripts/batch_run.py`，逐项调用 `ScenarioSet.build()`，失败按工况隔离并记录字段与原因；每个工况提交前执行适用的预检与检查，`batch_manifest.json` 逐项落盘，已有 `jobId` 只查询终态，提交结果不明标「待核对」且不自动重提。
- 方案列表：`scripts/scenario_select.py --rid <RID> --list`，读取参数方案与计算方案的名称和索引。已有工作副本时，导出当前 SDK Model 的完整文档，以 `--document <模型.json>` 代替 `--rid` 列方案和提交单次运行。编辑后接着运行时用通过回读核对的修改后文档，核对提交回执的 `revision_hash` 与关键参数。

指标定义为 `{"metrics":[{"name":"指标名","channel":"原通道名","quantity":"peak_abs 或 rms","window":{"start":0,"end":1}}]}`。全程可省略 `window`。同名通道需给出 `plot`。单位沿用来源；明确授权换算时记录目标 `unit`、`unit_basis: "声明换算"` 和 `scale`。使用同一任务的 SDK 归档时传 `--records <SDK归档>`；只读取归档、不连接服务时同时传 `--offline`。

批量调用传 `--rid <RID> --config <名称> --job <名称> --spec <工况.json> --out <目录>`。清单格式为 `{"scenarios":[{"name":"工况名","patches":{"实际实例ID":{"参数键":数值}}}]}`。续跑同批使用原清单和 `--resume`，先回读已有任务。批量入口以所给 RID 为基线。若要基于未保存的编辑做批量计算，可将编辑明确纳入各工况补丁（能由参数补丁表示时），或使用已获授权保存并且回读核对通过的工作副本 RID。批量入口无法表达的拓扑改动需要后者。
