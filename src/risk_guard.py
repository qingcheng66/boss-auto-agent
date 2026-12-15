from __future__ import annotations

import random
import subprocess
import time
from typing import Any

from playwright.sync_api import Page

from src.db import Database


class RiskStopException(Exception):
    """Raised when a hard risk-control boundary (quota or Boss warning) is reached."""


class RiskGuard:
    """
    BOSS 直聘防风控与节奏控制器：
    1. 每日 / 每小时 / 单次启动三重配额熔断
    2. 正态/随机拟人化停顿 + 周期性"摸鱼休息"
    3. 实时检测滑块验证 / 安全警告 / 今日沟通上限弹窗并触发 macOS 声音告警
    """

    CAPTCHA_KEYWORDS = (
        "安全验证",
        "滑动验证",
        "请完成验证",
        "点击验证",
        "异常访问",
        "操作过于频繁",
        "账号存在异常",
    )
    DAILY_LIMIT_KEYWORDS = (
        "今日沟通人数已达上限",
        "沟通人数已达上限",
        "今日打招呼已达上限",
        "已达今日上限",
    )

    def __init__(self, risk_cfg: dict[str, Any], db: Database) -> None:
        self.cfg = risk_cfg
        self.db = db
        self.daily_limit: int = int(risk_cfg.get("daily_limit", 80))
        self.hourly_limit: int = int(risk_cfg.get("hourly_limit", 35))
        self.session_limit: int = int(risk_cfg.get("session_limit", 50))
        self.dry_run: bool = bool(risk_cfg.get("dry_run", False))
        self.sound_alert: bool = bool(risk_cfg.get("sound_alert_on_captcha", True))

        self.session_greeted: int = 0
        self._next_break_at: int = self._roll_next_break()

    def _roll_next_break(self) -> int:
        lo, hi = self.cfg.get("break_every_n", [15, 22])
        return self.session_greeted + random.randint(int(lo), int(hi))

    def _human_sleep(self, low: float, high: float, label: str = "") -> None:
        # Clamped Gaussian around midpoint for more natural human distribution
        mid = (low + high) / 2.0
        sigma = (high - low) / 4.0
        sec = max(low, min(high, random.gauss(mid, sigma)))
        if label:
            print(f"  [节奏] {label}，等待 {sec:.1f}s...")
        time.sleep(sec)

    def wait_read_jd(self, already_spent_sec: float = 0.0) -> None:
        lo, hi = self.cfg.get("read_jd_delay", [2.5, 5.5])
        target = random.uniform(float(lo), float(hi))
        remain = target - already_spent_sec
        if remain > 0.3:
            time.sleep(remain)

    def wait_after_greet(self) -> None:
        lo, hi = self.cfg.get("after_greet_delay", [4.0, 8.5])
        self._human_sleep(float(lo), float(hi), "打招呼后自然停顿")

    def wait_after_skip(self) -> None:
        lo, hi = self.cfg.get("skip_delay", [0.8, 2.0])
        time.sleep(random.uniform(float(lo), float(hi)))

    def check_quota(self) -> None:
        if self.session_greeted >= self.session_limit:
            raise RiskStopException(f"已达本次启动打招呼上限（{self.session_greeted}/{self.session_limit}），自动收工")
        today = self.db.count_today_greetings()
        if today >= self.daily_limit:
            raise RiskStopException(f"已达今日打招呼上限（{today}/{self.daily_limit}），触发防风控停机")
        last_hour = self.db.count_last_hour_greetings()
        if last_hour >= self.hourly_limit:
            raise RiskStopException(f"已达近 1 小时打招呼上限（{last_hour}/{self.hourly_limit}），暂停防风控")

    def on_greet_success(self) -> None:
        self.session_greeted += 1
        if self.session_greeted >= self._next_break_at:
            lo, hi = self.cfg.get("break_duration_sec", [40, 85])
            sec = random.uniform(float(lo), float(hi))
            print(f"\n☕ [防风控休息] 本次已沟通 {self.session_greeted} 个岗位，模拟人工休息 {sec:.0f} 秒...\n")
            time.sleep(sec)
            self._next_break_at = self._roll_next_break()

    def alert_user(self, message: str) -> None:
        print(f"\n🚨 [风控告警] {message}\n")
        if self.sound_alert:
            try:
                subprocess.run(
                    ["afplay", "/System/Library/Sounds/Glass.aiff"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3,
                )
            except Exception:
                pass

    def inspect_page_risk(self, page: Page) -> None:
        """Inspect current page for Boss Zhipin captcha, warning, or daily limit dialogs."""
        url = page.url or ""
        if "verify-slider" in url or "safe/verify" in url:
            self.alert_user("检测到 BOSS 直聘安全滑块验证页！请手动完成验证，或按 Ctrl+C 退出。")
            raise RiskStopException("触发 BOSS 安全验证页，已安全暂停")

        try:
            # Check visible modal/dialog text quickly
            modal_text = page.evaluate(
                """() => {
                    const sels = ['.dialog-wrap', '.boss-popup__wrapper', '.geetest_panel', '.verify-slider', '.toast'];
                    return sels.map(s => Array.from(document.querySelectorAll(s)).map(e => e.innerText || '').join(' ')).join(' ');
                }"""
            )
        except Exception:
            modal_text = ""

        for kw in self.DAILY_LIMIT_KEYWORDS:
            if kw in modal_text:
                self.alert_user(f"检测到 BOSS 官方提示：{kw}，立即停机保护账号！")
                raise RiskStopException(f"触发 BOSS 官方上限：{kw}")

        for kw in self.CAPTCHA_KEYWORDS:
            if kw in modal_text:
                self.alert_user(f"检测到风控弹窗（{kw}），立即停机！")
                raise RiskStopException(f"触发 BOSS 风控弹窗：{kw}")
