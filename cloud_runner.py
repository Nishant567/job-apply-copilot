"""24/7 Cloud Daily Job Runner (works even when your laptop is OFF).

Designed for GitHub Actions cron, Render cron, or any always-on cloud container:
1. Pulls fresh matching jobs from free public job feeds (Remotive / Arbeitnow / RemoteOK).
2. If CLOUD_SESSION_B64 is provided, opens headless Chromium with your saved session to scan
   Naukri, Indeed, WorkIndia, Hirist, Shine, Foundit, NaukriGulf & LinkedIn Hiring Posts +
   Connections/Followers (safely skipping any portal that asks for OTP/CAPTCHA, never hanging).
3. Sends up to 10 personalized Gmail applications/day with Resume PDF attached (SMTP App Password).
4. Sends a daily morning summary email directly to your Gmail inbox.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import smtplib
import time
from email.message import EmailMessage
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

from app.config import DATA_DIR, RESUMES_DIR, ensure_directories
from app.db import Database
from app.gmail_engine import compute_human_email_delay, dispatch_single_email
from app.personalizer import compose_human_email, compute_job_match, extract_hr_emails


class CloudWorkerAdapter:
    """Non-blocking worker adapter for unattended cloud runs (never hangs on human gates)."""

    def __init__(self) -> None:
        self.human_prompts: list[str] = []

    def set_progress(self, done: int, total: int, message: str = "") -> None:
        return None

    def should_stop(self) -> bool:
        return False

    def wait_for_human(self, prompt: str) -> bool:
        self.human_prompts.append(prompt)
        return False


def _hydrate_profile_from_env(db: Database) -> dict[str, Any]:
    """Allow GitHub Actions Secrets / env vars to configure profile safely."""
    updates: dict[str, Any] = {}
    env_map = {
        "FULL_NAME": "full_name",
        "GMAIL_USER": "email",
        "GMAIL_APP_PASSWORD": "gmail_app_password",
        "PHONE": "phone",
        "TARGET_ROLE": "target_role",
        "TECH_STACK": "tech_stack",
        "EXPERIENCE_YEARS": "experience_years",
        "NOTICE_PERIOD": "notice_period",
        "LINKEDIN_URL": "linkedin_url",
        "RESUME_SUMMARY": "resume_summary",
    }
    for env_key, field in env_map.items():
        val = (os.environ.get(env_key) or "").strip()
        if val:
            updates[field] = val

    if updates.get("gmail_app_password"):
        updates["gmail_mode"] = "smtp"

    resume_b64 = (os.environ.get("RESUME_PDF_B64") or "").strip()
    if resume_b64:
        dest = RESUMES_DIR / (os.environ.get("RESUME_FILENAME") or "Nishant_Upadhyay_Resume.pdf")
        dest.write_bytes(base64.b64decode(resume_b64))
        updates["resume_path"] = str(dest)
        updates["resume_name"] = dest.name
    else:
        existing_pdfs = sorted(RESUMES_DIR.glob("*.pdf"))
        if existing_pdfs:
            updates["resume_path"] = str(existing_pdfs[0])
            updates["resume_name"] = existing_pdfs[0].name

    if updates:
        return db.update_profile(updates)
    return db.get_profile()


def fetch_public_matching_jobs(db: Database, profile: dict[str, Any]) -> list[dict[str, Any]]:
    """Fetch jobs from free public feeds (no login/CAPTCHA) and score them."""
    min_score = int(profile.get("min_naukri_match_score") or 60)
    feeds = [
        ("https://remotive.com/api/remote-jobs?category=software-dev&limit=50", "remotive"),
        ("https://www.arbeitnow.com/api/job-board-api", "arbeitnow"),
        ("https://remoteok.com/api", "remoteok"),
    ]
    high_matches: list[dict[str, Any]] = []

    for url, source_name in feeds:
        try:
            req = Request(url, headers={"User-Agent": "DailyJobApplyStudio/1.0"})
            with urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception:
            continue

        if isinstance(data, list):
            raw_jobs = [x for x in data if isinstance(x, dict) and x.get("position")]
        else:
            raw_jobs = data.get("jobs") or data.get("data") or []
        for item in raw_jobs[:60]:
            title = (item.get("title") or item.get("position") or "").strip()
            company = (item.get("company_name") or item.get("company") or "").strip()
            job_url = (item.get("url") or "").strip()
            location = (item.get("candidate_required_location") or item.get("location") or "Remote").strip()
            desc = (item.get("description") or "").strip()
            tags = item.get("tags") or []
            skills_str = ", ".join(str(t) for t in tags if t)

            if not title or not job_url:
                continue

            score, matched, missing = compute_job_match(profile, title, skills_str, desc)
            if score < min_score:
                continue

            hr_emails = extract_hr_emails(desc)
            hr_email = hr_emails[0] if hr_emails else ""
            job_id = db.upsert_job(
                {
                    "source": source_name,
                    "title": title,
                    "company": company,
                    "location": location,
                    "skills_found": skills_str,
                    "matched_skills": ", ".join(matched),
                    "missing_skills": ", ".join(missing),
                    "match_score": score,
                    "job_url": job_url,
                    "apply_type": "gmail_email" if hr_email else "company_site",
                    "hr_email": hr_email,
                    "description": desc[:4000],
                    "status": "discovered",
                }
            )
            if hr_email:
                subj, body = compose_human_email(
                    profile,
                    recipient_name="",
                    company=company,
                    role_title=title,
                    matched_skills=matched,
                )
                db.add_email_item(
                    {
                        "job_id": job_id,
                        "recipient_email": hr_email,
                        "company": company,
                        "role_title": title,
                        "subject": subj,
                        "body": body,
                        "attachment_path": profile.get("resume_path", ""),
                        "status": "approved",
                    }
                )
            high_matches.append({"title": title, "company": company, "score": score, "url": job_url, "hr_email": hr_email})

    high_matches.sort(key=lambda j: j["score"], reverse=True)
    return high_matches


def run_cloud_browser_portals(db: Database) -> dict[str, Any]:
    """Run headless Playwright portal & LinkedIn scans if CLOUD_SESSION_B64 is configured."""
    session_b64 = (os.environ.get("CLOUD_SESSION_B64") or "").strip()
    if not session_b64:
        return {"ran": False, "reason": "CLOUD_SESSION_B64 not set"}

    try:
        from playwright.sync_api import sync_playwright
        from playwright_stealth import Stealth
        from app.linkedin_engine import run_linkedin_daily_batch, search_linkedin_hiring_posts, search_linkedin_people
        from app.platforms_engine import search_all_platforms
    except Exception as exc:
        return {"ran": False, "reason": f"Playwright unavailable: {exc}"}

    session_file = DATA_DIR / "cloud_session.json"
    session_file.write_bytes(base64.b64decode(session_b64))

    adapter = CloudWorkerAdapter()
    portal_summary: dict[str, Any] = {}
    linkedin_sent = 0

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                storage_state=str(session_file),
                viewport={"width": 1320, "height": 860},
            )
            Stealth().apply_stealth_sync(context)
            page = context.new_page()

            portal_summary = search_all_platforms(
                page,
                adapter,  # type: ignore[arg-type]
                db,
                platforms=["naukri", "indeed", "workindia", "hirist", "shine", "foundit", "naukrigulf"],
                max_per_platform=8,
            )
            search_linkedin_hiring_posts(page, adapter, db, max_posts=10)  # type: ignore[arg-type]
            search_linkedin_people(page, adapter, db, max_people=7)  # type: ignore[arg-type]
            li_res = run_linkedin_daily_batch(page, adapter, db)  # type: ignore[arg-type]
            linkedin_sent = int(li_res.get("sent") or 0)
            browser.close()
    except Exception as exc:
        return {"ran": True, "error": str(exc), "human_gates": adapter.human_prompts}

    return {
        "ran": True,
        "portals": portal_summary,
        "linkedin_sent": linkedin_sent,
        "human_gates": adapter.human_prompts,
    }


def send_daily_summary_email(
    profile: dict[str, Any],
    sent_count: int,
    high_matches: list[dict[str, Any]],
    errors: list[str],
    portal_report: dict[str, Any] | None = None,
) -> bool:
    """Send a daily summary report to the user's own Gmail inbox."""
    sender = (profile.get("email") or "").strip()
    app_pass = (profile.get("gmail_app_password") or "").replace(" ", "").strip()
    if not sender or not app_pass:
        return False

    lines = [
        f"Hi {profile.get('full_name') or 'Nishant'},",
        "",
        "Here is your Daily 24/7 Cloud Job Apply Summary:",
        f"- Gmail Applications Sent Today: {sent_count}",
        f"- High-Match Jobs Found Today: {len(high_matches)}",
    ]
    if portal_report and portal_report.get("ran"):
        lines.append(f"- Cloud LinkedIn Outreach Sent: {portal_report.get('linkedin_sent', 0)}")
        gates = portal_report.get("human_gates") or []
        if gates:
            lines.append(f"- Portals Needing Quick Mobile Sign-in/OTP: {len(gates)}")
    lines.append("")

    if high_matches:
        lines.append("Top Matching Jobs to Check/Quick-Apply:")
        for job in high_matches[:12]:
            lines.append(f"  * [{job['score']}%] {job['title']} at {job['company']} -> {job['url']}")
        lines.append("")
    if errors:
        lines.append("Notes / Attention Needed:")
        for err in errors[:5]:
            lines.append(f"  - {err}")
        lines.append("")

    lines.append("Sent automatically by your Daily Job Apply Studio Cloud Runner.")

    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = sender
    msg["Subject"] = f"Daily Job Summary: {sent_count} Applied | {len(high_matches)} High-Match Jobs"
    msg.set_content("\n".join(lines))

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as smtp:
            smtp.login(sender, app_pass)
            smtp.send_message(msg)
        return True
    except Exception:
        return False


def run_daily_cloud_cycle(
    db: Database | None = None,
    skip_feeds: bool = False,
    skip_portals: bool = False,
    no_delay: bool = False,
    send_summary: bool = True,
) -> dict[str, Any]:
    """Execute one full unattended daily cycle."""
    ensure_directories()
    database = db or Database()
    profile = _hydrate_profile_from_env(database)

    high_matches = [] if skip_feeds else fetch_public_matching_jobs(database, profile)
    portal_report = {"ran": False} if skip_portals else run_cloud_browser_portals(database)

    usage = database.get_daily_usage()
    remaining = usage["gmail"]["remaining"]
    candidates = [
        e for e in database.list_emails(limit=50)
        if e["status"] in ("approved", "pending_review")
    ][:remaining]

    sent_count = 0
    errors: list[str] = []
    for idx, item in enumerate(candidates):
        res = dispatch_single_email(database, int(item["id"]), draft_only=False)
        if res.get("ok"):
            sent_count += 1
        else:
            errors.append(res.get("error") or f"Failed {item['recipient_email']}")
        if idx < len(candidates) - 1 and not no_delay:
            time.sleep(compute_human_email_delay())

    summary_sent = False
    if send_summary:
        summary_sent = send_daily_summary_email(profile, sent_count, high_matches, errors, portal_report)

    return {
        "sent_count": sent_count,
        "high_matches_found": len(high_matches),
        "portal_report": portal_report,
        "errors": errors,
        "summary_sent": summary_sent,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run 24/7 Cloud Daily Job Cycle")
    parser.add_argument("--skip-feeds", action="store_true")
    parser.add_argument("--skip-portals", action="store_true")
    parser.add_argument("--no-delay", action="store_true")
    parser.add_argument("--no-summary", action="store_true")
    args = parser.parse_args()

    result = run_daily_cloud_cycle(
        skip_feeds=args.skip_feeds,
        skip_portals=args.skip_portals,
        no_delay=args.no_delay,
        send_summary=not args.no_summary,
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
