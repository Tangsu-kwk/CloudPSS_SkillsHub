# SimBot 辅助建模部署与验收

普通部署使用 agent-prompt.md，HNDKY 使用 agent-prompt-offline.md。两者挂载相同的 cloudpss-diagram-modeling。离线沙箱在网络层限制外网出口，提供获准的内网 CloudPSS 服务。SimBot 每次启动进程时成对注入 CLOUDPSS_LOGIN_URL 和 CLOUDPSS_LOGIN_TOKEN，URL 使用站点根地址。切换登录后启动新进程。缺少这两个宿主标记时，独立脚本会遵循 SDK 自身配置及默认站点。

## 镜像构建

使用 Python 3.12+。默认现场组合为 cloudpss 5.0.7、mirascript 0.1.100、websocket-client 1.9.2。另一组回归环境为 5.0.10、0.1.103、1.9.0。两组使用 py-ubjson 0.16.1。版本范围只约束安装，运行时仅针对已知版本应用兼容处理。独立包的约束不能表达跨包配对，部署时务必同时指定一组。assets/sdk/requirements-tested.txt 记录现场直接依赖，包含可选绘图包。

在 Skill 根目录，可由部署人员执行 `python scripts/setup_sdk.py --venv PATH` 创建默认组合。已有预装镜像使用现有解释器。安装另一组合时使用 --compatible-versions 并通过 PIP_CONSTRAINT 指定组合。完全离线安装需事先提供匹配平台的所有依赖及传递依赖，设置 PIP_NO_INDEX=1 和 PIP_FIND_LINKS 指向 wheel 目录。内网镜像部署只使用指定 PIP_INDEX_URL，禁用额外索引。自定义图形和历史迁移需要本机 Node.js 18+。图片导出另需可选绘图依赖和本地浏览器。

从仓库根目录重建工具包可执行 `python scripts/build_modeling_wheel.py PATH_TO_EXTENSION`。源目录为 cloudpss-sdk-modeling-extension-v1，原始 pyproject.toml 版本 0.1.0，构建工具为 uv。构建在临时目录应用版本声明与端口处理改动，并更新随包 wheel 和 SHA256。

## 发布验收

在建模 Skill 目录使用实际解释器执行以下命令。仅用于部署验证或异常诊断。

```text
python -B scripts/model_pipeline.py doctor --verbose --check-capabilities
python -B scripts/verify_runtime.py
python -B scripts/verify_migration.py
python -B scripts/verify_connections.py
python -B scripts/verify_recovery.py
python -B ../short-circuit-analysis/scripts/verify_current_channels.py
```

正常用户任务直接走业务入口。覆盖项目必须同时给出 --overwrite 和 --baseline 原始文档。版本不符仅作为详细诊断。单次运行使用独立输出目录，先查已有回执。内存交接要求在同一进程加载两个已授权入口，单独挂载建模插件只能执行建模、运行与量测准备。短路分析仍会生成结果、故障摘要及回执。禁止保留全部工程信息时跳过文件型结果入口。

现场复测使用 evals/evals.json 和原短路请求。统计首次读取模型前工具调用及耗时、安装及枚举凭据次数、公网请求、重复提交、任务终态、故障窗和波形指标。普通及离线部署分别验证登录和切站，离线部署由出口日志核对公网请求为零。使用指定测试项目及已授权测试账号验证覆盖冲突和超时恢复。
