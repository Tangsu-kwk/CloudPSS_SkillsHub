# CloudPSS SkillsHub

## Skill目录与格式
本仓库的 Skill 放在 `skills/<skill-id>/` 下，一个目录一个 Skill，目录名就是 Skill 名。

其中，每个 Skill 至少包含 `SKILL.md`，其中用 YAML frontmatter 写明 `name` 与 `description`。
其余目录按该 Skill 的实际功能提供，仓库对目录组成不做统一约定：

- `scripts/`：可执行入口与辅助脚本
- `references/`：按需加载的说明、契约与数据
- `assets/`：随包携带的依赖或数据文件
- `agents/`：客户端展示配置
- `mylib/`、`evals/`：个别 Skill 自带

**示例文件树**
`SKILL.md` 为必需文件，其余文件和目录按需添加。

```
skills/
└── example-skill/         # 目录名与 SKILL.md 中的 name 一致
    ├── SKILL.md           # 说明适用场景、输入、执行步骤和输出
    ├── requirements.txt   # Python 依赖
    ├── scripts/           # 执行入口和辅助脚本
    ├── references/        # 按需读取的说明和参考资料
    ├── assets/            # 随 Skill 提供的资源
    ├── agents/            # 客户端配置
    ├── mylib/             # Python 辅助模块
    └── evals/             # 评测用例
```

其余文件和目录按需添加。比如有 Python 辅助模块时可用 `mylib/`，有评测用例时可用 `evals/`。

现有 Skill 见 [skills/](skills/)。

## 在SimBot中的使用方式

挂载本仓库时，正式使用选择 `main`。验收新贡献的 Skill 时，选择 `skills/extensions`。

## 贡献新 Skill

fork 本仓库，从上游 `skills/extensions` 创建工作分支，将新 Skill 放入 `skills/<skill-id>/`，并验证一个代表性用例。

提交 Pull Request 时，目标仓库选 `Tangsu-kwk/CloudPSS_SkillsHub`。base 分支选 `skills/extensions`。

验收通过后，由维护者发起发布 PR，将选定的 Skill 合入 `main`。[查看贡献指南](https://github.com/Tangsu-kwk/CloudPSS_SkillsHub/blob/skills/extensions/CONTRIBUTING.md)
