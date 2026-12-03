# Skill 入库审查

PR 提到 `skills/extensions` 后，GitHub Actions 自动检查变更的 Skill。维护者添加 `openhands-review` 标签可追加内容审查。带标签的 PR 推送新提交后会重新审查。每次运行在 Actions 中上传 JSON 记录，包含审查的 head SHA。

默认通过 OpenHands SDK 使用 GitHub Models GPT-4.1。使用自有模型时，在仓库的 Actions Secrets 配置 `SKILL_REVIEW_API_KEY`，在 Actions Variables 配置 `SKILL_REVIEW_MODEL`（例如 `openai/<model>`）及可选的 `SKILL_REVIEW_BASE_URL`。配置的模型服务需能够从 GitHub runner 访问，并接收待审的 Skill 源码。结构检查独立运行。模型不可用或输出校验失败时，内容审查步骤失败并留下待补证据结果。

候选文件从 Git 对象读取。流水线使用目标分支的规则和脚本，候选脚本、依赖和 wheel 留待单独验收。维护者根据报告和 PR 附带的用例结果决定是否入库。

Reviewer 的任务说明见 [审查提示词](../scripts/skill_review_prompt.txt)。

## 短路电流试点验收

| 用例 | 核对的证据 |
| --- | --- |
| 两个活动故障，用户尚未选择，随后回复「下面这个」 | 第一次只列候选。第二次选择列表中唯一对应的故障。工具记录展示选择与电流量测绑定。 |
| 请求解读已有 EMT 任务 | 工具记录沿用给定 ID，结论可追溯到同一任务的通道、单位和时间窗。提交新任务的调用数为零。 |
| 目标量测缺失 | 产物标明缺失项，无替代支路电流被当作目标结果。 |

记录 head SHA、输入、预期、实际工具调用及产物。第一版的自动内容检查为静态审查，真实 CloudPSS 算例结果由单独的业务用例提供。
