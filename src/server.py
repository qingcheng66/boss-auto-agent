from __future__ import annotations

import base64
import csv
import io
import json
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import yaml
from pypdf import PdfReader

from src.db import Database, make_job_uid, normalize_company
from src.llm_client import FreeOpenCodeClient
from src.risk_guard import RiskGuard, RiskStopException


class LocalAgentState:
    def __init__(
        self,
        cfg: dict[str, Any],
        config_path: Path,
        db: Database,
        llm: FreeOpenCodeClient,
        risk_guard: RiskGuard,
    ) -> None:
        self.cfg = cfg
        self.config_path = config_path
        self.db = db
        self.llm = llm
        self.risk_guard = risk_guard
        self.lock = threading.Lock()
        self.shutdown_event = threading.Event()

    def get_user_prompt(self) -> str:
        ps = self.cfg.get("prompt_screening", {})
        if ps.get("user_prompt"):
            return str(ps["user_prompt"])
        return str(self.cfg.get("candidate", {}).get("summary", ""))

    def get_persona(self) -> dict[str, str]:
        raw = self.cfg.setdefault("persona", {})
        keys = (
            "name", "age", "education", "school_major", "work_years",
            "skills", "internships", "work_projects", "target_summary",
        )
        return {k: str(raw.get(k) or "").strip() for k in keys}

    def format_persona_block(self) -> str:
        p = self.get_persona()
        parts = []
        if p["name"]: parts.append(f"姓名/称呼：{p['name']}")
        if p["age"]: parts.append(f"年龄：{p['age']}")
        if p["education"]: parts.append(f"学历：{p['education']}")
        if p["school_major"]: parts.append(f"院校专业：{p['school_major']}")
        if p["work_years"]: parts.append(f"工作经验：{p['work_years']}")
        if p["skills"]: parts.append(f"核心技能：{p['skills']}")
        if p["internships"]: parts.append(f"实习经历：{p['internships']}")
        if p["work_projects"]: parts.append(f"工作/项目经历：{p['work_projects']}")
        if p["target_summary"]: parts.append(f"核心优势与目标：{p['target_summary']}")
        return "\n".join(parts)

    def get_category_notes(self) -> dict[str, str]:
        raw = self.cfg.setdefault("category_notes", {})
        if not isinstance(raw, dict):
            return {}
        return {str(k).strip(): str(v).strip() for k, v in raw.items() if str(k).strip() and str(v).strip()}

    def get_combined_screening_prompt(self) -> str:
        sections: list[str] = []
        persona_block = self.format_persona_block().strip()
        if persona_block:
            sections.append(f"【候选人真实人物肖像】\n{persona_block}")
        hf = self.cfg.get("hard_filters", {})
        t_roles = [str(x).strip() for x in (hf.get("target_roles") or []) if str(x).strip()]
        if not t_roles and hf.get("target_role"):
            t_roles = [str(hf["target_role"]).strip()]
        if t_roles:
            sections.append("【用户当前勾选的意向岗位】\n" + "、".join(t_roles))
        user_prompt = self.get_user_prompt().strip()
        if user_prompt:
            sections.append(f"【用户总体选岗要求】\n{user_prompt}")
        cat_notes = self.get_category_notes()
        if cat_notes:
            note_lines = [f"- [{cat}]：{note}" for cat, note in cat_notes.items()]
            sections.append("【各岗位分类专属筛选备注（严格遵守）】\n" + "\n".join(note_lines))
        return "\n\n".join(sections)

    def get_public_settings(self) -> dict[str, Any]:
        ps = self.cfg.setdefault("prompt_screening", {})
        hf = self.cfg.setdefault("hard_filters", {})
        dd = self.cfg.setdefault("dedup", {})
        rc = self.cfg.setdefault("risk_control", {})
        llm_cfg = self.cfg.setdefault("llm", {})
        t_roles = [str(x).strip() for x in (hf.get("target_roles") or []) if str(x).strip()]
        if not t_roles and hf.get("target_role"):
            t_roles = [str(hf["target_role"]).strip()]
        return {
            "user_prompt": self.get_user_prompt(),
            "persona": self.get_persona(),
            "persona_active": bool(self.format_persona_block().strip()),
            "category_notes": self.get_category_notes(),
            "min_ai_score": int(ps.get("min_ai_score", 70)),
            "enable_batch_precheck": bool(ps.get("enable_batch_precheck", True)),
            "batch_size": int(ps.get("batch_size", 8)),
            # 硬性门槛 & 意向岗位（支持多选）
            "target_roles": t_roles,
            "target_role": t_roles[0] if t_roles else "",
            "role_pool": list(
                hf.get(
                    "role_pool",
                    ["Java开发", "后端开发", "Python开发", "AI应用开发", "数据开发", "全栈开发", "测试开发"],
                )
            ),
            "job_type": str(hf.get("job_type", "all")),
            "allowed_experience": list(hf.get("allowed_experience", [])),
            "allowed_cities": list(hf.get("allowed_cities", [])),
            "city_pool": list(
                hf.get(
                    "city_pool",
                    ["上海", "杭州", "南京", "北京", "深圳", "广州", "苏州", "成都", "武汉", "西安"],
                )
            ),
            # 模型与引擎信息
            "llm_mode": self.llm.mode,
            "llm_provider_label": self.llm.provider_label,
            "primary_model": self.llm.models[0] if self.llm.models else str(llm_cfg.get("primary_model", "deepseek-v4.1-flash-free")),
            "available_models": list(self.llm._discovered_models) if self.llm._discovered_models else list(self.llm.models),
            "reasoning_effort": self.llm.reasoning_effort,
            # 去重与冷却
            "enable_history_dedup": bool(dd.get("enable_history_dedup", True)),
            "enable_company_cooldown": bool(dd.get("enable_company_cooldown", True)),
            "company_cooldown_days": int(dd.get("company_cooldown_days", 14)),
            "max_greetings_per_company": int(dd.get("max_greetings_per_company", 2)),
            # 节奏与配额
            "daily_limit": int(rc.get("daily_limit", 80)),
            "hourly_limit": int(rc.get("hourly_limit", 40)),
            "session_limit": int(rc.get("session_limit", 50)),
            "read_jd_delay": list(rc.get("read_jd_delay", [1.0, 1.8])),
            "after_greet_delay": list(rc.get("after_greet_delay", [1.5, 2.5])),
            "skip_delay": list(rc.get("skip_delay", [0.3, 0.7])),
            "break_every_n": list(rc.get("break_every_n", [18, 25])),
            "break_duration_sec": list(rc.get("break_duration_sec", [15, 30])),
        }

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        ps = self.cfg.setdefault("prompt_screening", {})
        hf = self.cfg.setdefault("hard_filters", {})
        dd = self.cfg.setdefault("dedup", {})
        rc = self.cfg.setdefault("risk_control", {})
        llm_cfg = self.cfg.setdefault("llm", {})

        if "user_prompt" in patch:
            ps["user_prompt"] = str(patch["user_prompt"]).strip()
        if "persona" in patch and isinstance(patch["persona"], dict):
            p_cfg = self.cfg.setdefault("persona", {})
            for k in (
                "name", "age", "education", "school_major", "work_years",
                "skills", "internships", "work_projects", "target_summary",
            ):
                if k in patch["persona"]:
                    p_cfg[k] = str(patch["persona"][k] or "").strip()
        if "min_ai_score" in patch:
            ps["min_ai_score"] = max(0, min(100, int(patch["min_ai_score"])))
            self.llm.min_ai_score = ps["min_ai_score"]
        if "enable_batch_precheck" in patch:
            ps["enable_batch_precheck"] = bool(patch["enable_batch_precheck"])
        if "batch_size" in patch:
            ps["batch_size"] = max(3, min(20, int(patch["batch_size"])))

        # 硬性门槛 & 意向岗位更新（兼容多选）
        if "target_roles" in patch and isinstance(patch["target_roles"], list):
            roles_clean = [str(x).strip() for x in patch["target_roles"] if str(x).strip()]
            hf["target_roles"] = roles_clean
            hf["target_role"] = roles_clean[0] if roles_clean else ""
        elif "target_role" in patch:
            single = str(patch["target_role"] or "").strip()
            hf["target_role"] = single
            hf["target_roles"] = [single] if single else []
        if "role_pool" in patch and isinstance(patch["role_pool"], list):
            hf["role_pool"] = [str(x).strip() for x in patch["role_pool"] if str(x).strip()]
        if "category_notes" in patch and isinstance(patch["category_notes"], dict):
            self.cfg["category_notes"] = {
                str(k).strip(): str(v).strip()
                for k, v in patch["category_notes"].items()
                if str(k).strip() and str(v).strip()
            }
        if "job_type" in patch and patch["job_type"] in ("all", "fulltime", "intern"):
            hf["job_type"] = patch["job_type"]
        if "allowed_experience" in patch and isinstance(patch["allowed_experience"], list):
            hf["allowed_experience"] = [str(x).strip() for x in patch["allowed_experience"] if str(x).strip()]
        if "allowed_cities" in patch and isinstance(patch["allowed_cities"], list):
            hf["allowed_cities"] = [str(x).strip() for x in patch["allowed_cities"] if str(x).strip()]
        if "city_pool" in patch and isinstance(patch["city_pool"], list):
            hf["city_pool"] = [str(x).strip() for x in patch["city_pool"] if str(x).strip()]

        # 思考程度实时热切换（off / low / medium / high）
        if "reasoning_effort" in patch and patch["reasoning_effort"] is not None:
            eff = self.llm.set_reasoning_effort(str(patch["reasoning_effort"]))
            llm_cfg["reasoning_effort"] = eff

        # 模型实时热切换（兼容直连 API、Antigravity CLI 与 OpenCode 模式）
        if "primary_model" in patch and patch["primary_model"]:
            new_models = self.llm.set_primary_model(str(patch["primary_model"]))
            if self.llm.mode == "api":
                api_cfg = llm_cfg.setdefault("api", {})
                api_cfg["model"] = new_models[0]
                api_cfg["models"] = new_models
            elif self.llm.mode == "agy":
                llm_cfg["agy_primary_model"] = new_models[0]
                llm_cfg["agy_models"] = new_models
            else:
                llm_cfg["primary_model"] = new_models[0]
                llm_cfg["models"] = new_models

        if "enable_history_dedup" in patch:
            dd["enable_history_dedup"] = bool(patch["enable_history_dedup"])
        if "enable_company_cooldown" in patch:
            dd["enable_company_cooldown"] = bool(patch["enable_company_cooldown"])
        if "company_cooldown_days" in patch:
            dd["company_cooldown_days"] = max(1, int(patch["company_cooldown_days"]))
        if "max_greetings_per_company" in patch:
            dd["max_greetings_per_company"] = max(1, int(patch["max_greetings_per_company"]))

        if "daily_limit" in patch:
            rc["daily_limit"] = max(1, int(patch["daily_limit"]))
            self.risk_guard.daily_limit = rc["daily_limit"]
        if "hourly_limit" in patch:
            rc["hourly_limit"] = max(1, int(patch["hourly_limit"]))
            self.risk_guard.hourly_limit = rc["hourly_limit"]
        if "session_limit" in patch:
            rc["session_limit"] = max(1, int(patch["session_limit"]))
            self.risk_guard.session_limit = rc["session_limit"]
        if "after_greet_delay" in patch and isinstance(patch["after_greet_delay"], list) and len(patch["after_greet_delay"]) == 2:
            lo = max(0.8, float(patch["after_greet_delay"][0]))
            hi = max(lo + 0.4, float(patch["after_greet_delay"][1]))
            rc["after_greet_delay"] = [round(lo, 1), round(hi, 1)]
        if "break_duration_sec" in patch and isinstance(patch["break_duration_sec"], list) and len(patch["break_duration_sec"]) == 2:
            lo = max(5, int(patch["break_duration_sec"][0]))
            hi = max(lo + 5, int(patch["break_duration_sec"][1]))
            rc["break_duration_sec"] = [lo, hi]
        if "read_jd_delay" in patch and isinstance(patch["read_jd_delay"], list) and len(patch["read_jd_delay"]) == 2:
            lo = max(0.5, float(patch["read_jd_delay"][0]))
            hi = max(lo + 0.4, float(patch["read_jd_delay"][1]))
            rc["read_jd_delay"] = [round(lo, 1), round(hi, 1)]

        # 始终确保写入 config.yaml 时 llm.enabled 为 true，防止锁死
        llm_cfg["enabled"] = True
        with self.config_path.open("w", encoding="utf-8") as f:
            yaml.safe_dump(self.cfg, f, allow_unicode=True, sort_keys=False)

        return self.get_public_settings()

    def check_l0_and_hard_filters(self, card: dict[str, Any]) -> tuple[bool, str, str, str, str]:
        """L0 history/cooldown dedup + fast hard gates (job_type, experience, cities)."""
        dd = self.cfg.get("dedup", {})
        hf = self.cfg.get("hard_filters", {})
        aliases = dd.get("company_alias_groups") or []

        company = (card.get("company_name") or "").strip()
        job_name = (card.get("job_name") or "").strip()
        location = (card.get("location") or "").strip()
        salary = (card.get("salary") or "").strip()
        experience = (card.get("experience") or "").strip()
        tags_text = (card.get("tags_text") or "").strip()

        company_norm = normalize_company(company, aliases)
        job_uid = card.get("job_uid") or make_job_uid(company, job_name, location)

        # ---- L0: 历史去重 + 同公司冷却 ----
        if dd.get("enable_history_dedup", True):
            if self.db.has_applied(job_uid, company_norm, job_name):
                return False, "L0_DEDUP", "历史已沟通（去重跳过）", job_uid, company_norm

        if dd.get("enable_company_cooldown", True) and company_norm:
            days = int(dd.get("company_cooldown_days", 14))
            cap = int(dd.get("max_greetings_per_company", 2))
            cnt = self.db.count_company_recent(company_norm, days)
            if cnt >= cap:
                return False, "L0_DEDUP", f"同公司冷却（{days}天内已投{cnt}/{cap}次）", job_uid, company_norm

        # ---- L1 硬性门槛（全职/实习 + 经验 + 地区） ----
        job_type = str(hf.get("job_type", "all"))
        is_intern = (
            "实习" in job_name
            or "实习" in tags_text
            or "/天" in salary
            or "元/天" in salary
        )
        if job_type == "fulltime" and is_intern:
            return False, "HARD_FILTER", "硬筛跳过：实习/日薪岗位（已设只要全职）", job_uid, company_norm
        if job_type == "intern" and not is_intern:
            return False, "HARD_FILTER", "硬筛跳过：非实习岗位（已设只要实习）", job_uid, company_norm

        allowed_exp = [e for e in (hf.get("allowed_experience") or []) if e]
        if allowed_exp and "不限" not in allowed_exp and experience:
            if not any(e in experience for e in allowed_exp):
                return False, "HARD_FILTER", f"硬筛跳过：经验[{experience}]不在允许范围", job_uid, company_norm

        allowed_cities = [c for c in (hf.get("allowed_cities") or []) if c]
        if allowed_cities and location:
            if not any(c in location for c in allowed_cities):
                return False, "HARD_FILTER", f"硬筛跳过：地区[{location}]不在目标城市", job_uid, company_norm

        return True, "PASS_HARD", "通过硬性门槛", job_uid, company_norm


def run_local_server(
    cfg: dict[str, Any],
    project_root: Path,
    *,
    config_path: Path | None = None,
    host: str = "127.0.0.1",
    port: int = 18765,
    no_ai: bool = False,
) -> None:
    # 启动 serve 时若未显式 --no-ai，强制开启 AI，防止历史脏配置把 enabled 锁成 false
    cfg.setdefault("llm", {})["enabled"] = not no_ai
    cfg_file = config_path or (project_root / "config.yaml")

    db = Database(project_root / cfg["database"]["path"])
    try:
        risk_guard = RiskGuard(cfg["risk_control"], db)

        if cfg["llm"]["enabled"]:
            llm_mode = str(cfg["llm"].get("mode") or "opencode").lower()
            if llm_mode == "api":
                api_cfg = cfg["llm"].get("api") or {}
                print(
                    f"🚀 正在启动直连大模型 API 模式：{api_cfg.get('provider_name') or api_cfg.get('preset')} "
                    f"/ {api_cfg.get('model')}（无需启动 OpenCode 子进程）..."
                )
            elif llm_mode == "agy":
                print(
                    f"🛸 正在启动 Antigravity CLI (agy) 模式：{cfg['llm'].get('agy_primary_model') or 'gemini-4-neon-low'}..."
                )
            elif str(cfg["llm"].get("provider_id") or "opencode") == "opencode-go" and not bool(cfg["llm"].get("strict_free_only", True)):
                print(
                    f"🚀 正在启动 opencode serve（OpenCode Go 套餐极速通道 · {cfg['llm'].get('primary_model')}）..."
                )
            else:
                print("🚀 正在启动临时 opencode serve（极速免费模型，零 Go 套餐消耗）...")

        with FreeOpenCodeClient(cfg["llm"]) as llm:
            state = LocalAgentState(cfg, cfg_file, db, llm, risk_guard)
            # 后台预热拉取当前账号真实支持的全部模型，不阻塞启动
            if llm.enabled:
                threading.Thread(target=lambda: llm.discover_account_models(force=True), daemon=True).start()

            class Handler(BaseHTTPRequestHandler):
                def log_message(self, format: str, *args: Any) -> None:
                    return

                def _send_json(self, code: int, payload: dict[str, Any]) -> None:
                    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                    self.send_header("Access-Control-Allow-Headers", "Content-Type")
                    self.end_headers()
                    self.wfile.write(body)

                def do_OPTIONS(self) -> None:
                    self._send_json(200, {"ok": True})

                def _read_json(self) -> dict[str, Any]:
                    length = int(self.headers.get("Content-Length", "0") or 0)
                    raw = self.rfile.read(length) if length > 0 else b"{}"
                    return json.loads(raw.decode("utf-8"))

                def do_GET(self) -> None:
                    parsed_url = urlparse(self.path)
                    route = parsed_url.path
                    qs = parse_qs(parsed_url.query)

                    if route == "/api/health":
                        with state.lock:
                            st = state.db.get_stats()
                            settings = state.get_public_settings()
                            self._send_json(
                                200,
                                {
                                    "ok": True,
                                    "version": "2.0",
                                    "llm_enabled": state.llm.enabled,
                                    "llm_mode": state.llm.mode,
                                    "llm_provider_label": state.llm.provider_label,
                                    "models": state.llm.models,
                                    "stats": st,
                                    "settings": settings,
                                    "limits": {
                                        "daily": settings["daily_limit"],
                                        "hourly": settings["hourly_limit"],
                                        "session": settings["session_limit"],
                                        "session_greeted": state.risk_guard.session_greeted,
                                    },
                                },
                            )
                        return

                    if route == "/api/settings":
                        with state.lock:
                            self._send_json(200, {"ok": True, "settings": state.get_public_settings()})
                        return

                    if route == "/api/models":
                        force = (qs.get("refresh") or ["0"])[0] in ("1", "true", "yes")
                        models = state.llm.discover_account_models(force=force)
                        with state.lock:
                            primary = state.llm.models[0] if state.llm.models else (models[0] if models else "")
                            self._send_json(
                                200,
                                {
                                    "ok": True,
                                    "models": models,
                                    "primary_model": primary,
                                    "reasoning_effort": state.llm.reasoning_effort,
                                    "llm_mode": state.llm.mode,
                                    "llm_provider_label": state.llm.provider_label,
                                },
                            )
                        return

                    if route == "/api/recent_records":
                        limit = int((qs.get("limit") or ["40"])[0])
                        kw = (qs.get("q") or [""])[0]
                        with state.lock:
                            rows = state.db.list_recent_applications(limit=min(100, limit), keyword=kw)
                        self._send_json(200, {"ok": True, "records": rows})
                        return

                    if route == "/api/category_stats":
                        with state.lock:
                            stats = state.db.get_category_stats()
                            notes = state.get_category_notes()
                        self._send_json(200, {"ok": True, "categories": stats, "category_notes": notes})
                        return

                    if route == "/api/category_jobs":
                        cat = (qs.get("category") or [""])[0].strip()
                        sub = (qs.get("sub_category") or [""])[0].strip()
                        outcome = (qs.get("outcome") or ["all"])[0].strip().lower()
                        if outcome not in ("all", "passed", "rejected"):
                            outcome = "all"
                        limit = min(150, max(10, int((qs.get("limit") or ["80"])[0])))
                        with state.lock:
                            jobs = state.db.list_jobs_by_category(cat, sub_category=sub, outcome=outcome, limit=limit)
                        self._send_json(200, {"ok": True, "category": cat, "sub_category": sub, "outcome": outcome, "jobs": jobs})
                        return

                    if route == "/api/export_csv":
                        with state.lock:
                            rows = state.db.list_recent_applications(limit=50000, keyword="")
                        buf = io.StringIO()
                        writer = csv.writer(buf)
                        writer.writerow(["时间", "公司名称", "职位名称", "地点", "经验要求", "学历", "AI评分", "AI评估理由", "来源"])
                        for r in rows:
                            ts = r.get("apply_time_ms")
                            dt_s = datetime.fromtimestamp(ts / 1000).strftime("%Y-%m-%d %H:%M:%S") if ts else r.get("apply_date", "")
                            writer.writerow([
                                dt_s,
                                r.get("company_name", ""),
                                r.get("job_name", ""),
                                r.get("location", ""),
                                r.get("experience", ""),
                                r.get("education", ""),
                                r.get("ai_score") if r.get("ai_score") is not None else "",
                                r.get("ai_reason", ""),
                                r.get("source", ""),
                            ])
                        csv_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
                        fname = f"boss_records_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
                        self.send_response(200)
                        self.send_header("Content-Type", "text/csv; charset=utf-8")
                        self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                        self.send_header("Content-Length", str(len(csv_bytes)))
                        self.send_header("Access-Control-Allow-Origin", "*")
                        self.end_headers()
                        self.wfile.write(csv_bytes)
                        return

                    self._send_json(404, {"ok": False, "error": "not found"})

                def do_POST(self) -> None:
                    try:
                        data = self._read_json()
                    except Exception as e:
                        self._send_json(400, {"ok": False, "error": f"bad json: {e}"})
                        return

                    if self.path == "/api/settings":
                        with state.lock:
                            updated = state.update_settings(data)
                            print("⚙️  [面板同步] 已实时更新选岗提示词与运行配置（已保存至 config.yaml）")
                        self._send_json(200, {"ok": True, "settings": updated})
                        return

                    if self.path == "/api/parse_regions":
                        raw_text = str(data.get("text") or "").strip()
                        if not raw_text:
                            self._send_json(400, {"ok": False, "error": "请输入地区描述"})
                            return
                        try:
                            res = state.llm.parse_regions(raw_text)
                            regions = res.get("regions") or []
                            with state.lock:
                                cur = state.get_public_settings()
                                pool = list(cur.get("city_pool") or [])
                                for r_name in regions:
                                    if r_name not in pool:
                                        pool.append(r_name)
                                updated = state.update_settings({
                                    "city_pool": pool,
                                    "allowed_cities": regions,
                                })
                                print(
                                    f"📍 [AI地区解析] \"{raw_text}\" -> {regions} "
                                    f"[{res.get('model_used')}, {res.get('elapsed_sec')}s]"
                                )
                            self._send_json(
                                200,
                                {
                                    "ok": True,
                                    "regions": regions,
                                    "elapsed_sec": res.get("elapsed_sec", 0),
                                    "settings": updated,
                                },
                            )
                        except Exception as e:
                            self._send_json(500, {"ok": False, "error": str(e)})
                        return

                    if self.path == "/api/category_notes":
                        category = str(data.get("category") or "").strip()
                        note = str(data.get("note") or "").strip()
                        if not category:
                            self._send_json(400, {"ok": False, "error": "分类名称不能为空"})
                            return
                        with state.lock:
                            notes = state.get_category_notes()
                            if note:
                                notes[category] = note
                            else:
                                notes.pop(category, None)
                            updated = state.update_settings({"category_notes": notes})
                            print(f"📝 [分类备注] [{category}] -> {note or '(已清空)'}")
                        self._send_json(200, {"ok": True, "category_notes": updated["category_notes"]})
                        return

                    if self.path == "/api/backfill_categories":
                        limit = min(200, max(10, int(data.get("limit") or 100)))
                        with state.lock:
                            jobs = state.db.get_uncategorized_jobs(limit=limit)
                        if not jobs:
                            self._send_json(200, {"ok": True, "classified": 0, "remaining": 0, "message": "所有历史记录均已完成分类"})
                            return
                        classified = 0
                        batch_sz = 25
                        for start in range(0, len(jobs), batch_sz):
                            chunk = jobs[start : start + batch_sz]
                            try:
                                mapping = state.llm.batch_classify_jobs(chunk)
                                with state.lock:
                                    for uid, (cat, sub) in mapping.items():
                                        state.db.update_job_category(uid, cat, sub)
                                        classified += 1
                            except Exception as e:
                                print(f"  ⚠️ [历史归类] 批次 {start} 失败: {e}")
                                continue
                        with state.lock:
                            rem = len(state.db.get_uncategorized_jobs(limit=1000))
                        print(f"📊 [历史归类] 本次已归类 {classified} 条岗位，剩余未归类约 {rem} 条")
                        self._send_json(200, {"ok": True, "classified": classified, "remaining": rem})
                        return

                    if self.path == "/api/parse_persona":
                        raw_text = str(data.get("text") or "").strip()
                        pdf_b64 = str(data.get("pdf_base64") or "").strip()
                        if pdf_b64:
                            try:
                                # Strip optional data URI prefix
                                if "," in pdf_b64:
                                    pdf_b64 = pdf_b64.split(",", 1)[1]
                                pdf_bytes = base64.b64decode(pdf_b64)
                                reader = PdfReader(io.BytesIO(pdf_bytes))
                                pages_txt = [(pg.extract_text() or "").strip() for pg in reader.pages]
                                extracted = "\n".join(t for t in pages_txt if t).strip()
                                if not extracted:
                                    self._send_json(400, {"ok": False, "error": "PDF 未提取到文字（可能是纯图片扫描件），请改用文字粘贴"})
                                    return
                                raw_text = (extracted + ("\n" + raw_text if raw_text else "")).strip()
                            except Exception as e:
                                self._send_json(400, {"ok": False, "error": f"PDF 解析失败: {e}"})
                                return

                        if not raw_text:
                            self._send_json(400, {"ok": False, "error": "请上传 PDF 简历或输入个人文字简介"})
                            return
                        try:
                            res = state.llm.parse_persona(raw_text)
                            print(
                                f"👤 [AI肖像解析] 提取成功 [{res.get('model_used')}, {res.get('elapsed_sec')}s]"
                            )
                            self._send_json(
                                200,
                                {
                                    "ok": True,
                                    "persona": res.get("persona", {}),
                                    "extracted_chars": len(raw_text),
                                    "elapsed_sec": res.get("elapsed_sec", 0),
                                },
                            )
                        except Exception as e:
                            self._send_json(500, {"ok": False, "error": str(e)})
                        return

                    if self.path == "/api/batch_precheck":
                        cards: list[dict[str, Any]] = data.get("cards") or []
                        results: list[dict[str, Any]] = []
                        to_ai_cards: list[dict[str, Any]] = []
                        to_ai_orig_indices: list[int] = []

                        with state.lock:
                            try:
                                state.risk_guard.check_quota()
                            except RiskStopException as e:
                                self._send_json(200, {"ok": True, "should_stop": True, "reason": str(e), "results": []})
                                return

                            user_prompt = state.get_combined_screening_prompt()
                            use_batch_ai = bool(state.cfg.get("prompt_screening", {}).get("enable_batch_precheck", True))

                            for idx, card in enumerate(cards):
                                ok_pre, stage_pre, reason_pre, job_uid, co_norm = state.check_l0_and_hard_filters(card)
                                base = {
                                    "index": idx,
                                    "job_uid": job_uid,
                                    "company_norm": co_norm,
                                    "keep": ok_pre,
                                    "stage": stage_pre,
                                    "reason": reason_pre,
                                }
                                results.append(base)
                                if ok_pre:
                                    to_ai_cards.append(card)
                                    to_ai_orig_indices.append(idx)

                        ai_meta = {"model_used": "l0_only", "elapsed_sec": 0.0}
                        if use_batch_ai and state.llm.enabled and to_ai_cards:
                            batch_res = state.llm.batch_precheck_cards(user_prompt, to_ai_cards)
                            ai_meta = {
                                "model_used": batch_res.get("model_used", ""),
                                "elapsed_sec": batch_res.get("elapsed_sec", 0.0),
                            }
                            decisions = batch_res.get("decisions", {})
                            kept_cnt = 0
                            for sub_i, orig_idx in enumerate(to_ai_orig_indices):
                                d = decisions.get(str(sub_i), {"keep": True, "reason": "待终审", "category": "", "sub_category": ""})
                                keep = bool(d.get("keep", True))
                                cat = str(d.get("category") or "")
                                sub_cat = str(d.get("sub_category") or "")
                                results[orig_idx]["keep"] = keep
                                results[orig_idx]["stage"] = "BATCH_PASS" if keep else "BATCH_SKIP"
                                results[orig_idx]["reason"] = d.get("reason", "")
                                results[orig_idx]["category"] = cat
                                results[orig_idx]["sub_category"] = sub_cat
                                if keep:
                                    kept_cnt += 1
                                else:
                                    # 将批量预筛淘汰的岗位也写入 decision_logs，确保分类统计覆盖全部筛选过的岗位
                                    c_obj = cards[orig_idx]
                                    with state.lock:
                                        state.db.log_decision(
                                            job_uid=results[orig_idx]["job_uid"],
                                            company_name=c_obj.get("company_name", ""),
                                            job_name=c_obj.get("job_name", ""),
                                            stage="BATCH_SKIP",
                                            passed=False,
                                            ai_score=None,
                                            reason=d.get("reason", ""),
                                            category=cat,
                                            sub_category=sub_cat,
                                            salary=c_obj.get("salary", ""),
                                            location=c_obj.get("location", ""),
                                            jd_text=c_obj.get("tags_text", ""),
                                        )
                            print(
                                f"  ⚡ [批量AI预筛] {len(to_ai_cards)} 张新卡 -> 保留 {kept_cnt} 张进入详情终审 "
                                f"[{ai_meta['model_used']}, {ai_meta['elapsed_sec']}s]"
                            )

                        self._send_json(
                            200,
                            {
                                "ok": True,
                                "should_stop": False,
                                "results": results,
                                "model_used": ai_meta["model_used"],
                                "elapsed_sec": ai_meta["elapsed_sec"],
                            },
                        )
                        return

                    if self.path == "/api/evaluate":
                        with state.lock:
                            try:
                                state.risk_guard.check_quota()
                            except RiskStopException as e:
                                self._send_json(200, {"passed": False, "stage": "QUOTA_STOP", "should_stop": True, "reason": str(e)})
                                return
                            user_prompt = state.get_combined_screening_prompt()
                            min_score = int(state.cfg.get("prompt_screening", {}).get("min_ai_score", 70))

                        score_res = state.llm.score_job(user_prompt, data, min_score_override=min_score)
                        with state.lock:
                            state.db.log_decision(
                                job_uid=data.get("job_uid", ""),
                                company_name=data.get("company_name", ""),
                                job_name=data.get("job_name", ""),
                                stage="L2_AI",
                                passed=score_res.passed,
                                ai_score=score_res.score,
                                reason=score_res.reason,
                                category=score_res.category,
                                sub_category=score_res.sub_category,
                                salary=data.get("salary", ""),
                                location=data.get("location", ""),
                                jd_text=data.get("jd_text", ""),
                            )
                            print(
                                f"  🎯 [JD终审] [{score_res.category}/{score_res.sub_category}] "
                                f"{data.get('company_name')} - {data.get('job_name')} ({data.get('salary','')}) | "
                                f"{score_res.score}分 ({'通过' if score_res.passed else '淘汰'}) | {score_res.reason} "
                                f"[{score_res.model_used}, {score_res.elapsed_sec}s]"
                            )
                        self._send_json(
                            200,
                            {
                                "passed": score_res.passed,
                                "stage": "L2_AI",
                                "score": score_res.score,
                                "category": score_res.category,
                                "sub_category": score_res.sub_category,
                                "reason": score_res.reason,
                                "model_used": score_res.model_used,
                                "elapsed_sec": score_res.elapsed_sec,
                                "should_stop": False,
                            },
                        )
                        return

                    if self.path == "/api/record":
                        with state.lock:
                            state.db.record_application(
                                job_uid=data.get("job_uid", ""),
                                company_name=data.get("company_name", ""),
                                company_norm=data.get("company_norm", ""),
                                job_name=data.get("job_name", ""),
                                location=data.get("location", ""),
                                salary=data.get("salary", ""),
                                experience=data.get("experience", ""),
                                education=data.get("education", ""),
                                hr_info=data.get("hr_info", ""),
                                active_status=data.get("active_status", ""),
                                jd_text=data.get("jd_text", ""),
                                ai_score=data.get("ai_score"),
                                ai_reason=data.get("ai_reason", ""),
                                category=data.get("category", ""),
                                sub_category=data.get("sub_category", ""),
                                status="applied",
                                source="boss_agent_v2",
                            )
                            state.risk_guard.session_greeted += 1
                            st = state.db.get_stats()
                            should_stop = False
                            stop_reason = ""
                            try:
                                state.risk_guard.check_quota()
                            except RiskStopException as e:
                                should_stop = True
                                stop_reason = str(e)
                            print(
                                f"  ✅ [已打招呼] 本次 {state.risk_guard.session_greeted}/{state.risk_guard.session_limit} | "
                                f"今日 {st['today_greetings']}/{state.risk_guard.daily_limit} | "
                                f"{data.get('company_name')} - {data.get('job_name')}"
                            )
                            self._send_json(
                                200,
                                {
                                    "ok": True,
                                    "stats": st,
                                    "session_greeted": state.risk_guard.session_greeted,
                                    "should_stop": should_stop,
                                    "stop_reason": stop_reason,
                                },
                            )
                        return

                    if self.path == "/api/shutdown":
                        reason = data.get("reason", "用户在网页面板点击了收工关停")
                        print(f"\n🛑 收到关停指令：{reason}")
                        self._send_json(200, {"ok": True, "message": "本地服务正在安全关闭"})
                        state.shutdown_event.set()
                        return

                    self._send_json(404, {"ok": False, "error": "not found"})

            server = ThreadingHTTPServer((host, port), Handler)
            server.timeout = 0.5

            print("\n============================================================")
            print(f"✅ 本地 AI 选岗工作台 v2.0 已启动：http://{host}:{port}")
            print("👉 打开日常 Chrome 进入 BOSS 直聘职位页：")
            print("   https://www.zhipin.com/web/geek/jobs")
            print("   可在网页大工作台内随时调整选岗 Prompt、分数线与节奏参数！")
            print("============================================================\n")

            try:
                while not state.shutdown_event.is_set():
                    server.handle_request()
            except KeyboardInterrupt:
                print("\n👋 收到 Ctrl+C，正在安全关闭服务...")
            finally:
                server.server_close()

        if cfg["llm"]["enabled"] and str(cfg["llm"].get("mode") or "opencode").lower() == "opencode":
            print("🧹 临时 opencode serve 子进程已自动回收，后台零残留。")
    finally:
        db.close()
