# CloudPSS SkillsHub 仓库与 Skill 入库审查架构

> 核对日期：2026 年 12 月 7 日。GitHub 仓库为 `Tangsu-kwk/CloudPSS_SkillsHub`。以下分支状态以远端 `main` 提交 `94dfc4c`、`skills/extensions` 提交 `1d9d43d` 为准。分支内容会继续变化，使用时以 GitHub 上的当前提交为准。

## 1. 仓库和分支各承担什么

GitHub 仓库同时保存 Skill、投稿说明、结构检查工作流和入库审查代码。两个主要分支的职责如下。

| 位置 | 当前内容 | 用途 |
| --- | --- | --- |
| `main` | 五个 Skill：`cloudpss-aux-modeling`、`cloudpss-diagram-modeling`、`generate-simulation-report`、`n-1-analysis`、`short-circuit-analysis` | 已发布内容。SimBot 正式挂载时选择此分支。 |
| `skills/extensions` | 四个 Skill：除 `n-1-analysis` 外的上述四个 Skill；入库审查脚本与说明 | 团队 Skill 的投稿与审核入口。新 Skill PR 的 base 选此分支。 |
| 投稿者的 Fork／工作分支 | 投稿者新增或修改的 `skills/<skill-id>/` | 投稿者开发和提交 PR；个人使用可直接在 SimBot 挂载自己的 Fork。 |

`skills/extensions` 不是 `main` 的自动镜像。当前 `n-1-analysis` 已在 `main`，尚未进入 `skills/extensions`。向扩展分支合并 PR 也不会自动发布到 `main`。维护者决定发布时，还需要选择目标 Skill 发起面向 `main` 的发布 PR。

单个 Skill 放在 `skills/<skill-id>/`，入口为 `SKILL.md`。目录名须与 frontmatter 中的 `name` 一致，`description` 说明适用场景。`scripts/`、`references/`、`assets/` 等按实际需要提供。Plugin／Marketplace 的研究另走 `research/plugin-marketplace`，不属于当前 Skill 入库 PR 的目标分支。

## 2. 完整框架图

```mermaid
flowchart TD
    A[投稿者 Fork 仓库<br/>新增或修改 skills/skill-id] --> B[向 GitHub 仓库提交 PR<br/>base: skills/extensions]
    B --> C[GitHub Actions<br/>必要结构检查]
    T[Windows 计划任务<br/>用户登录时触发] --> D[守护脚本 Watch-SkillIntake.ps1<br/>单实例锁]
    D --> D1[启动自检<br/>GitHub 凭据 + 内网模型配置]
    D1 -->|通过| E[轮询程序 skill_intake_pr.py<br/>默认每 120 秒查询开放 PR]
    D1 -->|失败| D2[写入明确原因<br/>60 秒后重试]
    D2 --> D
    E -->|监听器退出| D3[自动重启<br/>写日志]
    D3 --> D
    B --> E
    E --> F{此 base SHA 和 head SHA<br/>已有评审评论？}
    F -- 是 --> G[跳过重复评论]
    F -- 否 --> H[取 PR 的提交对象<br/>只审查变更的 Skill]
    H --> I[skill_intake.py<br/>结构与静态内容准备]
    I --> J[内网模型 Responses API<br/>按审查规则检查内容]
    J --> K[本机保存 JSON 和 Markdown 报告<br/>给出入库建议]
    K --> L{PR 提交在评审期间<br/>仍保持原样？}
    L -- 否 --> M[保留本地报告<br/>下轮审查新提交]
    L -- 是 --> N[用当前 GitHub 账号<br/>把报告评论到原 PR]
    N --> O[维护者阅读证据<br/>决定合并、要求修改或关闭]
    C --> O
    O -->|合入扩展分支并确定发布| P[维护者选择 Skill<br/>发起面向 main 的发布 PR]
    P --> Q[main<br/>SimBot 正式挂载]
```

图中的 GitHub Actions 与内网轮询程序是两条并行路径。Actions 在发往 `skills/extensions` 的 PR 打开、重新打开或更新时运行**必要结构检查**，只有缺少 `SKILL.md`、frontmatter 无效、`name` 与目录不一致或 `description` 缺失时才判定失败；链接错误、Python 语法问题和内容审查建议仍写入报告，不影响检查状态。其内容审查步骤只配置在手动触发工作流时执行；GitHub 托管环境通常无法访问内网模型，因此日常的模型审查、入库建议和 PR 评论由内网轮询程序负责。PR 评论不是 Actions 自动发布的。

绿色检查只表示“具备 Skill 的必要结构”，不代表内容安全或业务能力已验证，也不阻止维护者手动合并。

## 3. 入库审查如何运行

1. 投稿者把 Skill 改动提交为 PR，目标分支为 `skills/extensions`。个人 Fork 中的 Skill 可直接用于个人 SimBot 配置，进入团队仓库才需要此 PR。
2. GitHub Actions 对 PR 的提交运行必要结构检查。轮询程序由 Windows 计划任务托管，在能访问 GitHub 和内网模型的电脑上常驻运行，默认每 120 秒查询一次目标分支的开放 PR。
3. 轮询程序读取 PR 的目标分支提交 SHA 和投稿提交 SHA。评论已包含这两个 SHA 时跳过，避免对同一版本重复发表报告。投稿者推送新提交后再次审查。
4. 审查程序从 Git 对象读取变更的 Skill。结构检查包含目录名、`SKILL.md` 的 YAML frontmatter、`name`／`description`、Python 语法和本地 Markdown 引用。读取到的脚本只做静态分析，不执行投稿者代码。
5. 内容审查使用 `scripts/skill_review_prompt.txt` 指导内网模型检查触发范围、输入输出、脚本与文档的一致性、凭据与操作边界、失败处理及结果依据。模型发现须给出文件位置、原文证据、触发场景和影响，并区分普通建议与待核实的高危风险。
6. 每个 Skill 的报告先显示入库建议，再显示结构检查、内容审查和待验证项。缺少必要入口结构时建议暂不入库；发现有文件证据的高危行为时建议暂缓并由维护者核实；一般缺陷或缺少测试仍可由维护者决定先入库。
7. 完整 JSON 和 Markdown 报告保存在本机。发表评论前，程序再次查询 PR 状态及两个 SHA。PR 已更新时只保留本地报告，下轮审查新版本。模型调用或结果解析失败时也保留本地报告并在后续轮询重试。
8. 报告作为评论发布到原 PR。维护者核对证据，手动决定是否合并到扩展分支；正式发布到 `main` 是另一项人工决策。

评审是静态审查，不能证明二进制依赖或业务效果绝对安全。没有执行的业务用例、未读取的资产会列在“待验证”中。评审意见不自动阻止合并，也不会自动把扩展分支发布到 `main`。

## 4. 本机运行与依赖

评审程序以 Windows 计划任务 `CloudPSS Skill Intake` 托管，用户登录后自动启动，隐藏窗口运行，不需要保持 PowerShell 窗口打开。

```
计划任务（登录时触发）
  └─ powershell.exe -File Watch-SkillIntake.ps1        守护进程，单实例
       ├─ Start-SkillIntake.ps1 -PreflightOnly         启动自检，约 3 秒
       └─ Start-SkillIntake.ps1                        轮询监听器
```

守护脚本位于 `%LOCALAPPDATA%\CloudPSS\SkillIntake\Watch-SkillIntake.ps1`，启动器与它同目录。启动器检出或更新 `skills/extensions` 到同级 `repo-v2`，调用 `oh_env` 中的 Python 和 PyYAML，从 Git Credential Manager 读取当前账号的 GitHub 凭据，从 CC Switch 当前 Codex 供应商读取内网模型配置。默认模型 ID 是 `gpt-6.2-sol`，模型请求直接走 Responses API。它没有使用 OpenHands 的 LiteLLM，也不需要独立的 GitHub 评审账号。

| 环节 | 行为 |
| --- | --- |
| 自动启动 | 计划任务登录时触发，`-WindowStyle Hidden` |
| 启动自检 | 每轮拉起监听器前检查 GitHub 凭据与 CC Switch 内网提供方，约 3 秒；凭据探测带 15 秒超时 |
| 失败重试 | 自检不通过写入明确原因并等 60 秒重试；监听器退出后同样自动重拉 |
| 运行日志 | `%LOCALAPPDATA%\CloudPSS\SkillIntake\logs\watcher.log` |
| 报告目录 | `%LOCALAPPDATA%\CloudPSS\SkillIntake\reports` |

自检输出形如 `PREFLIGHT github-token=ok`、`PREFLIGHT model-provider=ok`、`PREFLIGHT verdict=pass`。若出现 `github-token=missing` 需重新登录 Git Credential Manager；若出现 `model-provider=wrong-provider` 需在 CC Switch 中选中内网提供方。修好后下一轮重试会自动恢复，无需手工重启。

防重复发布有两层保护：命名互斥锁保证只有一个守护进程；拉起监听器前扫描已存在的监听进程，发现则等待而不重复启动，自检结束后再复查一次。

启动器在**启动时**拉取一次评审代码；仓库中的评审规则更新后，需重启监听器才会使用新版本。程序会在日志中记录发现 PR 和发布报告的事件。使用本人账号发表评论时，不应依赖评论中的自我 `@` 提及作为 GitHub 通知。

当前限制：计划任务在登录时触发而非开机服务，机器重启后需有人登录才恢复；关机或休眠期间不会评审新 PR。本机模型与 GitHub 任一侧不可访问时，自动评审会受影响，GitHub Actions 的结构检查仍可单独运行。

## 5. 已验收与仍需明确的事项

测试草稿 PR #20 把 `main` 中的 `n-1-analysis` 作为新 Skill 提交到 `skills/extensions`。已观察到轮询器自动发现 PR、完成结构与模型内容审查、在原 PR 发布含“可入库，附改进建议”的报告，并在再次检查同一提交时输出 `already published`。测试 PR 已关闭，报告评论保留。

仓库 `docs/skill-review.md` 已随 `1d9d43d` 更新：删除了“独立评审账号”和通过 GitHub Watch 接收提醒的旧说明，改为描述常驻服务、启动自检、失败重试和日志位置。正式发布到 `main` 的选取、版本和发布 PR 验收流程尚未由自动化程序实现。

已验收的运行方式：计划任务拉起守护进程 `Watch-SkillIntake.ps1`，自检输出 `PREFLIGHT verdict=pass` 后拉起监听器，进程链为 `svchost → powershell -File Watch-SkillIntake.ps1 → python 监听器`；杀掉监听器后 60 秒内被自动重拉，日志有对应记录。真实 PR 的评论写回路径由 #20 验证；由计划任务托管的进程写回评论可通过一个新 PR 复核。

相关入口：

- [GitHub 仓库](https://github.com/Tangsu-kwk/CloudPSS_SkillsHub)
- [投稿说明](https://github.com/Tangsu-kwk/CloudPSS_SkillsHub/blob/skills/extensions/CONTRIBUTING.md)
- [测试 PR #20 的评审评论](https://github.com/Tangsu-kwk/CloudPSS_SkillsHub/pull/20#issuecomment-7407380956)

## 6. 从 PR 到评论的代码调用链

这里的“审查”由两个 Python 文件完成。启动器 `Start-SkillIntake.ps1` 负责准备运行环境和凭据，然后调用 `skill_intake_pr.py`。后者负责 GitHub 交互及轮询，并调用 `skill_intake.py` 处理 Skill 文件。审查规则是与代码同仓库的 `scripts/skill_review_prompt.txt`。

```text
Start-SkillIntake.ps1
  └─ skill_intake_pr.main()
       ├─ pages() / github()                 查询目标分支的开放 PR
       └─ process(pr)
            ├─ 查找同一 base SHA + head SHA 的已发布评论
            ├─ git fetch                     取得 PR 提交对象
            ├─ skill_intake.build_report()
            │    ├─ changed_skills()          找出变更的 Skill 目录
            │    └─ 对每个 Skill
            │         ├─ inspect()            读取提交中的完整 Skill 并检查结构
            │         └─ review()             选择文本并请求模型
            │              ├─ request_review()
            │              └─ parse_review()
            ├─ write_report()                 保存 JSON、Markdown
            ├─ github()                       回读 PR 的最新状态和 SHA
            └─ report_comment() / github()    发布评论
```

`base` 是 PR 当前目标分支的提交，`head` 是投稿分支的提交。程序以 `merge-base(base, head)` 为比较起点，找出从共同祖先到 `head` 变更过的 `skills/<skill-id>/`。对每个变更目录，`inspect()` 会读取 `head` 提交中的**整个 Skill 当前版本**，所以内容审查可能指出此前已存在的问题。报告目前没有自动区分“本次引入”和“原有”问题，维护者需要结合 PR diff 判断归属。

## 7. 各方法实际做了什么

### GitHub 轮询与 PR 处理

以下方法位于 `scripts/skill_intake_pr.py`。

| 方法 | 输入与输出 | 处理机理 |
| --- | --- | --- |
| `github(path, data)` | GitHub API 路径和可选 JSON；返回 JSON | 使用 `SKILL_INTAKE_GITHUB_TOKEN` 发送 API 请求。传入 `data` 时发送写入请求；读取 PR、评论和发表评论都经过这里。请求超时 30 秒，禁用 HTTP 重定向。 |
| `pages(path)` | 分页 API 路径；逐条产出记录 | 每页请求 100 条，直到不足一页。用于列出开放 PR 和已有评论。 |
| `main()` | `--watch`、`--pr`、`--output` 等参数 | 校验参数及四个环境变量。发布模式先查询当前 GitHub 登录名。监听模式重复查询目标分支的开放 PR，逐个调用 `process()`，每轮结束后等待指定秒数；单 PR 模式只运行一轮。单个 PR 失败会打印异常类型，然后继续处理其他 PR 或下轮重试。 |
| `process(pr, out, maintainer, author, publish)` | 一个 PR、报告目录和发布设置 | 只处理开放且 base 为 `skills/extensions` 的 PR。校验两端 SHA，按当前评论作者和 SHA 标记去重，抓取目标分支及 PR head，调用 `build_report()`。有 Skill 变更才保存报告。模型审查报错时终止当次发布并留待重试。发表前回读 PR，确认仍开放且 base/head SHA 未改变。 |
| `report_comment(report, maintainer)` | 报告和维护者账号；返回评论正文 | 在正文加入 base/head SHA 的隐藏标记以支持去重，将报告内容转义后放入评论，并截断过长内容。实际发表评论由 `process()` 调用 `github()` 完成。 |

PowerShell 启动器还有两项包装行为。它从 Git Credential Manager 和 CC Switch 获取配置，将模型 ID 默认设为 `gpt-6.2-sol`；它拦截“发现 PR”和“发布报告”的输出，写到终端并尝试弹出 Windows 提醒。监听期间报告文件位于安装目录的同级 `reports/`。

### Skill 结构与内容审查

以下方法位于 `scripts/skill_intake.py`。

| 方法 | 输入与输出 | 处理机理 |
| --- | --- | --- |
| `git(*args)`、`tree(revision, prefix)` | Git 参数，或提交与路径前缀；返回 Git 输出／文件字典 | 调用 `git ls-tree` 等 Git 命令，从提交对象取得路径、文件模式和 blob ID。后续读取 `head` 中的文件，不依赖投稿者工作目录的当前文件。 |
| `changed_skills(base, head)` | 两个完整提交 SHA；返回 Skill 目录名列表 | 先取共同祖先，再用 `git diff --name-only --no-renames` 只看 `skills/` 下的变更。从路径第二段提取 Skill ID 并去重。其他目录的改动不会进入此轮 Skill 内容审查。 |
| `markdown_links(content)` | Markdown 文本；逐个产出链接 | 按行查找 Markdown 链接，跳过代码围栏内的内容。它是有限的文本检查，不等同于完整的 Markdown 解析器。 |
| `inspect(head, name)` | 待审提交和 Skill 名；返回包信息 | 读取该 Skill 在 `head` 中的全部文件。验证目录名、`SKILL.md` frontmatter 的 `name` 和 `description`、普通文件类型、Python 语法、本地 Markdown 引用。过大的文本及特定二进制类型放进 `assets`，不送入模型。返回 `files`、`assets`、`errors` 和 `blocking_errors`。必要入口结构问题才进入 `blocking_errors`；普通语法与引用问题进入 `errors`。 |
| `review(package, rules)` | `inspect()` 的包信息和审查规则；返回模型审查结果 | 优先选择 `SKILL.md`、Python 和 Markdown 文件，在约 240 KB 的总文本预算内组装带行号的输入。未放入的文件记入 `omitted`；二进制资产和省略内容加入“待验证”。随后调用模型并校验返回结果。 |
| `request_review(rules, payload)` | 规则文本和选中的文件；返回模型文本 | 直接向 `SKILL_REVIEW_BASE_URL/responses` POST，使用原始模型 ID 和 API Key，120 秒超时。提取 Responses API 的 `output_text`。这里没有运行 OpenHands SDK、LiteLLM 或投稿者脚本。 |
| `parse_review(raw, files)` | 模型 JSON 文本和实际提供的文件；返回已校验的字典 | 校验 `verdict`、`findings`、`checks`、`unverified` 的结构。每项发现须包含文件路径、有效行号、该行原文片段、触发场景、影响及 `high`／`normal` 风险等级。证据校验保证引用确实出现在所列行，无法单独证明模型推断的风险成立。 |
| `build_report(base, head, rules)` | 两个 SHA 与可选规则；返回总报告 | 找出变更的 Skill，逐个执行 `inspect()` 和 `review()`。模型或解析出错时只记异常类型及可用的 HTTP 状态，给该 Skill 标记“审查未完成”。 |
| `render_markdown(report)`、`write_report(report, path)` | 报告对象和输出路径；写 JSON、Markdown | 根据必要结构、高危标记、普通发现、未验证项和审查错误形成入库建议，并列出详细证据。报告写到本机；PR 程序再把 Markdown 包进评论。 |
| `main()` | 两个 SHA、`--report`、可选 `--review` | 提供直接运行的命令行入口。只给 `--report` 时做结构检查；给 `--review` 时连同模型内容审查一起运行。若结构错误、模型错误或 `changes_requested` 出现，则返回非零退出码。 |

`skill_review_prompt.txt` 要求模型检查 Skill 声明与实际脚本、输入输出、操作权限、凭据处理和失败路径，并输出结构化 JSON。模型只能根据所提供文本提出发现。`risk=high` 代表“需要维护者核实的高危风险”，不会自动执行封禁或合并操作。

## 8. 已收敛的问题与仍需补充的部分

**判定准确性。** 现在按 Skill 的完整当前版本审查，缺少 PR 新增问题与旧问题的归属。高危标记依赖模型判断，虽然要求文件行证据，但仍需维护者复核。二进制依赖、超过预算的文件和业务运行效果不会在这条静态流程中得到充分验证。

**运行可靠性。** 轮询程序已由 Windows 计划任务托管，具备登录自启、启动自检、失败重试和运行日志，不再依赖保持窗口打开。当前限制是登录时触发而非开机服务，机器重启后需有人登录才恢复。后续可改为服务方式以支持无人值守，但需先解决凭据存储与运维方式。

**规则与状态一致性。** PR #21 已把 GitHub Actions 的失败条件收敛到必要结构缺失：缺少 `SKILL.md`、frontmatter 无效、`name` 与目录不一致或 `description` 缺失才判定失败。链接错误、Python 语法问题和内容审查的一般建议继续写入报告，不影响检查状态，由维护者决定是否合并。`skill_intake.py` 的命令行退出码同样只在 `blocking_errors` 存在时非零。绿色检查仅表示具备必要结构，不代表内容已通过。模型标记的高危风险只作为人工核实项，不自动使检查失败，也保留维护者手动合并的决定权。

**文档和发布。** `docs/skill-review.md` 已随 `1d9d43d` 同步为常驻服务流程。Skill 从 `skills/extensions` 选取并发布到 `main` 的版本与验收流程仍需单独写清楚。
