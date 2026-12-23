from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx


# OpenCode 免费池精选降级链（按实测延迟与稳定性排序，全部 $0 免费）
OPENCODE_FREE_MODELS: list[str] = [
    "flint-v1.1-free",
    "nemotron-3.5-lightning-free",
    "iceman-free",
    "deepseek-v4.1-flash-free",
    "muse-ember-1.1-free",
    "hy4-flash-free",
]


# OpenCode Go 套餐推荐高性价比模型列表（按价格低+速度快综合排序）
OPENCODE_GO_MODELS: list[str] = [
    "claude-haiku-5-5",
    "minimax-m3.1-flash",
    "qwen3.8-flash",
    "glm-5.3-flash",
    "deepseek-v4.1-flash",
    "hy4-flash",
]


# OpenCode 常见模型内置思考档位表（兜底用，启动后会自动从 `opencode models --verbose` 动态刷新）
_DEFAULT_OPENCODE_VARIANTS: dict[str, list[str]] = {
    "hy4-flash": ["none", "high"],
    "claude-haiku-5-5": ["low", "medium", "high", "xhigh", "max"],
    "minimax-m3.1-flash": ["low", "medium", "high", "xhigh", "max"],
    "qwen3.8-flash": ["low", "medium", "xhigh"],
    "glm-5.3-flash": ["low", "high", "max"],
    "deepseek-v4.1-flash": ["low", "high", "max"],
    "deepseek-v4.1-flash-free": ["low", "high", "max"],
    "flint-v1.1-free": [],
}


# Antigravity CLI (agy) 推荐模型列表（优先低思考/轻量档以降低延迟与额度消耗）
AGY_MODELS: list[str] = [
    "gemini-4-hydrogen-low",
    "gemini-4-neon-low",
    "gemini-4-carbon-low",
    "claude-sonnet-5-5-low",
]


# 主流大模型 OpenAI 兼容 API 预设
API_PRESETS: dict[str, dict[str, Any]] = {
    "opencode_go": {
        "name": "OpenCode Go（直连 API · 推荐）",
        "base_url": "https://opencode.ai/inference/go/openai/v1",
        "models": [
            "hy4-flash",
            "deepseek-v4.1-flash",
            "qwen3.8-flash",
            "glm-5.3-flash",
            "minimax-m3.1-flash",
        ],
        "requires_key": True,
        "hint": "无需装 OpenCode CLI，直接填 Go API Key 即可极速直连（面板可随时切换多模型）",
    },
    "agnes": {
        "name": "Agnes AI",
        "base_url": "https://apihub.agnes-ai.com/v1",
        "models": ["agnes-3.0-flash"],
        "requires_key": True,
        "hint": "Agnes 3.0 Flash · 512K 上下文，天使用户体验价 $0",
    },
    "deepseek": {
        "name": "DeepSeek 官方",
        "base_url": "https://api.deepseek.com/v1",
        "models": ["deepseek-chat", "deepseek-reasoner"],
        "requires_key": True,
        "hint": "性价比极高，筛 100 个岗位仅几分钱",
    },
    "siliconflow": {
        "name": "硅基流动 SiliconFlow",
        "base_url": "https://api.siliconflow.cn/v1",
        "models": [
            "Qwen/Qwen2.5-7B-Instruct",
            "deepseek-ai/DeepSeek-V3",
            "THUDM/glm-4-9b-chat",
        ],
        "requires_key": True,
        "hint": "国内直连极速，7B/9B 模型常有免费额度",
    },
    "zhipu": {
        "name": "智谱 BigModel (GLM)",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "models": ["glm-4-flash", "glm-4-air", "glm-4-plus"],
        "requires_key": True,
        "hint": "glm-4-flash 免费高速，国内直连",
    },
    "dashscope": {
        "name": "阿里通义千问 (百炼)",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "models": ["qwen-turbo", "qwen-plus", "qwen-max"],
        "requires_key": True,
        "hint": "qwen-turbo 响应极快，新用户有百万级免费额度",
    },
    "moonshot": {
        "name": "Kimi (Moonshot)",
        "base_url": "https://api.moonshot.cn/v1",
        "models": ["moonshot-v1-8k", "kimi-k2-0711-preview"],
        "requires_key": True,
        "hint": "中文理解优秀",
    },
    "ark": {
        "name": "火山引擎豆包 (Ark)",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "models": ["doubao-1-5-lite-32k-250115", "doubao-1-5-pro-32k-250115"],
        "requires_key": True,
        "hint": "支持填模型名或推理接入点 ID (ep-xxx)",
    },
    "gemini": {
        "name": "Google Gemini (OpenAI 兼容)",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "models": ["gemini-2.5-flash", "gemini-2.0-flash"],
        "requires_key": True,
        "hint": "Google AI Studio 免费额度充足（需可访问外网）",
    },
    "openai": {
        "name": "OpenAI 官方",
        "base_url": "https://api.openai.com/v1",
        "models": ["gpt-4o-mini", "gpt-4.1-mini"],
        "requires_key": True,
        "hint": "标准 OpenAI 接口",
    },
    "ollama": {
        "name": "本地 Ollama（免 Key）",
        "base_url": "http://127.0.0.1:11434/v1",
        "models": ["qwen2.5:7b", "deepseek-r1:8b"],
        "requires_key": False,
        "hint": "纯本地离线运行，无需 API Key",
    },
    "custom": {
        "name": "自定义 OpenAI 兼容接口 / 中转站",
        "base_url": "",
        "models": [],
        "requires_key": True,
        "hint": "任意兼容 /v1/chat/completions 的 API",
    },
}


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


def _is_local_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
        return host in ("127.0.0.1", "localhost", "::1")
    except Exception:
        return False


def _build_remote_httpx_client(base_url: str, timeout: float) -> httpx.Client:
    """Create httpx.Client: bypass proxy for localhost; for remote APIs fall back to HTTP proxy if socksio is absent."""
    if _is_local_url(base_url):
        return httpx.Client(trust_env=False, timeout=timeout)
    try:
        return httpx.Client(trust_env=True, timeout=timeout)
    except ImportError:
        for env_key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
            px = (os.environ.get(env_key) or "").strip()
            if px.startswith(("http://", "https://")):
                return httpx.Client(trust_env=False, proxy=px, timeout=timeout)
        return httpx.Client(trust_env=False, timeout=timeout)


def _extract_json_object(text: str) -> dict[str, Any]:
    text = text.strip()
    # Strip <think>...</think> blocks from reasoning models if present
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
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
    Unified LLM client supporting two modes:
    1. `mode == "opencode"`: Managed local `opencode serve --pure` using strict free models (`*-free`, cost==0).
    2. `mode == "api"`: Direct OpenAI-compatible HTTP API (DeepSeek, SiliconFlow, Zhipu, DashScope, Gemini, Ollama, custom).
    """

    def __init__(self, llm_cfg: dict[str, Any]) -> None:
        self.enabled: bool = bool(llm_cfg.get("enabled", True))
        self.mode: str = str(llm_cfg.get("mode") or "opencode").strip().lower()
        if self.mode not in ("opencode", "api", "agy"):
            self.mode = "opencode"

        self.strict_free_only: bool = bool(llm_cfg.get("strict_free_only", True))
        self.provider_id: str = str(llm_cfg.get("provider_id", "opencode"))
        self.min_ai_score: int = int(llm_cfg.get("min_ai_score", 70))
        self.timeout_seconds: float = float(llm_cfg.get("timeout_seconds", 30))
        self.first_token_timeout: float = float(llm_cfg.get("first_token_timeout", 9.0))
        self.stall_timeout: float = float(llm_cfg.get("stall_timeout", 10.0))
        self.total_gen_timeout: float = float(llm_cfg.get("total_gen_timeout", 30.0))
        self.startup_timeout: float = float(llm_cfg.get("serve_startup_timeout", 20))
        effort = str(llm_cfg.get("reasoning_effort") or "off").strip().lower()
        self.reasoning_effort: str = effort if effort in ("off", "low", "medium", "high") else "off"

        # Direct API config
        api_cfg = llm_cfg.get("api") or {}
        self.api_preset: str = str(api_cfg.get("preset") or "deepseek").strip()
        preset_meta = API_PRESETS.get(self.api_preset, API_PRESETS["custom"])
        self.api_provider_name: str = str(api_cfg.get("provider_name") or preset_meta["name"]).strip()
        self.api_base_url: str = str(api_cfg.get("base_url") or preset_meta["base_url"]).strip().rstrip("/")
        self.api_key: str = str(api_cfg.get("api_key") or "").strip()
        self.api_models: list[str] = [
            str(m).strip() for m in (api_cfg.get("models") or preset_meta.get("models") or []) if str(m).strip()
        ]
        api_primary = str(api_cfg.get("model") or "").strip()
        if api_primary:
            self.api_models = [api_primary] + [m for m in self.api_models if m != api_primary]
        if not self.api_models and api_primary:
            self.api_models = [api_primary]

        # OpenCode free models config
        self.opencode_models: list[str] = list(
            llm_cfg.get("models", OPENCODE_FREE_MODELS)
        )
        oc_primary = str(llm_cfg.get("primary_model") or "").strip()
        if oc_primary and oc_primary in self.opencode_models:
            self.opencode_models = [oc_primary] + [m for m in self.opencode_models if m != oc_primary]

        # Antigravity CLI (agy) models config
        self.agy_models: list[str] = [
            str(m).strip() for m in (llm_cfg.get("agy_models") or AGY_MODELS) if str(m).strip()
        ]
        agy_primary = str(llm_cfg.get("agy_primary_model") or "").strip()
        if agy_primary and agy_primary in self.agy_models:
            self.agy_models = [agy_primary] + [m for m in self.agy_models if m != agy_primary]

        # Active model list exposed to server/UI
        if self.mode == "api":
            if not self.api_base_url:
                raise ValueError("直连 API 模式下必须配置 api.base_url")
            if not self.api_models:
                raise ValueError("直连 API 模式下必须配置 api.model")
            self.models: list[str] = list(self.api_models)
            self.provider_label: str = f"直连 API · {self.api_provider_name}"
        elif self.mode == "agy":
            self.models = list(self.agy_models)
            self.provider_label = "本地 Agent · Antigravity CLI (agy)"
        elif self.provider_id == "opencode-go" and not self.strict_free_only:
            self.models = list(self.opencode_models)
            self.provider_label = "OpenCode Go 套餐（极速通道）"
        else:
            self.models = list(self.opencode_models)
            self.provider_label = "本地 Agent · OpenCode 免费模型"
            self._validate_free_guardrail()

        self._port: int | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._client: httpx.Client | None = None
        self._base_url: str = ""
        self._session_id: str | None = None
        self._session_turn_count: int = 0
        self._json_mode_supported: bool = True
        self._reasoning_param_supported: bool = True
        self._agy_bin: str = ""
        self._agy_conversation_id: str | None = None
        self._agy_turn_count: int = 0
        self._discovered_models: list[str] | None = None
        self._model_variants: dict[str, list[str]] = dict(_DEFAULT_OPENCODE_VARIANTS)
        # Circuit-breaker cooldown state for fast failover on free/flaky models
        self._model_cooldown_until: dict[str, float] = {}
        self._model_fail_streak: dict[str, int] = {}

    def set_reasoning_effort(self, effort: str) -> str:
        val = (effort or "off").strip().lower()
        if val not in ("off", "low", "medium", "high"):
            val = "off"
        self.reasoning_effort = val
        # Reset stateful session/conversation so new effort takes effect cleanly
        self._session_id = None
        self._agy_conversation_id = None
        self._agy_turn_count = 0
        return self.reasoning_effort

    def discover_account_models(self, force: bool = False) -> list[str]:
        """Dynamically discover all models available to the current account/provider."""
        if self._discovered_models is not None and not force:
            # Keep active primary model first
            primary = self.models[0] if self.models else ""
            if primary:
                return [primary] + [m for m in self._discovered_models if m != primary]
            return list(self._discovered_models)

        found: list[str] = []
        try:
            if self.mode == "opencode":
                prefix = f"{self.provider_id}/"
                # Prefer --verbose so we discover both models and their supported reasoning variants in one shot
                proc_v = subprocess.run(
                    ["opencode", "models", "--verbose"],
                    capture_output=True,
                    text=True,
                    timeout=12,
                )
                raw_v = (proc_v.stdout or "").strip()
                if raw_v:
                    blocks = re.split(r"\n(?=[a-zA-Z0-9_-]+/[a-zA-Z0-9._-]+\n\{)", raw_v)
                    for b in blocks:
                        lines = b.strip().splitlines()
                        if not lines:
                            continue
                        key = lines[0].strip()
                        if not key.startswith(prefix):
                            continue
                        mid = key[len(prefix) :].strip()
                        if self.strict_free_only and not mid.endswith("-free"):
                            continue
                        if mid and mid not in found:
                            found.append(mid)
                        if len(lines) > 1:
                            try:
                                meta = json.loads("\n".join(lines[1:]))
                                variants = meta.get("variants")
                                if isinstance(variants, dict):
                                    self._model_variants[mid] = [str(k) for k in variants.keys()]
                            except Exception:
                                pass
                if not found:
                    proc = subprocess.run(
                        ["opencode", "models"],
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                    for line in (proc.stdout or "").splitlines():
                        s = line.strip()
                        if s.startswith(prefix):
                            mid = s[len(prefix) :].strip()
                            if self.strict_free_only and not mid.endswith("-free"):
                                continue
                            if mid and mid not in found:
                                found.append(mid)
            elif self.mode == "agy":
                agy_bin = self._agy_bin or shutil.which("agy") or os.path.expanduser("~/.local/bin/agy")
                if os.path.exists(agy_bin):
                    proc = subprocess.run(
                        [agy_bin, "models"],
                        capture_output=True,
                        text=True,
                        timeout=15,
                    )
                    # Clean ANSI/carriage-return spinner output
                    raw_out = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", proc.stdout or "")
                    for line in raw_out.replace("\r", "\n").splitlines():
                        s = line.strip()
                        if not s or s.startswith("Fetching") or "Fetching available models" in s:
                            continue
                        token = s.split()[0].strip()
                        if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{2,}", token) and token not in found:
                            found.append(token)
            elif self.mode == "api":
                client = self._client or _build_remote_httpx_client(self.api_base_url, 6.0)
                close_after = self._client is None
                try:
                    headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
                    base = self.api_base_url.rstrip("/")
                    if base.endswith("/chat/completions"):
                        base = base[: -len("/chat/completions")]
                    resp = client.get(f"{base}/models", headers=headers, timeout=6.0)
                    if resp.status_code == 200:
                        payload = resp.json()
                        items = payload.get("data") if isinstance(payload, dict) else payload
                        if isinstance(items, list):
                            for it in items:
                                mid = str((it.get("id") if isinstance(it, dict) else it) or "").strip()
                                if mid and mid not in found:
                                    found.append(mid)
                finally:
                    if close_after:
                        client.close()
        except Exception:
            found = []

        # Merge: active/configured models first, then newly discovered account models
        merged: list[str] = []
        for m in list(self.models) + found:
            if m and m not in merged:
                merged.append(m)
        self._discovered_models = merged
        return list(merged)

    def set_primary_model(self, model_id: str) -> list[str]:
        m = model_id.strip()
        if self.mode == "opencode":
            if self.strict_free_only and not m.endswith("-free"):
                raise ValueError(f"OpenCode 免费模式下仅允许切换 *-free 模型，拒绝: {m}")
            self.opencode_models = [m] + [x for x in self.opencode_models if x != m]
            self.models = list(self.opencode_models)
            self._session_id = None
        elif self.mode == "agy":
            self.agy_models = [m] + [x for x in self.agy_models if x != m]
            self.models = list(self.agy_models)
            self._agy_conversation_id = None
            self._agy_turn_count = 0
        else:
            self.api_models = [m] + [x for x in self.api_models if x != m]
            self.models = list(self.api_models)
        if self._discovered_models is not None:
            self._discovered_models = [m] + [x for x in self._discovered_models if x != m]
        # Manual model switch clears cooldown so user's explicit choice is tried immediately
        self._model_cooldown_until.pop(m, None)
        self._model_fail_streak.pop(m, None)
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
        if not self.enabled:
            return

        if self.mode == "api":
            if self._client is not None:
                return
            self._client = _build_remote_httpx_client(self.api_base_url, self.timeout_seconds)
            return

        if self.mode == "agy":
            agy_bin = shutil.which("agy") or os.path.expanduser("~/.local/bin/agy")
            if not os.path.exists(agy_bin):
                raise RuntimeError("未找到 Antigravity CLI (agy)，请确认已安装 agy 并登录。")
            self._agy_bin = agy_bin
            return

        # OpenCode managed subprocess mode
        if self._proc is not None:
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

    def _create_fresh_session(self) -> str:
        """Create a clean zero-history session per call to prevent multi-turn context snowballing."""
        assert self._client is not None
        r = self._client.post(f"{self._base_url}/session", json={"title": "boss-jd-filter"}, timeout=5.0)
        r.raise_for_status()
        sid = str(r.json()["id"])
        self._session_id = sid
        self._session_turn_count = 0
        return sid

    def _abort_session_quiet(self, sid: str) -> None:
        if self._client is None or not sid:
            return
        try:
            self._client.post(f"{self._base_url}/session/{sid}/abort", timeout=2.0)
        except Exception:
            pass

    def _call_openai_compat_json(self, prompt: str) -> tuple[dict[str, Any], str, float]:
        assert self._client is not None, "请先调用 start() 或使用 with 上下文"
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        endpoint = self.api_base_url
        if not endpoint.endswith("/chat/completions"):
            endpoint = f"{endpoint}/chat/completions"

        last_err: Exception | None = None
        for model_id in self.models:
            t0 = time.time()
            try:
                body: dict[str, Any] = {
                    "model": model_id,
                    "messages": [
                        {
                            "role": "system",
                            "content": "你是精准的求职辅助助手。请严格只输出合法的 JSON 对象，不要包含额外解释。",
                        },
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": 0.1,
                }
                if self.api_preset == "agnes":
                    body["chat_template_kwargs"] = {"enable_thinking": self.reasoning_effort != "off"}
                elif self.reasoning_effort in ("low", "medium", "high") and self._reasoning_param_supported:
                    body["reasoning_effort"] = self.reasoning_effort
                if self._json_mode_supported:
                    body["response_format"] = {"type": "json_object"}

                resp: httpx.Response | None = None
                backoff_schedule = (2.5, 5.0, 8.0)
                for attempt in range(len(backoff_schedule) + 1):
                    resp = self._client.post(endpoint, headers=headers, json=body)
                    if resp.status_code == 400 and ("response_format" in body or "reasoning_effort" in body):
                        # Strip optional params rejected by some OpenAI-compatible gateways/models
                        if "reasoning_effort" in body:
                            self._reasoning_param_supported = False
                            body.pop("reasoning_effort", None)
                        if "response_format" in body:
                            self._json_mode_supported = False
                            body.pop("response_format", None)
                        resp = self._client.post(endpoint, headers=headers, json=body)
                    if resp.status_code == 429 and attempt < len(backoff_schedule):
                        retry_hdr = (resp.headers.get("Retry-After") or "").strip()
                        try:
                            wait_s = min(15.0, max(1.0, float(retry_hdr))) if retry_hdr else backoff_schedule[attempt]
                        except ValueError:
                            wait_s = backoff_schedule[attempt]
                        print(
                            f"  ⏳ [API 限流 429] {model_id} 触发频控，{wait_s:.1f}s 后自动重试 "
                            f"({attempt + 1}/{len(backoff_schedule)})..."
                        )
                        time.sleep(wait_s)
                        continue
                    if resp.status_code in (502, 503, 504) and attempt == 0:
                        time.sleep(1.5)
                        continue
                    break

                assert resp is not None
                if resp.status_code >= 400:
                    err_snippet = resp.text[:240].replace("\n", " ")
                    raise RuntimeError(f"HTTP {resp.status_code}: {err_snippet}")

                data = resp.json()
                choices = data.get("choices") or []
                if not choices:
                    raise ValueError(f"API 返回缺少 choices: {str(data)[:200]}")
                msg = choices[0].get("message") or {}
                raw = str(msg.get("content") or "").strip()
                parsed = _extract_json_object(raw)
                return parsed, f"{self.api_preset}/{model_id}", round(time.time() - t0, 2)
            except Exception as e:
                last_err = e
                continue
        raise RuntimeError(f"直连 API 调用失败: {last_err}")

    def _resolve_opencode_variant(self, model_id: str) -> str | None:
        """
        Map panel reasoning_effort ('off'/'low'/'medium'/'high') to the model's supported OpenCode variant.
        When 'off': prefer 'none' -> 'minimal' -> 'low' so reasoning models don't waste 3000 tokens thinking.
        """
        supported = self._model_variants.get(model_id)
        effort = self.reasoning_effort
        if supported is None:
            return effort if effort in ("low", "medium", "high") else None
        if not supported:
            return None
        if effort == "off":
            for cand in ("none", "minimal", "low"):
                if cand in supported:
                    return cand
            return None
        if effort in supported:
            return effort
        fallback_map = {
            "low": ("minimal", "none", "medium"),
            "medium": ("low", "high"),
            "high": ("xhigh", "max", "medium"),
        }
        for cand in fallback_map.get(effort, ()):
            if cand in supported:
                return cand
        return None

    def _pick_opencode_candidates(self, max_tries: int = 3, exclude: set[str] | None = None) -> list[str]:
        """Return healthy OpenCode models first, skipping models in cooldown; expand with free fallback pool."""
        now = time.time()
        skip = exclude or set()
        pool: list[str] = []
        base_list = list(self.models)
        if self.strict_free_only:
            base_list.extend(OPENCODE_FREE_MODELS)
        for m in base_list:
            if m and m not in pool and m not in skip:
                if self.strict_free_only and not m.endswith("-free"):
                    continue
                pool.append(m)

        healthy = [m for m in pool if self._model_cooldown_until.get(m, 0.0) <= now]
        if healthy:
            return healthy[:max_tries]
        # If every model is in cooldown, pick the ones closest to recovery
        pool.sort(key=lambda m: self._model_cooldown_until.get(m, 0.0))
        return pool[:2]

    @staticmethod
    def _is_hard_rate_limit_error(err: Exception) -> bool:
        msg = str(err).lower()
        return any(
            k in msg
            for k in (
                "触发限流",
                "额度限制",
                "free_tier_limit",
                "free usage exceeded",
                "rate limit",
                "429",
                "quota",
            )
        )

    def _mark_model_failed(self, model_id: str, err: Exception, is_free_mode: bool = False) -> float:
        streak = self._model_fail_streak.get(model_id, 0) + 1
        self._model_fail_streak[model_id] = streak
        short_err = str(err).replace("\n", " ")[:90]

        if self._is_hard_rate_limit_error(err):
            cooldown = 180.0
            self._model_cooldown_until[model_id] = time.time() + cooldown
            print(f"  🚫 [硬伤熔断] {model_id} 触发限流/额度限制({short_err})，长熔断 {int(cooldown)}s，切换下一模型...")
            return cooldown

        if not is_free_mode:
            # Go 套餐软伤分级：第 1 次偶发超时/抖动仅本次切备胎不拉黑，连续 2 次才熔断 60s
            if streak == 1:
                print(f"  ⚠️ [软伤容错] {model_id} 偶发超时/异常({short_err})，本次切备胎，主模型保留健康...")
                return 0.0
            cooldown = 60.0 if streak == 2 else 180.0
            self._model_cooldown_until[model_id] = time.time() + cooldown
            print(f"  ⚡ [连续故障熔断] {model_id} 连续失败 {streak} 次({short_err})，熔断 {int(cooldown)}s...")
            return cooldown

        # 免费模式保持激进快切
        cooldown = 60.0 if streak == 1 else 180.0
        self._model_cooldown_until[model_id] = time.time() + cooldown
        print(f"  ⚡ [快速降级] {model_id} 失败/超时({short_err})，已熔断冷却 {int(cooldown)}s，立即切换下一健康模型...")
        return cooldown

    def _mark_model_success(self, model_id: str) -> None:
        self._model_fail_streak.pop(model_id, None)
        self._model_cooldown_until.pop(model_id, None)

    def _try_fetch_completed_json(
        self, sid: str, model_id: str, t0: float, state: dict[str, Any]
    ) -> tuple[dict[str, Any], float, float] | None:
        """
        Safety net before aborting: inspect /session/{sid}/message once.
        If the assistant already finished producing valid JSON (e.g. SSE dropped silently), salvage it!
        """
        assert self._client is not None
        try:
            msgs_resp = self._client.get(f"{self._base_url}/session/{sid}/message", timeout=3.0)
            if msgs_resp.status_code != 200:
                return None
            msgs = msgs_resp.json()
            assistant_msgs = [m for m in msgs if (m.get("info") or {}).get("role") == "assistant"]
            if not assistant_msgs:
                return None
            last_msg = assistant_msgs[-1]
            info = last_msg.get("info") or {}
            if info.get("error"):
                return None
            cost = float(info.get("cost") or 0)
            if self.strict_free_only and cost > 0:
                return None
            texts = [p.get("text", "") for p in last_msg.get("parts", []) if p.get("type") == "text"]
            raw = "\n".join(texts).strip()
            if not raw:
                return None
            parsed = _extract_json_object(raw)
            total_el = round(time.time() - t0, 2)
            ttft = round((state["first_token_at"] - t0), 2) if state.get("first_token_at") else total_el
            return parsed, total_el, ttft
        except Exception:
            return None

    def _stream_opencode_once(
        self,
        model_id: str,
        prompt: str,
        first_token_timeout: float,
        stall_timeout: float,
        total_timeout: float,
    ) -> tuple[dict[str, Any], float, float]:
        """
        Invoke opencode serve asynchronously via /prompt_async + long-lived /event SSE:
        - Segmented timers (Scheme C):
          1. First-activity timeout (TTFT, reasoning or text counts as alive)
          2. Mid-stream stall timeout (no new delta/activity for `stall_timeout` sec)
          3. Total generation timeout (`total_timeout` sec)
        - Immediately aborts on `status.type == "retry"` (hard rate limit / free tier exceeded)
        - Pre-abort safety net: checks `/session/{sid}/message` once before aborting to prevent false kills
        Returns (parsed_json, total_elapsed_sec, ttft_sec).
        """
        assert self._client is not None
        sid = self._create_fresh_session()
        base = self._base_url
        t0 = time.time()

        connected_ev = threading.Event()
        done_ev = threading.Event()
        stop_ev = threading.Event()
        active_client_box: list[httpx.Client] = []
        state: dict[str, Any] = {
            "first_token_at": None,
            "last_activity_at": t0,
            "assistant_msg_ids": set(),
            "error": None,
            "idle": False,
        }

        def _mark_activity(now_ts: float) -> None:
            if state["first_token_at"] is None:
                state["first_token_at"] = now_ts
            state["last_activity_at"] = now_ts

        def sse_worker() -> None:
            # Long-lived read timeout so quiet thinking pauses NEVER kill the SSE stream!
            read_t = max(35.0, total_timeout + 10.0)
            sc = httpx.Client(
                trust_env=False,
                timeout=httpx.Timeout(connect=5.0, read=read_t, write=5.0, pool=5.0),
            )
            active_client_box.append(sc)
            try:
                with sc.stream("GET", f"{base}/event") as resp:
                    connected_ev.set()
                    for line in resp.iter_lines():
                        if stop_ev.is_set():
                            return
                        if not line.startswith("data:"):
                            continue
                        try:
                            ev = json.loads(line[5:].strip())
                        except Exception:
                            continue
                        etype = ev.get("type")
                        if etype == "server.connected":
                            connected_ev.set()
                            continue
                        props = ev.get("properties") or {}
                        esid = (
                            props.get("sessionID")
                            or (props.get("part") or {}).get("sessionID")
                            or (props.get("info") or {}).get("sessionID")
                        )
                        if esid != sid:
                            continue

                        now_ts = time.time()
                        if etype == "message.updated":
                            info = props.get("info") or {}
                            if info.get("role") == "assistant" and info.get("id"):
                                state["assistant_msg_ids"].add(info["id"])
                            if info.get("error"):
                                state["error"] = str(info["error"])[:180]
                                done_ev.set()
                                return
                        elif etype == "message.part.delta":
                            mid = props.get("messageID")
                            if (
                                props.get("delta")
                                and (not mid or mid in state["assistant_msg_ids"])
                            ):
                                _mark_activity(now_ts)
                        elif etype == "message.part.updated":
                            part = props.get("part") or {}
                            mid = part.get("messageID")
                            if (
                                mid in state["assistant_msg_ids"]
                                and part.get("type") in ("text", "reasoning")
                                and (part.get("text") or "").strip()
                            ):
                                _mark_activity(now_ts)
                        elif etype == "session.status":
                            st = props.get("status") or {}
                            if st.get("type") == "retry":
                                msg = st.get("message") or (st.get("action") or {}).get("message") or "上游限流/重试"
                                state["error"] = f"触发限流或额度限制: {msg}"
                                done_ev.set()
                                return
                            if st.get("type") == "idle":
                                state["idle"] = True
                                done_ev.set()
                                return
                        elif etype == "session.idle":
                            state["idle"] = True
                            done_ev.set()
                            return
                        elif etype == "session.error":
                            state["error"] = str(props.get("error") or "session.error")[:180]
                            done_ev.set()
                            return
            except Exception:
                return
            finally:
                try:
                    sc.close()
                except Exception:
                    pass

        th = threading.Thread(target=sse_worker, daemon=True)
        th.start()
        connected_ev.wait(timeout=2.0)

        payload: dict[str, Any] = {
            "model": {"providerID": self.provider_id, "modelID": model_id},
            "system": "你是高效精准的求职岗位筛选与分类器。严禁调用任何工具，严格只输出合法 JSON 对象。",
            "parts": [{"type": "text", "text": prompt}],
        }
        resolved_variant = self._resolve_opencode_variant(model_id)
        if resolved_variant:
            payload["variant"] = resolved_variant

        try:
            r_post = self._client.post(f"{base}/session/{sid}/prompt_async", json=payload, timeout=5.0)
            if r_post.status_code == 400 and "variant" in payload:
                payload.pop("variant", None)
                r_post = self._client.post(f"{base}/session/{sid}/prompt_async", json=payload, timeout=5.0)
            r_post.raise_for_status()

            while not done_ev.is_set():
                now = time.time()
                elapsed = now - t0
                timeout_reason: str | None = None

                if state["first_token_at"] is None:
                    if elapsed >= first_token_timeout:
                        timeout_reason = f"首字超时(>{first_token_timeout:.0f}s)"
                else:
                    if elapsed >= total_timeout:
                        timeout_reason = f"完整生成超时(>{total_timeout:.0f}s)"
                    elif (now - state["last_activity_at"]) >= stall_timeout:
                        timeout_reason = f"吐字中途卡顿(>{stall_timeout:.0f}s无新输出)"

                if timeout_reason:
                    # Pre-abort safety net: check if assistant actually finished already
                    salvaged = self._try_fetch_completed_json(sid, model_id, t0, state)
                    if salvaged is not None:
                        return salvaged
                    self._abort_session_quiet(sid)
                    raise TimeoutError(timeout_reason)

                done_ev.wait(timeout=0.15)

            if state["error"]:
                self._abort_session_quiet(sid)
                raise RuntimeError(state["error"])
        finally:
            stop_ev.set()
            for sc in active_client_box:
                try:
                    sc.close()
                except Exception:
                    pass
            th.join(timeout=0.5)

        # Fetch completed assistant message from session
        msgs_resp = self._client.get(f"{base}/session/{sid}/message", timeout=5.0)
        msgs_resp.raise_for_status()
        msgs = msgs_resp.json()
        assistant_msgs = [m for m in msgs if (m.get("info") or {}).get("role") == "assistant"]
        if not assistant_msgs:
            raise RuntimeError("未收到模型助手回复")

        last_msg = assistant_msgs[-1]
        info = last_msg.get("info") or {}
        if info.get("error"):
            raise RuntimeError(str(info["error"])[:180])
        cost = float(info.get("cost") or 0)
        if self.strict_free_only and cost > 0:
            raise RuntimeError(f"检测到非零费用 cost={cost} (model={model_id})，触发免费熔断！")

        texts = [p.get("text", "") for p in last_msg.get("parts", []) if p.get("type") == "text"]
        raw = "\n".join(texts).strip()
        if not raw:
            raise RuntimeError("模型返回空文本")
        parsed = _extract_json_object(raw)
        total_el = round(time.time() - t0, 2)
        ttft = round((state["first_token_at"] - t0), 2) if state["first_token_at"] else total_el
        return parsed, total_el, ttft

    def _call_opencode_json(self, prompt: str) -> tuple[dict[str, Any], str, float]:
        assert self._client is not None, "请先调用 start() 或使用 with 上下文"
        last_err: Exception | None = None
        is_free_mode = self.strict_free_only and self.provider_id == "opencode"
        ttft_limit = self.first_token_timeout if is_free_mode else max(self.first_token_timeout, 10.0)
        stall_limit = self.stall_timeout
        gen_limit = self.total_gen_timeout
        total_deadline = time.time() + 45.0
        max_attempts = 3 if is_free_mode else 2
        tried: set[str] = set()

        for _ in range(max_attempts):
            remaining = total_deadline - time.time()
            if remaining < 4.0:
                break
            cands = self._pick_opencode_candidates(max_tries=1, exclude=tried)
            if not cands:
                break
            model_id = cands[0]
            tried.add(model_id)
            try:
                parsed, elapsed, _ttft = self._stream_opencode_once(
                    model_id=model_id,
                    prompt=prompt,
                    first_token_timeout=min(ttft_limit, remaining),
                    stall_timeout=min(stall_limit, remaining),
                    total_timeout=min(gen_limit, remaining),
                )
                self._mark_model_success(model_id)
                return parsed, f"{self.provider_id}/{model_id}", elapsed
            except Exception as e:
                last_err = e
                self._session_id = None
                self._mark_model_failed(model_id, e, is_free_mode=is_free_mode)
                continue
        raise RuntimeError(f"模型响应超时或失败: {last_err}")

    def _call_agy_json(self, prompt: str) -> tuple[dict[str, Any], str, float]:
        if not self._agy_bin:
            self.start()
        last_err: Exception | None = None
        timeout_sec = max(35, int(self.timeout_seconds))
        for model_id in self.models[:2]:
            t0 = time.time()
            try:
                agy_effort = self.reasoning_effort if self.reasoning_effort in ("low", "medium", "high") else "low"
                cmd = [
                    self._agy_bin,
                    "--model", model_id,
                    "--effort", agy_effort,
                    "--disable-slash-commands",
                    "--output-format", "json",
                    "--print-timeout", f"{timeout_sec}s",
                ]
                # Reuse conversation up to 8 turns to hit prompt cache and speed up replies
                if self._agy_conversation_id and self._agy_turn_count < 8:
                    cmd.extend(["--conversation", self._agy_conversation_id])
                cmd.extend(["-p", prompt])

                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=timeout_sec + 15,
                )
                stdout = (proc.stdout or "").strip()
                if proc.returncode != 0 or not stdout:
                    err_txt = (proc.stderr or stdout or f"exit={proc.returncode}")[:240].replace("\n", " ")
                    raise RuntimeError(err_txt)

                envelope = _extract_json_object(stdout)
                if envelope.get("status") != "SUCCESS":
                    raise RuntimeError(str(envelope.get("error") or envelope.get("status") or "agy error")[:240])
                cid = str(envelope.get("conversation_id") or "").strip()
                if cid:
                    self._agy_conversation_id = cid
                    self._agy_turn_count += 1
                raw_resp = str(envelope.get("response") or "").strip()
                parsed = _extract_json_object(raw_resp)
                return parsed, f"agy/{model_id}", round(time.time() - t0, 2)
            except Exception as e:
                last_err = e
                self._agy_conversation_id = None
                self._agy_turn_count = 0
                continue
        raise RuntimeError(f"Antigravity CLI (agy) 调用失败: {last_err}")

    def _call_json(self, prompt: str) -> tuple[dict[str, Any], str, float]:
        if self.mode == "api":
            return self._call_openai_compat_json(prompt)
        if self.mode == "agy":
            return self._call_agy_json(prompt)
        return self._call_opencode_json(prompt)

    def ping(self) -> tuple[bool, str, float]:
        """Quick 1-shot connectivity check used by CLI wizard and test-ai."""
        try:
            parsed, model_used, elapsed = self._call_json('请只返回 JSON：{"ok": true}')
            if isinstance(parsed, dict):
                return True, model_used, elapsed
            return False, "返回非 JSON 对象", elapsed
        except Exception as e:
            return False, str(e), 0.0

    def batch_precheck_cards(
        self,
        user_prompt: str,
        cards: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """
        Batch-screen 8~15 visible job cards in ONE single LLM call.
        Eliminates obviously mismatched cards without clicking DOM (faster + safer).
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
            parsed, model_used, elapsed = self._call_json(prompt)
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
                "decisions": {str(i): {"keep": True, "reason": "预筛降级放行"} for i in range(len(cards))},
                "model_used": "fallback",
                "elapsed_sec": 0.0,
                "error": str(e),
            }

    def score_job(self, user_prompt: str, job: dict[str, Any], min_score_override: int | None = None) -> JobScoreResult:
        if not self.enabled:
            return JobScoreResult(
                passed=False,
                score=0,
                reason="AI 未启用，为防止盲目乱投已自动拦截",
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
            f"JD 详情：\n{(job.get('jd_text') or '')[:1000]}"
        )

        try:
            parsed, model_used, elapsed = self._call_json(prompt)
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
                reason=f"模型调用异常，保守跳过: {e}",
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
        parsed, model_used, elapsed = self._call_json(prompt)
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
        parsed, model_used, elapsed = self._call_json(prompt)
        keys = (
            "name", "age", "education", "school_major", "work_years",
            "skills", "internships", "work_projects", "target_summary",
        )
        persona = {k: str(parsed.get(k) or "").strip() for k in keys}
        return {"persona": persona, "model_used": model_used, "elapsed_sec": elapsed}

    def batch_classify_jobs(self, jobs: list[dict[str, Any]]) -> dict[str, tuple[str, str]]:
        """Fast batch classifier for backfilling historical jobs (15~25 jobs per call)."""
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
        parsed, _, _ = self._call_json(prompt)
        out: dict[str, tuple[str, str]] = {}
        for item in parsed.get("items", []):
            idx = item.get("i")
            if isinstance(idx, int) and 0 <= idx < len(jobs):
                cat = str(item.get("cat") or "").strip()[:20] or "其他"
                sub = str(item.get("sub") or "").strip()[:24] or "通用"
                out[jobs[idx]["job_uid"]] = (cat, sub)
        return out
