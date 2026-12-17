from __future__ import annotations

import hashlib
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any


def normalize_company(name: str, alias_groups: list[list[str]] | None = None) -> str:
    cleaned = (name or "").strip().lower()
    for suffix in ("有限责任公司", "股份有限公司", "科技有限公司", "技术有限公司", "有限公司"):
        if cleaned.endswith(suffix) and len(cleaned) > len(suffix) + 1:
            cleaned = cleaned[: -len(suffix)]
    if alias_groups:
        raw_lower = (name or "").strip().lower()
        for group in alias_groups:
            canonical = group[0].strip().lower()
            for alias in group:
                a = alias.strip().lower()
                if a and (a in raw_lower or a in cleaned):
                    return canonical
    return cleaned


def make_job_uid(company: str, job_name: str, location: str = "") -> str:
    key = f"{company.strip().lower()}|{job_name.strip().lower()}|{location.strip().lower()}"
    return "job-" + hashlib.md5(key.encode("utf-8")).hexdigest()


class Database:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS applications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_uid TEXT UNIQUE NOT NULL,
                company_name TEXT NOT NULL,
                company_norm TEXT NOT NULL,
                job_name TEXT NOT NULL,
                location TEXT DEFAULT '',
                salary TEXT DEFAULT '',
                experience TEXT DEFAULT '',
                education TEXT DEFAULT '',
                hr_info TEXT DEFAULT '',
                active_status TEXT DEFAULT '',
                jd_text TEXT DEFAULT '',
                ai_score INTEGER,
                ai_reason TEXT DEFAULT '',
                status TEXT DEFAULT 'applied',
                source TEXT DEFAULT 'boss_agent',
                apply_time_ms INTEGER NOT NULL,
                apply_date TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_app_company_norm ON applications(company_norm);
            CREATE INDEX IF NOT EXISTS idx_app_apply_date ON applications(apply_date);
            CREATE INDEX IF NOT EXISTS idx_app_apply_time ON applications(apply_time_ms);

            CREATE TABLE IF NOT EXISTS decision_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_uid TEXT NOT NULL,
                company_name TEXT NOT NULL,
                job_name TEXT NOT NULL,
                stage TEXT NOT NULL,          -- L0_DEDUP / L1_RULE / L2_AI / GREETED / DRY_RUN / ERROR
                passed INTEGER NOT NULL,      -- 1 or 0
                ai_score INTEGER,
                reason TEXT DEFAULT '',
                category TEXT DEFAULT '',
                sub_category TEXT DEFAULT '',
                salary TEXT DEFAULT '',
                location TEXT DEFAULT '',
                jd_text TEXT DEFAULT '',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        # Idempotent migrations for existing databases
        for table in ("applications", "decision_logs"):
            cols = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if "category" not in cols:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN category TEXT DEFAULT ''")
            if "sub_category" not in cols:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN sub_category TEXT DEFAULT ''")
            if table == "decision_logs":
                if "salary" not in cols:
                    self.conn.execute("ALTER TABLE decision_logs ADD COLUMN salary TEXT DEFAULT ''")
                if "location" not in cols:
                    self.conn.execute("ALTER TABLE decision_logs ADD COLUMN location TEXT DEFAULT ''")
                if "jd_text" not in cols:
                    self.conn.execute("ALTER TABLE decision_logs ADD COLUMN jd_text TEXT DEFAULT ''")
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def has_applied(self, job_uid: str, company_norm: str, job_name: str) -> bool:
        cur = self.conn.execute(
            """
            SELECT 1 FROM applications
            WHERE job_uid = ?
               OR (company_norm = ? AND LOWER(job_name) = LOWER(?))
            LIMIT 1
            """,
            (job_uid, company_norm, job_name.strip()),
        )
        return cur.fetchone() is not None

    def count_company_recent(self, company_norm: str, days: int) -> int:
        cutoff_ms = int((datetime.now() - timedelta(days=days)).timestamp() * 1000)
        cur = self.conn.execute(
            """
            SELECT COUNT(*) FROM applications
            WHERE company_norm = ? AND apply_time_ms >= ?
            """,
            (company_norm, cutoff_ms),
        )
        return int(cur.fetchone()[0])

    def count_today_greetings(self) -> int:
        today = datetime.now().strftime("%Y-%m-%d")
        cur = self.conn.execute(
            "SELECT COUNT(*) FROM applications WHERE apply_date = ?",
            (today,),
        )
        return int(cur.fetchone()[0])

    def count_last_hour_greetings(self) -> int:
        cutoff_ms = int((time.time() - 3600) * 1000)
        cur = self.conn.execute(
            "SELECT COUNT(*) FROM applications WHERE apply_time_ms >= ?",
            (cutoff_ms,),
        )
        return int(cur.fetchone()[0])

    def record_application(
        self,
        *,
        job_uid: str,
        company_name: str,
        company_norm: str,
        job_name: str,
        location: str = "",
        salary: str = "",
        experience: str = "",
        education: str = "",
        hr_info: str = "",
        active_status: str = "",
        jd_text: str = "",
        ai_score: int | None = None,
        ai_reason: str = "",
        category: str = "",
        sub_category: str = "",
        status: str = "applied",
        source: str = "boss_agent",
        apply_time_ms: int | None = None,
    ) -> bool:
        ts = apply_time_ms or int(time.time() * 1000)
        apply_date = datetime.fromtimestamp(ts / 1000).strftime("%Y-%m-%d")
        try:
            self.conn.execute(
                """
                INSERT OR IGNORE INTO applications (
                    job_uid, company_name, company_norm, job_name, location,
                    salary, experience, education, hr_info, active_status,
                    jd_text, ai_score, ai_reason, category, sub_category,
                    status, source, apply_time_ms, apply_date
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_uid,
                    company_name,
                    company_norm,
                    job_name,
                    location,
                    salary,
                    experience,
                    education,
                    hr_info,
                    active_status,
                    jd_text,
                    ai_score,
                    ai_reason,
                    category,
                    sub_category,
                    status,
                    source,
                    ts,
                    apply_date,
                ),
            )
            self.conn.commit()
            return self.conn.total_changes > 0
        except sqlite3.Error:
            return False

    def log_decision(
        self,
        *,
        job_uid: str,
        company_name: str,
        job_name: str,
        stage: str,
        passed: bool,
        ai_score: int | None = None,
        reason: str = "",
        category: str = "",
        sub_category: str = "",
        salary: str = "",
        location: str = "",
        jd_text: str = "",
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO decision_logs (job_uid, company_name, job_name, stage, passed, ai_score, reason, category, sub_category, salary, location, jd_text)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_uid,
                company_name,
                job_name,
                stage,
                1 if passed else 0,
                ai_score,
                reason,
                category,
                sub_category,
                salary,
                location,
                jd_text,
            ),
        )
        self.conn.commit()

    def get_uncategorized_jobs(self, limit: int = 100) -> list[dict[str, Any]]:
        """Fetch recent uncategorized jobs across both decision_logs and applications (deduped by job_uid)."""
        rows = self.conn.execute(
            """
            SELECT job_uid, company_name, job_name, MAX(ts) AS latest_ts FROM (
                SELECT job_uid, company_name, job_name, id AS ts
                FROM decision_logs
                WHERE TRIM(COALESCE(category, '')) = '' AND TRIM(COALESCE(job_name, '')) != ''
                UNION ALL
                SELECT job_uid, company_name, job_name, apply_time_ms AS ts
                FROM applications
                WHERE TRIM(COALESCE(category, '')) = '' AND TRIM(COALESCE(job_name, '')) != ''
            )
            GROUP BY job_uid
            ORDER BY latest_ts DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def update_job_category(self, job_uid: str, category: str, sub_category: str) -> None:
        self.conn.execute(
            "UPDATE decision_logs SET category = ?, sub_category = ? WHERE job_uid = ? AND TRIM(COALESCE(category, '')) = ''",
            (category, sub_category, job_uid),
        )
        self.conn.execute(
            "UPDATE applications SET category = ?, sub_category = ? WHERE job_uid = ? AND TRIM(COALESCE(category, '')) = ''",
            (category, sub_category, job_uid),
        )
        self.conn.commit()

    def get_category_stats(self) -> list[dict[str, Any]]:
        """Aggregate all categorized jobs across both decision_logs and applications (deduped by job_uid)."""
        rows = self.conn.execute(
            """
            WITH combined AS (
                SELECT
                    job_uid,
                    TRIM(category) AS cat,
                    TRIM(sub_category) AS sub_cat,
                    passed,
                    CASE WHEN stage = 'BATCH_SKIP' THEN 1 ELSE 0 END AS is_batch_skip,
                    ai_score
                FROM decision_logs
                WHERE stage IN ('L2_AI', 'BATCH_SKIP') AND TRIM(COALESCE(category, '')) != ''
                UNION ALL
                SELECT
                    job_uid,
                    TRIM(category) AS cat,
                    TRIM(sub_category) AS sub_cat,
                    1 AS passed,
                    0 AS is_batch_skip,
                    ai_score
                FROM applications
                WHERE TRIM(COALESCE(category, '')) != ''
            ),
            dedup AS (
                SELECT
                    job_uid,
                    MAX(cat) AS cat,
                    MAX(sub_cat) AS sub_cat,
                    MAX(passed) AS passed,
                    CASE WHEN MAX(passed) = 1 THEN 0 ELSE MAX(is_batch_skip) END AS is_batch_skip,
                    MAX(ai_score) AS ai_score
                FROM combined
                GROUP BY job_uid
            )
            SELECT
                COALESCE(NULLIF(cat, ''), '未分类') AS cat,
                COALESCE(NULLIF(sub_cat, ''), '其他细分') AS sub_cat,
                COUNT(*) AS total,
                SUM(CASE WHEN passed = 1 THEN 1 ELSE 0 END) AS passed_cnt,
                SUM(CASE WHEN passed = 0 THEN 1 ELSE 0 END) AS rejected_cnt,
                SUM(CASE WHEN is_batch_skip = 1 THEN 1 ELSE 0 END) AS batch_skip_cnt,
                ROUND(AVG(CASE WHEN ai_score IS NOT NULL THEN ai_score END), 1) AS avg_score
            FROM dedup
            GROUP BY cat, sub_cat
            ORDER BY cat, total DESC
            """
        ).fetchall()
        grouped: dict[str, dict[str, Any]] = {}
        for r in rows:
            cat = r["cat"]
            g = grouped.setdefault(
                cat,
                {
                    "category": cat,
                    "total": 0,
                    "passed": 0,
                    "rejected": 0,
                    "batch_skip": 0,
                    "score_sum": 0.0,
                    "score_n": 0,
                    "sub_categories": [],
                },
            )
            cnt = int(r["total"])
            p_cnt = int(r["passed_cnt"] or 0)
            rej_cnt = int(r["rejected_cnt"] or 0)
            bs_cnt = int(r["batch_skip_cnt"] or 0)
            avg_s = r["avg_score"]
            g["total"] += cnt
            g["passed"] += p_cnt
            g["rejected"] += rej_cnt
            g["batch_skip"] += bs_cnt
            if avg_s is not None:
                g["score_sum"] += float(avg_s) * cnt
                g["score_n"] += cnt
            g["sub_categories"].append(
                {
                    "name": r["sub_cat"],
                    "total": cnt,
                    "passed": p_cnt,
                    "rejected": rej_cnt,
                    "batch_skip": bs_cnt,
                    "avg_score": avg_s if avg_s is not None else 0,
                }
            )
        result = []
        for g in grouped.values():
            result.append(
                {
                    "category": g["category"],
                    "total": g["total"],
                    "passed": g["passed"],
                    "rejected": g["rejected"],
                    "batch_skip": g["batch_skip"],
                    "avg_score": round(g["score_sum"] / g["score_n"], 1) if g["score_n"] else 0,
                    "sub_categories": g["sub_categories"],
                }
            )
        result.sort(key=lambda x: x["total"], reverse=True)
        return result

    def list_jobs_by_category(
        self,
        category: str,
        sub_category: str = "",
        outcome: str = "all",
        limit: int = 80,
    ) -> list[dict[str, Any]]:
        """List deduped jobs (both greeted and rejected/batch-skipped) under a category or sub_category."""
        cat = (category or "").strip()
        sub = (sub_category or "").strip()
        rows = self.conn.execute(
            """
            WITH combined AS (
                SELECT
                    job_uid,
                    company_name,
                    job_name,
                    COALESCE(NULLIF(TRIM(category), ''), '未分类') AS cat,
                    COALESCE(NULLIF(TRIM(sub_category), ''), '其他细分') AS sub_cat,
                    stage,
                    passed,
                    ai_score,
                    reason,
                    created_at AS sort_time,
                    1 AS prio
                FROM decision_logs
                WHERE stage IN ('L2_AI', 'BATCH_SKIP') AND TRIM(COALESCE(category, '')) != ''
                UNION ALL
                SELECT
                    job_uid,
                    company_name,
                    job_name,
                    COALESCE(NULLIF(TRIM(category), ''), '未分类') AS cat,
                    COALESCE(NULLIF(TRIM(sub_category), ''), '其他细分') AS sub_cat,
                    'APPLIED' AS stage,
                    1 AS passed,
                    ai_score,
                    COALESCE(ai_reason, '') AS reason,
                    COALESCE(apply_date, '') AS sort_time,
                    2 AS prio
                FROM applications
                WHERE TRIM(COALESCE(category, '')) != ''
            ),
            ranked AS (
                SELECT
                    *,
                    ROW_NUMBER() OVER (PARTITION BY job_uid ORDER BY prio DESC, sort_time DESC) AS rn
                FROM combined
            )
            SELECT job_uid, company_name, job_name, cat AS category, sub_cat AS sub_category,
                   stage, passed, ai_score, reason, sort_time
            FROM ranked
            WHERE rn = 1
              AND cat = ?
              AND (? = '' OR sub_cat = ?)
              AND (? = 'all' OR (? = 'passed' AND passed = 1) OR (? = 'rejected' AND passed = 0))
            ORDER BY sort_time DESC
            LIMIT ?
            """,
            (cat, sub, sub, outcome, outcome, outcome, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_stats(self) -> dict[str, Any]:
        total = self.conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0]
        companies = self.conn.execute("SELECT COUNT(DISTINCT company_norm) FROM applications").fetchone()[0]
        today = self.count_today_greetings()
        last_hour = self.count_last_hour_greetings()
        return {
            "total_applications": total,
            "unique_companies": companies,
            "today_greetings": today,
            "last_hour_greetings": last_hour,
        }

    def list_recent_applications(self, limit: int = 40, keyword: str = "") -> list[dict[str, Any]]:
        kw = (keyword or "").strip()
        if kw:
            like = f"%{kw}%"
            rows = self.conn.execute(
                """
                SELECT company_name, job_name, location, salary, experience, education,
                       ai_score, ai_reason, source, apply_time_ms, apply_date
                FROM applications
                WHERE company_name LIKE ? OR job_name LIKE ? OR location LIKE ?
                ORDER BY apply_time_ms DESC
                LIMIT ?
                """,
                (like, like, like, limit),
            ).fetchall()
        else:
            rows = self.conn.execute(
                """
                SELECT company_name, job_name, location, salary, experience, education,
                       ai_score, ai_reason, source, apply_time_ms, apply_date
                FROM applications
                ORDER BY apply_time_ms DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]
