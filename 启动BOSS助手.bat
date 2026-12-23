@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"

echo ============================================================
echo      BOSS AI 选岗服务（支持 OpenCode Go 直连 API / 本地免费 Agent）
echo ============================================================

if not exist ".venv\Scripts\python.exe" (
    echo [提示] 未检测到 .venv 虚拟环境，请先在 PowerShell 运行一键安装脚本：
    echo   irm https://raw.githubusercontent.com/qingcheng66/boss-auto-agent/main/install.ps1 ^| iex
    echo.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" main.py stats
".venv\Scripts\python.exe" main.py serve

echo.
echo 服务已安全关闭。
pause
