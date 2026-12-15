#!/usr/bin/env bash
set -euo pipefail

REPO_URL="https://github.com/qingcheng66/boss-auto-agent.git"
TARGET_DIR="boss-auto-agent"

echo "============================================================"
echo "   🚀 BOSS Auto Agent — 一键环境安装脚本 (macOS / Linux)"
echo "============================================================"

# 1. 如果不在项目目录内，则自动克隆仓库
if [[ ! -f "main.py" || ! -f "requirements.txt" ]]; then
  if [[ -d "$TARGET_DIR" ]]; then
    echo "📁 检测到已存在目录 $TARGET_DIR，直接进入更新..."
    cd "$TARGET_DIR"
  else
    echo "📥 正在克隆仓库 $REPO_URL ..."
    command -v git >/dev/null 2>&1 || { echo "❌ 请先安装 git"; exit 1; }
    git clone "$REPO_URL" "$TARGET_DIR"
    cd "$TARGET_DIR"
  fi
fi

# 2. 检查 Python 3.10+ 并创建虚拟环境 + 安装依赖
echo ""
echo "[1/3] 正在配置 Python 虚拟环境与依赖..."
PYTHON_BIN=""
for cand in python3.14 python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$cand" >/dev/null 2>&1; then
    if "$cand" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" 2>/dev/null; then
      PYTHON_BIN="$cand"
      break
    fi
  fi
done

if [[ -z "$PYTHON_BIN" ]]; then
  echo "❌ 未检测到 Python 3.10+，请先安装 Python 3.10 或更高版本（macOS 可运行: brew install python）"
  exit 1
fi

echo "  ✓ 使用 $($PYTHON_BIN --version)"
if [[ ! -d ".venv" ]]; then
  "$PYTHON_BIN" -m venv .venv
fi
.venv/bin/pip install --upgrade pip -q || .venv/bin/pip install --upgrade pip -i https://pypi.tuna.tsinghua.edu.cn/simple -q
.venv/bin/pip install -r requirements.txt -q || .venv/bin/pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple -q
echo "  ✓ Python 依赖安装完成"

# 3. 检查并自动安装 OpenCode CLI（用于本地免费大模型，支持国内 npm 镜像兜底）
echo ""
echo "[2/3] 正在检查 OpenCode CLI（提供本地免费模型）..."
if command -v opencode >/dev/null 2>&1; then
  echo "  ✓ 已安装 OpenCode: $(opencode --version 2>&1 | head -n 1)"
else
  echo "  ⏳ 未检测到 opencode，正在自动安装..."
  INSTALLED_OC=0
  if [[ "$(uname -s)" == "Darwin" ]] && command -v brew >/dev/null 2>&1; then
    brew install anomalyco/tap/opencode && INSTALLED_OC=1 || true
  fi
  if [[ "$INSTALLED_OC" -eq 0 ]]; then
    curl -fsSL --connect-timeout 8 https://opencode.ai/install | bash && INSTALLED_OC=1 || true
  fi
  if [[ "$INSTALLED_OC" -eq 0 ]] && command -v npm >/dev/null 2>&1; then
    echo "  🌐 官方源较慢，正在切换国内 npmmirror 镜像安装 opencode-ai..."
    npm install -g opencode-ai --registry=https://registry.npmmirror.com && INSTALLED_OC=1 || true
  fi
  export PATH="$HOME/.opencode/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
  if command -v opencode >/dev/null 2>&1; then
    echo "  ✓ OpenCode 安装成功: $(opencode --version 2>&1 | head -n 1)"
  else
    echo "  ⚠️  未能自动安装 OpenCode，请手动运行（国内推荐 npm 镜像）："
    echo "     npm install -g opencode-ai --registry=https://registry.npmmirror.com"
  fi
fi

# 4. 初始化默认配置与启动权限
echo ""
echo "[3/3] 正在初始化配置文件..."
if [[ ! -f "config.yaml" && -f "config.example.yaml" ]]; then
  cp config.example.yaml config.yaml
  echo "  ✓ 已生成默认 config.yaml"
else
  echo "  ✓ 保留已有 config.yaml"
fi
chmod +x "启动BOSS助手.command" 2>/dev/null || true

echo ""
echo "============================================================"
echo "✅ 环境一键安装完成！接下来只需 2 步："
echo "  1) 在 Chrome 脚本猫/篡改猴里新建脚本，粘贴以下文件内容并保存："
echo "     $(pwd)/userscript/boss_ai_panel.user.js"
echo "  2) 启动本地免费 AI 服务："
echo "     macOS 可直接双击：启动BOSS助手.command"
echo "     或终端运行：cd $(pwd) && .venv/bin/python main.py serve"
echo "============================================================"
