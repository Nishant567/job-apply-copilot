"""24/7 Cloud Daily Job Runner (works even when your laptop is OFF).

Designed for GitHub Actions cron, Render cron, or any always-on cloud container:
1. Pulls fresh matching jobs from free public feeds (Remotive, Arbeitnow, RemoteOK, Himalayas, Jobicy).
2. If CLOUD_SESSION_B64 is provided, opens headless Chromium with your saved session to scan
   Naukri, Indeed, WorkIndia, Hirist, Shine, Foundit, NaukriGulf & LinkedIn Hiring Posts +
   Connections/Followers (safely skipping any portal that asks for OTP/CAPTCHA, never hanging).
3. Sends personalized Gmail applications up to one below the configured daily cap with the Resume PDF attached (SMTP App Password).
4. Sends a complete 3-section Daily Summary Email (Gmail + Job Sites + LinkedIn) to your inbox.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import smtplib
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any

import requests
from bs4 import BeautifulSoup

from app.config import DATA_DIR, RESUMES_DIR, ensure_directories
from app.contact_harvester import build_google_search_url, build_harvest_queries, harvest_public_web_contacts
from app.db import Database
from app.gmail_engine import (
    compute_human_email_delay,
    dispatch_single_email,
    prepare_daily_email_candidates,
    queue_due_followups,
)
from app.linkedin_engine import build_linkedin_hiring_posts_url, build_linkedin_people_url
from app.naukri_engine import build_naukri_search_url
from app.personalizer import compose_human_email, compute_job_match, extract_hr_emails, is_preferred_geo
from app.platforms_engine import build_platform_search_url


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
        "CURRENT_CTC": "current_ctc",
        "EXPECTED_CTC": "expected_ctc",
        "NOTICE_PERIOD": "notice_period",
        "LINKEDIN_URL": "linkedin_url",
        "GITHUB_URL": "github_url",
        "RESUME_SUMMARY": "resume_summary",
        "GEMINI_API_KEY": "gemini_api_key",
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


def fetch_public_matching_jobs(db: Database, profile: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Fetch jobs from free public JSON & RSS feeds (no login/CAPTCHA) and score them."""
    min_score = int(profile.get("min_naukri_match_score") or 60)
    json_feeds = [
        ("https://himalayas.app/jobs/api/search?q=dotnet", "himalayas"),
        ("https://himalayas.app/jobs/api/search?q=asp.net", "himalayas"),
        ("https://himalayas.app/jobs/api/search?q=csharp", "himalayas"),
        ("https://himalayas.app/jobs/api/search?q=sql+server", "himalayas"),
        ("https://remotive.com/api/remote-jobs?category=software-dev&limit=80", "remotive"),
        ("https://remoteok.com/api", "remoteok"),
        ("https://www.arbeitnow.com/api/job-board-api", "arbeitnow"),
    ]
    rss_feeds = [
        ("https://weworkremotely.com/categories/remote-full-stack-programming-jobs.rss", "weworkremotely"),
        ("https://weworkremotely.com/categories/remote-back-end-programming-jobs.rss", "weworkremotely"),
    ]
    high_matches: list[dict[str, Any]] = []
    feed_counts: dict[str, int] = {}
    seen_urls: set[str] = set()
    detail_fetches = [0]
    hdr = {"User-Agent": "DailyJobApplyStudio/1.0"}

    def _consider_job(title: str, company: str, job_url: str, location: str, desc: str, skills_str: str, source_name: str) -> None:
        if not title or not job_url or job_url in seen_urls:
            return
        seen_urls.add(job_url)
        if not is_preferred_geo(location, title, desc):
            return

        score, matched, missing = compute_job_match(profile, title, skills_str, desc)
        if score < min_score:
            return

        hr_emails = extract_hr_emails(desc)
        if not hr_emails and score >= 70 and job_url.startswith(("https://weworkremotely.com/", "https://himalayas.app/")) and detail_fetches[0] < 10:
            detail_fetches[0] += 1
            try:
                page_resp = requests.get(job_url, headers=hdr, timeout=8)
                if page_resp.ok:
                    page_txt = BeautifulSoup(page_resp.text, "html.parser").get_text(" ", strip=True)
                    hr_emails = extract_hr_emails(page_txt)
            except Exception:
                pass
        hr_email = hr_emails[0] if hr_emails else ""
        job_id = db.upsert_job(
            {
                "source": source_name,
                "title": title,
                "company": company,
                "location": location or "Remote",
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
        feed_counts[source_name] += 1
        high_matches.append(
            {
                "source": source_name,
                "title": title,
                "company": company,
                "score": score,
                "url": job_url,
                "hr_email": hr_email,
            }
        )

    for url, source_name in json_feeds:
        feed_counts.setdefault(source_name, 0)
        try:
            resp = requests.get(url, headers=hdr, timeout=15)
            resp.raise_for_status()
            data = resp.json()
        except Exception:
            continue

        if isinstance(data, list):
            raw_jobs = [x for x in data if isinstance(x, dict) and (x.get("position") or x.get("title"))]
        else:
            raw_jobs = data.get("jobs") or data.get("data") or []

        for item in raw_jobs[:80]:
            title = (item.get("title") or item.get("position") or item.get("jobTitle") or "").strip()
            company = (item.get("company_name") or item.get("company") or item.get("companyName") or "").strip()
            job_url = (item.get("url") or item.get("applicationLink") or "").strip()
            raw_loc = item.get("candidate_required_location") or item.get("locationRestrictions") or item.get("location") or item.get("jobGeo") or "Remote"
            if isinstance(raw_loc, list):
                location = ", ".join(str(x) for x in raw_loc if x) or "Remote"
            else:
                location = str(raw_loc).strip() or "Remote"
            raw_desc = (item.get("description") or item.get("jobDescription") or item.get("jobExcerpt") or "").strip()
            desc = BeautifulSoup(raw_desc, "html.parser").get_text(" ", strip=True) if "<" in raw_desc else raw_desc
            tags = item.get("tags") or item.get("categories") or []
            skills_str = ", ".join(str(t) for t in tags if t)
            _consider_job(title, company, job_url, location, desc, skills_str, source_name)

    for rss_url, source_name in rss_feeds:
        feed_counts.setdefault(source_name, 0)
        try:
            resp = requests.get(rss_url, headers=hdr, timeout=15)
            resp.raise_for_status()
            root = ET.fromstring(resp.text)
        except Exception:
            continue

        for it in root.findall(".//item"):
            raw_title = (it.findtext("title") or "").strip()
            company, title = (raw_title.split(":", 1) + [""])[:2] if ":" in raw_title else ("", raw_title)
            title = title.strip() or raw_title
            company = company.strip()
            job_url = (it.findtext("link") or "").strip()
            region = (it.findtext("region") or "Remote").strip()
            raw_desc = (it.findtext("description") or "").strip()
            desc = BeautifulSoup(raw_desc, "html.parser").get_text(" ", strip=True) if "<" in raw_desc else raw_desc
            _consider_job(title, company, job_url, region, desc, "", source_name)

    high_matches.sort(key=lambda j: j["score"], reverse=True)
    return high_matches, feed_counts


def run_cloud_browser_portals(db: Database) -> dict[str, Any]:
    """Run headless Playwright portals ONLY when explicitly enabled (anti-ban datacenter IP guard)."""
    if os.environ.get("ENABLE_CLOUD_PORTALS", "").lower() not in ("1", "true", "yes"):
        return {
            "ran": False,
            "reason": "Anti-ban guard active: portals/LinkedIn run on your saved home browser profile; cloud runs ban-proof Gmail + .NET feeds.",
        }
    session_b64 = (os.environ.get("CLOUD_SESSION_B64") or "").strip()
    if not session_b64:
        return {"ran": False, "reason": "CLOUD_SESSION_B64 not set"}

    try:
        from playwright.sync_api import sync_playwright
        from playwright_stealth import Stealth
        from app.config import PLATFORM_DAILY_LIMITS
        from app.human_browser import decode_storage_state_b64, ensure_alive_page, get_saved_portal_logins
        from app.linkedin_engine import (
            run_linkedin_daily_batch,
            search_linkedin_hiring_posts,
            search_linkedin_people,
        )
        from app.platforms_engine import PLATFORM_SPECS, run_multiplatform_daily_batch, search_all_platforms
    except Exception as exc:
        return {"ran": False, "reason": f"Playwright unavailable: {exc}"}

    session_file = DATA_DIR / "cloud_session.json"
    session_file.write_bytes(decode_storage_state_b64(session_b64))

    adapter = CloudWorkerAdapter()
    portal_summary: dict[str, Any] = {}
    portal_applied: dict[str, Any] = {}
    linkedin_posts: dict[str, Any] = {}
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

            search_portals = list(PLATFORM_DAILY_LIMITS.keys())
            portal_summary = search_all_platforms(
                page,
                adapter,  # type: ignore[arg-type]
                db,
                platforms=search_portals,
                max_per_platform=8,
            )
            page = ensure_alive_page(page, adapter)
            logged_in_apply_portals = [
                s["key"]
                for s in get_saved_portal_logins(db=db)
                if s.get("logged_in") and s["key"] in PLATFORM_DAILY_LIMITS
            ] or ["naukri", "shine", "cutshort", "hirist", "foundit", "naukrigulf"]
            profile = db.get_profile()
            min_score = int(profile.get("min_naukri_match_score") or 60)
            ready_high_sources = {
                job.get("source")
                for job in db.list_jobs(limit=400)
                if job.get("status") in ("discovered", "queued")
                and int(job.get("match_score") or 0) >= max(45, min_score - 15)
            }
            for key, spec in PLATFORM_SPECS.items():
                if (
                    key in PLATFORM_DAILY_LIMITS
                    and spec.mode == "direct_apply"
                    and key in ready_high_sources
                    and key not in logged_in_apply_portals
                ):
                    logged_in_apply_portals.append(key)
            available_sources = {
                job.get("source") for job in db.list_jobs(limit=400)
                if job.get("status") in ("discovered", "queued")
            }
            logged_in_apply_portals.extend(
                source for source in ("remotive", "remoteok", "arbeitnow", "himalayas", "weworkremotely", "jobicy")
                if source in available_sources and source not in logged_in_apply_portals
            )
            portal_applied = run_multiplatform_daily_batch(
                page,
                adapter,  # type: ignore[arg-type]
                db,
                platforms=logged_in_apply_portals,
            )
            page = ensure_alive_page(page, adapter)
            linkedin_posts = search_linkedin_hiring_posts(page, adapter, db, max_posts=10)  # type: ignore[arg-type]
            search_linkedin_people(page, adapter, db, max_people=7)  # type: ignore[arg-type]
            li_res = run_linkedin_daily_batch(page, adapter, db)  # type: ignore[arg-type]
            linkedin_sent = int(li_res.get("sent") or 0)
            browser.close()
    except Exception as exc:
        return {"ran": True, "error": str(exc), "human_gates": adapter.human_prompts}

    return {
        "ran": True,
        "portals": portal_summary,
        "portal_applied": portal_applied,
        "linkedin_posts": linkedin_posts,
        "linkedin_sent": linkedin_sent,
        "human_gates": adapter.human_prompts,
    }


def send_daily_summary_email(
    profile: dict[str, Any],
    sent_count: int,
    sent_details: list[str],
    high_matches: list[dict[str, Any]],
    feed_counts: dict[str, int],
    errors: list[str],
    portal_report: dict[str, Any] | None = None,
    harvest_report: dict[str, Any] | None = None,
) -> bool:
    """Send a complete 3-section summary email (Gmail + Job Sites + LinkedIn)."""
    sender = (profile.get("email") or "").strip()
    app_pass = (profile.get("gmail_app_password") or "").replace(" ", "").strip()
    if not sender or not app_pass:
        return False

    lines = [
        f"Hi {profile.get('full_name') or 'Nishant'},",
        "",
        "=== 1. GMAIL DIRECT APPLICATIONS ===",
        f"- Emails Sent Today: {sent_count} / {profile.get('daily_gmail_limit', 10)}",
    ]
    for d in sent_details[:10]:
        lines.append(f"  * {d}")

    lines.extend(["", "=== 2. JOB PORTALS & CLOUD FEEDS UPDATE ==="])
    if feed_counts:
        feed_line = ", ".join(f"{k}: {v}" for k, v in feed_counts.items())
        lines.append(f"- Cloud Public Feeds High Matches: {feed_line}")
    if harvest_report and harvest_report.get("found_emails", 0) > 0:
        by_src = ", ".join(f"{k}: {v}" for k, v in (harvest_report.get("by_source") or {}).items() if v)
        lines.append(
            f"- Public Post/Social HR Emails Extracted (NextHire/Hirist/Apna/Glassdoor/LinkedIn/Instagram): "
            f"{harvest_report['found_emails']} ({by_src or 'queued'})"
        )

    if portal_report and portal_report.get("ran"):
        psummary = (portal_report.get("portals") or {}).get("summary") or {}
        if psummary:
            lines.append("- Portal Scan Results: " + ", ".join(f"{k}: {v}" for k, v in psummary.items()))
        papplied = portal_report.get("portal_applied") or {}
        by_plat = ", ".join(f"{k}: {v}" for k, v in (papplied.get("by_platform") or {}).items() if v)
        lines.append(
            f"- Portal Applications Submitted in Cloud: {papplied.get('applied', 0)}"
            + (f" ({by_plat})" if by_plat else "")
        )

    lines.append("")
    if high_matches:
        lines.append("Top High-Match Jobs Ready to Review / Quick Apply:")
        for job in high_matches[:15]:
            lines.append(f"  * [{job['score']}% | {job['source']}] {job['title']} at {job['company']} -> {job['url']}")
    else:
        lines.append("No new cloud feed matches above threshold today.")

    lines.extend([
        "",
        "1-Tap Mobile Search Links (Pre-filtered for your .NET / ASP.NET Core Stack):",
        f"  * Naukri: {build_naukri_search_url(profile)}",
        f"  * NextHire: {build_platform_search_url('nexthire', profile)}",
        f"  * Hirist.tech: {build_platform_search_url('hirist', profile)}",
        f"  * Apna Jobs: {build_platform_search_url('apna', profile)}",
        f"  * Glassdoor India: {build_platform_search_url('glassdoor', profile)}",
        f"  * Indeed India: {build_platform_search_url('indeed', profile)}",
        f"  * WorkIndia: {build_platform_search_url('workindia', profile)}",
        f"  * Shine: {build_platform_search_url('shine', profile)}",
        f"  * Instagram Hiring Posts & Reels (Google): {build_google_search_url(build_harvest_queries(profile, ['instagram'])[0][1])}",
    ])

    lines.extend(["", "=== 3. LINKEDIN CONNECTIONS & HIRING POSTS UPDATE ==="])
    if portal_report and portal_report.get("ran"):
        lines.append(f"- LinkedIn Messages Sent in Cloud: {portal_report.get('linkedin_sent', 0)}")
        lposts = portal_report.get("linkedin_posts") or {}
        lines.append(f"- LinkedIn Hiring Posts HR Emails Found: {lposts.get('found_emails', 0)}")
        gates = portal_report.get("human_gates") or []
        if gates:
            lines.append("- Verification / Security Gates Seen on Cloud IP:")
            for g in dict.fromkeys(gates):
                lines.append(f"  * {g}")
    else:
        reason = (portal_report or {}).get("reason") or "Cloud portals paused to protect your accounts."
        lines.append(f"- {reason}")

    lines.extend([
        "",
        "1-Tap LinkedIn Links (Use on Phone Browser / App):",
        f"  * LinkedIn Hiring Posts (.NET + Gmail): {build_linkedin_hiring_posts_url(profile)}",
        f"  * LinkedIn 1st-Degree Connections: {build_linkedin_people_url(profile, first_degree_only=True)}",
    ])

    if errors:
        lines.extend(["", "=== NOTES / ATTENTION NEEDED (LOGINS & QUESTIONS) ==="])
        for err in errors[:10]:
            lines.append(f"  - {err}")
        dash_url = (os.environ.get("CODESPACE_DASHBOARD_URL") or "").strip()
        if not dash_url and os.environ.get("CODESPACE_NAME"):
            dash_url = f"https://{os.environ['CODESPACE_NAME']}-7860.app.github.dev"
        if dash_url:
            clean_dash = dash_url.rstrip("/")
            lines.extend([
                "",
                "1-Click Fix Links (Re-login / Answer Custom Questions):",
                f"  * Open Dashboard: {clean_dash}/",
                f"  * Open Live Cloud Screen (noVNC): {clean_dash}/vnc/vnc.html?path=vnc/websockify&autoconnect=1&resize=scale&view_only=false",
            ])

    lines.extend(["", "Sent automatically by Daily Job Apply Studio."])

    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = sender
    msg["Subject"] = (
        f"Job Update: {sent_count} Gmail | "
        f"{len(high_matches)} High-Match Jobs | "
        f"LI: {(portal_report or {}).get('linkedin_sent', 0)}"
    )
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
    once_daily: bool = False,
) -> dict[str, Any]:
    """Execute one full unattended daily cycle."""
    ensure_directories()
    database = db or Database()
    today_ist = datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%Y-%m-%d")
    if once_daily:
        already = any(
            lg.get("channel") == "cloud_runner"
            and lg.get("action") == "Daily Cloud Cycle"
            and lg.get("status") in ("success", "no_eligible_emails")
            and str(lg.get("details") or "").startswith(today_ist)
            for lg in database.list_logs(limit=40)
        )
        if already:
            return {"skipped": True, "reason": f"Already ran today ({today_ist})", "sent_count": 0}
    profile = _hydrate_profile_from_env(database)
    database.archive_stale_jobs(days=21)

    if skip_feeds:
        high_matches, feed_counts = [], {}
        harvest_report: dict[str, Any] = {"found_emails": 0, "found_phones": 0, "by_source": {}}
    else:
        high_matches, feed_counts = fetch_public_matching_jobs(database, profile)
        try:
            harvest_report = harvest_public_web_contacts(database, fetch_pages=True)
        except Exception as exc:
            harvest_report = {"found_emails": 0, "found_phones": 0, "error": str(exc)}

    portal_report = {"ran": False} if skip_portals else run_cloud_browser_portals(database)

    queue_due_followups(database, days_wait=4, max_followups=3)
    usage = database.get_daily_usage()
    remaining = usage["gmail"]["remaining"]
    target = max(0, remaining - 1)
    candidates = prepare_daily_email_candidates(database, profile, high_matches, target)

    sent_count = 0
    send_failures = 0
    sent_details: list[str] = []
    errors: list[str] = []
    for idx, item in enumerate(candidates):
        res = dispatch_single_email(database, int(item["id"]), draft_only=False)
        if res.get("ok"):
            sent_count += 1
            sent_details.append(f"{item['recipient_email']} ({item.get('company') or item.get('role_title')})")
        else:
            send_failures += 1
            errors.append(res.get("error") or f"Failed {item['recipient_email']}")
        if idx < len(candidates) - 1 and not no_delay:
            time.sleep(compute_human_email_delay())

    summary_sent = False
    if send_summary:
        summary_sent = send_daily_summary_email(
            profile, sent_count, sent_details, high_matches, feed_counts, errors, portal_report, harvest_report
        )

    if send_failures:
        run_status = "partial" if sent_count else "failed"
    else:
        run_status = "success" if sent_count else "no_eligible_emails"
    database.log_activity(
        "cloud_runner",
        "Daily Cloud Cycle",
        run_status,
        f"{today_ist} | sent={sent_count}, matches={len(high_matches)}, eligible_emails={len(candidates)}, errors={len(errors)}",
    )

    return {
        "sent_count": sent_count,
        "eligible_emails": len(candidates),
        "send_failures": send_failures,
        "status": run_status,
        "high_matches_found": len(high_matches),
        "feed_counts": feed_counts,
        "harvest_report": {
            "found_emails": harvest_report.get("found_emails", 0),
            "found_phones": harvest_report.get("found_phones", 0),
            "search_hits": harvest_report.get("search_hits", 0),
            "pages_fetched": harvest_report.get("pages_fetched", 0),
            "by_source": harvest_report.get("by_source", {}),
        },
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
    parser.add_argument("--once-daily", action="store_true")
    args = parser.parse_args()

    result = run_daily_cloud_cycle(
        skip_feeds=args.skip_feeds,
        skip_portals=args.skip_portals,
        no_delay=args.no_delay,
        send_summary=not args.no_summary,
        once_daily=args.once_daily,
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
