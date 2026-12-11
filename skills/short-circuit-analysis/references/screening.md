# 短路电流越限筛查

筛查读取已完成短路分析生成的 `analysis_result.json`。可以传入一份结果，也可以重复指定 `--result`，用同一套规则筛查多个工况。只需要 Python 标准库。

```text
python -B scripts/analyze.py screen --result case-a/analysis_result.json --result case-b/analysis_result.json --rules rules.json --output-dir screening-run
```

输出目录应为新目录。脚本生成 `screening.csv` 和 `screening.json`，逐条记录模型、任务 ID、故障及通道、指标、时间窗、数值、单位、限值来源和原始 JSON 字段路径。越限量是实测值与触碰边界的差的绝对值。若规则排除边界，恰等于边界也会标记越限，越限量为零。

## 规则配置

```json
{
  "rules": [
    {
      "id": "branch-current-rms",
      "metric": "fault_rms_current",
      "channel": "Ifabc:0",
      "unit": "kA",
      "max": 0.9,
      "max_inclusive": true,
      "limit_source": "IEEE3 冒烟测试演示限值"
    }
  ]
}
```

- 每条规则提供唯一 `id`、`metric`、`unit`、`limit_source` 及至少一个限值 `min` 或 `max`。边界默认包含，可将 `min_inclusive` 或 `max_inclusive` 设为 `false`。
- 可选 `model_rid`、`task_id`、`fault_id`、`fault_bus` 用于核对结果身份。用 `channel`、`component_id`、`plot_index` 定位记录。多个条件同时提供时要求都匹配。每条规则会对每份结果留下判定，身份不匹配时记录 `result_selector_mismatch`。单通道结果可省略通道选择。要逐条筛查同一规则匹配的所有电流通道，显式设置 `all_channels: true`。
- 相别需用模型或量测绑定证据确认，再填写相应的实际通道名。`fault_phases` 描述故障涉及的相别，通道后缀的含义由量测绑定决                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  、fault_peak_current、steady_fault_rms_current、steady_fault_peak_current、prefault_rms_current 和 postfault_rms_current。可用 window: [起点秒, 终点秒] 核对指标的分析窗。省略时采用对应指标在结果里记录的分析窗。window_s 记录结果中的分析窗。故障窗及稳态子窗有样点边界时，另用 actual_sample_window_s 记录实际统计的首尾样点。
- 单位按通道记录的归一化单位精确匹配，阈值应使用同一单位。现有 EMT 采样指标的工程适用范围见[指标与标准](metrics-and-standards.md)。

输出状态为 `within_limits`（满足）、`above_limit`（越上限）、`below_limit`（越下限）和 `undetermined`（无法判定）。缺结果、缺阈值、测点有歧义、窗口或单位不匹配时，明细保留相应原因，批次中的其他条目继续判定。脚本成功生成报告时返回零，是否有越限看报告的 `counts` 和 `rows`。
