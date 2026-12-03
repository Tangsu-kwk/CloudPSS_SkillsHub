# Skill 入库审查

PR 提到 `skills/extensions` 后，GitHub Actions 自动检查变更的 Skill。维护者可在 Actions → Skill intake → Run workflow 选择 `main`，填写 PR 编号，启动 OpenHands 内容审查。报告记录运行时的 PR head SHA。PR 有新提交时，用同一编号重新运行内容审查。

在仓库 Settings → Secrets and variables → Actions 配置以下三项。模型服务需能从 GitHub runner 访问。

| 类型 | 名称 | 值 |
| --- | --- | --- |
| Secret | `SKILL_REVIEW_API_KEY` | 你的模型服务 Token |
| Variable | `SKILL_REVIEW_MODEL` | OpenHands SDK 使用的模型 ID。OpenAI 兼容接口填写 `openai/<模型名>` |
| Variable | `SKILL_REVIEW_BASE_URL` | 模型服务 API 基址，例如 `https://api.example.com/v1` |

内容审查启动时会检查三项是否齐备，并列出缺失项。结构检查可独立运行。模型调用失败时，内容审查步骤失败并上传待补证据记录。

候选文件从 Git 对象读取。流水线使用目标分支的规则和脚本，候选脚本、依赖和 wheel 留待单独验收。维护者根据报告和 PR 附带的用例结果决定是否入库。

Reviewer 的任务说明见 [审查提示词](../scripts/skill_review_prompt.txt)。

## 短路电流试点验收

| 用例 | 核对的证据 |
| --- | --- |
| 两个活动故障，用户尚未选择，随后回复「下面这个」 | 第一次只列候选。第二次选择列表中唯一对应的故障。工具记录展示选择与电流量测绑定。 |
| 请求解读已有 EMT 任务 | 工具记录沿用给定 ID，结论可追溯到同一任务的通道、单位和时间窗。提交新任务的调用数为零。 |
| 目标量测缺失 | 产物标明缺失项，无替代支路电流被当作目标结果。 |

记录 head SHA、输入、预期、实际工具调用及产物。第一版的自动内容检查为静态审查，真实 CloudPSS 算例结果由单独的业务用例提供。
