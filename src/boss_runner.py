from __future__ import annotations

import atexit
import os
import random
import signal
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx
from playwright.sync_api import Browser, BrowserContext, Page, sync_playwright

from src.db import Database
from src.filter_engine import FilterEngine
from src.llm_client import FreeOpenCodeClient
from src.risk_guard import RiskGuard, RiskStopException


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _launch_clean_chrome(user_data_dir: Path, start_url: str) -> tuple[subprocess.Popen[bytes], int]:
    """
    Launch real Google Chrome directly WITHOUT Playwright's --enable-automation / --no-sandbox flags,
    so BOSS 直聘 sees a 100% genuine browser (navigator.webdriver === false, no warning banner).
    """
    chrome_bin = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    if not Path(chrome_bin).exists():
        raise FileNotFoundError(f"未找到本机 Google Chrome: {chrome_bin}")

    port = _find_free_port()
    user_data_dir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        [
            chrome_bin,
            f"--remote-debugging-port={port}",
            f"--user-data-dir={user_data_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            start_url,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )

    deadline = time.time() + 15
    with httpx.Client(trust_env=False, timeout=2.0) as client:
        while time.time() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"Chrome 启动退出，退出码: {proc.returncode}")
            try:
                r = client.get(f"http://127.0.0.1:{port}/json/version")
                if r.status_code == 200:
                    return proc, port
            except Exception:
                pass
            time.sleep(0.3)

    raise TimeoutError("等待原生 Chrome 调试端口就绪超时")


class BossAutoRunner:
    """
    Deterministic Playwright automation for BOSS 直聘 job screening + greeting.
    Browser actions are strictly deterministic; AI (FreeOpenCodeClient) is only called
    for JD semantic scoring on jobs that pass L0+L1 rules.
    """

    def __init__(
        self,
        cfg: dict[str, Any],
        project_root: Path,
        db: Database,
        llm: FreeOpenCodeClient,
        filter_engine: FilterEngine,
        risk_guard: RiskGuard,
    ) -> None:
        self.cfg = cfg
        self.project_root = project_root
        self.db = db
        self.llm = llm
        self.filter_engine = filter_engine
        self.risk_guard = risk_guard
        self.browser_cfg = cfg.get("browser", {})
        self.candidate_summary = cfg.get("candidate", {}).get("summary", "")

    def _extract_card_info(self, card: Any) -> dict[str, str]:
        return card.evaluate(
            """(el) => {
                const pick = (sels) => {
                    for (const s of sels) {
                        const n = el.querySelector(s);
                        if (n && n.textContent && n.textContent.trim()) return n.textContent.trim();
                    }
                    return '';
                };
                const tags = Array.from(el.querySelectorAll('.tag-list li, .job-tag, .tag'))
                    .map(n => (n.textContent || '').trim()).filter(Boolean);
                const exp = tags.find(t => /(应届|不限|年|在校)/.test(t)) || '';
                const edu = tags.find(t => /(本科|硕士|博士|大专|学历)/.test(t)) || '';
                const imgAlt = el.querySelector('.job-tag-icon')?.getAttribute('alt') || '';
                return {
                    job_name: pick(['.job-name', '.job-title']),
                    salary: pick(['.salary', '.job-salary']),
                    company_name: pick(['.company-name', '.boss-name']),
                    location: pick(['.job-area', '.company-location', '.job-address-desc']),
                    experience: exp,
                    education: edu,
                    tags_text: [imgAlt, ...tags].filter(Boolean).join(' ')
                };
            }"""
        )

    def _extract_detail_pane(self, page: Page) -> dict[str, str]:
        return page.evaluate(
            """() => {
                const online = document.querySelector('.boss-online-tag');
                let active = '未知';
                if (online && online.textContent.trim()) {
                    active = online.textContent.trim();
                } else {
                    const actEl = document.querySelector('.boss-active-time');
                    if (actEl && actEl.textContent.trim()) active = actEl.textContent.trim();
                }
                const jdEl = document.querySelector('.job-detail-body .desc, .job-sec-text, .job-detail-body');
                const jdText = jdEl ? (jdEl.innerText || '').trim() : '';
                const hrEl = document.querySelector('.boss-info-attr, .job-boss-info .name');
                const hrInfo = hrEl ? (hrEl.innerText || '').replace(/\\s+/g, ' ').trim() : '';
                const btn = document.querySelector('a.op-btn-chat');
                const btnText = btn ? (btn.textContent || '').trim() : '';
                return { active_status: active, jd_text: jdText, hr_info: hrInfo, chat_btn_text: btnText };
            }"""
        )

    def _dismiss_greeting_modal(self, page: Page) -> None:
        time.sleep(random.uniform(1.2, 2.2))
        try:
            stay_btn = page.locator(".default-btn.cancel-btn", has_text="留在此页").first
            if stay_btn.is_visible(timeout=2500):
                stay_btn.click()
                time.sleep(random.uniform(0.6, 1.2))
                return
        except Exception:
            pass
        # Fallback: press Escape if a modal is blocking
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass

    def _scroll_job_list(self, page: Page) -> None:
        page.evaluate(
            """() => {
                const box = document.querySelector('.rec-job-list, .search-job-result, .job-list-container');
                if (box && box.scrollHeight > box.clientHeight) {
                    box.scrollBy({ top: 700, behavior: 'smooth' });
                } else {
                    window.scrollBy({ top: 700, behavior: 'smooth' });
                }
            }"""
        )
        time.sleep(random.uniform(1.5, 2.8))

    def _process_page(self, page: Page) -> None:
        seen_in_run: set[str] = set()
        empty_scrolls = 0

        while True:
            self.risk_guard.check_quota()
            self.risk_guard.inspect_page_risk(page)

            cards = page.locator("li.job-card-box")
            count = cards.count()
            if count == 0:
                print("⚠️  当前页面未检测到职位卡片（li.job-card-box），等待 3 秒重试...")
                time.sleep(3)
                empty_scrolls += 1
                if empty_scrolls >= 4:
                    print("未找到职位列表，结束本次任务。")
                    return
                continue

            new_found_in_batch = 0
            for idx in range(count):
                self.risk_guard.check_quota()
                self.risk_guard.inspect_page_risk(page)

                card = cards.nth(idx)
                try:
                    info = self._extract_card_info(card)
                except Exception:
                    continue

                card_key = f"{info['company_name']}|{info['job_name']}|{info['location']}"
                if not info["job_name"] or card_key in seen_in_run:
                    continue
                seen_in_run.add(card_key)
                new_found_in_batch += 1

                # ---- L0 + L1 快速过滤（不点击卡片，零耗时） ----
                decision = self.filter_engine.check_l0_and_l1(info)
                if not decision.passed:
                    print(f"  [跳过 {decision.stage}] {info['company_name']} - {info['job_name']} | {decision.reason}")
                    self.db.log_decision(
                        job_uid=decision.job_uid,
                        company_name=info["company_name"],
                        job_name=info["job_name"],
                        stage=decision.stage,
                        passed=False,
                        reason=decision.reason,
                    )
                    continue

                # ---- 点开卡片查看活跃度与完整 JD ----
                try:
                    card.scroll_into_view_if_needed(timeout=3000)
                    time.sleep(random.uniform(0.3, 0.8))
                    card.click(timeout=3000)
                    time.sleep(random.uniform(1.2, 2.2))
                except Exception as e:
                    print(f"  [跳过 点击失败] {info['company_name']} - {info['job_name']}: {e}")
                    continue

                self.risk_guard.inspect_page_risk(page)
                detail = self._extract_detail_pane(page)

                if detail["chat_btn_text"] != "立即沟通":
                    print(
                        f"  [跳过 已沟通/不可聊] {info['company_name']} - {info['job_name']} "
                        f"(按钮: {detail['chat_btn_text'] or '无'})"
                    )
                    self.risk_guard.wait_after_skip()
                    continue

                ok_active, active_reason = self.filter_engine.check_active_status(detail["active_status"])
                if not ok_active:
                    print(f"  [跳过 L1_ACTIVE] {info['company_name']} - {info['job_name']} | {active_reason}")
                    self.db.log_decision(
                        job_uid=decision.job_uid,
                        company_name=info["company_name"],
                        job_name=info["job_name"],
                        stage="L1_ACTIVE",
                        passed=False,
                        reason=active_reason,
                    )
                    self.risk_guard.wait_after_skip()
                    continue

                # ---- L2 AI 精准打分（本地免费 opencode serve） ----
                full_job = {**info, **detail}
                score_res = self.llm.score_job(self.candidate_summary, full_job)
                print(
                    f"  [L2 AI] {info['company_name']} - {info['job_name']} ({info['salary']}) | "
                    f"分数={score_res.score} | 通过={score_res.passed} | {score_res.reason} "
                    f"[{score_res.model_used}, {score_res.elapsed_sec}s]"
                )
                self.db.log_decision(
                    job_uid=decision.job_uid,
                    company_name=info["company_name"],
                    job_name=info["job_name"],
                    stage="L2_AI",
                    passed=score_res.passed,
                    ai_score=score_res.score,
                    reason=score_res.reason,
                )
                if not score_res.passed:
                    self.risk_guard.wait_after_skip()
                    continue

                # 补足阅读 JD 的自然停顿（扣除 AI 推理已消耗时间）
                self.risk_guard.wait_read_jd(already_spent_sec=score_res.elapsed_sec)

                # ---- 执行打招呼（或 Dry-Run） ----
                if self.risk_guard.dry_run:
                    print(f"  🧪 [DRY-RUN 试运行] 命中目标岗位，未实际点击：{info['company_name']} - {info['job_name']}")
                    continue

                chat_btn = page.locator("a.op-btn-chat", has_text="立即沟通").first
                if not chat_btn.is_visible(timeout=2000):
                    continue

                chat_btn.click()
                self._dismiss_greeting_modal(page)
                self.risk_guard.inspect_page_risk(page)

                self.db.record_application(
                    job_uid=decision.job_uid,
                    company_name=info["company_name"],
                    company_norm=decision.company_norm,
                    job_name=info["job_name"],
                    location=info["location"],
                    salary=info["salary"],
                    experience=info["experience"],
                    education=info["education"],
                    hr_info=detail["hr_info"],
                    active_status=detail["active_status"],
                    jd_text=detail["jd_text"],
                    ai_score=score_res.score,
                    ai_reason=score_res.reason,
                    status="applied",
                    source="boss_agent",
                )
                self.risk_guard.on_greet_success()
                print(
                    f"  ✅ [已打招呼] ({self.risk_guard.session_greeted}/{self.risk_guard.session_limit}) "
                    f"{info['company_name']} - {info['job_name']} | 评分 {score_res.score}"
                )
                self.risk_guard.wait_after_greet()

            if new_found_in_batch == 0:
                empty_scrolls += 1
                if empty_scrolls >= 4:
                    print("📌 当前搜索结果已到底部，无更多新岗位，自动结束。")
                    return
            else:
                empty_scrolls = 0

            self._scroll_job_list(page)

    def run(self) -> None:
        mode = self.browser_cfg.get("mode", "persistent")
        close_on_exit = bool(self.browser_cfg.get("close_browser_on_exit", True))
        start_url = self.browser_cfg.get("start_url", "https://www.zhipin.com/web/geek/job")
        chrome_proc: subprocess.Popen[bytes] | None = None

        def _cleanup_chrome() -> None:
            nonlocal chrome_proc
            if chrome_proc is not None and close_on_exit:
                proc = chrome_proc
                chrome_proc = None
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                    proc.wait(timeout=5)
                except Exception:
                    try:
                        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                    except Exception:
                        pass

        atexit.register(_cleanup_chrome)

        with sync_playwright() as p:
            browser: Browser | None = None
            context: BrowserContext | None = None
            try:
                debug_port: int | None = None
                if mode == "cdp":
                    cdp_url = self.browser_cfg.get("cdp_url", "http://127.0.0.1:9222")
                    print(f"🔗 将在确认登录后通过 CDP 连接已有 Chrome: {cdp_url}")
                else:
                    user_data_dir = (self.project_root / self.browser_cfg.get("user_data_dir", "data/chrome_profile")).resolve()
                    login_url = "https://www.zhipin.com/web/user/?ka=header-login"
                    print(f"🌐 正在启动纯净原生 Chrome（登录期间完全不挂载 Playwright/CDP，彻底避免反复跳转）...")
                    chrome_proc, debug_port = _launch_clean_chrome(user_data_dir, login_url)

                print("\n============================================================")
                print("纯净 Chrome 已打开，此时 Playwright 尚未接入，请放心操作：")
                print("  1) 在 Chrome 里完成扫码登录（已登录会自动跳过）")
                print("  2) 登录后点顶部「职位」，选好城市 / 搜好你想投的岗位列表")
                print("  3) 确认页面已经显示出职位列表，再回到本终端窗口输入 y 按回车开始")
                print("     （输入 q 按回车可随时退出）")
                print("============================================================")

                while True:
                    ans = input("👉 登录并打开职位列表页后，请输入 y 开始（q 退出）: ").strip().lower()
                    if ans in ("q", "quit", "exit"):
                        print("👋 已取消运行，正在安全退出...")
                        return
                    if ans not in ("y", "yes", "go"):
                        print("  ⏳ 已暂停等待中，请完成登录并打开职位列表后再输入 y 回车。")
                        continue

                    # 登录完成后才挂载 CDP，避开 BOSS 登录态校验期的反爬重定向
                    if browser is None:
                        target_cdp = (
                            self.browser_cfg.get("cdp_url", "http://127.0.0.1:9222")
                            if mode == "cdp"
                            else f"http://127.0.0.1:{debug_port}"
                        )
                        print(f"🔗 正在接入已登录的 Chrome ({target_cdp})...")
                        browser = p.chromium.connect_over_cdp(target_cdp)
                        context = browser.contexts[0]

                    assert context is not None
                    # 自动复用包含 zhipin 的最新标签页
                    zhipin_pages = [pg for pg in context.pages if "zhipin.com" in (pg.url or "")]
                    if not zhipin_pages:
                        print("  ⚠️  未检测到已打开的 BOSS 直聘标签页，请先在 Chrome 打开 zhipin.com 职位列表页再输入 y。")
                        continue
                    page = zhipin_pages[-1]

                    cur_url = page.url or ""
                    if "/web/user" in cur_url or "login" in cur_url:
                        print(f"  ⚠️  检测到当前仍在登录页 ({cur_url})，请先完成扫码登录再输入 y。")
                        continue

                    try:
                        card_cnt = page.locator("li.job-card-box").count()
                    except Exception:
                        card_cnt = 0

                    if card_cnt == 0:
                        print(
                            f"  ⚠️  当前页面 ({cur_url}) 未检测到职位列表卡片。\n"
                            "     请先在 Chrome 里点进「职位」搜索/推荐列表页，看到岗位后再输入 y。"
                        )
                        continue

                    print(f"  ✅ 已确认登录且检测到 {card_cnt} 个职位卡片，开始自动筛选！")
                    break

                self._process_page(page)

            except RiskStopException as e:
                print(f"\n🛑 {e}")
            except KeyboardInterrupt:
                print("\n👋 收到手动退出信号 (Ctrl+C)，正在安全清理...")
            finally:
                if close_on_exit:
                    print("🧹 正在自动关闭浏览器...")
                    if browser is not None:
                        try:
                            browser.close()
                        except Exception:
                            pass
                    _cleanup_chrome()
