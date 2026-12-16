# 保存和恢复

先检查目标路径、旧值、类型、新值、单位和方案覆盖。拒绝重复请求与目标外变更，已符合目标的字段跳过，第三种值按冲突处理。工作区 save_new 只创建新 RID。

project_task.py save 创建副本时使用空闲目标。明确授权覆盖时同时提供 `--overwrite --baseline ORIGINAL.json`，ORIGINAL.json 必须是当前站点该目标编辑前独立读取的完整文档。对比包括方案和修订。使用原始不可变基线，禁止临时把最新远端当作旧基线。写前复核仍有并发窗口。保存后核对 receipt.json 的 readback_verified、changed_paths、metadata_changes 和项目检查，核实标签、自动图形和其他平台规范化差异。

遇到 save_started、submitting、unknown 或通讯中断，先读取目标和任务列表。已有 job_id 使用 collect 或结果读取入口。单次 run_selected.py 保留最初提交记录，批量使用原目录 --resume。旧回执缺站点时先核对原任务来源。无法判定时保留不确定状态，禁止直接重复提交或更换目标。
