$ErrorActionPreference = "Stop"

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "   BOSS Auto Agent — 一键环境安装脚本 (Windows)" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

$RepoUrl = "https://github.com/qingcheng66/boss-auto-agent.git"
$TargetDir = "boss-auto-agent"

if (-not (Test-Path "main.py") -or -not (Test-Path "requirements.txt")) {
    if (Test-Path $TargetDir) {
        Set-Location $TargetDir
    } else {
        if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
            Write-Error "未检测到 git，请先安装 Git for Windows：https://git-scm.com/download/win"
            exit 1
        }
        git clone $RepoUrl $TargetDir
        Set-Location $TargetDir
    }
}

Write-Host "`n[1/3] 正在配置 Python 虚拟环境与依赖..."
$PyExe = $null
$PyArgs = @()
if (Get-Command python -ErrorAction SilentlyContinue) {
    $PyExe = "python"
} elseif (Get-Command py -ErrorAction SilentlyContinue) {
    $PyExe = "py"
    $PyArgs = @("-3")
} else {
    Write-Error "未检测到 Python 3.10+，请先安装 Python（勾选 Add python.exe to PATH）：https://www.python.org/downloads/windows/"
    exit 1
}

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    & $PyExe @PyArgs -m venv .venv
}

$PipExe = ".\.venv\Scripts\pip.exe"
try {
    & $PipExe install --upgrade pip -q
    & $PipExe install -r requirements.txt -q
} catch {
    Write-Host "  默认 PyPI 源较慢或失败，正在切换清华镜像源重试..." -ForegroundColor Yellow
    & $PipExe install --upgrade pip -q -i https://pypi.tuna.tsinghua.edu.cn/simple
    & $PipExe install -r requirements.txt -q -i https://pypi.tuna.tsinghua.edu.cn/simple
}
Write-Host "  ✓ Python 依赖安装完成" -ForegroundColor Green

Write-Host "`n[2/3] 正在检查 OpenCode CLI（可选）..."
Write-Host "  提示：如果你用 OpenCode Go API Key 等直连模式，可跳过 OpenCode CLI，完全不影响使用。" -ForegroundColor DarkGray
if (Get-Command opencode -ErrorAction SilentlyContinue) {
    Write-Host "  ✓ 已安装 OpenCode: $(opencode --version)" -ForegroundColor Green
} else {
    if (Get-Command npm -ErrorAction SilentlyContinue) {
        try {
            Write-Host "  正在尝试通过 npm 安装 opencode-ai（如网络较慢可跳过）..."
            npm install -g opencode-ai --registry=https://registry.npmmirror.com
            if (Get-Command opencode -ErrorAction SilentlyContinue) {
                Write-Host "  ✓ OpenCode 安装成功: $(opencode --version)" -ForegroundColor Green
            } else {
                Write-Host "  跳过 OpenCode CLI（不影响 API Key 直连模式）" -ForegroundColor Yellow
            }
        } catch {
            Write-Host "  跳过 OpenCode CLI（不影响 API Key 直连模式）：$($_.Exception.Message)" -ForegroundColor Yellow
        }
    } else {
        Write-Host "  未检测到 npm，跳过 OpenCode CLI 安装（不影响 API Key 直连模式）" -ForegroundColor Yellow
    }
}

Write-Host "`n[3/3] 正在初始化配置文件..."
if ((-not (Test-Path "config.yaml")) -and (Test-Path "config.example.yaml")) {
    Copy-Item "config.example.yaml" "config.yaml"
    Write-Host "  ✓ 已生成默认 config.yaml" -ForegroundColor Green
} else {
    Write-Host "  ✓ 保留已有 config.yaml" -ForegroundColor Green
}

Write-Host "`n============================================================" -ForegroundColor Cyan
Write-Host "环境安装完成！接下来只需 2 步：" -ForegroundColor Green
Write-Host "  1) 在 Chrome/Edge 脚本猫或篡改猴里新建脚本，粘贴以下文件内容并保存："
Write-Host "     $(Get-Location)\userscript\boss_ai_panel.user.js"
Write-Host "  2) 直接双击项目目录里的：启动BOSS助手.bat"
Write-Host "     （或在终端运行：.\.venv\Scripts\python.exe main.py serve）"
Write-Host "============================================================" -ForegroundColor Cyan
