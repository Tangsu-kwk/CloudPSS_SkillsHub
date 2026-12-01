# Plugin 改造指南 — 一个智能体一个插件，仓库即市场

本指南基于 `sdk-modeling-single-skill` 分支（最新进度，含 4 个 Skill）整理，
解释仓库的多插件结构、每处文件的作用，以及如何跨平台验证。
配合 `README.md` 阅读并保持同步。

## 一、心智模型

三层结构，自上而下：

- **Marketplace（仓库根）**：只做登记与分发，不承载任何 Skill。
- **Plugin（`plugins/<agent-id>/`）**：一个智能体家族一个插件，唯一必需文件是
  `.claude-plugin/plugin.json`；其余组件全部可选。
- **Skill（根 `skills/<skill-id>/`）**：单一能力单元，**真身只有一份**，规范不变
  （frontmatter 常驻、正文触发加载、references 按需读取）；插件通过符号链接引用。

```
CloudPSS_SkillsHub/                     ← 插件市场（marketplace）
├── .claude-plugin/
│   └── marketplace.json                ← 总清单：登记所有插件
├── skills/                             ← 4 个 Skill 的唯一真身（SimBot 拉取点）
├── setup-symlinks.sh                   ← 一键建链（幂等）
└── plugins/
    ├── short-circuit-analysis/         ← 插件1：短路电流智能体
    │   ├── .claude-plugin/plugin.json  ← 唯一必需文件
    │   ├── skills/                    ← 3 个指向根 skills/ 的符号链接
    │   ├── commands/                   ← 3 条斜杠命令
    │   ├── hooks/ + scripts/hooks/     ← 产物校验提醒钩子
    │   ├── agents/emt-analyst.md       ← 全链路子代理
    │   ├── scripts/                    ← simbot_regression.py / verify_short_circuit_artifacts.py
    │   └── docs/short-circuit/
    └── cloudpss-sdk-modeling/          ← 插件2：SDK 建模智能体（开发中，仅清单）
```

## 二、短路智能体插件内的文件说明

| 文件 | 作用 |
|---|---|
| `plugins/short-circuit-analysis/.claude-plugin/plugin.json` | 插件清单：name=short-circuit-analysis，v1.1.1 |
| `skills/<skill-id>` | 分别引用模型准备、短路分析和报告生成三个 Skill。识图建模仍在根 `skills/`。 |
| `commands/prepare-model.md` 等 3 个 | 斜杠命令，分别指向 3 个核心 Skill |
| `agents/emt-analyst.md` | 子代理：串联"准备→分析→报告"全链路 |
| `hooks/hooks.json` + `scripts/hooks/post_edit_verify.py` | PostToolUse 钩子：改了分析产物时提醒重跑 verify 脚本。仅 Claude Code / OpenHands 运行时生效，SimBot 不执行 |
| `.mcp.json` | 刻意未提供：现有架构走 Python SDK 直连，不依赖 MCP 转发 |

## 三、符号链接：单一副本 + SimBot 契约不变

这是对"以前用链接不复制"做法的正式化：

- **根 `skills/` 是唯一真身**：改一处，所有插件立即生效；SimBot 从 main 拉取根
  `skills/` 的约定完全不用改。
- **插件内是相对路径符号链接**（`skills/<skill-id> -> ../../../skills/<skill-id>`），git 原生跟踪（mode 120000），
  clone 后自动可用（macOS / Linux）。
- **Windows 注意**：创建/检出符号链接需要"开发者模式"或管理员权限；未开启时链接会退化
  为文本文件。开启后以 `git -c core.symlinks=true clone …` 重新检出，再运行 `bash setup-symlinks.sh` 自检。提交前用
  `git ls-files --stage | grep 120000` 自检，防止把副本当真身提交。
- 链接方向说明：真身在根、链接在插件内，这样即使某台机器链接失效，根 `skills/` 依然完整，
  SimBot 与人工维护不受影响。
- **Windows 临时替代（junction）**：未开开发者模式时，可用不需要管理员权限的目录联接
  `mklink /J`（目标必须写绝对路径）。注意两点：junction 会被 git 当作普通目录，
  **绝不能把链接目录 add 进仓库**（会提交成副本）；junction 是机器本地的，换机器后仍需
  用 `setup-symlinks.sh` 建立正式的符号链接。仓库正式形态以 symlink（mode 120000）为准。

## 四、新增智能体插件的流程（以 cloudpss-sdk-modeling 为例）

1. 在分支上开发 SKILL.md 与脚本；
2. 合并 main，Skill 真身放入根 `skills/cloudpss-sdk-modeling/`；
3. 在 `setup-symlinks.sh` 中取消对应 `link` 行的注释并运行（当前为占位注释）；
4. `marketplace.json` 已登记该插件（v0.1.0，开发中），无需再动；
5. `commands/`、`hooks/`、`agents/` 可选，照抄 short-circuit-analysis 的模式。

## 五、跨平台验证步骤

1. Claude Code：`/plugin marketplace add Tangsu-kwk/CloudPSS_SkillsHub` →
   `/plugin install short-circuit-analysis` → 确认 `/short-circuit-analysis:short-circuit` 命令与 emt-analyst 出现。
2. OpenHands SDK（Python 3.12+，`pip install openhands-sdk`）：
   ```python
   from openhands.sdk.plugin import Plugin
   plugin = Plugin.load("./plugins/short-circuit-analysis")   # 按插件目录加载
   print([skill.name for skill in plugin.skills])  # 应列出 3 个 Skill
   print([command.name for command in plugin.commands])  # 应列出 3 条命令
   print(plugin.hooks)    # 应读到 PostToolUse 配置
   ```
   SimBot 按照 Profile 单独挂载插件时，可使用 README 中的 `PluginSource`。斜杠菜单以当前会话的 `/skills` 返回为准。
3. WorkBuddy：把某个 `skills/<id>/` 目录复制到 `~/.workbuddy/skills/<id>/` 测试触发；
   WorkBuddy 消费 AgentSkills 规范的 Skill，不消费 plugin 清单。
4. SimBot：从 main 根 `skills/` 拉取，行为与改造前完全一致，验证一次挂载无异常即可。

## 六、hook 兼容性注意

- Claude Code 用 `${CLAUDE_PLUGIN_ROOT}` 定位插件内脚本，stdin 传 JSON。
- OpenHands hooks.json 结构相同（PostToolUse + matcher + command），但插件根路径变量
  可能不同；`post_edit_verify.py` 读不到输入即静默退出，两边都不会阻塞主流程。
- 上线前在目标平台各跑一次"编辑分析产物"用例确认提醒文案出现。

## 七、后续演进建议

- 各 SKILL.md 的 `description` 复查触发词覆盖（OpenHands 另支持 `trigger.keywords`）。
- 若未来 CloudPSS 官方提供 MCP 服务，再在对应插件目录加 `.mcp.json`。
- 版本管理：各插件 version 独立递增，marketplace.json 与 plugin.json 同步更新。
- main 分支上的 `cloudpss-model-operations` 在本分支已不存在；若确属废弃，合并时以本分支为准。
