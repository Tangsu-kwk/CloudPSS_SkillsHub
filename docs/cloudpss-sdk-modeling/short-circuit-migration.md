# 短路分析集成后迁移清单（待执行）

2026-12-16。目标为包含 85dfdab（已含 d4436ab）和 13f99a3 的短路分析集成版。以新集成版为基准，保留标准模块、证据判断、多测点和精确时间端点逻辑。先确认集成提交，再逐函数迁移。分工见 [skill-boundary.md](skill-boundary.md)。

## 先处理新版本的额外冲突

两条目标线都要求首次云端调用运行 doctor。scripts/analyze.py 的 doctor 使用 line.strip().split("==") 拆包名和版本。换成范围声明后会触发解包错误。先同步修改该函数、SKILL.md、references/cloudpss-analysis.md、智能体提示词及插件入口。正常任务直接执行业务。显式诊断按包名读取已装版本，缺少必要模块才报告阻塞，详细模式列差异。保留标准库即可运行的离线筛查和知识入口，避免顶层导入云端 SDK。

## 来源与迁移顺序

原始变更可从仓库根目录重建，命令为 `git diff --binary --output=short-circuit-compat-reference.patch 4ce120f^ e61cf96 -- skills/short-circuit-analysis`。该范围含 4ce120f、18a0a5c 和 e61cf96，涉及六个文件。补丁仅供审查，直接用旧目录覆盖会丢失新功能。

- [ ] requirements.txt 与建模包共同解析。现场组合 cloudpss 5.0.7、mirascript 0.1.100、websocket-client 1.9.2。另一组 5.0.10、0.1.103、1.9.0。py-ubjson 0.16.1。以 e61cf96 的范围为参考，部署约束指定完整组合，交叉组合未验证。
- [ ] scripts/short_circuit/runtime.py 的 configure_endpoint 和 _configure_cloudpss_auth 成对使用当前 LOGIN_URL 和 LOGIN_TOKEN，覆盖旧 SDK 地址和凭据，缺半组停止。独立环境保留原有配置。检查普通、离线和续读入口。
- [ ] runtime.py 的 load_prepared_workspace、validate_binding、analyze_model_from_source 接收文件或同进程 memory_handoff。核对站点、RID、摘要、修订、方案和量测。保留新版 primary、all_declared、explicit 及 skipped 信息。禁止模型落盘时裁剪 analysis-context.json 和 model_parameters.json 中的完整模型与元件集合。
- [ ] runtime.py 的 _read_channel、_find_trace 和所有 getPlotChannelData 调用核对实际名称、重复绑定、有限性与时间轴。保留 13f99a3 对精确十进制取窗端点的修复及不同口径的拒判规则。
- [ ] scripts/short_circuit/task_recovery.py 在取结果前核对回执站点、任务身份和修订。旧回执缺站点时核对来源。提交不确定时先查任务。
- [ ] scripts/verify_current_channels.py 保留现有测试并补充错名曲线、登录切换、内存交接和归档裁剪。同步补上新 doctor 对范围依赖与缺包的测试。

## 完成条件

在两套环境分别验证安装、直接业务调用、显式 doctor、缺包及离线筛查。验证公网切内网、旧凭据残留、已有 jobId 零重提、跨站拒绝、同一故障只提交一次。对照原计划复跑 29 项自动化、39 题三轮盲测、历史波形和 SimBot 33 题黄金集，保留原 69.7% 基线，记录测试集版本、实际提交、失败项与工具调用。以上项目均为待集成验收项。
