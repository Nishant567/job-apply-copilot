"""Built-in 24/7 daily cloud scheduler for always-on container deployments."""

from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from .db import Database
from .human_browser import BrowserWorker, ensure_alive_page

IST = timezone(timedelta(hours=5, minutes=30))


class DailyCloudScheduler:
    """Runs daily automated discovery, Gmail apply, and portal/LinkedIn checks at 10:00 AM IST."""

    def __init__(self, db: Database, worker: BrowserWorker) -> None:
        self.db = db
        self.worker = worker
        self.enabled = os.environ.get("ENABLE_CLOUD_SCHEDULER", "").lower() in ("1", "true", "yes")
        self.target_hour_ist = int(os.environ.get("SCHEDULE_HOUR_IST") or 10)
        self.last_run_date = ""
        self._autopilot_lock = threading.Lock()
        self.status: dict[str, Any] = {
            "enabled": self.enabled,
            "autopilot_running": False,
            "target_time_ist": f"{self.target_hour_ist:02d}:00 IST",
            "last_run_date": "",
            "last_result": None,
        }
        self._stop_event = threading.Event()
        if self.enabled:
            threading.Thread(target=self._loop, name="DailyCloudScheduler", daemon=True).start()

    def get_status(self) -> dict[str, Any]:
        return dict(self.status)

    def run_full_autopilot_async(self) -> bool:
        """Launch a complete full-day autopilot cycle in the background immediately."""
        with self._autopilot_lock:
            if self.status.get("autopilot_running"):
                return False
            self.status["autopilot_running"] = True

        def _bg() -> None:
            try:
                self.run_once_now()
            finally:
                with self._autopilot_lock:
                    self.status["autopilot_running"] = False

        threading.Thread(target=_bg, name="ManualAutopilotRun", daemon=True).start()
        return True

    def run_once_now(self) -> dict[str, Any]:
        """Execute one full cloud cycle safely without ever hanging on interactive human prompts."""
        from cloud_runner import fetch_public_matching_jobs, send_daily_summary_email
        from app.config import PLATFORM_DAILY_LIMITS
        from app.contact_harvester import harvest_public_web_contacts, harvest_via_google_browser
        from app.gmail_engine import (
            compute_human_email_delay,
            dispatch_single_email,
            prepare_daily_email_candidates,
            queue_due_followups,
        )
        from app.human_browser import get_saved_portal_logins
        from app.linkedin_engine import run_linkedin_daily_batch, search_linkedin_hiring_posts, search_linkedin_people
        from app.naukri_engine import refresh_naukri_profile, run_naukri_daily_batch
        from app.platforms_engine import PLATFORM_SPECS, run_multiplatform_daily_batch, search_all_platforms

        today_ist = datetime.now(IST).strftime("%Y-%m-%d")
        self.db.archive_stale_jobs(days=21)
        profile = self.db.get_profile()
        high_matches, feed_counts = fetch_public_matching_jobs(self.db, profile)
        try:
            harvest_report = harvest_public_web_contacts(self.db, fetch_pages=True)
        except Exception as exc:
            harvest_report = {"found_emails": 0, "found_phones": 0, "error": str(exc)}

        portal_report: dict[str, Any] = {"ran": False, "reason": "Browser task busy or skipped"}
        done_evt = threading.Event()
        all_portals = list(PLATFORM_DAILY_LIMITS.keys())

        class _UnattendedWorkerProxy:
            """Forwards progress/stop checks to BrowserWorker without blocking unattended cloud runs."""

            def __init__(self, inner: BrowserWorker) -> None:
                self.inner = inner
                self.human_gates: list[str] = []

            def set_progress(self, done: int, total: int, message: str = "") -> None:
                self.inner.set_progress(done, total, message)

            def should_stop(self) -> bool:
                return self.inner.should_stop()

            def wait_for_human(self, prompt: str) -> bool:
                if prompt not in self.human_gates:
                    self.human_gates.append(prompt)
                return False

            def recover_page(self) -> Any:
                return self.inner.recover_page()

        def _cloud_browser_job(page, worker):
            nonlocal portal_report
            proxy = _UnattendedWorkerProxy(worker)
            try:
                page = ensure_alive_page(page, proxy)
                ref_res = refresh_naukri_profile(page, proxy, self.db)  # type: ignore[arg-type]
                page = ensure_alive_page(page, proxy)
                p_sum = search_all_platforms(
                    page,
                    proxy,  # type: ignore[arg-type]
                    self.db,
                    platforms=all_portals,
                    max_per_platform=8,
                )
                page = ensure_alive_page(page, proxy)
                n_app = run_naukri_daily_batch(page, proxy, self.db)  # type: ignore[arg-type]
                active_portals = [
                    s["key"]
                    for s in get_saved_portal_logins(db=self.db)
                    if s.get("logged_in")
                    and s["key"] in PLATFORM_DAILY_LIMITS
                    and s["key"] != "naukri"
                ]
                min_score = int(profile.get("min_naukri_match_score") or 60)
                ready_high_sources = {
                    job.get("source")
                    for job in self.db.list_jobs(limit=400)
                    if job.get("status") in ("discovered", "queued")
                    and int(job.get("match_score") or 0) >= max(45, min_score - 15)
                }
                for key, spec in PLATFORM_SPECS.items():
                    if (
                        key != "naukri"
                        and key in PLATFORM_DAILY_LIMITS
                        and spec.mode == "direct_apply"
                        and key in ready_high_sources
                        and key not in active_portals
                    ):
                        active_portals.append(key)
                available_sources = {
                    job.get("source") for job in self.db.list_jobs(limit=400)
                    if job.get("status") in ("discovered", "queued")
                }
                active_portals.extend(
                    source for source in ("remotive", "remoteok", "arbeitnow", "himalayas", "weworkremotely", "jobicy")
                    if source in available_sources and source not in active_portals
                )
                page = ensure_alive_page(page, proxy)
                mp_app = (
                    run_multiplatform_daily_batch(page, proxy, self.db, platforms=active_portals)  # type: ignore[arg-type]
                    if active_portals
                    else {"applied": 0, "by_platform": {}, "blocked_portals": []}
                )
                naukri_cnt = int(n_app.get("applied") or 0)
                by_platform = {"naukri": naukri_cnt, **(mp_app.get("by_platform") or {})}
                page = ensure_alive_page(page, proxy)
                g_harv = harvest_via_google_browser(page, proxy, self.db, max_per_source=5)  # type: ignore[arg-type]
                page = ensure_alive_page(page, proxy)
                l_posts = search_linkedin_hiring_posts(page, proxy, self.db, max_posts=10)  # type: ignore[arg-type]
                search_linkedin_people(page, proxy, self.db, max_people=7)  # type: ignore[arg-type]
                l_sent = run_linkedin_daily_batch(page, proxy, self.db)  # type: ignore[arg-type]
                portal_report = {
                    "ran": True,
                    "naukri_refreshed": bool(ref_res.get("ok")),
                    "portals": p_sum,
                    "portal_applied": {
                        "applied": naukri_cnt + int(mp_app.get("applied") or 0),
                        "by_platform": by_platform,
                        "blocked_portals": mp_app.get("blocked_portals") or [],
                    },
                    "google_harvest": g_harv.get("found_emails", 0),
                    "linkedin_posts": l_posts,
                    "linkedin_sent": int(l_sent.get("sent") or 0),
                    "human_gates": proxy.human_gates,
                }
                return portal_report
            finally:
                done_evt.set()

        if os.environ.get("RUN_BROWSER_IN_SCHEDULER", "true").lower() in ("1", "true", "yes"):
            if self.worker.submit("Scheduled Daily Cloud Run", _cloud_browser_job):
                done_evt.wait(timeout=1800)

        queue_due_followups(self.db, days_wait=4, max_followups=3)
        usage = self.db.get_daily_usage()
        remaining = usage["gmail"]["remaining"]
        target = max(0, remaining - 1)
        candidates = prepare_daily_email_candidates(self.db, profile, high_matches, target)

        sent_count = 0
        send_failures = 0
        sent_details: list[str] = []
        errors: list[str] = []
        for idx, item in enumerate(candidates):
            res = dispatch_single_email(self.db, int(item["id"]), draft_only=False)
            if res.get("ok"):
                sent_count += 1
                sent_details.append(f"{item['recipient_email']} ({item.get('company') or item.get('role_title')})")
            else:
                send_failures += 1
                errors.append(res.get("error") or f"Failed {item['recipient_email']}")
            if idx < len(candidates) - 1:
                time.sleep(compute_human_email_delay())

        for lg in self.db.list_logs(limit=30):
            ch = str(lg.get("channel") or "")
            act = str(lg.get("action") or "")
            if (ch == "session_alert" or act.startswith(("Missing fields on", "Chatbot question noted"))) and str(lg.get("details") or ""):
                note = f"{act}: {lg['details']}"
                if note not in errors:
                    errors.append(note)
        for mq in self.db.list_missing_questions(unresolved_only=True, limit=6):
            note = f"Unanswered Form Question ({mq['company'] or mq['source']}): {mq['question_text']}"
            if note not in errors:
                errors.append(note)

        send_daily_summary_email(
            profile, sent_count, sent_details, high_matches, feed_counts, errors, portal_report, harvest_report
        )
        if send_failures:
            run_status = "partial" if sent_count else "failed"
        else:
            run_status = "success" if sent_count else "no_eligible_emails"
        self.db.log_activity(
            "cloud_scheduler",
            "Daily Cloud Scheduler Run",
            run_status,
            f"{today_ist} | sent={sent_count}, matches={len(high_matches)}, eligible_emails={len(candidates)}, errors={len(errors)}",
        )
        result = {
            "sent_count": sent_count,
            "high_matches": len(high_matches),
            "eligible_emails": len(candidates),
            "send_failures": send_failures,
            "status": run_status,
            "errors": errors,
            "portal_report": portal_report,
        }
        self.status["last_result"] = result
        return result

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            now_ist = datetime.now(IST)
            today_str = now_ist.strftime("%Y-%m-%d")
            already_logged = any(
                lg.get("channel") == "cloud_scheduler"
                and lg.get("action") == "Daily Cloud Scheduler Run"
                and lg.get("status") in ("success", "no_eligible_emails")
                and str(lg.get("details") or "").startswith(today_str)
                for lg in self.db.list_logs(limit=40)
            )
            if now_ist.hour >= self.target_hour_ist and self.last_run_date != today_str and not already_logged:
                self.last_run_date = today_str
                self.status["last_run_date"] = today_str
                try:
                    self.run_once_now()
                except Exception as exc:
                    self.status["last_result"] = {"error": str(exc)}
            self._stop_event.wait(60.0)
