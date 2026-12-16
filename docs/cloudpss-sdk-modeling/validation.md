# 辅助建模升级验证记录

基线为 sdk-modeling-single-skill 的 18a0a5c。现场历史导出含 55 次智能体工具调用，曾出现 mirascript 0.1.103 和 websocket-client 1.9.0 在内网镜像无法取得。该记录来自早于本基线的版本，用于复测场景。

## 本地验证

在 Windows、CPython 3.12 的独立环境中，从两个 Skill 的发布 ZIP 解压后安装随包 wheel，联合解析两个 requirements.txt，分别指定以下版本。测试使用真实 SDK 类型，本地样例和模拟远端响应。

| 检查 | 5.0.7 / 0.1.100 / 1.9.2 | 5.0.10 / 0.1.103 / 1.9.0 |
| --- | --- | --- |
| verify_runtime.py 查询、预览、新增与修改 | 通过 | 通过 |
| verify_migration.py 模板、方案、拓扑与创建回读 | 通过 | 通过 |
| verify_connections.py 7 项 | 通过 | 通过 |
| verify_recovery.py 17 项 | 通过 | 通过 |
| verify_current_channels.py 6 项 | 通过 | 通过 |

两个 ZIP 均通过 CRC 和 Skill 结构检查。覆盖登录切站、内存改参、站点隔离、动态引脚、保存前冲突、模拟创建及回读、提交后查询超时、缺失和错名波形、离线归档指标、短路交接上下文裁剪。官方 Checker 使用空白工厂模型执行表达式和连接检查。短路交接验证模拟 EMT 和报告生成，检查恢复文件及传给报告生成器的摘要。

## 待现场复测

当前进程没有 SimBot 测试服务配置。尚缺 HNDKY 沙箱访问、授权测试模型和站点切换条件。未对真实工程执行保存或仿真。尚无新版本真实智能体的耗时、工具次数、网络日志和工程数值。由部署环境按 deployment.md 复测并记录结果。不同 SDK 与 mirascript 的交叉组合未验证。
