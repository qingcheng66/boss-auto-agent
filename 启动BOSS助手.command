#!/bin/zsh
set -u

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$PROJECT_DIR" || exit 1
PYTHON="$PROJECT_DIR/.venv/bin/python"

clear
echo "============================================================"
echo "     🚀 BOSS 免费 AI 选岗服务（双击即启 · 零 Go 套餐消耗）"
echo "============================================================"
"$PYTHON" main.py stats
echo ""
"$PYTHON" main.py serve

echo ""
echo "✅ 服务已安全关闭。"
read -r "?按回车关闭窗口..."
