# 短路电流越限筛查

筛查读取已完成短路分析生成的 `analysis_result.json`。可以传入一份结果，也可以重复指定 `--result`，用同一套规则筛查多个工况。只需要 Python 标准库。

```text
python -B scripts/analyze.py screen --result case-a/analysis_result.json --result case-b/analysis_result.json --rules rules.json --output-dir screening-run
```

输出目录应为新目录。脚本生成 `screening.csv` 和 `screening.json`，逐条记录模型、任务 ID、故障及通道、指标、时间窗、数值、单位、限值来源和原始 JSON 字段路径。越限量是实测值与触碰边界的差的绝对值。若规则排除边界，恰等于边界也会标记越限，越限量为零。

## 规则配置

默认子窗从声明的故障起止时刻向内裁剪，再取落入的样点。相同显式子窗应得到相同指标。通道中的 `steady_fault_requested_window_s` 与结果分析窗不一致时返回 `analysis_window_conflict`。旧结果缺少此证据时只按已记录的指标筛查；临界样点可能受旧版裁剪影响，需要时用原波形重新分析。嵌入回执与顶层任务 ID 不一致时返回 `task_identity_conflict`。热积分、设备校核及标准计算口径见[指标与标准](metrics-and-standards.md)。

筛查限于分析文件里的测点。若要覆盖全部直接电流来源，分析时选 `channels.mode=all_declared`。全通道筛查遇到跳过的来源会追加 `incomplete_channel_coverage`，请逐项说明缺失范围。故障子窗样点不足时，仅该子窗的指标返回 `insufficient_samples`。

有效值和绝对峰值的上下限均须为非负有限数，零有效。筛查只判断指定指标与限值的数值关系。校核断路器开断能力时，需另外确认开断时刻、电流分量和适用标准，不能用故障窗总 RMS 直接给出设备合格结论。

如果结果提供采样边界，首尾样点应按时间递增且落在分析窗内，允许 1 纳秒的浮点误差。边界残缺或越出分析窗时，该项无法判定。旧结果缺少两端记录时沿用分析窗，实际采样范围未知。

使用 `all_channels: true` 时，若 `summary.channel_count` 与通道列表总数不符或通道记录残缺，报告会保留可用测点的判定，并额外记录一条 `undetermined`（`channel_count_mismatch` 或 `invalid_channel_record`）。这条记录表示覆盖范围不确定，不能据此宣称所有通道均合格。摘要缺少总数时，结论仅覆盖文件中列出的匹配通道。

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
- 相别需用模型或量测绑定证据确认，再填写相应的实际通道名。`fault_phases` 描述故障涉及的相别，通道后缀的含义由量测绑定决定。
- `metric` 取 `fault_rms_current`、`fault_peak_current`、`steady_fault_rms_current`、`steady_fault_peak_current`、`prefault_rms_current` 和 `postfault_rms_current`。可用 `window: [起点秒, 终点秒]` 核对指标的分析窗。省略时采用对应指标在结果里记录的分析窗。`window_s` 记录结果中的分析窗。故障窗及稳态子窗有样点边界时，另用 `actual_sample_window_s` 记录实际统计的首尾样点。
- 单位按通道记录的归一化单位精确匹配，阈值应使用同一单位。现有 EMT 采样指标的工程适用范围见[指标与标准](metrics-and-standards.md)。

输出状态为 `within_limits`（满足）、`above_limit`（越上限）、`below_limit`（越下限）和 `undetermined`（无法判定）。缺结果、缺阈值、测点有歧义、窗口或单位不匹配时，明细保留相应原因，批次中的其他条目继续判定。脚本成功生成报告时返回零，是否有越限看报告的 `counts` 和 `rows`。
