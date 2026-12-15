from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from src.db import Database, make_job_uid, normalize_company


@dataclass
class FilterDecision:
    passed: bool
    stage: str       # L0_DEDUP / L1_RULE / PASS
    reason: str
    job_uid: str
    company_norm: str


def _parse_salary_k(salary_text: str) -> tuple[int | None, int | None]:
    """Parse Boss salary strings like '15-25K', '12-20K·14薪', '200-300元/天'."""
    if not salary_text:
        return None, None
    m = re.search(r"(\d+)\s*-\s*(\d+)\s*[kK]", salary_text)
    if m:
        return int(m.group(1)), int(m.group(2))
    return None, None


class FilterEngine:
    """L0 (SQLite + company cooldown dedup) and L1 (hard rule) fast screening funnel."""

    def __init__(self, cfg: dict[str, Any], db: Database) -> None:
        self.cfg = cfg
        self.db = db
        self.filters = cfg.get("filters", {})
        self.candidate = cfg.get("candidate", {})
        self.alias_groups: list[list[str]] = self.filters.get("company_alias_groups", [])

    def check_l0_and_l1(self, job: dict[str, Any]) -> FilterDecision:
        company = (job.get("company_name") or "").strip()
        job_name = (job.get("job_name") or "").strip()
        location = (job.get("location") or "").strip()
        salary = (job.get("salary") or "").strip()
        experience = (job.get("experience") or "").strip()
        tags_text = (job.get("tags_text") or "").strip()

        company_norm = normalize_company(company, self.alias_groups)
        job_uid = job.get("job_uid") or make_job_uid(company, job_name, location)

        # ---- L0: 历史去重 + 同公司冷却期 ----
        if self.db.has_applied(job_uid, company_norm, job_name):
            return FilterDecision(False, "L0_DEDUP", "历史已打过招呼（重复岗位）", job_uid, company_norm)

        cooldown_days = int(self.filters.get("company_cooldown_days", 14))
        max_per_co = int(self.filters.get("max_greetings_per_company", 2))
        if company_norm and max_per_co > 0:
            recent_cnt = self.db.count_company_recent(company_norm, cooldown_days)
            if recent_cnt >= max_per_co:
                return FilterDecision(
                    False,
                    "L0_DEDUP",
                    f"同公司冷却中（近{cooldown_days}天已投{recent_cnt}次，上限{max_per_co}）",
                    job_uid,
                    company_norm,
                )

        # ---- L1: 硬规则初筛 ----
        title_lower = job_name.lower()
        combined_lower = f"{job_name} {company} {tags_text}".lower()

        # 1) 屏蔽词（标题/公司/标签命中即淘汰）
        exclude_kws: list[str] = self.filters.get("exclude_keywords", [])
        for kw in exclude_kws:
            k = kw.strip().lower()
            if k and k in combined_lower:
                return FilterDecision(False, "L1_RULE", f"命中屏蔽词 [{kw}]", job_uid, company_norm)

        # 2) 标题白名单（至少命中一个）
        include_kws: list[str] = self.filters.get("include_keywords", [])
        if include_kws:
            if not any(kw.strip().lower() in title_lower for kw in include_kws if kw.strip()):
                return FilterDecision(False, "L1_RULE", "职位标题未命中目标白名单", job_uid, company_norm)

        # 3) 城市过滤
        loc_kws: list[str] = self.filters.get("location_keywords", [])
        if loc_kws and location:
            if not any(kw.strip() in location for kw in loc_kws if kw.strip()):
                return FilterDecision(False, "L1_RULE", f"工作地点 [{location}] 不在目标城市", job_uid, company_norm)

        # 4) 薪资范围过滤（仅对月薪 K 格式生效）
        min_k = int(self.candidate.get("min_salary_k", 0) or 0)
        max_k = int(self.candidate.get("max_salary_k", 0) or 0)
        s_low, s_high = _parse_salary_k(salary)
        if s_low is not None and s_high is not None:
            if min_k > 0 and s_high < min_k:
                return FilterDecision(False, "L1_RULE", f"薪资上限 {s_high}K 低于最低要求 {min_k}K", job_uid, company_norm)
            if max_k > 0 and s_low > max_k:
                return FilterDecision(False, "L1_RULE", f"薪资下限 {s_low}K 超过设定上限 {max_k}K", job_uid, company_norm)

        # 5) 经验要求过滤
        allowed_exp: list[str] = self.filters.get("allowed_experience", [])
        if allowed_exp and experience:
            if not any(e in experience for e in allowed_exp):
                return FilterDecision(False, "L1_RULE", f"经验要求 [{experience}] 不匹配", job_uid, company_norm)

        return FilterDecision(True, "PASS", "通过 L0/L1 初筛", job_uid, company_norm)

    def check_active_status(self, active_status: str) -> tuple[bool, str]:
        allowed: list[str] = self.filters.get("allowed_active_status", [])
        if not allowed or "不限" in allowed:
            return True, "活跃度不限"
        st = (active_status or "").strip()
        if any(a in st for a in allowed):
            return True, f"活跃度匹配 [{st}]"
        return False, f"招聘者活跃度 [{st or '未知'}] 不在允许列表"
