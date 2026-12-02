# Skill 使用与提交指南

## 在 SimBot 中使用自己的 Skill

1. 在 GitHub 上 Fork 本仓库，创建自己名下的副本。[Fork CloudPSS SkillsHub](https://github.com/Tangsu-kwk/CloudPSS_SkillsHub/fork)
2. 在自己的 Fork 中新增或修改 `skills/<skill-id>/`，把改动推送到 GitHub。
3. 在 SimBot 中挂载自己的 Fork，选择包含该 Skill 的分支。新建会话，用一个代表性请求确认 Skill 能按预期触发。

个人使用的改动可以留在自己的 Fork，无需向团队仓库提交 PR。

## 将 Skill 纳入团队仓库

如果希望团队复用你新增或修改的 Skill，请先联系仓库维护者，说明适用场景和验证结果。提交 Pull Request（PR）时，目标仓库选 `Tangsu-kwk/CloudPSS_SkillsHub`，**base 选 `skills/extensions`**。

1. 从上游最新的 `skills/extensions` 创建工作分支。分支名可以按任务命名，例如 `feat/example-skill`。
2. 将 Skill 文件放在 `skills/<skill-id>/`。目录名使用小写字母、数字和连字符，并与 `SKILL.md` 中的 `name` 一致。用 `description` 写清适用场景，正文交代所需输入、执行步骤、输出和验收方式。按需添加脚本、参考资料和依赖声明。[Skill 目录示例](README.md)
3. 用可分享的输入验证一个代表性案例。记录运行前提、复现步骤、预期结果和实际结果。如果需要 CloudPSS 凭据，在 PR 中说明如何配置运行环境，凭据留在运行环境中。涉及 SimBot 挂载或触发的改动，请用新会话验证。
4. 将工作分支推送到自己的 Fork。在 GitHub 创建 PR 时选择 **compare across forks**，来源选自己的 Fork 和工作分支，目标选团队仓库的 `skills/extensions`。已有原仓库写权限的维护者也可以从原仓库的工作分支提交 PR。[从 Fork 创建 PR](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/proposing-changes-to-your-work-with-pull-requests/creating-a-pull-request-from-a-fork)

维护者在 `skills/extensions` 审核和验收。确定发布后，由维护者另行提交 PR，将选定的 Skill 合入 `main`，供团队在 SimBot 中使用。

### 提交 PR 的命令示例

把 `YOUR_GITHUB_USER` 换成自己的 GitHub 用户名，把 `example-skill` 换成实际的 Skill 名。

```bash
git clone https://github.com/YOUR_GITHUB_USER/CloudPSS_SkillsHub.git
cd CloudPSS_SkillsHub
git remote add upstream https://github.com/Tangsu-kwk/CloudPSS_SkillsHub.git
git fetch upstream
git switch -c feat/example-skill upstream/skills/extensions

# 完成并验证 Skill 后提交
git add -- skills/example-skill
git commit -m "Add example skill"
git push -u origin feat/example-skill
```

### PR 描述模板

```markdown
## 改动说明

- Skill 路径：
- 适用场景和改动内容：

## 验证结果

- 测试输入和运行前提：
- 复现步骤或命令：
- 预期结果：
- 实际结果及产物位置：
- 待验证事项（如有）：
```

## Plugin 开发与提交（试验阶段）

可以独立使用的能力，作为单独的 Skill 放在根 `skills/`。需要一起安装、升级和验证的专用能力可以组成 Plugin。例如短路电流插件引用模型准备、短路分析和报告生成三个 Skill，并提供对应的斜杠命令。

涉及 Plugin、Marketplace 或插件斜杠命令的 PR，base 选 `research/plugin-marketplace`。请在 SimBot 新会话中核对实际加载的 Skill 和命令。SimBot 目前按 Marketplace 控制自动加载，逐插件开关仍待完善。[插件改造指南](https://github.com/Tangsu-kwk/CloudPSS_SkillsHub/blob/research/plugin-marketplace/PLUGIN-UPGRADE-GUIDE.md)
