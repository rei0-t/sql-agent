#!/usr/bin/env bash
# 一键更新并部署。
#
#   sudo bash deploy/aliyun/update.sh
#
# 为什么不直接 `git pull`：部署机上出现过太多次「本地改动会阻止合并」——
# 原因基本是换行被转换成 CRLF（Windows 上编辑过、或 git 开了 core.autocrlf），
# 于是每个文件都显示为已修改，`git pull` 直接 Aborting。
# 部署机上的代码就该等于远端，所以这里强制对齐：
#
#   git fetch + git reset --hard origin/main
#
# 安全性：.env.prod、deploy/aliyun/data/、Docker 数据卷都在 .gitignore 里，
# 不会被 reset 动到。真正的状态在它们那里，不在被跟踪的文件里。

set -euo pipefail

cd "$(dirname "$0")/../.."
ROOT="$(pwd)"

say() { printf '\n\033[1m==> %s\033[0m\n' "$1"; }
warn() { printf '\033[33m!! %s\033[0m\n' "$1"; }

if [[ $EUID -ne 0 ]]; then
  echo "请用 root 运行：sudo bash deploy/aliyun/update.sh" >&2
  exit 1
fi

# ---------- 1. 看看有没有会被丢掉的东西 ----------
if ! git diff --quiet || ! git diff --cached --quiet; then
  warn "工作区有本地改动，将被丢弃（只涉及 git 跟踪的文件）："
  git status --short | sed 's/^/      /' | head -20
  if git ls-files --error-unmatch .env.prod >/dev/null 2>&1; then
    warn ".env.prod 居然被 git 跟踪了 —— 请立刻把它从版本库里移除，先别继续"
    exit 1
  fi
fi

# ---------- 2. 对齐远端 ----------
say "拉取最新代码"
BEFORE="$(git rev-parse --short HEAD)"
git fetch origin
git reset --hard origin/main
AFTER="$(git rev-parse --short HEAD)"
echo "    $BEFORE → $AFTER  $(git log -1 --pretty=%s)"

# 换行自检：被跟踪的 .sh 必须是 LF，否则 bash 直接报 $'\r': command not found
if grep -lI $'\r' deploy/aliyun/*.sh >/dev/null 2>&1; then
  warn "检测到 CRLF，自动修正"
  sed -i 's/\r$//' deploy/aliyun/*.sh
fi

# ---------- 3. 部署 ----------
say "执行部署"
exec bash deploy/aliyun/install.sh