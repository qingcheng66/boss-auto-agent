#!/usr/bin/env python3
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

# 防止 Windows GBK 控制台输出中文/emoji 时报 UnicodeEncodeError
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import yaml

from src.boss_runner import BossAutoRunner
from src.db import Database
from src.filter_engine import FilterEngine
from src.import_history import import_scriptcat_records
from src.llm_client import AGY_MODELS, API_PRESETS, OPENCODE_FREE_MODELS, OPENCODE_GO_MODELS, FreeOpenCodeClient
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


def save_config(cfg: dict[str, Any], config_path: Path) -> None:
    with config_path.open("w", encoding="utf-8") as f:
        yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False)


def _mask_key(key: str) -> str:
    k = (key or "").strip()
    if not k:
        return "(未设置)"
    if len(k) <= 10:
        return k[:2] + "****" + k[-2:]
    return k[:4] + "****" + k[-4:]


def _describe_current_llm(cfg: dict[str, Any]) -> str:
    llm_cfg = cfg.get("llm", {})
    mode = str(llm_cfg.get("mode") or "opencode").strip().lower()
    if mode == "api":
        api_cfg = llm_cfg.get("api") or {}
        preset = str(api_cfg.get("preset") or "custom")
        pname = str(api_cfg.get("provider_name") or API_PRESETS.get(preset, {}).get("name") or preset)
        model = str(api_cfg.get("model") or "")
        return f"直连 API · {pname} / {model}"
    if mode == "agy":
        model = str(llm_cfg.get("agy_primary_model") or (llm_cfg.get("agy_models") or AGY_MODELS)[0])
        return f"Antigravity CLI (agy) · {model}"
    provider_id = str(llm_cfg.get("provider_id") or "opencode")
    model = str(llm_cfg.get("primary_model") or (llm_cfg.get("models") or ["deepseek-v4.1-flash-free"])[0])
    if provider_id == "opencode-go" and not bool(llm_cfg.get("strict_free_only", True)):
        return f"OpenCode Go 套餐（极速）· {model}"
    return f"OpenCode 免费模型 · {model}"


def _configure_api_interactive(cfg: dict[str, Any], config_path: Path) -> None:
    llm_cfg = cfg.setdefault("llm", {})
    prev_api = dict(llm_cfg.get("api") or {})
    preset_keys = list(API_PRESETS.keys())

    while True:
        print("\n📡 请选择大模型 API 平台：")
        for idx, pk in enumerate(preset_keys, 1):
            meta = API_PRESETS[pk]
            mark = " (上次使用)" if prev_api.get("preset") == pk else ""
            print(f"  [{idx:2d}] {meta['name']}{mark}  — {meta['hint']}")

        default_idx = 1
        if prev_api.get("preset") in preset_keys:
            default_idx = preset_keys.index(prev_api["preset"]) + 1

        raw_pick = input(f"\n请输入平台编号 [默认 {default_idx}]: ").strip()
        if not raw_pick:
            pick_idx = default_idx
        elif raw_pick.isdigit() and 1 <= int(raw_pick) <= len(preset_keys):
            pick_idx = int(raw_pick)
        else:
            print("⚠️  输入无效，请输入列表中的数字编号。")
            continue

        preset_key = preset_keys[pick_idx - 1]
        meta = API_PRESETS[preset_key]
        same_preset = prev_api.get("preset") == preset_key

        # 1. Base URL
        if preset_key == "custom":
            prev_url = str(prev_api.get("base_url") or "") if same_preset else ""
            prompt_url = f"请输入 Base URL（如 https://xxx.com/v1）"
            if prev_url:
                prompt_url += f" [回车沿用 {prev_url}]"
            base_url = input(prompt_url + ": ").strip() or prev_url
            if not base_url:
                print("⚠️  Base URL 不能为空，请重新选择。")
                continue
            provider_name = input(
                f"给该接口起个名字 [默认 {(prev_api.get('provider_name') if same_preset else '') or '自定义API'}]: "
            ).strip() or (str(prev_api.get("provider_name") or "") if same_preset else "") or "自定义API"
        else:
            base_url = str(meta["base_url"])
            provider_name = str(meta["name"])

        # 2. API Key
        prev_key = str(prev_api.get("api_key") or "") if same_preset else ""
        if meta.get("requires_key", True):
            if prev_key:
                key_in = input(f"请输入 API Key（直接回车沿用已保存的 {_mask_key(prev_key)}）: ").strip()
                api_key = key_in or prev_key
            else:
                api_key = input("请输入 API Key: ").strip()
            if not api_key:
                print("⚠️  API Key 不能为空，请重新输入。")
                continue
        else:
            api_key = input("API Key（本地 Ollama 可直接回车跳过）: ").strip() or prev_key

        # 3. Model selection
        preset_models: list[str] = list(meta.get("models") or [])
        prev_model = str(prev_api.get("model") or "") if same_preset else ""
        if prev_model and prev_model not in preset_models:
            preset_models = [prev_model] + preset_models

        if preset_models:
            print("\n🧠 请选择模型（也可直接输入自定义模型 ID）：")
            for i, m in enumerate(preset_models, 1):
                print(f"  [{i}] {m}")
            raw_m = input(f"请输入编号或模型名 [默认 1: {preset_models[0]}]: ").strip()
            if not raw_m:
                chosen_model = preset_models[0]
            elif raw_m.isdigit() and 1 <= int(raw_m) <= len(preset_models):
                chosen_model = preset_models[int(raw_m) - 1]
            else:
                chosen_model = raw_m
        else:
            chosen_model = input(f"请输入模型名称（如 deepseek-chat / gpt-4o-mini）" + (f" [回车沿用 {prev_model}]" if prev_model else "") + ": ").strip() or prev_model
            if not chosen_model:
                print("⚠️  模型名称不能为空。")
                continue

        models_list = [chosen_model] + [m for m in preset_models if m != chosen_model]

        new_api_cfg = {
            "preset": preset_key,
            "provider_name": provider_name,
            "base_url": base_url.rstrip("/"),
            "api_key": api_key,
            "model": chosen_model,
            "models": models_list,
        }
        llm_cfg["mode"] = "api"
        llm_cfg["enabled"] = True
        llm_cfg["api"] = new_api_cfg

        # 4. Live connectivity test before starting server
        print(f"\n🔌 正在测试连通性：{provider_name} / {chosen_model} ...")
        try:
            with FreeOpenCodeClient(llm_cfg) as test_client:
                ok, info, elapsed = test_client.ping()
        except Exception as e:
            ok, info, elapsed = False, str(e), 0.0

        if ok:
            print(f"✅ 连通性测试通过！（{info}，耗时 {elapsed}s）")
            save_config(cfg, config_path)
            print(f"💾 已自动保存配置到 {config_path.name}（本地私有文件，不会上传 GitHub）。")
            return

        print(f"❌ 连通性测试失败：{info}")
        retry = input("是否重新配置 API？[Y 重新填写 / n 忽略报错强行启动]: ").strip().lower()
        if retry == "n":
            save_config(cfg, config_path)
            return
        prev_api = new_api_cfg


def interactive_select_llm_mode(cfg: dict[str, Any], config_path: Path) -> None:
    """Interactive terminal prompt on startup: choose OpenCode Free / OpenCode Go / Direct API."""
    llm_cfg = cfg.setdefault("llm", {})
    has_saved_api = bool((llm_cfg.get("api") or {}).get("base_url") and (llm_cfg.get("api") or {}).get("model"))
    current_mode = str(llm_cfg.get("mode") or "opencode").strip().lower()
    current_desc = _describe_current_llm(cfg)

    print("\n🤖 请选择本次 AI 驱动方式：")
    print(f"  [1] 沿用上次配置（当前: {current_desc}）  [默认回车]")
    print("  [2] OpenCode 免费模型（零费用 · 零 Go 套餐消耗）")
    print("  [3] OpenCode Go 套餐（极速通道 · minimax-m3.1-flash / claude-haiku-5-5 等）")
    print("  [4] Antigravity CLI (agy)（使用本地 agy 账号额度 · gemini-4-neon-low 等）")
    print("  [5] 直连大模型 API（OpenCode Go Key / DeepSeek / Agnes / 硅基流动 / 智谱等）")
    choice = input("\n请输入数字并按回车 [默认 1]: ").strip() or "1"
    if choice == "1":
        if current_mode == "api" and not has_saved_api:
            _configure_api_interactive(cfg, config_path)
        return
    if choice == "2":
        llm_cfg["mode"] = "opencode"
        llm_cfg["provider_id"] = "opencode"
        llm_cfg["strict_free_only"] = True
        llm_cfg["primary_model"] = OPENCODE_FREE_MODELS[0]
        llm_cfg["models"] = list(OPENCODE_FREE_MODELS)
        llm_cfg["enabled"] = True
        save_config(cfg, config_path)
        return
    if choice == "3":
        llm_cfg["mode"] = "opencode"
        llm_cfg["provider_id"] = "opencode-go"
        llm_cfg["strict_free_only"] = False
        llm_cfg["primary_model"] = OPENCODE_GO_MODELS[0]
        llm_cfg["models"] = list(OPENCODE_GO_MODELS)
        llm_cfg["enabled"] = True
        save_config(cfg, config_path)
        return
    if choice == "4":
        llm_cfg["mode"] = "agy"
        llm_cfg["agy_primary_model"] = AGY_MODELS[0]
        llm_cfg["agy_models"] = list(AGY_MODELS)
        llm_cfg["enabled"] = True
        save_config(cfg, config_path)
        return
    if choice == "5":
        _configure_api_interactive(cfg, config_path)
        return
    print("ℹ️  未识别选项，默认沿用上次配置。")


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
    mode = str(cfg.get("llm", {}).get("mode") or "opencode").lower()
    print(f"🚀 正在测试 AI 引擎（{_describe_current_llm(cfg)}）...")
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
        print(f"✅ 模型测试成功：{res}")
    if mode != "api":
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
            print(f"🚀 正在初始化 AI 引擎：{_describe_current_llm(cfg)}...")

        with FreeOpenCodeClient(cfg["llm"]) as llm:
            runner = BossAutoRunner(cfg, PROJECT_ROOT, db, llm, filter_engine, risk_guard)
            runner.run()

        if cfg["llm"]["enabled"] and str(cfg["llm"].get("mode", "opencode")) != "api":
            print("🧹 临时 opencode serve 子进程已自动回收，后台零残留。")
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="BOSS 直聘 AI 精准筛选与防风控自动打招呼助手")
    parser.add_argument("-c", "--config", default=str(PROJECT_ROOT / "config.yaml"), help="配置文件路径")
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="启动本地 AI 筛选服务（配合日常 Chrome 悬浮面板操作，零反爬，推荐）")
    p_serve.add_argument("--port", type=int, default=18765, help="本地监听端口（默认 18765）")
    p_serve.add_argument("--no-ai", action="store_true", help="跳过 L2 AI 打分，仅本地规则")
    p_serve.add_argument(
        "--mode",
        choices=["opencode", "opencode-go", "agy", "api"],
        default=None,
        help="直接指定 AI 驱动模式：opencode（免费）、opencode-go（Go 套餐极速）、agy（Antigravity CLI）或 api（直连大模型 API）",
    )
    p_serve.add_argument("--no-prompt", action="store_true", help="跳过终端交互菜单，直接按 config.yaml 启动")

    p_run = sub.add_parser("run", help="Playwright 独立浏览器模式")
    p_run.add_argument("--dry-run", action="store_true", help="试运行模式：只做筛选和 AI 打分，不真正点击立即沟通")
    p_run.add_argument("--no-ai", action="store_true", help="跳过 L2 AI 打分，仅使用 L0/L1 本地规则筛选")

    p_imp = sub.add_parser("import", help="导入脚本猫导出的历史打招呼 JSON 到本地 SQLite")
    p_imp.add_argument("json_file", help="boss_greeting_records.json 路径")

    sub.add_parser("stats", help="查看本地数据库与今日配额统计")
    sub.add_parser("test-ai", help="测试当前配置的 AI 模型打分连通性")

    args = parser.parse_args()
    cfg_path = Path(args.config)
    cfg = load_config(cfg_path)

    if args.command == "stats":
        cmd_stats(cfg)
    elif args.command == "import":
        cmd_import(cfg, args.json_file)
    elif args.command == "test-ai":
        cmd_test_ai(cfg)
    elif args.command == "serve":
        if not args.no_ai:
            if args.mode == "opencode-go":
                llm_cfg = cfg.setdefault("llm", {})
                llm_cfg["mode"] = "opencode"
                llm_cfg["provider_id"] = "opencode-go"
                llm_cfg["strict_free_only"] = False
                llm_cfg["primary_model"] = OPENCODE_GO_MODELS[0]
                llm_cfg["models"] = list(OPENCODE_GO_MODELS)
                save_config(cfg, cfg_path)
            elif args.mode == "agy":
                llm_cfg = cfg.setdefault("llm", {})
                llm_cfg["mode"] = "agy"
                llm_cfg["agy_primary_model"] = AGY_MODELS[0]
                llm_cfg["agy_models"] = list(AGY_MODELS)
                save_config(cfg, cfg_path)
            elif args.mode:
                cfg.setdefault("llm", {})["mode"] = args.mode
                if args.mode == "api" and not (cfg["llm"].get("api") or {}).get("base_url"):
                    if sys.stdin.isatty():
                        _configure_api_interactive(cfg, cfg_path)
            elif not args.no_prompt and sys.stdin.isatty():
                interactive_select_llm_mode(cfg, cfg_path)
        run_local_server(cfg, PROJECT_ROOT, config_path=cfg_path, port=args.port, no_ai=args.no_ai)
    elif args.command == "run":
        cmd_run(cfg, dry_run=args.dry_run, no_ai=args.no_ai)


if __name__ == "__main__":
    main()
