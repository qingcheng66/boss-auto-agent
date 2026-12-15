$ErrorActionPreference = "Stop"

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "   🚀 BOSS Auto Agent — 一键环境安装脚本 (Windows)" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

$RepoUrl = "https://github.com/qingcheng66/boss-auto-agent.git"
$TargetDir = "boss-auto-agent"

if (-not (Test-Path "main.py") -or -not (Test-Path "requirements.txt")) {
    if (Test-Path $TargetDir) {
        Set-Location $TargetDir
    } else {
        if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
            Write-Error "未检测到 git，请先安装 Git for Windows。"
            exit 1
        }
        git clone $RepoUrl $TargetDir
        Set-Location $TargetDir
    }
}

Write-Host "`n[1/3] 正在配置 Python 虚拟环境与依赖..."
$PyCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $PyCmd) {
    Write-Error "未检测到 Python 3.10+，请先安装 Python 并勾选 Add to PATH。"
    exit 1
}
if (-not (Test-Path ".venv")) {
    python -m venv .venv
}
.\.venv\Scripts\pip.exe install --upgrade pip -q
.\.venv\Scripts\pip.exe install -r requirements.txt -q
Write-Host "  ✓ Python 依赖安装完成" -ForegroundColor Green

Write-Host "`n[2/3] 正在检查 OpenCode CLI..."
if (Get-Command opencode -ErrorAction SilentlyContinue) {
    Write-Host "  ✓ 已安装 OpenCode: $(opencode --version)" -ForegroundColor Green
} else {
    Write-Host "  ⏳ 正在通过 npm 安装 opencode-ai..."
    if (Get-Command npm -ErrorAction SilentlyContinue) {
        npm install -g opencode-ai
    } else {
        Write-Warning "未检测到 npm，请前往 https://opencode.ai 手动安装 OpenCode CLI。"
    }
}

Write-Host "`n[3/3] 正在初始化配置文件..."
if ((-not (Test-Path "config.yaml")) -and (Test-Path "config.example.yaml")) {
    Copy-Item "config.example.yaml" "config.yaml"
    Write-Host "  ✓ 已生成默认 config.yaml" -ForegroundColor Green
}

Write-Host "`n============================================================" -ForegroundColor Cyan
Write-Host "✅ 环境安装完成！接下来只需 2 步：" -ForegroundColor Green
Write-Host "  1) 在浏览器脚本猫/篡改猴里导入：$(Get-Location)\userscript\boss_ai_panel.user.js"
Write-Host "  2) 启动本地免费 AI 服务：.\.venv\Scripts\python.exe main.py serve"
Write-Host "============================================================" -ForegroundColor Cyan
