"""Daily Gmail job application engine supporting Antigravity Gmail CLI and Gmail SMTP."""

from __future__ import annotations

import mimetypes
import os
import random
import shutil
import smtplib
import subprocess
import tempfile
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from .config import EMAIL_DELAY_RANGE, RESUMES_DIR
from .db import Database, now_local_str
from .personalizer import compose_followup_email, compose_human_email


def check_gmail_cli_available() -> bool:
    """Return True if the Antigravity Gmail plugin CLI is available on PATH."""
    return shutil.which("gmail") is not None


def _send_via_gmail_cli(
    recipient: str,
    subject: str,
    body: str,
    attachment_path: str = "",
    draft_only: bool = False,
) -> tuple[bool, str, str]:
    """Send or draft an email using the installed Antigravity `gmail` CLI."""
    if not check_gmail_cli_available():
        return False, "gmail_cli", "Gmail plugin CLI is not available in this shell."

    temp_path = ""
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".txt", encoding="utf-8", delete=False
        ) as tf:
            tf.write(body)
            temp_path = tf.name

        # Windows cmd shim treats % specially in inline args
        safe_subject = subject.replace("%", "%%").replace('"', "'")
        if draft_only:
            cmd = [
                "gmail",
                "mutate",
                "create-draft",
                "--to",
                recipient,
                "--subject",
                safe_subject,
                "--body-file",
                temp_path,
            ]
            if attachment_path and Path(attachment_path).is_file():
                cmd.extend(["--file", attachment_path])
        elif attachment_path and Path(attachment_path).is_file():
            cmd = [
                "gmail",
                "mutate",
                "send-with-attachment",
                "--to",
                recipient,
                "--subject",
                safe_subject,
                "--body-file",
                temp_path,
                "--file",
                attachment_path,
            ]
        else:
            cmd = [
                "gmail",
                "mutate",
                "send",
                "--to",
                recipient,
                "--subject",
                safe_subject,
                "--body-file",
                temp_path,
            ]

        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
        if proc.returncode == 0:
            method = "gmail_cli_draft" if draft_only else "gmail_cli"
            return True, method, proc.stdout.strip() or "OK"
        err = (proc.stderr or proc.stdout or "").strip()
        return False, "gmail_cli", err
    except Exception as exc:
        return False, "gmail_cli", str(exc)
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass


def _send_via_smtp(
    sender_email: str,
    app_password: str,
    recipient: str,
    subject: str,
    body: str,
    attachment_path: str = "",
) -> tuple[bool, str, str]:
    """Send an email directly via Gmail SMTP SSL using a Gmail App Password."""
    if not sender_email or not app_password:
        return False, "smtp", "Sender Gmail or App Password is missing."

    msg = EmailMessage()
    msg["From"] = sender_email
    msg["To"] = recipient
    msg["Subject"] = subject
    msg.set_content(body)

    if attachment_path and Path(attachment_path).is_file():
        file_path = Path(attachment_path)
        ctype, _ = mimetypes.guess_type(str(file_path))
        maintype, subtype = (ctype or "application/pdf").split("/", 1)
        msg.add_attachment(
            file_path.read_bytes(),
            maintype=maintype,
            subtype=subtype,
            filename=file_path.name,
        )

    cleaned_password = app_password.replace(" ", "").strip()
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as smtp:
            smtp.login(sender_email.strip(), cleaned_password)
            smtp.send_message(msg)
        return True, "smtp", "Sent via Gmail SMTP"
    except Exception as exc:
        return False, "smtp", str(exc)


def build_gmail_compose_url(recipient: str, subject: str, body: str) -> str:
    """Build a direct Gmail web compose fallback URL."""
    from urllib.parse import quote

    return (
        "https://mail.google.com/mail/?view=cm&fs=1"
        f"&to={quote(recipient)}"
        f"&su={quote(subject)}"
        f"&body={quote(body)}"
    )


def dispatch_single_email(
    db: Database,
    email_id: int,
    draft_only: bool = False,
) -> dict[str, Any]:
    """Send or draft a single queued email respecting daily limits and profile settings."""
    item = db.get_email(email_id)
    if not item:
        return {"ok": False, "error": "Email item not found"}

    usage = db.get_daily_usage()
    if usage["gmail"]["remaining"] <= 1:
        return {
            "ok": False,
            "error": f"Daily Gmail limit reached (target {max(0, usage['gmail']['limit'] - 1)} of {usage['gmail']['limit']}/day).",
        }

    is_followup = str(item.get("subject") or "").lower().startswith("re:")
    if not is_followup and db.is_company_or_hr_on_cooldown(
        company=item.get("company", ""),
        recipient_email=item.get("recipient_email", ""),
        days=30,
    ):
        db.update_email(email_id, {"status": "skipped", "error_msg": "30-day company/HR cooldown active"})
        return {"ok": False, "skipped": True, "error": "30-day company/HR cooldown active"}

    profile = db.get_profile()
    mode = (profile.get("gmail_mode") or "auto").lower()
    sender_email = (profile.get("email") or "").strip()
    app_password = (profile.get("gmail_app_password") or "").strip()
    attachment = (item.get("attachment_path") or profile.get("resume_path") or "").strip()
    if attachment and not Path(attachment).is_file():
        alt = RESUMES_DIR / Path(attachment).name
        if alt.is_file():
            attachment = str(alt)
    elif not attachment and (profile.get("resume_name") or "").strip():
        alt = RESUMES_DIR / Path(str(profile["resume_name"])).name
        if alt.is_file():
            attachment = str(alt)

    if not attachment or not Path(attachment).is_file():
        err = "Resume PDF is required before sending Gmail applications. Please upload your Resume in Profile & Resume."
        db.update_email(email_id, {"status": "failed", "error_msg": err})
        return {"ok": False, "error": err}

    ok = False
    method = ""
    detail = ""

    if mode == "smtp" or (mode == "auto" and sender_email and app_password):
        ok, method, detail = _send_via_smtp(
            sender_email,
            app_password,
            item["recipient_email"],
            item["subject"],
            item["body"],
            attachment,
        )
    if not ok and mode in ("auto", "cli"):
        ok, method, detail = _send_via_gmail_cli(
            item["recipient_email"],
            item["subject"],
            item["body"],
            attachment,
            draft_only=draft_only,
        )
        # Fallback to Gmail draft if unattended mode blocks immediate send
        if not ok and not draft_only and "AGY_UNATTENDED" in detail:
            ok, method, detail = _send_via_gmail_cli(
                item["recipient_email"],
                item["subject"],
                item["body"],
                attachment,
                draft_only=True,
            )

    if ok:
        new_status = "drafted" if "draft" in method else "sent"
        db.update_email(
            email_id,
            {
                "status": new_status,
                "send_method": method,
                "error_msg": "",
                "sent_at": now_local_str(),
                "attachment_path": attachment,
            },
        )
        if item.get("job_id"):
            db.update_job_status(int(item["job_id"]), "applied", f"Applied via {method}")
        db.log_activity(
            "gmail",
            f"{'Drafted' if new_status == 'drafted' else 'Sent'} to {item['recipient_email']}",
            "success",
            detail,
        )
        return {"ok": True, "status": new_status, "method": method, "detail": detail}

    db.update_email(email_id, {"status": "failed", "error_msg": detail})
    db.log_activity("gmail", f"Failed {item['recipient_email']}", "error", detail)
    return {
        "ok": False,
        "error": detail,
        "compose_url": build_gmail_compose_url(
            item["recipient_email"], item["subject"], item["body"]
        ),
    }


def compute_human_email_delay() -> float:
    """Return randomized delay in seconds between human-paced email sends."""
    return random.uniform(*EMAIL_DELAY_RANGE)


def queue_due_followups(db: Database, days_wait: int = 4, max_followups: int = 3) -> int:
    """Queue polite 4-day follow-up emails for past applications with no follow-up yet."""
    profile = db.get_profile()
    due = db.list_followup_candidates(days_wait=days_wait, limit=max_followups)
    queued = 0
    for orig in due:
        subj, body = compose_followup_email(
            profile,
            recipient_name=orig.get("recipient_name", ""),
            company=orig.get("company", ""),
            role_title=orig.get("role_title", ""),
            original_subject=orig.get("subject", ""),
        )
        db.add_email_item(
            {
                "job_id": orig.get("job_id"),
                "recipient_email": orig["recipient_email"],
                "recipient_name": orig.get("recipient_name", ""),
                "hr_phone": orig.get("hr_phone", ""),
                "company": orig.get("company", ""),
                "role_title": orig.get("role_title", ""),
                "subject": subj,
                "body": body,
                "attachment_path": profile.get("resume_path") or orig.get("attachment_path") or "",
                "status": "approved",
                "send_method": "followup_pending",
            },
            allow_duplicate=True,
        )
        queued += 1
    if queued:
        db.log_activity("gmail", "Queued 4-day follow-ups", "info", f"{queued} follow-up email(s) prepared")
    return queued


def prepare_daily_email_candidates(
    db: Database,
    profile: dict[str, Any],
    high_matches: list[dict[str, Any]],
    remaining: int,
) -> list[dict[str, Any]]:
    """Return up to the supplied Gmail target of approved candidates, promoting high-match leads safely."""
    if remaining <= 0:
        return []
    min_score = int(profile.get("min_naukri_match_score") or 60)
    approved_now = [e for e in db.list_emails(limit=80) if e["status"] == "approved"]

    if len(approved_now) < remaining:
        for item in high_matches:
            if len(approved_now) >= remaining:
                break
            hm_email = (item.get("hr_email") or "").strip()
            if not hm_email:
                continue
            if db.is_company_or_hr_on_cooldown(company=item.get("company", ""), recipient_email=hm_email, days=30):
                continue
            subj, body = compose_human_email(
                profile,
                recipient_name="",
                company=item.get("company", ""),
                role_title=item.get("title", ""),
                matched_skills=[],
            )
            eid = db.add_email_item(
                {
                    "recipient_email": hm_email,
                    "company": item.get("company", ""),
                    "role_title": item.get("title", ""),
                    "subject": subj,
                    "body": body,
                    "attachment_path": profile.get("resume_path", ""),
                    "status": "approved",
                }
            )
            if eid:
                approved_now.append({"id": eid, "status": "approved"})

        jobs_by_id = {int(j["id"]): j for j in db.list_jobs(limit=250)}
        for e in db.list_emails(limit=100):
            if len(approved_now) >= remaining:
                break
            if e["status"] == "pending_review" and e.get("recipient_email"):
                linked_score = int((jobs_by_id.get(int(e.get("job_id") or 0)) or {}).get("match_score") or 0)
                if linked_score >= min_score and not db.is_company_or_hr_on_cooldown(
                    company=e.get("company", ""), recipient_email=e["recipient_email"], days=30
                ):
                    db.update_email(int(e["id"]), {"status": "approved"})
                    approved_now.append(e)

    return [e for e in db.list_emails(limit=80) if e["status"] == "approved"][:remaining]
