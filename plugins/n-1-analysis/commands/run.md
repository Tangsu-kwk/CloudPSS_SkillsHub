---
description: Run or interpret CloudPSS N-1 analysis and generate interactive HTML reports
argument-hint: "[Model RID, result RID, or local results and request]"
---

Request: $ARGUMENTS

- For analysis or interpretation, use `n-1-analysis`. Honor explanation-only, script-only, and static-only requests.
- When the user also requests an HTML report, run `generate-simulation-report` after `n-1-analysis`. Pass the original request, analysis findings, and available result files from this run or batch. Identify failed or unevaluated cases in the report.
- For an HTML report from existing results only, use `generate-simulation-report` directly with the supplied result RID or local files. Do not start a new simulation.
