# 贡献 Skill 和 Plugin

CloudPSS SkillsHub 面向项目组维护可复用的 CloudPSS 能力。新增 Skill 时，请提交一个可独立验收的 Pull Request（PR），让同事能按同一套输入复现结果。

## 选 Skill 还是 Plugin

- **通用或可以独立使用的能力**放在 `skills/<skill-id>/`。例如识图建模可以被多个智能体复用，单独维护和验证。
- **需要一起安装、升级和验证的专用能力**可以组成 Plugin。例如短路电流插件将模型准备、短路分析和报告生成组合起来，并提供三个对应的斜杠命令。Skill 的源文件仍放在根 `skills/`，Plugin 只引用它需要的成员。
- **SimBot 的加载范围**取决于平台当前按 Marketplace 提供的 Auto-Load 开关。打开后会尝试自动加载市场登记的所有 Plugin，关闭后停止该市场的自动加载。总市场可以继续登记多个 Plugin。需要让某个智能体只自动加载其中一个时，应在平台侧支持按 Profile 选择 Plugin，并在新会话验证实际加载结果。

目前普通 Skill 的贡献目标是 `main`，这是 SimBot 拉取根 `skills/` 的分支。多插件结构仍在 `sdk-modeling-single-skill` 验证。若要修改现有 Plugin 或市场清单，先在 Issue 中说明目标和验证场景，当前改造的 PR 以 `sdk-modeling-single-skill` 为目标。插件结构和开发说明见 [插件改造指南](https://github.com/Tangsu-kwk/CloudPSS_SkillsHub/blob/sdk-modeling-single-skill/PLUGIN-UPGRADE-GUIDE.md)。

## 提交一个 Skill

1. 在 GitHub 打开 [仓库](https://github.com/Tangsu-kwk/CloudPSS_SkillsHub)，点 **Fork**，再克隆自己的 Fork。从最新的上游 `main` 创建分支，例如 `feat/sweep-frequency-analysis`。已有上游写权限的维护者也可以在原仓库创建工作分支，走同样的 PR 审核流程。
2. 在 `skills/<skill-id>/` 新增或更新能力。目录名使用小写字母、数字和连字符，与 `SKILL.md` 的 `name` 一致。用 `description` 写清适用场景。正文说明输入、执行入口、输出以及如何判断结果有效。按需带上脚本、参考资料、资源和依赖声明。示例请使用可分享的输入，凭据由运行环境提供。
3. 在目标环境跑一个代表性案例，记录执行命令、结果位置和预期结果。若需要 CloudPSS 凭据或特定模型，在 PR 中说明运行前提。修改 Plugin 时，还要核对加载到的 Skill 和斜杠命令。如果变更影响 SimBot，开一个新会话确认实际挂载和命令触发。
4. 推送个人分支，创建 PR。普通 Skill 的 **base** 选上游 `Tangsu-kwk/CloudPSS_SkillsHub:main`，**compare** 选提交者的工作分支。在描述里写明用途、改动目录、复现步骤、实际结果和待验证项。仓库维护者审核后合并。

第一次提交可以从下面的命令开始，将 `YOUR_GITHUB_USER` 换成自己的 GitHub 用户名。

```bash
git clone https://github.com/YOUR_GITHUB_USER/CloudPSS_SkillsHub.git
cd CloudPSS_SkillsHub
git remote add upstream https://github.com/Tangsu-kwk/CloudPSS_SkillsHub.git
git fetch upstream main
git switch -c feat/sweep-frequency-analysis upstream/main

# 完成并验证 Skill 后提交
git add -- skills/sweep-frequency-analysis
git commit -m "Add sweep frequency analysis skill"
git push -u origin feat/sweep-frequency-analysis
```

[GitHub Fork 说明](https://docs.github.com/en/get-started/quickstart/fork-a-repo) · [从 Fork 创建 PR](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/proposing-changes-to-your-work-with-pull-requests/creating-a-pull-request-from-a-fork)
