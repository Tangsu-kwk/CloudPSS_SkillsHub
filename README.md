# CloudPSS SkillsHub

CloudPSS 智能体插件仓库：**一个智能体家族 = 一个 Plugin**，根目录是插件市场（marketplace）。

**Skill 单一副本原则**：所有 Skill 真身只存在一份，位于根 `skills/`（SimBot 仍从 main 分支
根 `skills/` 拉取，契约不变）；各插件目录内通过**符号链接**引用所需 Skill，不复制内容。

## 仓库结构

```
CloudPSS_SkillsHub/                     ← 插件市场（marketplace）
├── .claude-plugin/
│   └── marketplace.json                ← 总清单：登记所有插件
├── skills/                             ← ★ 所有 Skill 的唯一真身（SimBot 拉取点）
│   ├── cloudpss-aux-modeling/          ← 为短路分析准备模型
│   ├── cloudpss-diagram-modeling/      ← 识图建模 + 潮流/EMT 验证
│   ├── generate-simulation-report/     ← HTML 分析报告生成
│   ├── n-1-analysis/                   ← N-1 静态/暂态校核
│   └── short-circuit-analysis/         ← 短路计算与指标解读
├── setup-symlinks.sh                   ← 一键创建插件内的 skills 符号链接（幂等）
└── plugins/
    ├── short-circuit-analysis/         ← 插件：短路电流智能体
    │   ├── .claude-plugin/plugin.json
    │   ├── skills/                    ← 3 个指向根 skills/ 的符号链接
    │   ├── commands/                   ← prepare-model / short-circuit / sim-report
    │   ├── hooks/                      ← 分析产物修改后的校验提醒钩子
    │   ├── agents/                     ← emt-analyst 子代理
    │   └── scripts/  docs/
    └── cloudpss-sdk-modeling/          ← 插件：CloudPSS SDK 通用建模智能体
        ├── .claude-plugin/plugin.json
        └── skills/                     ← 仅 1 个链接：cloudpss-diagram-modeling
```

## 克隆后初始化（重要）

符号链接由 git 原生跟踪（模式 120000）。macOS / Linux 克隆即自动就位；
**Windows 需开启一次"开发者模式"**（设置 → 系统 → 开发者选项），然后：

```bash
bash setup-symlinks.sh
```

自检：

```bash
# git 层面：应看到 120000 模式
git ls-files --stage | grep 120000
# 运行层面：应能通过链接读到内容
cat plugins/short-circuit-analysis/skills/short-circuit-analysis/SKILL.md | head -3
```

注意：若在未开开发者模式的 Windows 上克隆，符号链接会退化成包含目标路径的普通文本文件，
此时**不要提交**，先开开发者模式并以 core.symlinks=true 重新克隆，再运行 `setup-symlinks.sh`。

## 安装方式

- Claude Code：`/plugin marketplace add Tangsu-kwk/CloudPSS_SkillsHub`，之后可逐个安装
  `short-circuit-analysis`、`cloudpss-sdk-modeling` 等。
- OpenHands SDK：只给短路会话传入 `PluginSource(source="github:Tangsu-kwk/CloudPSS_SkillsHub", ref="sdk-modeling-single-skill", repo_path="plugins/short-circuit-analysis")`。命令采用 `/short-circuit-analysis:<命令名>`。
- SimBot：拉取路径保持 `main` 分支根 `skills/` 不变；新增 Skill 真身放在这里，SimBot 自动可见。
  各插件的 commands/hooks/agents 对 SimBot 不可见（仅 Claude Code / OpenHands 运行时生效）。

## 新增一个智能体插件的流程

1. 新建 `plugins/<agent-id>/`，内含 `.claude-plugin/plugin.json`；
2. Skill 真身放入根 `skills/<skill-id>/`，运行 `setup-symlinks.sh` 建链（或手工
   `ln -s ../../../skills/<skill-id> plugins/<agent-id>/skills/<skill-id>`）；
3. 在 `.claude-plugin/marketplace.json` 的 `plugins` 数组里登记一行；
4. `commands/`、`hooks/`、`agents/` 均为可选，按需添加。

每个 Skill 至少包含 `SKILL.md`（YAML frontmatter 写明 `name` 与 `description`），
`scripts/`、`references/`、`assets/` 等目录按 Skill 实际功能提供。
详细说明见 `PLUGIN-UPGRADE-GUIDE.md`。
