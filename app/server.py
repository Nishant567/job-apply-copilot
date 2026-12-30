"""Local HTTP API and static web dashboard server for Job Apply Copilot."""

from __future__ import annotations

import base64
import hmac
import json
import mimetypes
import os
import re
import threading
import time
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .config import DATA_DIR, DEFAULT_HOST, DEFAULT_PORT, RESUMES_DIR, WEB_DIR, ensure_directories
from .command_360 import audit_sent_and_replies, build_360_snapshot, seed_daily_followups, seed_it_park_referrals
from .contact_harvester import HARVEST_SOURCES, harvest_public_web_contacts, harvest_via_google_browser
from .db import Database
from .gmail_engine import (
    check_gmail_cli_available,
    compute_human_email_delay,
    dispatch_single_email,
)
from .human_browser import (
    LOGIN_PORTAL_TARGETS,
    BrowserWorker,
    get_saved_portal_logins,
    run_portal_login_session,
    verify_portal_logins,
)
from .linkedin_engine import (
    run_linkedin_daily_batch,
    search_linkedin_hiring_posts,
    search_linkedin_people,
    send_single_linkedin_outreach,
)
from .naukri_engine import (
    apply_single_job,
    extract_contacts_from_url,
    run_naukri_daily_batch,
    search_naukri_jobs,
)
from .platforms_engine import (
    PLATFORM_SPECS,
    apply_platform_job,
    run_multiplatform_daily_batch,
    search_all_platforms,
    search_platform_jobs,
)
from .personalizer import (
    compose_human_email,
    compose_it_park_referral_message,
    compose_linkedin_outreach,
    compute_job_match,
    extract_hr_emails,
    extract_hr_phones,
    parse_skills,
)
from .scheduler import DailyCloudScheduler


class AppState:
    """Shared application services."""

    def __init__(
        self,
        db: Database | None = None,
        worker: BrowserWorker | None = None,
        access_pin: str | None = None,
    ) -> None:
        ensure_directories()
        self.db = db or Database()
        self.worker = worker or BrowserWorker()
        self.scheduler = DailyCloudScheduler(self.db, self.worker)
        self.access_pin = (
            access_pin if access_pin is not None else os.environ.get("COPILOT_ACCESS_PIN", "")
        ).strip()
        self.email_batch_lock = threading.Lock()
        self.email_batch_status: dict[str, Any] = {
            "running": False,
            "done": 0,
            "total": 0,
            "message": "",
            "stop_requested": False,
        }


def _safe_filename(name: str) -> str:
    base = Path(name or "resume.pdf").name
    return re.sub(r"[^A-Za-z0-9._-]+", "_", base) or "resume.pdf"


def create_handler(state: AppState):
    """Build a request handler class bound to shared AppState."""

    class CopilotHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            # Keep console output clean during normal polling
            return

        def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            body = self.rfile.read(length)
            return json.loads(body.decode("utf-8"))

        def _serve_static(self, rel_path: str) -> None:
            target = (WEB_DIR / rel_path.lstrip("/")).resolve()
            if not str(target).startswith(str(WEB_DIR.resolve())) or not target.is_file():
                self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
                return
            mime, _ = mimetypes.guess_type(str(target))
            data = target.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", f"{mime or 'application/octet-stream'}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _is_authorized(self) -> bool:
            if not state.access_pin:
                return True
            header_pin = (self.headers.get("X-Copilot-Pin") or "").strip()
            if header_pin and hmac.compare_digest(header_pin, state.access_pin):
                return True
            raw_cookie = self.headers.get("Cookie") or ""
            if raw_cookie:
                c = SimpleCookie()
                c.load(raw_cookie)
                if "copilot_pin" in c:
                    cookie_pin = c["copilot_pin"].value.strip()
                    if hmac.compare_digest(cookie_pin, state.access_pin):
                        return True
            return False

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/" or path == "/index.html":
                return self._serve_static("index.html")
            if path in ("/styles.css", "/app.js"):
                return self._serve_static(path)
            if path == "/api/auth-status":
                return self._send_json({"pin_required": bool(state.access_pin)})
            if path == "/api/auth-check":
                if self._is_authorized():
                    return self._send_json({"ok": True})
                return self._send_json({"ok": False}, HTTPStatus.UNAUTHORIZED)

            if not self._is_authorized():
                return self._send_json({"error": "PIN required", "pin_required": True}, HTTPStatus.UNAUTHORIZED)

            if path == "/api/bootstrap":
                return self._send_json(
                    {
                        "profile": state.db.get_profile(),
                        "usage": state.db.get_daily_usage(),
                        "worker": state.worker.get_status(),
                        "scheduler": state.scheduler.get_status(),
                        "is_cloud_container": bool(os.environ.get("DISPLAY") and os.environ.get("ENABLE_CLOUD_SCHEDULER")),
                        "email_batch": dict(state.email_batch_status),
                        "gmail_cli_available": check_gmail_cli_available(),
                        "login_statuses": get_saved_portal_logins(db=state.db),
                        "jobs": state.db.list_jobs(limit=250),
                        "emails": state.db.list_emails(limit=150),
                        "linkedin_contacts": state.db.list_linkedin_contacts(limit=150),
                        "missing_questions": state.db.list_missing_questions(unresolved_only=True, limit=40),
                        "snapshot_360": build_360_snapshot(state.db),
                        "session_alerts": [
                            lg for lg in state.db.list_logs(limit=40)
                            if lg.get("channel") == "session_alert"
                        ][:8],
                        "logs": state.db.list_logs(limit=60),
                    }
                )

            if path == "/api/status":
                return self._send_json(
                    {
                        "usage": state.db.get_daily_usage(),
                        "worker": state.worker.get_status(),
                        "scheduler": state.scheduler.get_status(),
                        "email_batch": dict(state.email_batch_status),
                        "login_statuses": get_saved_portal_logins(db=state.db),
                        "metrics_360": state.db.get_360_honest_metrics(),
                        "session_alerts": [
                            lg for lg in state.db.list_logs(limit=40)
                            if lg.get("channel") == "session_alert"
                        ][:6],
                        "missing_questions": state.db.list_missing_questions(unresolved_only=True, limit=40),
                        "missing_questions_count": len(state.db.list_missing_questions(unresolved_only=True, limit=40)),
                    }
                )

            if path == "/api/360/snapshot":
                return self._send_json({"ok": True, **build_360_snapshot(state.db)})

            if path == "/api/missing-questions":
                return self._send_json(
                    {"ok": True, "questions": state.db.list_missing_questions(unresolved_only=True, limit=50)}
                )

            return self._send_json({"error": "Unknown route"}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                data = self._read_json()
            except Exception as exc:
                return self._send_json({"error": f"Invalid JSON: {exc}"}, HTTPStatus.BAD_REQUEST)

            if path == "/api/jobs/archive-stale":
                archived = state.db.archive_stale_jobs(days=int(data.get("days", 21)))
                return self._send_json({"ok": True, "archived": archived})

            if path == "/api/360/audit-sent":
                audit = audit_sent_and_replies(state.db)
                return self._send_json({"ok": True, "audit": audit, "snapshot": build_360_snapshot(state.db)})

            if path == "/api/360/followup":
                if data.get("seed_only"):
                    added = seed_daily_followups(state.db)
                    return self._send_json({"ok": True, "added": added, "snapshot": build_360_snapshot(state.db)})
                fid = data.get("id")
                if fid is not None:
                    state.db.update_followup_call(int(fid), data)
                else:
                    fid = state.db.add_or_update_followup(data)
                return self._send_json({"ok": True, "id": fid, "snapshot": build_360_snapshot(state.db)})

            if path == "/api/360/referral":
                if data.get("seed_only"):
                    added = seed_it_park_referrals(state.db, state.db.get_profile())
                    return self._send_json({"ok": True, "added": added, "snapshot": build_360_snapshot(state.db)})
                rid = data.get("id")
                if rid is not None:
                    state.db.update_referral(int(rid), data)
                else:
                    profile = state.db.get_profile()
                    if not (data.get("custom_note") or "").strip():
                        data["custom_note"] = compose_it_park_referral_message(
                            profile,
                            company=str(data.get("company") or ""),
                            sector=str(data.get("sector") or "Sector 62"),
                            contact_name=str(data.get("contact_name") or ""),
                            role_title=str(data.get("role_title") or ".NET / ASP.NET Core Developer"),
                        )
                    rid = state.db.add_referral_target(data)
                return self._send_json({"ok": True, "id": rid, "snapshot": build_360_snapshot(state.db)})

            if path == "/api/360/prep":
                module_key = str(data.get("module_key") or "").strip()
                if not module_key:
                    return self._send_json({"ok": False, "error": "module_key is required"}, HTTPStatus.BAD_REQUEST)
                state.db.save_prep_progress(
                    module_key=module_key,
                    minutes_done=int(data.get("minutes_done") or 0),
                    completed=bool(data.get("completed", False)),
                    notes=str(data.get("notes") or ""),
                )
                return self._send_json({"ok": True, "snapshot": build_360_snapshot(state.db)})

            if path == "/api/autopilot/run":
                if state.worker.get_status().get("state") in ("running", "waiting_human"):
                    return self._send_json(
                        {"ok": False, "error": "A browser task is currently active. Stop or resume it first."},
                        HTTPStatus.CONFLICT,
                    )
                started = state.scheduler.run_full_autopilot_async()
                if not started:
                    return self._send_json({"ok": False, "error": "Full Autopilot cycle is already running."}, HTTPStatus.CONFLICT)
                return self._send_json({"ok": True})

            if path == "/api/verify-pin":
                pin = str(data.get("pin") or "").strip()
                if not state.access_pin or hmac.compare_digest(pin, state.access_pin):
                    raw = json.dumps({"ok": True}).encode("utf-8")
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw)))
                    if state.access_pin:
                        self.send_header("Set-Cookie", f"copilot_pin={pin}; Path=/; HttpOnly; SameSite=Lax")
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                return self._send_json({"ok": False, "error": "Incorrect PIN"}, HTTPStatus.UNAUTHORIZED)

            if not self._is_authorized():
                return self._send_json({"error": "PIN required", "pin_required": True}, HTTPStatus.UNAUTHORIZED)

            if path == "/api/profile":
                updated = state.db.update_profile(data)
                state.db.log_activity("profile", "Updated job profile", "success", updated.get("target_role", ""))
                return self._send_json({"ok": True, "profile": updated, "usage": state.db.get_daily_usage()})

            if path == "/api/resume":
                filename = _safe_filename(data.get("filename", "resume.pdf"))
                b64 = data.get("content_base64", "")
                if "," in b64:
                    b64 = b64.split(",", 1)[1]
                try:
                    raw = base64.b64decode(b64)
                except Exception as exc:
                    return self._send_json({"error": f"Invalid file encoding: {exc}"}, HTTPStatus.BAD_REQUEST)
                dest = RESUMES_DIR / filename
                dest.write_bytes(raw)
                updated = state.db.update_profile({"resume_path": str(dest), "resume_name": filename})
                state.db.log_activity("profile", "Uploaded resume", "success", filename)
                return self._send_json({"ok": True, "profile": updated})

            if path == "/api/browser/login":
                platform = (data.get("platform") or "batch1").strip().lower()
                target_map = {t["key"]: t for t in LOGIN_PORTAL_TARGETS}
                if platform in target_map:
                    chosen = [target_map[platform]]
                elif platform in ("batch1", "priority", "core"):
                    chosen = [t for t in LOGIN_PORTAL_TARGETS if t["group"] == "batch1"]
                elif platform in ("batch2", "batch3", "batch4", "batch5"):
                    chosen = [t for t in LOGIN_PORTAL_TARGETS if t["group"] == platform]
                elif platform in ("missing", "unlogged"):
                    unlogged_keys = {s["key"] for s in get_saved_portal_logins(db=state.db) if not s.get("logged_in")}
                    chosen = [t for t in LOGIN_PORTAL_TARGETS if t["key"] in unlogged_keys][:5] or [
                        t for t in LOGIN_PORTAL_TARGETS if t["group"] == "batch1"
                    ]
                elif platform == "all":
                    chosen = list(LOGIN_PORTAL_TARGETS)
                else:
                    chosen = [t for t in LOGIN_PORTAL_TARGETS if t["group"] in ("batch1", "batch2")]

                tab_pairs = [(t["label"], t["login_url"]) for t in chosen]
                add_fn = getattr(state.worker, "add_login_tabs_if_active", None)
                if callable(add_fn) and add_fn(tab_pairs):
                    return self._send_json({"ok": True, "added_tabs": len(tab_pairs)})

                def _open_login_tabs(page, worker):
                    profile = state.db.get_profile()
                    return run_portal_login_session(
                        page,
                        worker,
                        state.db,
                        chosen,
                        user_email=str(profile.get("email") or ""),
                    )

                accepted = state.worker.submit("Account Login Session", _open_login_tabs)
                if not accepted:
                    return self._send_json({"ok": False, "error": "Another browser task is already active. Click Resume or Stop at the top first."}, HTTPStatus.CONFLICT)
                return self._send_json({"ok": True})

            if path == "/api/browser/verify-logins":
                raw_platforms = data.get("platforms")
                keys = [str(p).strip().lower() for p in raw_platforms] if isinstance(raw_platforms, list) and raw_platforms else None
                accepted = state.worker.submit(
                    "Verify Real Portal Logins",
                    lambda page, worker: verify_portal_logins(page, worker, state.db, portal_keys=keys),
                )
                if not accepted:
                    return self._send_json({"ok": False, "error": "Another browser task is already active."}, HTTPStatus.CONFLICT)
                return self._send_json({"ok": True})

            if path == "/api/cloud/export-session":
                try:
                    b64 = state.worker.export_storage_state_b64()
                    return self._send_json({"ok": True, "session_b64": b64})
                except Exception as exc:
                    return self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)

            if path == "/api/cloud/import-session":
                b64 = (data.get("session_b64") or "").strip()
                if not b64:
                    return self._send_json({"ok": False, "error": "Please paste your CLOUD_SESSION_B64 text."}, HTTPStatus.BAD_REQUEST)
                try:
                    imported = state.worker.import_storage_state_b64(b64)
                    return self._send_json({"ok": True, "imported_cookies": imported, "login_statuses": get_saved_portal_logins(db=state.db)})
                except Exception as exc:
                    return self._send_json({"ok": False, "error": f"Invalid session data: {exc}"}, HTTPStatus.BAD_REQUEST)

            if path == "/api/browser/resume":
                state.worker.resume_from_human()
                return self._send_json({"ok": True})

            if path == "/api/browser/stop":
                state.worker.request_stop()
                return self._send_json({"ok": True})

            if path == "/api/naukri/search":
                max_jobs = max(5, min(40, int(data.get("max_jobs", 20))))
                accepted = state.worker.submit(
                    "Naukri Job Search",
                    lambda page, worker: search_naukri_jobs(page, worker, state.db, max_jobs=max_jobs),
                )
                if not accepted:
                    return self._send_json({"ok": False, "error": "Browser task already running."}, HTTPStatus.CONFLICT)
                return self._send_json({"ok": True})

            if path == "/api/naukri/apply" or path == "/api/portals/apply":
                job_id = data.get("job_id")
                job_ids = data.get("job_ids")
                platforms = data.get("platforms")
                if job_id is not None:
                    accepted = state.worker.submit(
                        f"Apply Job #{job_id}",
                        lambda page, worker: apply_platform_job(page, worker, state.db, int(job_id)),
                    )
                elif platforms or path == "/api/portals/apply":
                    accepted = state.worker.submit(
                        "Multi-Platform High-Match Apply",
                        lambda page, worker: run_multiplatform_daily_batch(page, worker, state.db, platforms=platforms),
                    )
                else:
                    accepted = state.worker.submit(
                        "Daily Naukri Apply Batch",
                        lambda page, worker: run_naukri_daily_batch(page, worker, state.db, job_ids=job_ids),
                    )
                if not accepted:
                    return self._send_json({"ok": False, "error": "Browser task already running."}, HTTPStatus.CONFLICT)
                return self._send_json({"ok": True})

            if path == "/api/portals/search":
                platform = (data.get("platform") or "all").strip().lower()
                max_jobs = max(5, min(30, int(data.get("max_jobs", 12))))
                if platform == "all":
                    accepted = state.worker.submit(
                        "All Portals Job Search",
                        lambda page, worker: search_all_platforms(page, worker, state.db, max_per_platform=max_jobs),
                    )
                else:
                    accepted = state.worker.submit(
                        f"{platform.title()} Job Search",
                        lambda page, worker: search_platform_jobs(page, worker, state.db, platform, max_jobs=max_jobs),
                    )
                if not accepted:
                    return self._send_json({"ok": False, "error": "Browser task already running."}, HTTPStatus.CONFLICT)
                return self._send_json({"ok": True})

            if path == "/api/jobs/manual":
                profile = state.db.get_profile()
                title = (data.get("title") or profile.get("target_role") or "Software Developer").strip()
                company = (data.get("company") or "").strip()
                desc = (data.get("description") or "").strip()
                job_url = (data.get("job_url") or "").strip()
                hr_email = (data.get("hr_email") or "").strip()
                skills_found = (data.get("skills_found") or "").strip()
                if not hr_email and desc:
                    extracted = extract_hr_emails(desc)
                    if extracted:
                        hr_email = extracted[0]
                extracted_phones = extract_hr_phones(desc) if desc else []
                hr_phone = (data.get("hr_phone") or (extracted_phones[0] if extracted_phones else "")).strip()

                score, matched, missing = compute_job_match(profile, title, skills_found, desc)
                apply_type = "gmail_email" if hr_email else ("company_site" if job_url else "manual")
                job_id = state.db.upsert_job(
                    {
                        "source": "company" if job_url and "naukri.com" not in job_url.lower() else ("naukri" if job_url else "manual"),
                        "title": title,
                        "company": company,
                        "location": (data.get("location") or "").strip(),
                        "skills_found": skills_found,
                        "matched_skills": ", ".join(matched),
                        "missing_skills": ", ".join(missing),
                        "match_score": score,
                        "job_url": job_url,
                        "apply_type": apply_type,
                        "hr_email": hr_email,
                        "hr_phone": hr_phone,
                        "description": desc,
                        "status": "queued",
                    }
                )
                email_id = None
                if hr_email:
                    subj, body = compose_human_email(
                        profile,
                        recipient_name=(data.get("recipient_name") or "").strip(),
                        company=company,
                        role_title=title,
                        matched_skills=matched,
                    )
                    email_id = state.db.add_email_item(
                        {
                            "job_id": job_id,
                            "recipient_email": hr_email,
                            "recipient_name": (data.get("recipient_name") or "").strip(),
                            "hr_phone": hr_phone,
                            "company": company,
                            "role_title": title,
                            "subject": subj,
                            "body": body,
                            "attachment_path": profile.get("resume_path", ""),
                            "status": "approved",
                        }
                    )
                return self._send_json({"ok": True, "job_id": job_id, "email_id": email_id, "match_score": score, "hr_phone": hr_phone})

            if path == "/api/extract/url":
                target_url = (data.get("url") or "").strip()
                if not target_url.startswith("http"):
                    return self._send_json({"ok": False, "error": "Please enter a valid http/https URL."}, HTTPStatus.BAD_REQUEST)
                accepted = state.worker.submit(
                    "Extract HR Emails & Phones",
                    lambda page, worker: extract_contacts_from_url(page, worker, state.db, target_url),
                )
                if not accepted:
                    return self._send_json({"ok": False, "error": "Browser task already running."}, HTTPStatus.CONFLICT)
                return self._send_json({"ok": True})

            if path == "/api/linkedin/hiring-posts":
                custom_query = (data.get("query") or "").strip()
                accepted = state.worker.submit(
                    "LinkedIn Hiring Posts Scan",
                    lambda page, worker: search_linkedin_hiring_posts(page, worker, state.db, custom_query=custom_query),
                )
                if not accepted:
                    return self._send_json({"ok": False, "error": "Browser task already running."}, HTTPStatus.CONFLICT)
                return self._send_json({"ok": True})

            if path == "/api/harvest/contacts":
                raw_source = (data.get("source") or "all").strip().lower()
                sources = list(HARVEST_SOURCES) if raw_source in ("", "all") else [s for s in raw_source.split(",") if s in HARVEST_SOURCES]
                custom_query = (data.get("query") or "").strip()
                accepted = state.worker.submit(
                    "Multi-Source & Google/Instagram Post Harvester",
                    lambda page, worker: harvest_via_google_browser(
                        page, worker, state.db, sources=sources or list(HARVEST_SOURCES), custom_query=custom_query
                    ),
                )
                if not accepted:
                    return self._send_json({"ok": False, "error": "Browser task already running."}, HTTPStatus.CONFLICT)
                return self._send_json({"ok": True})

            if path == "/api/harvest/web":
                raw_source = (data.get("source") or "all").strip().lower()
                sources = list(HARVEST_SOURCES) if raw_source in ("", "all") else [s for s in raw_source.split(",") if s in HARVEST_SOURCES]
                custom_query = (data.get("query") or "").strip()
                fetch_pages = bool(data.get("fetch_pages", True))
                res = harvest_public_web_contacts(
                    state.db, sources=sources or list(HARVEST_SOURCES), custom_query=custom_query, fetch_pages=fetch_pages
                )
                return self._send_json({"ok": True, **res})

            m_job_status = re.fullmatch(r"/api/jobs/(\d+)/status", path)
            if m_job_status:
                job_id = int(m_job_status.group(1))
                state.db.update_job_status(job_id, data.get("status", "queued"), data.get("notes", ""))
                return self._send_json({"ok": True})

            if path == "/api/emails/queue":
                profile = state.db.get_profile()
                entries = data.get("entries") or []
                if not entries and data.get("bulk_text"):
                    # Parse lines like: hr@company.com | Company Name | Role | HR Name
                    for line in str(data["bulk_text"]).splitlines():
                        line = line.strip()
                        if not line:
                            continue
                        parts = [p.strip() for p in re.split(r"[|,;\t]+", line)]
                        emails = extract_hr_emails(line)
                        if not emails:
                            continue
                        entries.append(
                            {
                                "recipient_email": emails[0],
                                "company": parts[1] if len(parts) > 1 and "@" not in parts[1] else "",
                                "role_title": parts[2] if len(parts) > 2 else "",
                                "recipient_name": parts[3] if len(parts) > 3 else "",
                            }
                        )
                created_ids: list[int] = []
                for entry in entries:
                    rec_email = (entry.get("recipient_email") or "").strip()
                    if not rec_email:
                        continue
                    role_title = (entry.get("role_title") or profile.get("target_role") or "Software Developer").strip()
                    company = (entry.get("company") or "").strip()
                    rec_name = (entry.get("recipient_name") or "").strip()
                    subj, body = compose_human_email(
                        profile,
                        recipient_name=rec_name,
                        company=company,
                        role_title=role_title,
                        matched_skills=parse_skills(profile.get("tech_stack", "")),
                    )
                    eid = state.db.add_email_item(
                        {
                            "recipient_email": rec_email,
                            "recipient_name": rec_name,
                            "company": company,
                            "role_title": role_title,
                            "subject": subj,
                            "body": body,
                            "attachment_path": profile.get("resume_path", ""),
                            "status": "approved",
                        }
                    )
                    created_ids.append(eid)
                return self._send_json({"ok": True, "created_count": len(created_ids), "ids": created_ids})

            m_email_update = re.fullmatch(r"/api/emails/(\d+)/update", path)
            if m_email_update:
                email_id = int(m_email_update.group(1))
                state.db.update_email(email_id, data)
                return self._send_json({"ok": True})

            m_email_send = re.fullmatch(r"/api/emails/(\d+)/send", path)
            if m_email_send:
                email_id = int(m_email_send.group(1))
                draft_only = bool(data.get("draft_only", False))
                result = dispatch_single_email(state.db, email_id, draft_only=draft_only)
                return self._send_json(result)

            m_email_del = re.fullmatch(r"/api/emails/(\d+)/delete", path)
            if m_email_del:
                state.db.delete_email(int(m_email_del.group(1)))
                return self._send_json({"ok": True})

            if path == "/api/emails/run-daily":
                draft_only = bool(data.get("draft_only", False))
                instant_test = bool(data.get("no_delay", False))
                with state.email_batch_lock:
                    if state.email_batch_status["running"]:
                        return self._send_json({"ok": False, "error": "Email batch is already running."}, HTTPStatus.CONFLICT)
                    profile = state.db.get_profile()
                    resume_path = (profile.get("resume_path") or "").strip()
                    if not resume_path or not Path(resume_path).is_file():
                        return self._send_json(
                            {"ok": False, "error": "Please upload your Resume PDF in Profile & Resume before sending Gmail applications."},
                            HTTPStatus.BAD_REQUEST,
                        )
                    usage = state.db.get_daily_usage()
                    remaining = usage["gmail"]["remaining"]
                    target = max(0, remaining - 1)
                    if target <= 0:
                        return self._send_json({"ok": False, "error": "Daily Gmail target is reached (daily cap minus one)."})
                    candidates = [
                        e for e in state.db.list_emails(limit=100)
                        if e["status"] == "approved"
                    ][:target]
                    if not candidates:
                        pending_count = sum(
                            1 for e in state.db.list_emails(limit=100)
                            if e["status"] == "pending_review"
                        )
                        message = "No approved emails are ready to send."
                        if pending_count:
                            message += f" {pending_count} email(s) need review and approval first."
                        return self._send_json({"ok": False, "error": message})
                    state.email_batch_status.update(
                        {
                            "running": True,
                            "done": 0,
                            "total": len(candidates),
                            "message": f"Starting daily Gmail run ({len(candidates)} emails)...",
                            "stop_requested": False,
                        }
                    )

                def _run_emails() -> None:
                    try:
                        for idx, item in enumerate(candidates):
                            if state.email_batch_status["stop_requested"]:
                                break
                            state.email_batch_status["message"] = (
                                f"Sending {idx + 1}/{len(candidates)} to {item['recipient_email']}..."
                            )
                            dispatch_single_email(state.db, int(item["id"]), draft_only=draft_only)
                            state.email_batch_status["done"] = idx + 1
                            if idx < len(candidates) - 1 and not instant_test and not state.email_batch_status["stop_requested"]:
                                delay_s = compute_human_email_delay()
                                state.email_batch_status["message"] = (
                                    f"Sent {idx + 1}/{len(candidates)}. Human pause ({int(delay_s)}s) before next email..."
                                )
                                time.sleep(delay_s)
                    finally:
                        state.email_batch_status["running"] = False
                        state.email_batch_status["message"] = "Daily Gmail batch finished."

                threading.Thread(target=_run_emails, daemon=True).start()
                return self._send_json({"ok": True, "queued": len(candidates)})

            if path == "/api/emails/stop-daily":
                state.email_batch_status["stop_requested"] = True
                return self._send_json({"ok": True})

            m_mq_resolve = re.fullmatch(r"/api/missing-questions/(\d+)/resolve", path)
            if m_mq_resolve:
                qid = int(m_mq_resolve.group(1))
                state.db.resolve_missing_question(qid, str(data.get("suggested_answer") or ""))
                return self._send_json({"ok": True})

            if path == "/api/linkedin/search":
                custom_query = (data.get("query") or "").strip()
                audience = (data.get("audience") or "").strip()
                max_people = max(1, min(15, int(data.get("max_people", 10))))
                accepted = state.worker.submit(
                    "LinkedIn Contacts Discovery",
                    lambda page, worker: search_linkedin_people(
                        page, worker, state.db, custom_query=custom_query, max_people=max_people, audience=audience
                    ),
                )
                if not accepted:
                    return self._send_json({"ok": False, "error": "Browser task already running."}, HTTPStatus.CONFLICT)
                return self._send_json({"ok": True})

            if path == "/api/linkedin/add":
                profile = state.db.get_profile()
                person_name = (data.get("person_name") or "").strip()
                profile_url = (data.get("profile_url") or "").strip()
                if not person_name or not profile_url:
                    return self._send_json({"ok": False, "error": "Name and LinkedIn profile URL are required."}, HTTPStatus.BAD_REQUEST)
                headline = (data.get("headline") or "").strip()
                company = (data.get("company") or "").strip()
                relationship = (data.get("relationship") or "connection").strip()
                note, msg = compose_linkedin_outreach(
                    profile,
                    person_name,
                    headline,
                    company,
                    is_existing_connection=(relationship in ("connection", "follower")),
                )
                cid = state.db.upsert_linkedin_contact(
                    {
                        "person_name": person_name,
                        "headline": headline,
                        "company": company,
                        "profile_url": profile_url,
                        "relationship": relationship,
                        "target_job_role": profile.get("target_role", ""),
                        "connection_note": note,
                        "message_text": msg,
                        "status": "approved",
                    }
                )
                return self._send_json({"ok": True, "id": cid})

            m_li_update = re.fullmatch(r"/api/linkedin/(\d+)/update", path)
            if m_li_update:
                state.db.update_linkedin_contact(int(m_li_update.group(1)), data)
                return self._send_json({"ok": True})

            if path == "/api/linkedin/run-daily":
                cid = data.get("contact_id")
                cids = data.get("contact_ids")
                if cid is not None:
                    accepted = state.worker.submit(
                        f"LinkedIn Outreach #{cid}",
                        lambda page, worker: send_single_linkedin_outreach(page, worker, state.db, int(cid)),
                    )
                else:
                    accepted = state.worker.submit(
                        "LinkedIn Top 10 Daily Outreach",
                        lambda page, worker: run_linkedin_daily_batch(page, worker, state.db, contact_ids=cids),
                    )
                if not accepted:
                    return self._send_json({"ok": False, "error": "Browser task already running."}, HTTPStatus.CONFLICT)
                return self._send_json({"ok": True})

            return self._send_json({"error": "Unknown route"}, HTTPStatus.NOT_FOUND)

    return CopilotHandler


def run_server(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, state: AppState | None = None) -> ThreadingHTTPServer:
    """Create and return a configured ThreadingHTTPServer."""
    app_state = state or AppState()
    handler_cls = create_handler(app_state)
    return ThreadingHTTPServer((host, port), handler_cls)
