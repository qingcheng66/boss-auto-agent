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
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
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
                    jd_text, ai_score, ai_reason, status, source,
                    apply_time_ms, apply_date
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO decision_logs (job_uid, company_name, job_name, stage, passed, ai_score, reason)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (job_uid, company_name, job_name, stage, 1 if passed else 0, ai_score, reason),
        )
        self.conn.commit()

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
