#!/usr/bin/env bash
# 按插件所需的 Skill 创建相对符号链接。
#
# Windows 前置条件（二选一）：
#   1. 开启"开发者模式"：设置 → 系统 → 开发者选项 → 打开；
#   2. 或在管理员终端运行本脚本。
# macOS / Linux / 已开启开发者模式的 git-bash 直接运行：bash setup-symlinks.sh
#
# 提交前自检：git ls-files --stage | grep 120000
#   （120000 = git 以符号链接记录；若看到实际文件内容说明链接没建成，勿提交副本）

set -euo pipefail
cd "$(dirname "$0")"
export MSYS=winsymlinks:nativestrict

link() {
  local target="$1" path="$2"
  if [ -L "$path" ]; then
    if [ "$(readlink "$path")" != "$target" ]; then
      echo "错误: $path 指向意外的目标，请核对 Git 中的链接" >&2
      exit 1
    fi
    echo "已是符号链接，跳过: $path"
    return
  fi
  if [ -e "$path" ]; then
    echo "错误: $path 已存在且不是符号链接，请先手动处理" >&2
    exit 1
  fi
  mkdir -p "$(dirname "$path")"
  ln -s "$target" "$path"
  echo "已创建: $path -> $target"
}

# 短路插件只引用这三个 Skill。
for skill in cloudpss-diagram-modeling short-circuit-analysis generate-simulation-report; do
  link "../../../skills/$skill" "plugins/short-circuit-analysis/skills/$skill"
done

# N-1 Analysis
link ../../../skills/n-1-analysis plugins/n-1-analysis/skills/n-1-analysis

# cloudpss-sdk-modeling：SDK 通用建模智能体，只挂载识图建模这一个 Skill。
link ../../../skills/cloudpss-diagram-modeling plugins/cloudpss-sdk-modeling/skills/cloudpss-diagram-modeling

link ../../../skills/coupled-sweep-analysis plugins/coupled-sweep-analysis/skills/coupled-sweep-analysis

echo
echo "完成。验证读取链路：cat plugins/cloudpss-sdk-modeling/skills/cloudpss-diagram-modeling/SKILL.md | head -3"
