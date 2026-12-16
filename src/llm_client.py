from __future__ import annotations

import atexit
import json
import os
import re
import signal
import socket
import subprocess
import time
from dataclasses import dataclass
from typing import Any

import httpx


@dataclass
class JobScoreResult:
    passed: bool
    score: int
    reason: str
    model_used: str
    elapsed_sec: float
    category: str = ""
    sub_category: str = ""


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _extract_json_object(text: str) -> dict[str, Any]:
    text = text.strip()
    # Strip markdown fences if present
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fenced:
        return json.loads(fenced.group(1))
    # Find first {...} block
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        return json.loads(text[start : end + 1])
    raise ValueError(f"No JSON object found in LLM output: {text[:200]}")


class FreeOpenCodeClient:
    """
    Managed local `opencode serve --pure` client.
    - Spawns a temporary local OpenCode server on startup and terminates it cleanly on exit.
    - Enforces `provider_id == "opencode"` and `*-free` models so it NEVER consumes paid `opencode-go` quota.
    """

    def __init__(self, llm_cfg: dict[str, Any]) -> None:
        self.enabled: bool = bool(llm_cfg.get("enabled", True))
        self.strict_free_only: bool = bool(llm_cfg.get("strict_free_only", True))
        self.provider_id: str = str(llm_cfg.get("provider_id", "opencode"))
        self.models: list[str] = list(llm_cfg.get("models", ["deepseek-v4.1-flash-free"]))
        primary = str(llm_cfg.get("primary_model") or "").strip()
        if primary and primary in self.models:
            self.models = [primary] + [m for m in self.models if m != primary]
        self.min_ai_score: int = int(llm_cfg.get("min_ai_score", 70))
        self.timeout_seconds: float = float(llm_cfg.get("timeout_seconds", 35))
        self.startup_timeout: float = float(llm_cfg.get("serve_startup_timeout", 20))

        self._validate_free_guardrail()

        self._port: int | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._client: httpx.Client | None = None
        self._base_url: str = ""
        self._session_id: str | None = None
        self._session_turn_count: int = 0

    def set_primary_model(self, model_id: str) -> list[str]:
        m = model_id.strip()
        if self.strict_free_only and not m.endswith("-free"):
            raise ValueError(f"仅允许切换免费模型（必须以 -free 结尾），拒绝: {m}")
        self.models = [m] + [x for x in self.models if x != m]
        self._session_id = None
        return self.models

    def _validate_free_guardrail(self) -> None:
        if not self.strict_free_only:
            return
        if self.provider_id != "opencode":
            raise ValueError(
                f"[安全拦截] strict_free_only=true 时禁止使用 provider_id={self.provider_id!r}，"
                "必须为 'opencode' 以防消耗付费 Go 套餐！"
            )
        for m in self.models:
            if not m.endswith("-free"):
                raise ValueError(
                    f"[安全拦截] strict_free_only=true 时禁止使用非免费模型 {m!r}（必须以 '-free' 结尾）！"
                )

    def start(self) -> None:
        if not self.enabled or self._proc is not None:
            return
        self._port = _find_free_port()
        self._base_url = f"http://127.0.0.1:{self._port}"
        self._proc = subprocess.Popen(
            ["opencode", "serve", "--port", str(self._port), "--hostname", "127.0.0.1", "--pure"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        atexit.register(self.stop)
        for sig in (signal.SIGTERM, signal.SIGHUP):
            try:
                signal.signal(sig, lambda _s, _f: (self.stop(), os._exit(0)))
            except Exception:
                pass

        # IMPORTANT: trust_env=False so localhost never routes through macOS SOCKS proxy
        self._client = httpx.Client(trust_env=False, timeout=self.timeout_seconds)

        deadline = time.time() + self.startup_timeout
        while time.time() < deadline:
            if self._proc.poll() is not None:
                raise RuntimeError(f"opencode serve 启动失败，退出码: {self._proc.returncode}")
            try:
                resp = self._client.get(f"{self._base_url}/global/health", timeout=2.0)
                if resp.status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.4)

        self.stop()
        raise TimeoutError(f"等待 opencode serve ({self._base_url}) 启动超时")

    def stop(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None
        if self._proc is not None:
            proc = self._proc
            self._proc = None
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                proc.wait(timeout=5)
            except Exception:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except Exception:
                    pass
        self._session_id = None

    def __enter__(self) -> FreeOpenCodeClient:
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()

    def _ensure_session(self) -> str:
        assert self._client is not None
        # Rotate session every 12 jobs so context stays tiny & fast
        if self._session_id is None or self._session_turn_count >= 12:
            r = self._client.post(f"{self._base_url}/session", json={"title": "boss-jd-filter"})
            r.raise_for_status()
            self._session_id = r.json()["id"]
            self._session_turn_count = 0
        return self._session_id

    def _call_free_json(self, prompt: str) -> tuple[dict[str, Any], str, float]:
        assert self._client is not None, "请先调用 start() 或使用 with 上下文"
        last_err: Exception | None = None
        for model_id in self.models:
            t0 = time.time()
            try:
                sid = self._ensure_session()
                resp = self._client.post(
                    f"{self._base_url}/session/{sid}/message",
                    json={
                        "model": {"providerID": self.provider_id, "modelID": model_id},
                        "parts": [{"type": "text", "text": prompt}],
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                info = data.get("info", {})
                cost = float(info.get("cost") or 0)
                if self.strict_free_only and cost > 0:
                    raise RuntimeError(f"检测到非零费用 cost={cost} (model={model_id})，触发免费熔断！")
                texts = [p.get("text", "") for p in data.get("parts", []) if p.get("type") == "text"]
                raw = "\n".join(texts).strip()
                parsed = _extract_json_object(raw)
                self._session_turn_count += 1
                return parsed, f"{self.provider_id}/{model_id}", round(time.time() - t0, 2)
            except Exception as e:
                last_err = e
                self._session_id = None
                continue
        raise RuntimeError(f"所有免费模型调用失败: {last_err}")

    def batch_precheck_cards(
        self,
        user_prompt: str,
        cards: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """
        Batch-screen 8~15 visible job cards in ONE single LLM call (~2s).
        Eliminates obviously mismatched cards without clicking DOM (faster + safer).
        Returns {"decisions": {idx_str: {"keep": bool, "reason": str}}, "model_used": str, "elapsed_sec": float}.
        """
        if not self.enabled or not cards:
            return {
                "decisions": {str(i): {"keep": True, "reason": "默认进入终审"} for i in range(len(cards))},
                "model_used": "disabled",
                "elapsed_sec": 0.0,
            }

        lines = []
        for idx, c in enumerate(cards):
            lines.append(
                f"[{idx}] 职位:{c.get('job_name','')} | 公司:{c.get('company_name','')} | "
                f"薪资:{c.get('salary','')} | 地点:{c.get('location','')} | "
                f"经验:{c.get('experience','')} | 学历:{c.get('education','')} | 标签:{c.get('tags_text','')}"
            )

        prompt = (
            "你是高效求职初筛与分类器。请严格根据【用户的选岗要求】，对下面这批岗位列表卡片做快速批量初筛并顺手归类：\n"
            "- 明显不符合用户要求的岗位设 keep=false，并用12字以内说明原因；\n"
            "- 可能符合或需要点开看详细JD才能确认的岗位设 keep=true；\n"
            "- 同时为每个岗位标注大类 cat（如 后端开发/AI工程/数据开发/前端全栈/测试运维/产品设计/销售运营/其他非研发）和细类 sub（2-8字，如 Java后端/数据标注/短剧编剧）。\n"
            "只输出严格合法的 JSON（不要任何解释或代码块），格式如下：\n"
            "{\"items\": [{\"i\": 0, \"keep\": true, \"cat\": \"后端开发\", \"sub\": \"Java后端\", \"reason\": \"方向经验匹配\"}, {\"i\": 1, \"keep\": false, \"cat\": \"销售运营\", \"sub\": \"外贸销售\", \"reason\": \"非研发岗\"}]}\n\n"
            f"【用户的选岗要求】\n{user_prompt.strip()}\n\n"
            f"【待初筛岗位卡片】\n" + "\n".join(lines)
        )

        try:
            parsed, model_used, elapsed = self._call_free_json(prompt)
            decisions: dict[str, dict[str, Any]] = {}
            for item in parsed.get("items", []):
                idx_s = str(item.get("i"))
                decisions[idx_s] = {
                    "keep": bool(item.get("keep", True)),
                    "reason": str(item.get("reason", ""))[:40],
                    "category": str(item.get("cat") or item.get("category") or "").strip()[:20],
                    "sub_category": str(item.get("sub") or item.get("sub_category") or "").strip()[:24],
                }
            # Any missing index defaults to keep=True so we don't accidentally drop good jobs
            for i in range(len(cards)):
                decisions.setdefault(str(i), {"keep": True, "reason": "待看详情确认", "category": "", "sub_category": ""})
            return {"decisions": decisions, "model_used": model_used, "elapsed_sec": elapsed}
        except Exception as e:
            return {
                "decisions": {str(i): {"keep": True, "reason": f"预筛降级放行"} for i in range(len(cards))},
                "model_used": "fallback",
                "elapsed_sec": 0.0,
                "error": str(e),
            }

    def score_job(self, user_prompt: str, job: dict[str, Any], min_score_override: int | None = None) -> JobScoreResult:
        if not self.enabled:
            return JobScoreResult(
                passed=False,
                score=0,
                reason="AI 未启用，为防止盲目乱投已自动拦截（请用菜单 [1] 启动 AI 服务）",
                model_used="disabled",
                elapsed_sec=0.0,
            )

        threshold = int(min_score_override if min_score_override is not None else self.min_ai_score)
        prompt = (
            "你是精准求职岗位决策与分类器。请完全依据【候选人肖像】【选岗要求】与【各分类专属备注】评估下面的【完整岗位详情】，决定是否发起打招呼，并顺手归类该岗位。\n"
            "要求：\n"
            "1. 只返回严格合法的 JSON，不要输出任何额外文字或代码块。\n"
            "2. 格式：{\"pass\": boolean, \"score\": 0到100整数, \"category\": \"大类(如后端开发/AI工程/数据开发/前端全栈/测试运维/产品设计/销售运营/其他非研发)\", \"sub_category\": \"细类(2-8字,如Java后端/AI Agent/数据标注/ETL开发)\", \"reason\": \"25字以内核心判断理由\"}\n"
            f"3. 只有真正契合用户选岗要求时才设 pass=true 且 score>={threshold}；违反用户要求或分类备注则 pass=false。\n\n"
            f"【用户要求与画像】\n{user_prompt.strip()}\n\n"
            f"【完整岗位详情】\n"
            f"职位名称：{job.get('job_name', '')}\n"
            f"公司名称：{job.get('company_name', '')}\n"
            f"薪资：{job.get('salary', '')}\n"
            f"地点：{job.get('location', '')}\n"
            f"经验/学历：{job.get('experience', '')} / {job.get('education', '')}\n"
            f"招聘者状态：{job.get('active_status', '')}\n"
            f"JD 详情：\n{(job.get('jd_text') or '')[:1600]}"
        )

        try:
            parsed, model_used, elapsed = self._call_free_json(prompt)
            score = max(0, min(100, int(parsed.get("score", 0))))
            passed = bool(parsed.get("pass", False)) and score >= threshold
            reason = str(parsed.get("reason", ""))[:80]
            category = str(parsed.get("category", "")).strip()[:20] or "其他"
            sub_category = str(parsed.get("sub_category", "")).strip()[:24] or "通用"
            return JobScoreResult(
                passed=passed,
                score=score,
                reason=reason,
                model_used=model_used,
                elapsed_sec=elapsed,
                category=category,
                sub_category=sub_category,
            )
        except Exception as e:
            return JobScoreResult(
                passed=False,
                score=0,
                reason=f"免费模型调用异常，保守跳过: {e}",
                model_used="fallback_error",
                elapsed_sec=0.0,
            )

    def parse_regions(self, text: str) -> dict[str, Any]:
        """Parse natural-language region description into clean city/district keywords for BOSS filtering."""
        raw_text = (text or "").strip()
        if not raw_text:
            return {"regions": [], "model_used": "empty", "elapsed_sec": 0.0}
        prompt = (
            "你是中国招聘地区解析器。请把用户输入的自然语言地区描述，解析为可用于 BOSS 直聘工作地点子串匹配的标准城市或区县短名称列表。\n"
            "要求：\n"
            "1. 只返回严格合法的 JSON，不要额外文字或代码块。\n"
            "2. 格式：{\"regions\": [\"杭州\", \"上海\", \"南京\"]}\n"
            "3. 去掉“市”字（如返回“杭州”而非“杭州市”）；若用户明确提到具体区（如“杭州滨江区”），可直接返回“滨江”或“杭州·滨江”；严格遵守用户的“排除/不要”条件。\n\n"
            f"用户输入：{raw_text}"
        )
        parsed, model_used, elapsed = self._call_free_json(prompt)
        regions = []
        seen = set()
        for item in parsed.get("regions", []):
            s = str(item).strip()
            if s.endswith("市") and len(s) >= 3:
                s = s[:-1]
            if s and s not in seen:
                seen.add(s)
                regions.append(s)
        return {"regions": regions, "model_used": model_used, "elapsed_sec": elapsed}

    def parse_persona(self, raw_text: str) -> dict[str, Any]:
        """Extract structured candidate persona fields from resume PDF text or free-form bio."""
        text = (raw_text or "").strip()
        if not text:
            return {"persona": {}, "model_used": "empty", "elapsed_sec": 0.0}
        prompt = (
            "你是精准的中文简历与候选人肖像提取器。请从下面候选人提供的简历或自我介绍文本中提取结构化信息。\n"
            "要求：\n"
            "1. 只返回严格合法的 JSON，不要任何额外解释或代码块。\n"
            "2. 所有字段值均为简洁中文字符串，原文未提及的字段留空字符串 \"\"，严禁捏造事实。\n"
            "3. JSON 字段严格如下：\n"
            "{\n"
            "  \"name\": \"姓名或称呼\",\n"
            "  \"age\": \"年龄（如 22岁）\",\n"
            "  \"education\": \"最高学历与毕业年份（如 本科·2026届）\",\n"
            "  \"school_major\": \"毕业院校与专业\",\n"
            "  \"work_years\": \"工作经验年限（如 在校/应届、1年以内、2年）\",\n"
            "  \"skills\": \"核心技术栈与工具（逗号分隔）\",\n"
            "  \"internships\": \"实习经历要点摘要（200字以内）\",\n"
            "  \"work_projects\": \"工作或核心项目经历要点摘要（250字以内）\",\n"
            "  \"target_summary\": \"一句话求职方向与核心优势总结\"\n"
            "}\n\n"
            f"【候选人原文】\n{text[:4500]}"
        )
        parsed, model_used, elapsed = self._call_free_json(prompt)
        keys = (
            "name", "age", "education", "school_major", "work_years",
            "skills", "internships", "work_projects", "target_summary",
        )
        persona = {k: str(parsed.get(k) or "").strip() for k in keys}
        return {"persona": persona, "model_used": model_used, "elapsed_sec": elapsed}

    def batch_classify_jobs(self, jobs: list[dict[str, Any]]) -> dict[str, tuple[str, str]]:
        """Fast batch classifier for backfilling historical jobs (20~25 jobs per call)."""
        if not self.enabled or not jobs:
            return {}
        lines = [f"[{i}] {j.get('company_name','')} - {j.get('job_name','')}" for i, j in enumerate(jobs)]
        prompt = (
            "请把下面这批招聘岗位快速归类为标准大类(cat)和细类(sub)。\n"
            "常见大类参考：后端开发、AI工程、数据开发、前端全栈、测试运维、嵌入式硬件、产品设计、销售运营、职能综合、其他。\n"
            "细类2-8字（如 Java后端、Python后端、AI应用/Agent、数据标注、ETL数据开发、带货主播、BD销售等）。\n"
            "只输出严格合法 JSON（不要代码块或解释）：\n"
            "{\"items\":[{\"i\":0,\"cat\":\"后端开发\",\"sub\":\"Java后端\"}]}\n\n"
            + "\n".join(lines)
        )
        parsed, _, _ = self._call_free_json(prompt)
        out: dict[str, tuple[str, str]] = {}
        for item in parsed.get("items", []):
            idx = item.get("i")
            if isinstance(idx, int) and 0 <= idx < len(jobs):
                cat = str(item.get("cat") or "").strip()[:20] or "其他"
                sub = str(item.get("sub") or "").strip()[:24] or "通用"
                out[jobs[idx]["job_uid"]] = (cat, sub)
        return out
