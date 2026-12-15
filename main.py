#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

import yaml

from src.boss_runner import BossAutoRunner
from src.db import Database
from src.filter_engine import FilterEngine
from src.import_history import import_scriptcat_records
from src.llm_client import FreeOpenCodeClient
from src.risk_guard import RiskGuard
from src.server import run_local_server

PROJECT_ROOT = Path(__file__).resolve().parent


def load_config(config_path: Path) -> dict[str, Any]:
    if not config_path.exists():
        example_path = PROJECT_ROOT / "config.example.yaml"
        if example_path.exists():
            config_path.write_text(example_path.read_text(encoding="utf-8"), encoding="utf-8")
            print(f"ℹ️  未找到 {config_path.name}，已自动从 config.example.yaml 初始化默认配置。")
    with config_path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def cmd_stats(cfg: dict[str, Any]) -> None:
    db = Database(PROJECT_ROOT / cfg["database"]["path"])
    try:
        st = db.get_stats()
        print("📊 本地数据库统计：")
        print(f"  - 历史累计打招呼：{st['total_applications']} 条")
        print(f"  - 覆盖不重复公司：{st['unique_companies']} 家")
        print(f"  - 今日已打招呼  ：{st['today_greetings']} / {cfg['risk_control']['daily_limit']}")
        print(f"  - 近 1 小时次数 ：{st['last_hour_greetings']} / {cfg['risk_control']['hourly_limit']}")
    finally:
        db.close()


def cmd_import(cfg: dict[str, Any], json_file: str) -> None:
    db = Database(PROJECT_ROOT / cfg["database"]["path"])
    try:
        aliases = cfg.get("filters", {}).get("company_alias_groups", [])
        inserted, skipped = import_scriptcat_records(json_file, db, aliases)
        print(f"✅ 导入完成：新增 {inserted} 条，跳过重复/无效 {skipped} 条。")
        st = db.get_stats()
        print(f"   当前库内共 {st['total_applications']} 条记录，覆盖 {st['unique_companies']} 家公司。")
    finally:
        db.close()


def cmd_test_ai(cfg: dict[str, Any]) -> None:
    print("🚀 正在临时冷启动 opencode serve --pure（仅使用免费模型，不消耗 Go 套餐）...")
    with FreeOpenCodeClient(cfg["llm"]) as llm:
        sample_job = {
            "job_name": "Java 后端开发工程师（应届/1-3年）",
            "company_name": "某互联网科技公司",
            "salary": "15-22K",
            "location": "杭州·滨江区",
            "experience": "1-3年",
            "education": "本科",
            "jd_text": "负责核心业务后端微服务开发，技术栈 Java / Spring Boot / MySQL / Redis，欢迎优秀应届生及 1-3 年开发者。",
        }
        prompt_text = cfg.get("prompt_screening", {}).get("user_prompt") or cfg.get("candidate", {}).get("summary", "")
        res = llm.score_job(prompt_text, sample_job)
        print(f"✅ 免费模型测试成功：{res}")
    print("🧹 opencode serve 已自动关闭回收。")


def cmd_run(cfg: dict[str, Any], dry_run: bool, no_ai: bool) -> None:
    if dry_run:
        cfg["risk_control"]["dry_run"] = True
    if no_ai:
        cfg["llm"]["enabled"] = False

    db = Database(PROJECT_ROOT / cfg["database"]["path"])
    try:
        st = db.get_stats()
        print(
            f"📊 启动前状态：历史库 {st['total_applications']} 条 | "
            f"今日已打招呼 {st['today_greetings']}/{cfg['risk_control']['daily_limit']} | "
            f"模式={'试运行(DRY-RUN)' if cfg['risk_control']['dry_run'] else '正式打招呼'}"
        )

        filter_engine = FilterEngine(cfg, db)
        risk_guard = RiskGuard(cfg["risk_control"], db)
        risk_guard.check_quota()

        if cfg["llm"]["enabled"]:
            print("🚀 正在随用随启临时 opencode serve（免费模型模式，绝不消耗 Go 套餐）...")

        # Context manager guarantees opencode serve is killed cleanly on ANY exit
        with FreeOpenCodeClient(cfg["llm"]) as llm:
            runner = BossAutoRunner(cfg, PROJECT_ROOT, db, llm, filter_engine, risk_guard)
            runner.run()

        if cfg["llm"]["enabled"]:
            print("🧹 临时 opencode serve 子进程已自动回收，后台零残留。")
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="BOSS 直聘 AI 精准筛选与防风控自动打招呼助手（Phase 1）")
    parser.add_argument("-c", "--config", default=str(PROJECT_ROOT / "config.yaml"), help="配置文件路径")
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="启动本地 AI 筛选服务（配合日常 Chrome 悬浮面板操作，零反爬，推荐）")
    p_serve.add_argument("--port", type=int, default=18765, help="本地监听端口（默认 18765）")
    p_serve.add_argument("--no-ai", action="store_true", help="跳过 L2 AI 打分，仅本地规则")

    p_run = sub.add_parser("run", help="Playwright 独立浏览器模式")
    p_run.add_argument("--dry-run", action="store_true", help="试运行模式：只做筛选和 AI 打分，不真正点击立即沟通")
    p_run.add_argument("--no-ai", action="store_true", help="跳过 L2 AI 打分，仅使用 L0/L1 本地规则筛选")

    p_imp = sub.add_parser("import", help="导入脚本猫导出的历史打招呼 JSON 到本地 SQLite")
    p_imp.add_argument("json_file", help="boss_greeting_records.json 路径")

    sub.add_parser("stats", help="查看本地数据库与今日配额统计")
    sub.add_parser("test-ai", help="测试临时冷启动 opencode serve 免费模型打分与自动回收")

    args = parser.parse_args()
    cfg = load_config(Path(args.config))

    if args.command == "stats":
        cmd_stats(cfg)
    elif args.command == "import":
        cmd_import(cfg, args.json_file)
    elif args.command == "test-ai":
        cmd_test_ai(cfg)
    elif args.command == "serve":
        run_local_server(cfg, PROJECT_ROOT, config_path=Path(args.config), port=args.port, no_ai=args.no_ai)
    elif args.command == "run":
        cmd_run(cfg, dry_run=args.dry_run, no_ai=args.no_ai)


if __name__ == "__main__":
    main()
