"""360 Job Search Command Center helpers: Sent/Bounce Audit, Follow-up Calls, IT Park Referrals, & Interview Prep."""

from __future__ import annotations

import imaplib
import json
import subprocess
from datetime import datetime, timedelta
from email import message_from_bytes
from email.header import decode_header
from typing import Any

from .db import Database
from .gmail_engine import check_gmail_cli_available
from .personalizer import compose_it_park_referral_message

CALL_SCRIPT_5Q = (
    "Active .NET/C# vacancy hai? Employer, exact location, salary, work mode aur interview date kya hai? "
    "Candidate se koi registration ya placement fee to nahi?"
)

IT_PARK_SECTORS = (
    "Sector 62",
    "Sector 63",
    "Sector 135",
    "Sector 142",
    "Sector 144",
    "NSEZ",
    "Greater Noida West",
)

PREP_MODULES: list[dict[str, Any]] = [
    {
        "key": "csharp_dotnet",
        "title": "C# / .NET 8 & Async Internals",
        "target_minutes": 20,
        "focus": "async/await deadlocks, Task vs ValueTask, Span<T>, LINQ deferred execution, GC & IDisposable",
        "sample_prompts": [
            "Difference between Task.Run and async I/O; why ConfigureAwait(false) matters in libraries?",
            "How does LINQ IQueryable differ from IEnumerable when hitting SQL Server via EF Core?",
        ],
    },
    {
        "key": "aspnet_webapi",
        "title": "ASP.NET Core Web API, DI & Auth",
        "target_minutes": 20,
        "focus": "Middleware pipeline, Transient/Scoped/Singleton lifetime traps, JWT + RBAC, Global Exception Handling",
        "sample_prompts": [
            "What happens if a Scoped DbContext is injected into a Singleton service?",
            "Walk through how you secured student/trainer/admin endpoints in Cliniminds LMS.",
        ],
    },
    {
        "key": "sql_ef_dapper",
        "title": "SQL Server 2022, EF Core & Dapper",
        "target_minutes": 20,
        "focus": "Clustered vs Non-Clustered Index, Execution Plan bottlenecks, N+1 fixes, EF Core vs Dapper choice",
        "sample_prompts": [
            "How did you cut stored procedure latency by 60% (5s -> 2s) on Cliniminds LMS?",
            "When do you choose Dapper stored procedures over EF Core 8 LINQ queries?",
        ],
    },
    {
        "key": "project_defense_lms_erp",
        "title": "Cliniminds LMS & FASPI ERP Project Defense",
        "target_minutes": 25,
        "focus": "Architecture, 1,000+ users scale, INR 50L+ fee workflow, WinForms/DevExpress XtraReports, AI usage honesty",
        "sample_prompts": [
            "Explain Cliniminds LMS architecture end-to-end (APIs, schema, Azure CI/CD zero-downtime release).",
            "Explain a concrete module where you built/verified business logic vs how you used AI coding tools safely.",
        ],
    },
]

_SEED_IT_PARK_COMPANIES: list[tuple[str, str, str]] = [
    ("Sector 62", "Coforge Limited (Greater Noida / Sector 62)", "Engineering / Talent Acquisition"),
    ("Sector 63", "HCLTech Noida Hiring Team", "Tech Lead / .NET Panel"),
    ("Sector 135", "Tech Mahindra Noida (Sector 135)", ".NET Core Delivery Manager"),
    ("Sector 142", "Birlasoft / KPIT Noida (Sector 142)", "Enterprise .NET Hiring Team"),
    ("Sector 144", "Infosys / Nagarro NCR (Sector 144 Corridor)", "Backend .NET / Azure Team"),
    ("NSEZ", "NTT DATA / NSEZ Noida Engineering", "Application Engineering Team"),
    ("Greater Noida West", "Tenet / NCR Product & ERP Teams", ".NET & SQL Server Team"),
]


def seed_daily_followups(db: Database, target_count: int = 5) -> int:
    """Ensure at least daily target follow-up items exist from contacted agencies/HR emails."""
    existing = db.list_followups(limit=50)
    existing_keys = {
        (f.get("email") or "").lower() or (f.get("company") or "").lower()
        for f in existing
    }
    added = 0
    for em in db.list_emails(limit=80):
        if len(existing) + added >= max(target_count, 5) * 2:
            break
        if em.get("status") not in ("sent", "pending_review", "approved"):
            continue
        addr = (em.get("recipient_email") or "").strip().lower()
        comp = (em.get("company") or "").strip()
        if not addr or addr in existing_keys or comp.lower() in existing_keys:
            continue
        db.add_or_update_followup(
            {
                "company": comp or addr.split("@")[1],
                "contact_name": em.get("recipient_name") or "",
                "phone": em.get("hr_phone") or "",
                "email": addr,
                "source": "gmail_outreach" if em.get("status") == "sent" else "queued_hr",
                "call_status": "pending",
                "notes": f"Role: {em.get('role_title') or '.NET Developer'}",
            }
        )
        existing_keys.add(addr)
        added += 1
    return added


def seed_it_park_referrals(db: Database, profile: dict[str, Any] | None = None) -> int:
    """Seed tailored non-repetitive Noida IT Park outreach drafts if queue is sparse."""
    prof = profile or db.get_profile()
    existing = db.list_referrals(limit=60)
    existing_companies = {r["company"].lower() for r in existing}
    added = 0
    for sector, company, contact_role in _SEED_IT_PARK_COMPANIES:
        if company.lower() in existing_companies:
            continue
        note = compose_it_park_referral_message(
            prof,
            company=company,
            sector=sector,
            role_title=".NET / ASP.NET Core Developer",
        )
        db.add_referral_target(
            {
                "sector": sector,
                "company": company,
                "contact_name": contact_role,
                "role_title": ".NET / ASP.NET Core Developer",
                "custom_note": note,
                "status": "draft",
            }
        )
        added += 1
    return added


def _run_gmail_readonly_json(query: str, max_items: int = 20) -> tuple[bool, list[dict[str, Any]]]:
    """Run `gmail readonly search --json` safely, returning parsed entries."""
    if not check_gmail_cli_available():
        return False, []
    try:
        proc = subprocess.run(
            ["gmail", "readonly", "search", query, "--max", str(max_items), "--json"],
            capture_output=True,
            text=True,
            timeout=25,
        )
        if proc.returncode != 0:
            return False, []
        data = json.loads(proc.stdout or "[]")
        return True, data if isinstance(data, list) else []
    except Exception:
        return False, []


def _decode_mime_header(raw: str) -> str:
    """Decode RFC 2047 email headers cleanly into readable strings."""
    if not raw:
        return ""
    parts: list[str] = []
    for chunk, charset in decode_header(raw):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return "".join(parts).strip()


def _audit_via_imap(db: Database) -> dict[str, Any]:
    """Fallback live Sent/Bounce/Reply audit over Gmail IMAP when Gmail plugin CLI is absent."""
    profile = db.get_profile()
    user = (profile.get("email") or "").strip()
    app_pass = (profile.get("gmail_app_password") or "").replace(" ", "").strip()
    if not user or not app_pass:
        return {"ok": False}

    since_7d = (datetime.now() - timedelta(days=7)).strftime("%d-%b-%Y")
    since_2d = (datetime.now() - timedelta(days=2)).strftime("%d-%b-%Y")
    sent_count = 0
    bounce_snippets: list[str] = []
    urgent_replies: list[dict[str, str]] = []

    try:
        with imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=15) as imap:
            imap.login(user, app_pass)

            # 1. Count Sent emails in last 7 days
            for sent_box in ('"[Gmail]/Sent Mail"', '"[Google Mail]/Sent Mail"', "Sent"):
                st, _ = imap.select(sent_box, readonly=True)
                if st == "OK":
                    typ, data = imap.search(None, "SINCE", since_7d)
                    if typ == "OK" and data and data[0]:
                        sent_count = len(data[0].split())
                    break

            # 2. Check INBOX for delivery failures & recent recruiter replies
            if imap.select("INBOX", readonly=True)[0] == "OK":
                typ_b, data_b = imap.search(None, "SINCE", since_7d, "FROM", "mailer-daemon")
                if typ_b == "OK" and data_b and data_b[0]:
                    for msg_num in data_b[0].split()[-15:]:
                        ftyp, fdata = imap.fetch(msg_num, "(BODY.PEEK[HEADER.FIELDS (SUBJECT FROM DATE)] BODY.PEEK[TEXT]<0.1500>)")
                        if ftyp == "OK" and fdata:
                            raw_hdr = b"\n".join(p[1] for p in fdata if isinstance(p, tuple))
                            msg_obj = message_from_bytes(raw_hdr)
                            subj = _decode_mime_header(msg_obj.get("Subject", ""))
                            body_preview = raw_hdr.decode("utf-8", errors="ignore")[:900].replace("\r", " ").replace("\n", " ")
                            bounce_snippets.append(f"{subj}: {body_preview[:300]}")

                typ_r, data_r = imap.search(None, "SINCE", since_2d)
                if typ_r == "OK" and data_r and data_r[0]:
                    for msg_num in data_r[0].split()[-25:]:
                        ftyp, fdata = imap.fetch(msg_num, "(BODY.PEEK[HEADER.FIELDS (SUBJECT FROM DATE)])")
                        if ftyp != "OK" or not fdata or not isinstance(fdata[0], tuple):
                            continue
                        hdr = message_from_bytes(fdata[0][1])
                        frm = _decode_mime_header(hdr.get("From", ""))
                        subj = _decode_mime_header(hdr.get("Subject", ""))
                        frm_low = frm.lower()
                        subj_low = subj.lower()
                        if user.lower() in frm_low or any(skip in frm_low for skip in ("mailer-daemon", "postmaster", "noreply", "no-reply", "donotreply", "naukri.com", "hostadvice", "tcsion")):
                            continue
                        if any(k in subj_low for k in ("re:", "interview", "shortlist", "vacancy", "opening", "dotnet", ".net", "interest", "resume")):
                            urgent_replies.append(
                                {
                                    "id": msg_num.decode(errors="ignore"),
                                    "from": frm[:120],
                                    "subject": subj[:140],
                                    "date": _decode_mime_header(hdr.get("Date", "")),
                                }
                            )
        return {
            "ok": True,
            "source": "gmail_imap",
            "sent_count": sent_count,
            "bounce_snippets": bounce_snippets,
            "urgent_replies": urgent_replies,
        }
    except Exception:
        return {"ok": False}


def audit_sent_and_replies(db: Database) -> dict[str, Any]:
    """Verify real Sent emails, detect delivery bounces, and flag same-day recruiter replies."""
    ok_sent, sent_items = _run_gmail_readonly_json("in:sent newer_than:7d", max_items=50)
    ok_bounce, bounce_items = _run_gmail_readonly_json(
        'from:(mailer-daemon OR postmaster) ("undelivered" OR "failed" OR "address not found" OR "bounced") newer_than:7d',
        max_items=20,
    )
    ok_replies, reply_items = _run_gmail_readonly_json(
        "in:inbox -from:me (re: OR interview OR shortlist OR hr OR hiring OR dotnet OR developer) newer_than:2d",
        max_items=15,
    )

    audit_source = "gmail_cli" if ok_sent else "db_only"
    live_sent_count = len(sent_items) if ok_sent else 0
    urgent_replies: list[dict[str, str]] = []
    bounced_snippets = [
        f"{b.get('subject', '')} {b.get('snippet', '')}"[:240]
        for b in bounce_items
    ]

    if ok_replies:
        for item in reply_items:
            subj = str(item.get("subject") or "")
            frm = str(item.get("from") or "")
            if any(skip in frm.lower() for skip in ("mailer-daemon", "noreply", "donotreply", "naukri.com")):
                continue
            urgent_replies.append(
                {
                    "id": str(item.get("id") or ""),
                    "from": frm[:120],
                    "subject": subj[:140],
                    "date": str(item.get("date") or ""),
                }
            )
    elif not ok_sent:
        imap_res = _audit_via_imap(db)
        if imap_res.get("ok"):
            ok_sent = True
            ok_bounce = True
            audit_source = "gmail_imap"
            live_sent_count = int(imap_res.get("sent_count") or 0)
            bounced_snippets = list(imap_res.get("bounce_snippets") or [])
            urgent_replies = list(imap_res.get("urgent_replies") or [])

    bounced_count = 0
    if bounced_snippets:
        joined = "\n".join(bounced_snippets).lower()
        for em in db.list_emails(limit=150):
            addr = (em.get("recipient_email") or "").lower()
            if addr and addr in joined and em.get("status") == "sent":
                db.update_email(int(em["id"]), {"status": "failed", "error_msg": "Detected delivery bounce in Gmail"})
                bounced_count += 1

    db_metrics = db.get_360_honest_metrics()
    return {
        "live_gmail_checked": ok_sent,
        "audit_source": audit_source,
        "gmail_sent_7d_count": live_sent_count if ok_sent else db_metrics["emails_sent_total"],
        "db_sent_total": db_metrics["emails_sent_total"],
        "db_sent_with_resume": db_metrics["emails_with_resume_total"],
        "bounced_detected": len(bounced_snippets) if ok_bounce else db_metrics["emails_failed_bounced"],
        "bounced_updated_in_db": bounced_count,
        "bounced_samples": bounced_snippets[:6],
        "urgent_replies_count": len(urgent_replies),
        "urgent_replies": urgent_replies[:8],
        "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def build_360_snapshot(db: Database) -> dict[str, Any]:
    """Assemble full 360 Command Center payload for dashboard rendering."""
    seed_daily_followups(db)
    seed_it_park_referrals(db)
    metrics = db.get_360_honest_metrics()
    prep_rows = {r["module_key"]: r for r in db.get_today_prep_progress()}
    prep_modules = []
    for mod in PREP_MODULES:
        saved = prep_rows.get(mod["key"], {})
        prep_modules.append(
            {
                **mod,
                "minutes_done": int(saved.get("minutes_done") or 0),
                "completed": bool(saved.get("completed")),
                "notes": str(saved.get("notes") or ""),
            }
        )
    tracker_jobs = [
        j for j in db.list_jobs(limit=150)
        if j.get("status") in ("applied", "needs_human", "discovered", "queued")
    ][:60]
    return {
        "metrics": metrics,
        "call_script": CALL_SCRIPT_5Q,
        "it_park_sectors": list(IT_PARK_SECTORS),
        "followups": db.list_followups(limit=25),
        "referrals": db.list_referrals(limit=30),
        "prep_modules": prep_modules,
        "tracker_jobs": tracker_jobs,
    }
