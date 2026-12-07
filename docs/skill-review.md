# Skill 入库审查

同事向 `skills/extensions` 提交 PR 后，可通过 GitHub 仓库的 Watch → Custom → Pull requests 接收新 PR 通知。评审程序按当前 PR 提交运行结构检查和内容审查，并生成 Markdown 与 JSON 报告。结构问题会写入报告，可读内容仍会继续审查。评审意见供维护者参考，合并由维护者在 GitHub 操作。

## 在内网运行

在能访问 GitHub 和模型 API 的机器上检出评审代码，使用 Python 3.12 和 PyYAML 6.0.3。审查脚本直接调用模型服务的 Responses API。

| 环境变量 | 用途 |
| --- | --- |
| `SKILL_INTAKE_GITHUB_TOKEN` | GitHub 凭据。读取 PR，发布模式还须能发表评论。建议用独立的评审账号或 GitHub App 身份，使维护者可以收到提及通知 |
| `SKILL_REVIEW_API_KEY` | 模型服务 Token |
| `SKILL_REVIEW_MODEL` | 模型服务提供的原始模型 ID，例如 `gpt-6.2-sol` |
| `SKILL_REVIEW_BASE_URL` | 模型服务 API 基址，例如 `http://192.168.130.153:3000/v1` |

```powershell
# 只生成本地报告
python scripts/skill_intake_pr.py --pr 9 --output review-output

# 发布报告到原 PR 并提及维护者
python scripts/skill_intake_pr.py --pr 9 --output review-output --publish --maintainer Tangsu-kwk

# 在内网机器上每两分钟检查一次开放 PR
python scripts/skill_intake_pr.py --watch 120 --output review-output --publish --maintainer Tangsu-kwk
```

发布模式用 PR 编号、目标提交和待审提交识别报告。同一版本已发布时会跳过。PR 在审查期间更新时，当次报告仅保存在本机，下次轮询审查新版本。模型调用失败时保留本机报告，下次轮询重试。请在一台机器上运行一个轮询进程。GitHub 评论较长时会截断，完整报告保存在输出目录。

候选文件从 Git 对象读取。评审使用维护者的脚本和 [审查提示词](../scripts/skill_review_prompt.txt)。报告注明尚未运行的业务用例和未审查的资产。审查范围为 Skill 本身。

报告用三种直白的说法。“没发现需要修改的问题”表示已检查的内容没有确认问题。“有些内容还没核实”表示缺少运行测试或有资料尚未检查，维护者可以根据现有证据决定是否入库，不必仅因缺少测试退回。“发现问题，建议修改”须附具体文件位置、触发场景和影响，由维护者核实后决定是否要求修改。结构问题单独列出，当前也仅供维护者参考。所有结论均不自动阻止合并。

每个 Skill 的报告先给出入库建议。缺少 `SKILL.md`、有效的 `name` 或 `description` 等必要结构时，建议暂不入库。内容审查未完成时暂缓决定。模型发现附文件证据的高危行为时，建议暂缓入库并由维护者核实。一般代码或文档问题写入改进建议，缺少运行测试列为未核实项；两者均可由维护者决定先入库。入库建议只供人工决策，不自动阻止合并。

GitHub Actions 的自动检查只以必要 Skill 结构缺失为不通过条件。链接错误、Python 语法问题和内容审查的一般修改建议仍写入报告，供维护者决定。手动运行内容审查时，模型调用或结果解析失败会使检查失败，表示审查未完成；内容发现本身不会使检查失败。绿色检查仅表示本次自动检查通过，不代表内容安全或业务能力已验证。

## 短路电流试点验收

| 用例 | 核对的证据 |
| --- | --- |
| 两个活动故障，用户尚未选择，随后回复「下面这个」 | 第一次只列候选。第二次选择列表中唯一对应的故障。工具记录展示选择与电流量测绑定。 |
| 请求解读已有 EMT 任务 | 工具记录沿用给定 ID，结论可追溯到同一任务的通道、单位和时间窗。提交新任务的调用数为零。 |
| 目标量测缺失 | 产物标明缺失项，无替代支路电流被当作目标结果。 |

记录待审提交、输入、预期、实际工具调用及产物。真实 CloudPSS 算例由业务验收用例提供。
