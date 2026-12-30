"""SQLite persistence layer for Job Apply Copilot."""

from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from .config import (
    DB_PATH,
    DEFAULT_GMAIL_DAILY_LIMIT,
    DEFAULT_LINKEDIN_DAILY_LIMIT,
    DEFAULT_MIN_NAUKRI_MATCH,
    DEFAULT_NAUKRI_DAILY_LIMIT,
    PLATFORM_DAILY_LIMITS,
    ensure_directories,
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS profile (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    full_name TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    target_role TEXT NOT NULL DEFAULT '',
    tech_stack TEXT NOT NULL DEFAULT '',
    experience_years TEXT NOT NULL DEFAULT '',
    current_ctc TEXT NOT NULL DEFAULT '',
    expected_ctc TEXT NOT NULL DEFAULT '',
    notice_period TEXT NOT NULL DEFAULT 'Immediate / 15 Days',
    preferred_locations TEXT NOT NULL DEFAULT 'Noida, Gurgaon, Gurugram, Delhi NCR, Hybrid, Remote, Gulf, UAE, Dubai, Germany, UK, US, Vietnam',
    work_mode TEXT NOT NULL DEFAULT 'Any (Remote / Hybrid / Onsite)',
    target_companies TEXT NOT NULL DEFAULT '',
    linkedin_url TEXT NOT NULL DEFAULT '',
    github_url TEXT NOT NULL DEFAULT '',
    portfolio_url TEXT NOT NULL DEFAULT '',
    resume_path TEXT NOT NULL DEFAULT '',
    resume_name TEXT NOT NULL DEFAULT '',
    resume_summary TEXT NOT NULL DEFAULT '',
    gmail_mode TEXT NOT NULL DEFAULT 'auto',
    gmail_app_password TEXT NOT NULL DEFAULT '',
    daily_gmail_limit INTEGER NOT NULL DEFAULT 10,
    daily_naukri_limit INTEGER NOT NULL DEFAULT 10,
    daily_linkedin_limit INTEGER NOT NULL DEFAULT 7,
    min_naukri_match_score INTEGER NOT NULL DEFAULT 60,
    linkedin_audience TEXT NOT NULL DEFAULT 'connections_and_followers',
    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    title TEXT NOT NULL,
    company TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    experience_req TEXT NOT NULL DEFAULT '',
    salary TEXT NOT NULL DEFAULT '',
    skills_found TEXT NOT NULL DEFAULT '',
    matched_skills TEXT NOT NULL DEFAULT '',
    missing_skills TEXT NOT NULL DEFAULT '',
    match_score INTEGER NOT NULL DEFAULT 0,
    job_url TEXT NOT NULL DEFAULT '',
    apply_type TEXT NOT NULL DEFAULT 'naukri_direct',
    hr_email TEXT NOT NULL DEFAULT '',
    hr_phone TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'discovered',
    notes TEXT NOT NULL DEFAULT '',
    gemini_api_key TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    applied_at TEXT DEFAULT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_url_unique
ON jobs(job_url)
WHERE job_url != '';

CREATE TABLE IF NOT EXISTS email_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER DEFAULT NULL,
    recipient_email TEXT NOT NULL,
    recipient_name TEXT NOT NULL DEFAULT '',
    hr_phone TEXT NOT NULL DEFAULT '',
    company TEXT NOT NULL DEFAULT '',
    role_title TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    attachment_path TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending_review',
    send_method TEXT NOT NULL DEFAULT '',
    error_msg TEXT NOT NULL DEFAULT '',
    gemini_api_key TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    sent_at TEXT DEFAULT NULL,
    FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS linkedin_contacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_name TEXT NOT NULL,
    headline TEXT NOT NULL DEFAULT '',
    company TEXT NOT NULL DEFAULT '',
    profile_url TEXT NOT NULL,
    role_category TEXT NOT NULL DEFAULT 'recruiter',
    relationship TEXT NOT NULL DEFAULT 'connection',
    target_job_role TEXT NOT NULL DEFAULT '',
    connection_note TEXT NOT NULL DEFAULT '',
    message_text TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'discovered',
    error_msg TEXT NOT NULL DEFAULT '',
    gemini_api_key TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    sent_at TEXT DEFAULT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_linkedin_profile_unique
ON linkedin_contacts(profile_url);

CREATE TABLE IF NOT EXISTS activity_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL,
    action TEXT NOT NULL,
    status TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS missing_questions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL DEFAULT 'naukri',
    company TEXT NOT NULL DEFAULT '',
    job_title TEXT NOT NULL DEFAULT '',
    job_url TEXT NOT NULL DEFAULT '',
    question_text TEXT NOT NULL,
    suggested_answer TEXT NOT NULL DEFAULT '',
    resolved INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS portal_verifications (
    portal_key TEXT PRIMARY KEY,
    verified INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT '',
    account_hint TEXT NOT NULL DEFAULT '',
    checked_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS recruiter_followups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    company TEXT NOT NULL,
    contact_name TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'agency',
    employer_name TEXT NOT NULL DEFAULT '',
    exact_location TEXT NOT NULL DEFAULT '',
    salary_offered TEXT NOT NULL DEFAULT '',
    work_mode TEXT NOT NULL DEFAULT '',
    interview_date TEXT NOT NULL DEFAULT '',
    fee_free_confirmed INTEGER NOT NULL DEFAULT -1,
    call_status TEXT NOT NULL DEFAULT 'pending',
    notes TEXT NOT NULL DEFAULT '',
    last_called_at TEXT DEFAULT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS referral_outreach (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sector TEXT NOT NULL DEFAULT 'Sector 62',
    company TEXT NOT NULL,
    contact_name TEXT NOT NULL DEFAULT '',
    role_title TEXT NOT NULL DEFAULT '.NET / ASP.NET Core Developer',
    email TEXT NOT NULL DEFAULT '',
    linkedin_url TEXT NOT NULL DEFAULT '',
    custom_note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'draft',
    sent_at TEXT DEFAULT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS interview_prep_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    prep_date TEXT NOT NULL,
    module_key TEXT NOT NULL,
    minutes_done INTEGER NOT NULL DEFAULT 0,
    completed INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    UNIQUE(prep_date, module_key)
);
"""


_GENERIC_COMPANY_NAMES = {
    "",
    "company",
    "hiring team",
    "hiring team (via linkedin)",
    "linkedin post",
    "linkedin hiring post",
    "your team",
    "confidential",
    "undisclosed",
}


def normalize_company_name(company: str) -> str:
    """Normalize a company name for 30-day duplicate/cooldown comparisons."""
    raw = (company or "").lower().strip()
    raw = re.sub(r"\([^)]*\)", " ", raw)
    raw = re.sub(r"\b(?:pvt|private|ltd|limited|llc|llp|inc|corp|technologies|solutions|services|india)\b\.?", " ", raw)
    return re.sub(r"[^a-z0-9]+", " ", raw).strip()


_TRACKING_QUERY_PARAMS = {
    "position_in_results",
    "jobtype",
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "fbclid",
    "gclid",
    "ref",
    "src",
}


def canonical_job_url(url: str) -> str:
    """Strip volatile tracking query params so repeat searches match the same job row."""
    raw = (url or "").strip()
    if not raw or "://" not in raw:
        return raw
    try:
        parsed = urlparse(raw)
        kept = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=False) if k.lower() not in _TRACKING_QUERY_PARAMS]
        clean_path = parsed.path.rstrip("/") if parsed.path not in ("", "/") else parsed.path
        return urlunparse((parsed.scheme, parsed.netloc, clean_path, parsed.params, urlencode(kept), ""))
    except Exception:
        return raw


def now_local_str() -> str:
    """Return local timestamp formatted consistently with SQLite localtime."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class Database:
    """Thread-safe SQLite helper creating short-lived connections per operation."""

    def __init__(self, db_path: Path | str = DB_PATH) -> None:
        self.db_path = Path(db_path)
        ensure_directories()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            # Safe schema migrations for existing DBs
            prof_cols = {r["name"] for r in conn.execute("PRAGMA table_info(profile)").fetchall()}
            if "min_naukri_match_score" not in prof_cols:
                conn.execute("ALTER TABLE profile ADD COLUMN min_naukri_match_score INTEGER NOT NULL DEFAULT 60")
            if "linkedin_audience" not in prof_cols:
                conn.execute("ALTER TABLE profile ADD COLUMN linkedin_audience TEXT NOT NULL DEFAULT 'connections_and_followers'")
            if "gemini_api_key" not in prof_cols:
                conn.execute("ALTER TABLE profile ADD COLUMN gemini_api_key TEXT NOT NULL DEFAULT ''")

            li_cols = {r["name"] for r in conn.execute("PRAGMA table_info(linkedin_contacts)").fetchall()}
            if "relationship" not in li_cols:
                conn.execute("ALTER TABLE linkedin_contacts ADD COLUMN relationship TEXT NOT NULL DEFAULT 'new_prospect'")

            job_cols = {r["name"] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
            if "hr_phone" not in job_cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN hr_phone TEXT NOT NULL DEFAULT ''")

            eq_cols = {r["name"] for r in conn.execute("PRAGMA table_info(email_queue)").fetchall()}
            if "hr_phone" not in eq_cols:
                conn.execute("ALTER TABLE email_queue ADD COLUMN hr_phone TEXT NOT NULL DEFAULT ''")

            conn.execute(
                """
                INSERT OR IGNORE INTO profile (
                    id, daily_gmail_limit, daily_naukri_limit, daily_linkedin_limit,
                    min_naukri_match_score, linkedin_audience
                ) VALUES (1, ?, ?, ?, ?, ?)
                """,
                (
                    DEFAULT_GMAIL_DAILY_LIMIT,
                    DEFAULT_NAUKRI_DAILY_LIMIT,
                    DEFAULT_LINKEDIN_DAILY_LIMIT,
                    DEFAULT_MIN_NAUKRI_MATCH,
                    "connections_and_followers",
                ),
            )

    def get_profile(self) -> dict[str, Any]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM profile WHERE id = 1").fetchone()
            return dict(row) if row else {}

    def update_profile(self, payload: dict[str, Any]) -> dict[str, Any]:
        allowed_fields = {
            "full_name",
            "email",
            "phone",
            "target_role",
            "tech_stack",
            "experience_years",
            "current_ctc",
            "expected_ctc",
            "notice_period",
            "preferred_locations",
            "work_mode",
            "target_companies",
            "linkedin_url",
            "github_url",
            "portfolio_url",
            "resume_path",
            "resume_name",
            "resume_summary",
            "gmail_mode",
            "gmail_app_password",
            "gemini_api_key",
            "daily_gmail_limit",
            "daily_naukri_limit",
            "daily_linkedin_limit",
            "min_naukri_match_score",
            "linkedin_audience",
        }
        updates = {k: v for k, v in payload.items() if k in allowed_fields}
        if not updates:
            return self.get_profile()

        for limit_key, max_cap, default_val in (
            ("daily_gmail_limit", 10, DEFAULT_GMAIL_DAILY_LIMIT),
            ("daily_naukri_limit", 15, DEFAULT_NAUKRI_DAILY_LIMIT),
            ("daily_linkedin_limit", 10, DEFAULT_LINKEDIN_DAILY_LIMIT),
        ):
            if limit_key in updates:
                try:
                    updates[limit_key] = max(1, min(max_cap, int(updates[limit_key])))
                except (TypeError, ValueError):
                    updates[limit_key] = default_val

        if "min_naukri_match_score" in updates:
            try:
                updates["min_naukri_match_score"] = max(20, min(95, int(updates["min_naukri_match_score"])))
            except (TypeError, ValueError):
                updates["min_naukri_match_score"] = DEFAULT_MIN_NAUKRI_MATCH

        updates["updated_at"] = now_local_str()
        set_clause = ", ".join(f"{col} = ?" for col in updates)
        values = list(updates.values())
        with self.connect() as conn:
            conn.execute(f"UPDATE profile SET {set_clause} WHERE id = 1", values)
        return self.get_profile()

    def get_daily_usage(self) -> dict[str, Any]:
        profile = self.get_profile()
        with self.connect() as conn:
            gmail_sent = conn.execute(
                """
                SELECT COUNT(*) FROM email_queue
                WHERE status IN ('sent', 'drafted')
                  AND date(sent_at) = date('now', 'localtime')
                """
            ).fetchone()[0]
            naukri_applied = conn.execute(
                """
                SELECT COUNT(*) FROM jobs
                WHERE source IN ('naukri', 'company')
                  AND status = 'applied'
                  AND date(applied_at) = date('now', 'localtime')
                """
            ).fetchone()[0]
            portal_counts: dict[str, int] = {}
            for p_key in PLATFORM_DAILY_LIMITS:
                portal_counts[p_key] = conn.execute(
                    """
                    SELECT COUNT(*) FROM jobs
                    WHERE source = ?
                      AND status = 'applied'
                      AND date(applied_at) = date('now', 'localtime')
                    """,
                    (p_key,),
                ).fetchone()[0]
            linkedin_sent = conn.execute(
                """
                SELECT COUNT(*) FROM linkedin_contacts
                WHERE status = 'sent'
                  AND date(sent_at) = date('now', 'localtime')
                """
            ).fetchone()[0]

            total_jobs = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
            total_applied = conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE status = 'applied'"
            ).fetchone()[0]
            total_emails_sent = conn.execute(
                "SELECT COUNT(*) FROM email_queue WHERE status = 'sent'"
            ).fetchone()[0]
            total_linkedin_sent = conn.execute(
                "SELECT COUNT(*) FROM linkedin_contacts WHERE status = 'sent'"
            ).fetchone()[0]

        gmail_limit = int(profile.get("daily_gmail_limit") or DEFAULT_GMAIL_DAILY_LIMIT)
        naukri_limit = int(profile.get("daily_naukri_limit") or DEFAULT_NAUKRI_DAILY_LIMIT)
        linkedin_limit = int(profile.get("daily_linkedin_limit") or DEFAULT_LINKEDIN_DAILY_LIMIT)

        portals_usage: dict[str, dict[str, int]] = {}
        for p_key, default_cap in PLATFORM_DAILY_LIMITS.items():
            cap = naukri_limit if p_key == "naukri" else default_cap
            used = portal_counts.get(p_key, 0)
            portals_usage[p_key] = {
                "used": used,
                "limit": cap,
                "remaining": max(0, cap - used),
            }

        return {
            "gmail": {
                "used": gmail_sent,
                "limit": gmail_limit,
                "remaining": max(0, gmail_limit - gmail_sent),
            },
            "naukri": {
                "used": naukri_applied,
                "limit": naukri_limit,
                "remaining": max(0, naukri_limit - naukri_applied),
            },
            "portals": portals_usage,
            "linkedin": {
                "used": linkedin_sent,
                "limit": linkedin_limit,
                "remaining": max(0, linkedin_limit - linkedin_sent),
            },
            "totals": {
                "jobs_discovered": total_jobs,
                "jobs_applied": total_applied,
                "emails_sent": total_emails_sent,
                "linkedin_sent": total_linkedin_sent,
            },
            "funnel": self.get_funnel_metrics(),
        }

    def get_funnel_metrics(self, conn: sqlite3.Connection | None = None) -> dict[str, int]:
        """Return end-to-end daily & total pipeline funnel metrics cleanly."""
        def _query(c: sqlite3.Connection) -> dict[str, int]:
            return {
                "jobs_discovered": int(c.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]),
                "jobs_ready": int(c.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('discovered', 'queued')").fetchone()[0]),
                "jobs_needs_human": int(c.execute("SELECT COUNT(*) FROM jobs WHERE status = 'needs_human'").fetchone()[0]),
                "jobs_expired": int(c.execute("SELECT COUNT(*) FROM jobs WHERE status = 'expired'").fetchone()[0]),
                "jobs_applied_today": int(c.execute("SELECT COUNT(*) FROM jobs WHERE status = 'applied' AND date(applied_at) = date('now', 'localtime')").fetchone()[0]),
                "jobs_applied_total": int(c.execute("SELECT COUNT(*) FROM jobs WHERE status = 'applied'").fetchone()[0]),
                "emails_queued": int(c.execute("SELECT COUNT(*) FROM email_queue WHERE status IN ('approved', 'pending_review')").fetchone()[0]),
                "emails_sent_today": int(c.execute("SELECT COUNT(*) FROM email_queue WHERE status = 'sent' AND date(sent_at) = date('now', 'localtime')").fetchone()[0]),
                "linkedin_queued": int(c.execute("SELECT COUNT(*) FROM linkedin_contacts WHERE status IN ('approved', 'discovered')").fetchone()[0]),
                "linkedin_sent_today": int(c.execute("SELECT COUNT(*) FROM linkedin_contacts WHERE status = 'sent' AND date(sent_at) = date('now', 'localtime')").fetchone()[0]),
            }

        if conn is not None:
            return _query(conn)
        with self.connect() as owned:
            return _query(owned)

    def archive_stale_jobs(self, days: int = 21) -> int:
        """Archive unapplied discovered jobs older than N days as 'expired' so queues stay fresh."""
        modifier = f"-{max(7, int(days))} days"
        with self.connect() as conn:
            cur = conn.execute(
                """
                UPDATE jobs
                SET status = 'expired',
                    notes = CASE WHEN trim(notes) = '' THEN 'Archived stale listing (>21 days)' ELSE notes END
                WHERE status IN ('discovered', 'queued')
                  AND datetime(created_at) < datetime('now', 'localtime', ?)
                """,
                (modifier,),
            )
            return int(cur.rowcount or 0)

    def is_company_or_hr_on_cooldown(
        self,
        company: str = "",
        recipient_email: str = "",
        days: int = 30,
    ) -> bool:
        """Return True if this HR email or normalized company was already contacted/applied within N days."""
        modifier = f"-{max(1, int(days))} days"
        email_low = (recipient_email or "").strip().lower()
        comp_raw = (company or "").strip().lower()
        comp_norm = "" if comp_raw in _GENERIC_COMPANY_NAMES else normalize_company_name(company)
        if not email_low and len(comp_norm) < 3:
            return False

        with self.connect() as conn:
            if email_low:
                hit_email = conn.execute(
                    """
                    SELECT 1 FROM email_queue
                    WHERE lower(recipient_email) = ?
                      AND status = 'sent'
                      AND sent_at IS NOT NULL
                      AND datetime(sent_at) >= datetime('now', 'localtime', ?)
                    LIMIT 1
                    """,
                    (email_low, modifier),
                ).fetchone()
                if hit_email:
                    return True

            if len(comp_norm) >= 3:
                recent_applied = conn.execute(
                    """
                    SELECT company FROM jobs
                    WHERE status = 'applied'
                      AND applied_at IS NOT NULL
                      AND datetime(applied_at) >= datetime('now', 'localtime', ?)
                    """,
                    (modifier,),
                ).fetchall()
                for r in recent_applied:
                    if normalize_company_name(str(r["company"] or "")) == comp_norm:
                        return True

                recent_emailed = conn.execute(
                    """
                    SELECT company FROM email_queue
                    WHERE status = 'sent'
                      AND sent_at IS NOT NULL
                      AND datetime(sent_at) >= datetime('now', 'localtime', ?)
                    """,
                    (modifier,),
                ).fetchall()
                for r in recent_emailed:
                    if normalize_company_name(str(r["company"] or "")) == comp_norm:
                        return True
        return False

    def upsert_job(self, job: dict[str, Any]) -> int:
        with self.connect() as conn:
            job_url = canonical_job_url(job.get("job_url") or "")
            raw_url = (job.get("job_url") or "").strip()
            if job_url:
                existing = conn.execute(
                    "SELECT id FROM jobs WHERE job_url = ? OR job_url = ?",
                    (job_url, raw_url),
                ).fetchone()
                if existing:
                    job_id = existing["id"]
                    conn.execute(
                        """
                        UPDATE jobs
                        SET title = ?, company = ?, location = ?, experience_req = ?,
                            salary = ?, skills_found = ?, matched_skills = ?,
                            missing_skills = ?, match_score = ?, apply_type = ?,
                            hr_email = CASE WHEN ? != '' THEN ? ELSE hr_email END,
                            hr_phone = CASE WHEN ? != '' THEN ? ELSE hr_phone END,
                            description = CASE WHEN ? != '' THEN ? ELSE description END
                        WHERE id = ?
                        """,
                        (
                            job.get("title", ""),
                            job.get("company", ""),
                            job.get("location", ""),
                            job.get("experience_req", ""),
                            job.get("salary", ""),
                            job.get("skills_found", ""),
                            job.get("matched_skills", ""),
                            job.get("missing_skills", ""),
                            int(job.get("match_score") or 0),
                            job.get("apply_type", "naukri_direct"),
                            job.get("hr_email", ""),
                            job.get("hr_email", ""),
                            job.get("hr_phone", ""),
                            job.get("hr_phone", ""),
                            job.get("description", ""),
                            job.get("description", ""),
                            job_id,
                        ),
                    )
                    return int(job_id)

            cur = conn.execute(
                """
                INSERT INTO jobs (
                    source, title, company, location, experience_req, salary,
                    skills_found, matched_skills, missing_skills, match_score,
                    job_url, apply_type, hr_email, hr_phone, description, status, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job.get("source", "manual"),
                    job.get("title", "Untitled Role"),
                    job.get("company", ""),
                    job.get("location", ""),
                    job.get("experience_req", ""),
                    job.get("salary", ""),
                    job.get("skills_found", ""),
                    job.get("matched_skills", ""),
                    job.get("missing_skills", ""),
                    int(job.get("match_score") or 0),
                    job_url,
                    job.get("apply_type", "naukri_direct"),
                    job.get("hr_email", ""),
                    job.get("hr_phone", ""),
                    job.get("description", ""),
                    job.get("status", "discovered"),
                    job.get("notes", ""),
                ),
            )
            return int(cur.lastrowid)

    def list_jobs(self, status: str = "", source: str = "", limit: int = 100) -> list[dict[str, Any]]:
        query = "SELECT * FROM jobs WHERE 1=1"
        params: list[Any] = []
        if status:
            query += " AND status = ?"
            params.append(status)
        if source:
            query += " AND source = ?"
            params.append(source)
        query += " ORDER BY match_score DESC, id DESC LIMIT ?"
        params.append(limit)
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(query, params).fetchall()]

    def get_job(self, job_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return dict(row) if row else None

    def update_job_status(self, job_id: int, status: str, notes: str = "") -> None:
        applied_at = now_local_str() if status == "applied" else None
        with self.connect() as conn:
            if applied_at:
                conn.execute(
                    "UPDATE jobs SET status = ?, notes = ?, applied_at = ? WHERE id = ?",
                    (status, notes, applied_at, job_id),
                )
            else:
                conn.execute(
                    "UPDATE jobs SET status = ?, notes = ? WHERE id = ?",
                    (status, notes, job_id),
                )

    def add_email_item(self, item: dict[str, Any], allow_duplicate: bool = False) -> int:
        recipient = (item.get("recipient_email") or "").strip().lower()
        company = (item.get("company") or "").strip()
        is_followup = str(item.get("subject") or "").lower().startswith("re:") or "followup" in str(item.get("send_method") or "").lower()
        if not allow_duplicate and not is_followup and self.is_company_or_hr_on_cooldown(company=company, recipient_email=recipient, days=30):
            return 0
        with self.connect() as conn:
            if not allow_duplicate:
                existing = conn.execute(
                    """
                    SELECT id FROM email_queue
                    WHERE lower(recipient_email) = ? AND status IN ('pending_review', 'approved', 'sent')
                    """,
                    (recipient,),
                ).fetchone()
                if existing:
                    return int(existing["id"])

            cur = conn.execute(
                """
                INSERT INTO email_queue (
                    job_id, recipient_email, recipient_name, hr_phone, company, role_title,
                    subject, body, attachment_path, status, send_method
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item.get("job_id"),
                    recipient,
                    item.get("recipient_name", ""),
                    item.get("hr_phone", ""),
                    item.get("company", ""),
                    item.get("role_title", ""),
                    item.get("subject", ""),
                    item.get("body", ""),
                    item.get("attachment_path", ""),
                    item.get("status", "pending_review"),
                    item.get("send_method", ""),
                ),
            )
            return int(cur.lastrowid)

    def list_followup_candidates(self, days_wait: int = 4, limit: int = 3) -> list[dict[str, Any]]:
        """Return sent initial emails older than N days that haven't received a follow-up yet."""
        modifier = f"-{max(1, int(days_wait))} days"
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT e.*
                FROM email_queue e
                WHERE e.status = 'sent'
                  AND e.sent_at IS NOT NULL
                  AND datetime(e.sent_at) <= datetime('now', 'localtime', ?)
                  AND lower(coalesce(e.subject, '')) NOT LIKE 're:%'
                  AND lower(coalesce(e.send_method, '')) NOT LIKE '%followup%'
                  AND NOT EXISTS (
                      SELECT 1 FROM email_queue f
                      WHERE lower(f.recipient_email) = lower(e.recipient_email)
                        AND (f.id > e.id OR lower(coalesce(f.subject, '')) LIKE 're:%')
                  )
                ORDER BY e.sent_at ASC
                LIMIT ?
                """,
                (modifier, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_emails(self, status: str = "", limit: int = 100) -> list[dict[str, Any]]:
        query = "SELECT * FROM email_queue WHERE 1=1"
        params: list[Any] = []
        if status:
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(query, params).fetchall()]

    def get_email(self, email_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM email_queue WHERE id = ?", (email_id,)).fetchone()
            return dict(row) if row else None

    def update_email(self, email_id: int, fields: dict[str, Any]) -> None:
        allowed = {"subject", "body", "recipient_email", "recipient_name", "company", "role_title", "status", "send_method", "error_msg", "sent_at", "attachment_path"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        with self.connect() as conn:
            conn.execute(
                f"UPDATE email_queue SET {set_clause} WHERE id = ?",
                list(updates.values()) + [email_id],
            )

    def delete_email(self, email_id: int) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM email_queue WHERE id = ?", (email_id,))

    def upsert_linkedin_contact(self, contact: dict[str, Any]) -> int:
        profile_url = (contact.get("profile_url") or "").strip().split("?")[0]
        with self.connect() as conn:
            existing = conn.execute(
                "SELECT id FROM linkedin_contacts WHERE profile_url = ?",
                (profile_url,),
            ).fetchone()
            if existing:
                return int(existing["id"])
            cur = conn.execute(
                """
                INSERT INTO linkedin_contacts (
                    person_name, headline, company, profile_url, role_category,
                    relationship, target_job_role, connection_note, message_text, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    contact.get("person_name", ""),
                    contact.get("headline", ""),
                    contact.get("company", ""),
                    profile_url,
                    contact.get("role_category", "recruiter"),
                    contact.get("relationship", "connection"),
                    contact.get("target_job_role", ""),
                    contact.get("connection_note", ""),
                    contact.get("message_text", ""),
                    contact.get("status", "discovered"),
                ),
            )
            return int(cur.lastrowid)

    def list_linkedin_contacts(self, status: str = "", limit: int = 100) -> list[dict[str, Any]]:
        query = "SELECT * FROM linkedin_contacts WHERE 1=1"
        params: list[Any] = []
        if status:
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(query, params).fetchall()]

    def get_linkedin_contact(self, contact_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM linkedin_contacts WHERE id = ?", (contact_id,)
            ).fetchone()
            return dict(row) if row else None

    def update_linkedin_contact(self, contact_id: int, fields: dict[str, Any]) -> None:
        allowed = {"connection_note", "message_text", "status", "error_msg", "sent_at", "role_category", "company"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        with self.connect() as conn:
            conn.execute(
                f"UPDATE linkedin_contacts SET {set_clause} WHERE id = ?",
                list(updates.values()) + [contact_id],
            )

    def log_activity(self, channel: str, action: str, status: str, details: str = "") -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO activity_logs (channel, action, status, details, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (channel, action, status, details, now_local_str()),
            )

    def list_logs(self, limit: int = 80) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM activity_logs ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
            ]

    def record_missing_question(
        self,
        source: str,
        company: str,
        job_title: str,
        job_url: str,
        question_text: str,
    ) -> int:
        """Persist an unanswered ATS/chatbot question once (deduplicated within 7 days)."""
        clean_q = " ".join((question_text or "").split())[:260]
        if not clean_q:
            return 0
        with self.connect() as conn:
            existing = conn.execute(
                """
                SELECT id FROM missing_questions
                WHERE lower(question_text) = lower(?)
                  AND datetime(created_at) >= datetime('now', 'localtime', '-7 days')
                LIMIT 1
                """,
                (clean_q,),
            ).fetchone()
            if existing:
                return int(existing["id"])
            cur = conn.execute(
                """
                INSERT INTO missing_questions (
                    source, company, job_title, job_url, question_text, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (source, company, job_title, job_url, clean_q, now_local_str()),
            )
            return int(cur.lastrowid)

    def list_missing_questions(self, unresolved_only: bool = True, limit: int = 50) -> list[dict[str, Any]]:
        query = "SELECT * FROM missing_questions WHERE 1=1"
        if unresolved_only:
            query += " AND resolved = 0"
        query += " ORDER BY id DESC LIMIT ?"
        junk_phrases = (
            "thank you for your responses",
            "thank you for applying",
            "thanks for applying",
            "application submitted",
            "response recorded",
        )
        with self.connect() as conn:
            rows = [dict(r) for r in conn.execute(query, (limit,)).fetchall()]
            cleaned: list[dict[str, Any]] = []
            junk_ids: list[int] = []
            for r in rows:
                q_low = str(r.get("question_text") or "").lower()
                if any(p in q_low for p in junk_phrases):
                    if not r.get("resolved"):
                        junk_ids.append(int(r["id"]))
                    continue
                cleaned.append(r)
            for jid in junk_ids:
                conn.execute("UPDATE missing_questions SET resolved = 1 WHERE id = ?", (jid,))
            return cleaned

    def resolve_missing_question(self, qid: int, suggested_answer: str = "") -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE missing_questions SET resolved = 1, suggested_answer = ? WHERE id = ?",
                (suggested_answer.strip(), qid),
            )

    def find_learned_answer(self, question_text: str) -> str:
        """Look up a user-saved answer from resolved missing_questions (case/whitespace normalized)."""
        clean_q = " ".join((question_text or "").split()).strip().lower()
        if not clean_q:
            return ""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT question_text, suggested_answer
                FROM missing_questions
                WHERE resolved = 1 AND trim(suggested_answer) != ''
                ORDER BY id DESC
                LIMIT 100
                """
            ).fetchall()
            for r in rows:
                saved_q = " ".join(str(r["question_text"] or "").split()).strip().lower()
                if saved_q == clean_q or (len(saved_q) >= 12 and (saved_q in clean_q or clean_q in saved_q)):
                    return str(r["suggested_answer"]).strip()
        return ""

    def set_portal_verification(
        self,
        portal_key: str,
        verified: bool,
        reason: str = "",
        account_hint: str = "",
    ) -> None:
        """Persist live DOM login verification result for a job portal."""
        key = (portal_key or "").strip().lower()
        if not key:
            return
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO portal_verifications (portal_key, verified, reason, account_hint, checked_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(portal_key) DO UPDATE SET
                    verified = excluded.verified,
                    reason = excluded.reason,
                    account_hint = CASE WHEN excluded.account_hint != '' THEN excluded.account_hint ELSE portal_verifications.account_hint END,
                    checked_at = excluded.checked_at
                """,
                (key, 1 if verified else 0, (reason or "")[:240], (account_hint or "")[:120], now_local_str()),
            )

    def clear_failed_portal_verification(self, portal_key: str) -> None:
        """Clear a stale failed verification row when fresh auth cookies are captured."""
        key = (portal_key or "").strip().lower()
        if not key:
            return
        with self.connect() as conn:
            conn.execute(
                "DELETE FROM portal_verifications WHERE portal_key = ? AND verified = 0",
                (key,),
            )

    def get_portal_verifications(self) -> dict[str, dict[str, Any]]:
        """Return saved live portal login verification states keyed by portal_key."""
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM portal_verifications").fetchall()
            return {
                str(r["portal_key"]): {
                    "verified": bool(r["verified"]),
                    "reason": str(r["reason"] or ""),
                    "account_hint": str(r["account_hint"] or ""),
                    "checked_at": str(r["checked_at"] or ""),
                }
                for r in rows
            }

    def add_or_update_followup(self, data: dict[str, Any]) -> int:
        """Create or update a recruiter call/follow-up item for daily 5 follow-up tracking."""
        company = (data.get("company") or "").strip()
        email = (data.get("email") or "").strip().lower()
        phone = (data.get("phone") or "").strip()
        if not company and not email and not phone:
            raise ValueError("Company, email, or phone is required for follow-up")
        with self.connect() as conn:
            existing = None
            if email:
                existing = conn.execute(
                    "SELECT id FROM recruiter_followups WHERE lower(email) = ?",
                    (email,),
                ).fetchone()
            if not existing and company:
                existing = conn.execute(
                    "SELECT id FROM recruiter_followups WHERE lower(company) = ?",
                    (company.lower(),),
                ).fetchone()
            if existing:
                fid = int(existing["id"])
                self.update_followup_call(fid, data)
                return fid
            status_val = (data.get("call_status") or "pending").strip()
            called_at = now_local_str() if status_val != "pending" else None
            cur = conn.execute(
                """
                INSERT INTO recruiter_followups (
                    company, contact_name, phone, email, source,
                    employer_name, exact_location, salary_offered,
                    work_mode, interview_date, fee_free_confirmed,
                    call_status, notes, last_called_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    company,
                    (data.get("contact_name") or "").strip(),
                    phone,
                    email,
                    (data.get("source") or "agency").strip(),
                    (data.get("employer_name") or "").strip(),
                    (data.get("exact_location") or "").strip(),
                    (data.get("salary_offered") or "").strip(),
                    (data.get("work_mode") or "").strip(),
                    (data.get("interview_date") or "").strip(),
                    int(data.get("fee_free_confirmed", -1)),
                    status_val,
                    (data.get("notes") or "").strip(),
                    called_at,
                    now_local_str(),
                ),
            )
            return int(cur.lastrowid)

    def list_followups(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return recruiter follow-ups ordered with active/pending calls first."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM recruiter_followups
                ORDER BY
                    CASE call_status
                        WHEN 'interview_scheduled' THEN 0
                        WHEN 'active_mandate' THEN 1
                        WHEN 'pending' THEN 2
                        WHEN 'called' THEN 3
                        ELSE 4
                    END,
                    id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def update_followup_call(self, fid: int, updates: dict[str, Any]) -> None:
        """Update outcome/metadata of a recruiter follow-up call."""
        allowed = {
            "company", "contact_name", "phone", "email", "source",
            "employer_name", "exact_location", "salary_offered",
            "work_mode", "interview_date", "fee_free_confirmed",
            "call_status", "notes", "last_called_at",
        }
        payload = {k: v for k, v in updates.items() if k in allowed}
        if payload.get("call_status") and payload["call_status"] != "pending" and "last_called_at" not in payload:
            payload["last_called_at"] = now_local_str()
        if not payload:
            return
        cols = ", ".join(f"{k} = ?" for k in payload)
        vals = list(payload.values()) + [fid]
        with self.connect() as conn:
            conn.execute(f"UPDATE recruiter_followups SET {cols} WHERE id = ?", vals)

    def add_referral_target(self, data: dict[str, Any]) -> int:
        """Add or update a Noida IT Park referral / direct hiring outreach target."""
        company = (data.get("company") or "").strip()
        if not company:
            raise ValueError("Company name is required for referral outreach")
        sector = (data.get("sector") or "Sector 62").strip()
        with self.connect() as conn:
            existing = conn.execute(
                "SELECT id FROM referral_outreach WHERE lower(company) = ? AND lower(sector) = ?",
                (company.lower(), sector.lower()),
            ).fetchone()
            if existing:
                rid = int(existing["id"])
                self.update_referral(rid, data)
                return rid
            cur = conn.execute(
                """
                INSERT INTO referral_outreach (
                    sector, company, contact_name, role_title, email,
                    linkedin_url, custom_note, status, sent_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sector,
                    company,
                    (data.get("contact_name") or "").strip(),
                    (data.get("role_title") or ".NET / ASP.NET Core Developer").strip(),
                    (data.get("email") or "").strip().lower(),
                    (data.get("linkedin_url") or "").strip(),
                    (data.get("custom_note") or "").strip(),
                    (data.get("status") or "draft").strip(),
                    now_local_str() if data.get("status") == "sent" else None,
                    now_local_str(),
                ),
            )
            return int(cur.lastrowid)

    def list_referrals(self, limit: int = 60) -> list[dict[str, Any]]:
        """List IT park referral targets ordered newest/pending first."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM referral_outreach
                ORDER BY CASE status WHEN 'draft' THEN 0 WHEN 'sent' THEN 1 ELSE 2 END, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def update_referral(self, rid: int, updates: dict[str, Any]) -> None:
        """Update referral target fields and stamp sent_at when marked sent."""
        allowed = {
            "sector", "company", "contact_name", "role_title",
            "email", "linkedin_url", "custom_note", "status", "sent_at",
        }
        payload = {k: v for k, v in updates.items() if k in allowed}
        if payload.get("status") == "sent" and "sent_at" not in payload:
            payload["sent_at"] = now_local_str()
        if not payload:
            return
        cols = ", ".join(f"{k} = ?" for k in payload)
        vals = list(payload.values()) + [rid]
        with self.connect() as conn:
            conn.execute(f"UPDATE referral_outreach SET {cols} WHERE id = ?", vals)

    def get_today_prep_progress(self, prep_date: str | None = None) -> list[dict[str, Any]]:
        """Return interview prep records for today (or given YYYY-MM-DD)."""
        day = prep_date or datetime.now().strftime("%Y-%m-%d")
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM interview_prep_logs WHERE prep_date = ? ORDER BY module_key",
                (day,),
            ).fetchall()
            return [dict(r) for r in rows]

    def save_prep_progress(
        self,
        module_key: str,
        minutes_done: int,
        completed: bool,
        notes: str = "",
        prep_date: str | None = None,
    ) -> None:
        """Persist daily interview practice progress cleanly."""
        day = prep_date or datetime.now().strftime("%Y-%m-%d")
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO interview_prep_logs (prep_date, module_key, minutes_done, completed, notes, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(prep_date, module_key) DO UPDATE SET
                    minutes_done = excluded.minutes_done,
                    completed = excluded.completed,
                    notes = CASE WHEN trim(excluded.notes) != '' THEN excluded.notes ELSE interview_prep_logs.notes END,
                    updated_at = excluded.updated_at
                """,
                (day, module_key.strip(), max(0, int(minutes_done)), 1 if completed else 0, notes.strip(), now_local_str()),
            )

    def get_360_honest_metrics(self) -> dict[str, Any]:
        """Return strictly verified 360 daily execution metrics without counting unsubmitted drafts."""
        today = datetime.now().strftime("%Y-%m-%d")
        with self.connect() as conn:
            applied_today = int(conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE status = 'applied' AND date(applied_at) = date('now', 'localtime')"
            ).fetchone()[0])
            needs_human = int(conn.execute("SELECT COUNT(*) FROM jobs WHERE status = 'needs_human'").fetchone()[0])
            sent_today = int(conn.execute(
                "SELECT COUNT(*) FROM email_queue WHERE status = 'sent' AND date(sent_at) = date('now', 'localtime')"
            ).fetchone()[0])
            sent_with_resume = int(conn.execute(
                "SELECT COUNT(*) FROM email_queue WHERE status = 'sent' AND trim(attachment_path) != ''"
            ).fetchone()[0])
            sent_total = int(conn.execute("SELECT COUNT(*) FROM email_queue WHERE status = 'sent'").fetchone()[0])
            failed_total = int(conn.execute("SELECT COUNT(*) FROM email_queue WHERE status = 'failed'").fetchone()[0])
            followups_today = int(conn.execute(
                "SELECT COUNT(*) FROM recruiter_followups WHERE call_status != 'pending' AND date(last_called_at) = ?",
                (today,),
            ).fetchone()[0])
            referrals_today = int(conn.execute(
                "SELECT COUNT(*) FROM referral_outreach WHERE status = 'sent' AND date(sent_at) = ?",
                (today,),
            ).fetchone()[0])
            prep_minutes_today = int(conn.execute(
                "SELECT COALESCE(SUM(minutes_done), 0) FROM interview_prep_logs WHERE prep_date = ?",
                (today,),
            ).fetchone()[0])
        return {
            "portal_applied_today": applied_today,
            "portal_target_today": 9,
            "needs_human_unsubmitted": needs_human,
            "emails_sent_today": sent_today,
            "emails_sent_total": sent_total,
            "emails_with_resume_total": sent_with_resume,
            "emails_failed_bounced": failed_total,
            "followups_done_today": followups_today,
            "followups_target_daily": 5,
            "referrals_sent_today": referrals_today,
            "prep_minutes_today": prep_minutes_today,
            "prep_target_min": 60,
            "prep_target_max": 90,
        }
