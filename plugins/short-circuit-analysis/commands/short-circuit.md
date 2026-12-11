---
description: 使用 short-circuit-analysis 技能做短路计算、指标解读与电流越限筛查
argument-hint: [模型RID或EMT任务目录或分析结果文件]
---

使用 short-circuit-analysis 技能完成以下任务：$ARGUMENTS

按该技能 SKILL.md 的流程执行：解读或继续读取已有 CloudPSS EMT 任务，计算单相/两相/三相短路指标，并核对分析产物一致性（task_id、selection、revision_hash）。

用户要求按限值筛查时，使用该技能的筛查入口读取 `analysis_result.json` 和限值规则，交付可追溯的判定明细。
