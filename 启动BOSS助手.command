#!/bin/zsh
set -u

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$PROJECT_DIR" || exit 1
PYTHON="$PROJECT_DIR/.venv/bin/python"

clear
echo "============================================================"
echo "     🚀 BOSS AI 选岗服务（支持直连大模型 API / 本地免费 Agent）"
echo "============================================================"
"$PYTHON" main.py stats
"$PYTHON" main.py serve

echo ""
echo "✅ 服务已安全关闭。"
read -r "?按回车关闭窗口..."
