---
name: cloudpss-diagram-modeling
description: CloudPSS 通用建模。根据电路图和参数表新建 CloudPSS 模型并做潮流或电磁暂态验证。也用于查看或修改既有模型的元件、接线、参数和参数方案，按指定方案运行单次或批量工况，以及按 jobId 读取仿真结果和提取指标。支持准备短路工况、配置 EMT 电流量测并导出分析交接。
---

# CloudPSS 通用建模

从图纸创建模型，或在当前 SDK 工作副本、项目 RID、本地模型文档上继续工作。用户描述目标，按本轮请求选择下表的入口。同一请求包含多项操作时按依赖顺序执行，并在各步使用正确的模型版本。

| 用户任务 | 使用入口 |
| --- | --- |
| 根据主电路图、控制图或参数表从空白建模，按要求验证 | 读 [从图纸和参数表建模](references/diagram-build.md)，按材料、连接计划、构建、项目级检查及适用的数值验证推进。 |
| 查看或修改既有模型的元件、接线、参数，或修改参数方案 | 读 [既有模型查询与修改](references/model-edits.md)，确定工作模型，定位对象及字段，按请求查询或编辑。此入口可直接处理无图请求。跨轮继续时，对工作区 CLI 支持的操作，使用 [会话工作区](references/workspace.md) 保存工作版本。 |
| 准备短路工况、调整故障相别和时序、配置 EMT 电流或导出短路模型 | 读 [短路工况的模型准备](references/short-circuit-preparation.md)。使用同一个工作区执行预览、确认和回读，输出模型文件及交接文件供短路分析 Skill 使用。 |
| 列方案、按方案提交单次计算、跑批量工况 | 读 [仿真执行指引](references/simulation.md)，核对实际版本、参数方案和计算方案。 |
| 按 jobId 或已有归档读取波形、提取指标 | 读 [仿真执行指引](references/simulation.md) 的结果读取说明，沿用已有任务身份。 |

## 运行环境

- 首次执行脚本或切换解释器后，用实际运行任务的 Python 在 Skill 根目录执行 `python -B scripts/model_pipeline.py doctor`。本分支要求 Python 3.12+、`cloudpss==5.0.7` 和 `mirascript==0.1.100`。以检查结果中的 `python`、`dependencies` 和 `issues` 核对环境。
- 若依赖缺失或版本不符，按[环境、依赖与鉴权](references/sdk-workflow.md#环境依赖与鉴权)准备独立环境。使用内网镜像时，按部署配置为安装进程设置 `PIP_INDEX_URL` 和 `PIP_TRUSTED_HOST`，禁用额外索引，清除 `PIP_NO_INDEX`。仅在已有完整本地依赖目录时设置 `PIP_NO_INDEX=1` 和 `PIP_FIND_LINKS`。执行 `python scripts/setup_sdk.py --venv <环境目录>`，再用新解释器复查。
- SimBot 仅注入 `CLOUDPSS_LOGIN_URL` 和 `CLOUDPSS_LOGIN_TOKEN` 时，入口自动将服务根地址和凭据映射到 `CLOUDPSS_API_URL` 和 `CLOUDPSS_TOKEN`。已有 SDK 配置优先。登录页路径不能直接作为服务根地址，两个地址来源冲突时停止并核实。禁止打印凭据或将其拼入命令行。
- 使用随包脚本。建模入口和官方校验子进程会自动加载 `scripts/cloudpss_compat.py`，补齐 5.0.7 的表达式变量读取和元件 `context`、`style` 空值处理。直接导入随包 `auto_modeling` 前，先在同一进程调用 `sdk_bootstrap.activate()`。
- 首次访问云端前，使用同一解释器执行 `python -B scripts/model_pipeline.py doctor --check-auth`，检查宿主提供的凭据是否已配置。服务端鉴权结果以实际请求为准。

## 共用约定

- 首次整体构建后做项目级检查，按图交付时核对图面布局。提交前核对实际使用的模型和方案。物理行为以约定工况下的数值证据验收。
- 查询只做读取。编辑在独立副本上执行，核对目标变化、接线、方案及目标外字段后接纳为当前工作副本。连续轮次沿用这份副本，跨进程用完整本地模型文档恢复。副本无法恢复时说明受影响的改动，重新确定工作起点。
- 按当前请求及其授权范围保存或提交计算。改完接着单次运行时，用已核对的修改后文档传给运行入口。分别记录源模型 RID、已经保存并回读的 RID 和计算任务 jobId。

- 同一短路任务的查询与编辑沿用工作区 CLI 的当前版本。图纸新建的模型可用工作区的 open --document 导入，接着完成故障设置及量测交接。
