from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from src.db import Database, make_job_uid, normalize_company


def import_scriptcat_records(
    json_path: str | Path,
    db: Database,
    alias_groups: list[list[str]] | None = None,
) -> tuple[int, int]:
    """Import historical ScriptCat applicationRecords JSON into SQLite."""
    path = Path(json_path)
    records: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
    inserted = 0
    skipped = 0
    for rec in records:
        company = (rec.get("companyName") or "").strip()
        job_name = (rec.get("jobName") or "").strip()
        location = (rec.get("location") or "").strip()
        if not company and not job_name:
            skipped += 1
            continue
        uid = (rec.get("uid") or rec.get("id") or make_job_uid(company, job_name, location)).strip()
        company_norm = normalize_company(company, alias_groups)
        before = db.conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0]
        db.record_application(
            job_uid=uid,
            company_name=company,
            company_norm=company_norm,
            job_name=job_name,
            location=location,
            experience=(rec.get("experience") or "").strip(),
            education=(rec.get("education") or "").strip(),
            hr_info=(rec.get("hrPosition") or "").strip(),
            status=(rec.get("status") or "applied").strip(),
            source="scriptcat_import",
            apply_time_ms=rec.get("applyTime"),
        )
        after = db.conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0]
        if after > before:
            inserted += 1
        else:
            skipped += 1
    return inserted, skipped
