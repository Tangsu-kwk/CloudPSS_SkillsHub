# 受限模型和长任务

先核对站点、完整 RID、允许修改的字段、保存目标及计算权限。仅查询时使用只读操作。范围内复用已有授权，用户最新要求优先。换站、换项目或账号后重新核对授权。

## 仅在内存操作

在允许处理该模型的沙箱中，使用同一个 Python 进程并将 Skill 的 scripts 目录加入模块路径。以下示例假定目标、请求与允许字段已经从本轮授权中确定。

```python
from memory_session import MemorySession

session = MemorySession(rid)
before = session.inspect()
allowed = [("revision", "implements", "diagram", "cells", cid, "args", field)]
request = {"operation": "update_parameters", "component": cid,
           "values": {field: value}, "units": {field: unit}}
preview = session.preview(request, allowed=allowed)
if preview["status"] == "preview_required":
    # 核对 changes 和 paths，满足当前授权及预览要求后执行
    session.apply(preview["preview_id"])
```

允许路径使用独立授权清单，精确到字段。新增、删除和连线涉及的路径须先核对范围。检查用 session.validate()，有计算授权时用 session.run(config_index, job_index)。保存副本用 session.save(new_rid)，获准覆盖原项目时用 session.save(rid, overwrite=True)。同一会话同一内容及方案复用已有 jobId。

跳过工作区、模型文件、预览文件、完整日志及导出。只输出必要的字段摘要。SDK 工具代码会解包到临时缓存。若限制涉及任何本地文件或数据离开服务器，先核对沙箱与平台能力。进程结束后未保存的内存修改会丢失，重新抓取并核对基线后仅重放仍需修改的授权项。

## 恢复

允许保留工作区摘要时运行 `python -B scripts/task_state.py WORK --update SUMMARY.json`，读取用 `python -B scripts/task_state.py WORK`。摘要字段为字符串，可选 objective、permissions、restrictions、completed、ruled_out、pending、job_id、acceptance、next_step、saved_rid。仅写非秘密摘要，禁止写入令牌、配置全文或模型。版本变化时先核对差异并更新 pending。任务记录只帮助恢复上下文，授权以用户实际指令为准。

在接受修改、保存、提交和排除假设后更新摘要。禁止保留摘要时仅在获准会话中跟踪。恢复时对照远端 RID、站点、工作版本、提交回执与已有任务，核对已生效、待改及冲突项。
