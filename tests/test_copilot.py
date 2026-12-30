"""Automated unit and API tests for Job Apply Copilot."""

from __future__ import annotations

import base64
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.request import ProxyHandler, Request, build_opener

_OPENER = build_opener(ProxyHandler({}))


def _open(req_or_url):
    return _OPENER.open(req_or_url)

from app.db import Database, now_local_str
from app.gmail_engine import dispatch_single_email
from app.personalizer import (
    classify_linkedin_role,
    compose_human_email,
    compose_linkedin_outreach,
    compute_job_match,
    extract_hr_emails,
)
from app.server import AppState, run_server


class FakeWorker:
    def __init__(self) -> None:
        self.submitted: list[str] = []

    def get_status(self) -> dict:
        return {
            "state": "idle",
            "current_task": "",
            "message": "Ready",
            "human_prompt": "",
            "progress": {"done": 0, "total": 0},
        }

    def submit(self, name: str, fn) -> bool:
        self.submitted.append(name)
        return True

    def resume_from_human(self) -> None:
        return None

    def request_stop(self) -> None:
        return None

    def set_progress(self, done: int, total: int, message: str = "") -> None:
        return None

    def should_stop(self) -> bool:
        return False


class CopilotTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.db = Database(self.db_path)
        self.profile = self.db.update_profile(
            {
                "full_name": "Nishant Upadhyay",
                "email": "nishant@example.com",
                "target_role": "Full-Stack Developer",
                "tech_stack": "React, Node.js, TypeScript, Python, SQL",
                "experience_years": "2",
                "daily_gmail_limit": 10,
                "daily_naukri_limit": 10,
                "daily_linkedin_limit": 10,
            }
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_job_matching_and_email_extraction(self) -> None:
        jd = (
            "We need a Full-Stack Developer skilled in React, Node.js and Python. "
            "Send CV to hr@acmetech.in or noreply@naukri.com."
        )
        score, matched, missing = compute_job_match(
            self.profile, "Full-Stack Developer", "React, Node.js, Python", jd
        )
        self.assertGreaterEqual(score, 70)
        self.assertIn("React", matched)
        self.assertIn("TypeScript", missing)

        emails = extract_hr_emails(jd)
        self.assertEqual(emails, ["hr@acmetech.in"])

        # Long 20-skill profile should still score core .NET match >= 70%
        long_profile = {
            "target_role": "ASP.NET Core Developer / .NET Software Engineer",
            "tech_stack": "C#, ASP.NET Core 8, .NET 8, Web API, EF Core 8, Dapper, LINQ, SQL Server 2022, REST APIs, Microservices, Redis, Azure App Services, Azure DevOps, CI/CD, JavaScript, TypeScript, HTML5, CSS3, Bootstrap 5, jQuery, WinForms, DevExpress",
        }
        s2, m2, _ = compute_job_match(
            long_profile,
            "Senior .NET Core Developer",
            "C#, .NET 8, ASP.NET Core 8, SQL Server 2022, REST APIs",
            "Looking for ASP.NET Core 8 and C# developer with SQL Server 2022.",
        )
        self.assertGreaterEqual(s2, 70)
        self.assertGreaterEqual(len(m2), 4)

        # Short Indeed card ".Net Developer" with empty skills snippet must score >= 70%
        s_short, _, _ = compute_job_match(long_profile, ".Net Developer", "", "HyTechPro Noida")
        self.assertGreaterEqual(s_short, 70)

        # Unversioned skill aliases ('ASP.NET Core 8' -> 'ASP.NET Core', 'SQL Server 2022' -> 'SQL Server', 'EF Core 8' -> 'Entity Framework')
        s_alias, m_alias, _ = compute_job_match(
            long_profile,
            "Senior .NET Developer",
            "ASP.NET Core, SQL Server, Entity Framework Core",
            "We need a .NET developer building Web APIs with SQL Server and Entity Framework.",
        )
        self.assertGreaterEqual(s_alias, 65)
        self.assertIn("ASP.NET Core 8", m_alias)
        self.assertIn("SQL Server 2022", m_alias)
        self.assertIn("EF Core 8", m_alias)

        # Unrelated QA Engineer or Demo Engineer titles should not falsely pass 60% high-match filter
        s_qa, _, _ = compute_job_match(long_profile, "Lead QA Engineer (AI Voice)", "Azure DevOps, JavaScript, TypeScript", "")
        self.assertLess(s_qa, 60)
        s_demo, _, _ = compute_job_match(long_profile, "Staff Demo Engineer", "JavaScript, TypeScript, CI/CD", "")
        self.assertLess(s_demo, 60)
        self.assertEqual(extract_hr_emails("Contact contact@dotnetfoundation.org, hiringaccommodation@mozilla.com or hr@dotnetcompany.in"), ["hr@dotnetcompany.in"])
        s_rails, _, _ = compute_job_match(long_profile, "Tech Lead Full-Stack Rails Engineer", "REST APIs, CI/CD, JavaScript", "Building Rails services.")
        self.assertLess(s_rails, 60)

    def test_linkedin_personalization_limits_and_roles(self) -> None:
        self.assertEqual(classify_linkedin_role("Senior Technical Recruiter at Razorpay"), "recruiter")
        self.assertEqual(classify_linkedin_role("Engineering Manager at Swiggy"), "hiring_manager")
        self.assertEqual(classify_linkedin_role("Software Engineer II"), "engineer")

        note, msg = compose_linkedin_outreach(
            self.profile, "Ananya Sharma", "Technical Recruiter", "Razorpay"
        )
        self.assertLessEqual(len(note), 295)
        self.assertIn("Ananya", note)
        self.assertIn("Razorpay", msg)

        conn_note, conn_msg = compose_linkedin_outreach(
            self.profile,
            "Vikram Patel",
            "Senior .NET Lead at Infosys",
            "Infosys",
            is_existing_connection=True,
        )
        self.assertLessEqual(len(conn_note), 295)
        self.assertIn("connected", conn_msg.lower())

        # Limits must clamp LinkedIn and Gmail safely to max 10
        clamped = self.db.update_profile({"daily_linkedin_limit": 25, "daily_gmail_limit": 30})
        self.assertEqual(clamped["daily_linkedin_limit"], 10)
        self.assertEqual(clamped["daily_gmail_limit"], 10)

        subj, body = compose_human_email(
            self.profile, "Priya", "Acme Tech", "Full-Stack Developer", ["React", "Node.js"]
        )
        self.assertIn("Acme Tech", subj)
        self.assertIn("Priya", body)
        self.assertIn("Nishant Upadhyay", body)
        self.assertIn("Key technical competencies:", body)

        # Ensure noisy scraped titles/portal labels and CI/CD slashes render naturally
        dotnet_profile = {
            **self.profile,
            "target_role": "ASP.NET Core Developer / .NET Software Engineer",
            "tech_stack": "C#, ASP.NET Core 8, SQL Server 2022, Azure DevOps, CI/CD, EF Core 8",
            "experience_years": "3",
            "resume_summary": "ASP.NET Core & .NET Developer with 3+ years of experience building scalable APIs.",
        }
        subj_clean, body_clean = compose_human_email(
            dotnet_profile,
            "",
            "Hirist.tech",
            ".NET Platform · GitHub",
            ["C#", "CI/CD"],
            job_context="your recent hiring post on Hirist.tech",
        )
        self.assertNotIn("GitHub", subj_clean)
        self.assertNotIn("Hirist.tech", subj_clean)
        self.assertNotIn("Dear Hirist.tech", body_clean)
        self.assertNotIn("CI, CD", body_clean)
        self.assertIn("CI/CD", body_clean)
        self.assertNotIn("3 years of hands-on experience", body_clean)
        # Ensure LinkedIn outreach never uses stiff 'your organization' when company is blank
        _, blank_li_msg = compose_linkedin_outreach(self.profile, "Karan", "Recruiter", "")
        self.assertNotIn("your organization", blank_li_msg)
        asp_note, _ = compose_linkedin_outreach(
            {**self.profile, "target_role": "ASP.NET Core Developer"}, "Rahul", "Manager", "Razorpay", is_existing_connection=True
        )
        self.assertIn("an ASP.NET", asp_note)

    def test_gmail_requires_resume_pdf_and_naukri_filters_high_match(self) -> None:
        from app.naukri_engine import run_naukri_daily_batch

        eid = self.db.add_email_item(
            {
                "recipient_email": "hr@testcorp.in",
                "company": "TestCorp",
                "role_title": "ASP.NET Core Developer",
                "subject": "Application",
                "body": "Body",
                "status": "approved",
            }
        )
        res = dispatch_single_email(self.db, eid)
        self.assertFalse(res["ok"])
        self.assertIn("resume", res["error"].lower())

        # Insert low-match job (20%) only -> batch should skip it
        self.db.upsert_job(
            {
                "source": "naukri",
                "title": "Sales Executive",
                "company": "SalesCo",
                "match_score": 20,
                "job_url": "https://www.naukri.com/job-low-1",
                "status": "discovered",
            }
        )
        self.db.update_profile({"min_naukri_match_score": 60})
        batch_res = run_naukri_daily_batch(None, FakeWorker(), self.db)
        self.assertEqual(batch_res["applied"], 0)
        self.assertIn("high-match", batch_res["message"].lower())

    def test_daily_limit_enforcement_on_gmail(self) -> None:
        # Fill 10 sent emails today
        for idx in range(10):
            eid = self.db.add_email_item(
                {
                    "recipient_email": f"hr{idx}@company{idx}.com",
                    "company": f"Company {idx}",
                    "role_title": "Developer",
                    "subject": "Hello",
                    "body": "Test",
                    "status": "sent",
                }
            )
            self.db.update_email(eid, {"sent_at": now_local_str()})

        eid_11 = self.db.add_email_item(
            {
                "recipient_email": "hr11@company11.com",
                "company": "Company 11",
                "role_title": "Developer",
                "subject": "Hello",
                "body": "Test",
                "status": "approved",
            }
        )
        res = dispatch_single_email(self.db, eid_11)
        self.assertFalse(res["ok"])
        self.assertIn("limit", res["error"].lower())

    def test_http_api_end_to_end(self) -> None:
        state = AppState(db=self.db, worker=FakeWorker())
        server = run_server(host="127.0.0.1", port=0, state=state)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            base = f"http://127.0.0.1:{port}"
            with _open(f"{base}/api/bootstrap") as resp:
                boot = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(boot["profile"]["target_role"], "Full-Stack Developer")

            # Upload resume
            b64 = base64.b64encode(b"%PDF-1.4 sample").decode("ascii")
            req = Request(
                f"{base}/api/resume",
                data=json.dumps({"filename": "nishant_cv.pdf", "content_base64": b64}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with _open(req) as resp:
                res_up = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(res_up["profile"]["resume_name"], "nishant_cv.pdf")

            # Add manual job with HR email inside JD -> auto creates email draft too
            req2 = Request(
                f"{base}/api/jobs/manual",
                data=json.dumps(
                    {
                        "title": "React Node Developer",
                        "company": "BlueWave",
                        "description": "Hiring React and Node.js dev. Email careers@bluewave.io",
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with _open(req2) as resp:
                job_res = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(job_res["ok"])
            self.assertIsNotNone(job_res["email_id"])

            # Send mocked email via Gmail CLI mock
            with patch("app.gmail_engine._send_via_gmail_cli", return_value=(True, "gmail_cli", "Sent")):
                req3 = Request(
                    f"{base}/api/emails/{job_res['email_id']}/send",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with _open(req3) as resp:
                    send_res = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(send_res["ok"])
                self.assertEqual(send_res["status"], "sent")

            # Add LinkedIn person
            req4 = Request(
                f"{base}/api/linkedin/add",
                data=json.dumps(
                    {
                        "person_name": "Rohan Verma",
                        "profile_url": "https://www.linkedin.com/in/rohan-verma-test",
                        "company": "BlueWave",
                        "headline": "Engineering Manager",
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with _open(req4) as resp:
                li_res = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(li_res["ok"])
        finally:
            server.shutdown()
            server.server_close()

    def test_pin_lock_and_cloud_runner_cycle(self) -> None:
        from urllib.error import HTTPError
        from cloud_runner import run_daily_cloud_cycle

        # 1. Verify PIN protection when COPILOT_ACCESS_PIN is configured
        state = AppState(db=self.db, worker=FakeWorker(), access_pin="4829")
        server = run_server(host="127.0.0.1", port=0, state=state)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            base = f"http://127.0.0.1:{port}"
            with self.assertRaises(HTTPError) as ctx:
                _open(f"{base}/api/bootstrap")
            self.assertEqual(ctx.exception.code, 401)

            req_ok = Request(f"{base}/api/bootstrap", headers={"X-Copilot-Pin": "4829"})
            with _open(req_ok) as resp:
                self.assertEqual(resp.status, 200)

            req_auth_fail = Request(f"{base}/api/auth-check")
            with self.assertRaises(HTTPError) as ctx2:
                _open(req_auth_fail)
            self.assertEqual(ctx2.exception.code, 401)

            req_auth_cookie = Request(f"{base}/api/auth-check", headers={"Cookie": "copilot_pin=4829"})
            with _open(req_auth_cookie) as resp:
                self.assertEqual(resp.status, 200)
        finally:
            server.shutdown()
            server.server_close()

        # 2. Verify cloud runner sends queued application + daily summary email
        resume_file = Path(self.tmp.name) / "resume.pdf"
        resume_file.write_bytes(b"%PDF-1.4 mock")
        self.db.update_profile(
            {
                "email": "nishant@example.com",
                "gmail_app_password": "abcd efgh ijkl mnop",
                "gmail_mode": "smtp",
                "resume_path": str(resume_file),
                "resume_name": "resume.pdf",
            }
        )
        self.db.add_email_item(
            {
                "recipient_email": "hr@cloudtest.in",
                "company": "CloudTest",
                "role_title": "ASP.NET Core Developer",
                "subject": "Application",
                "body": "Hello",
                "attachment_path": str(resume_file),
                "status": "approved",
            }
        )
        # Unapproved pending_review drafts must NOT be auto-sent by unattended cloud runs
        self.db.add_email_item(
            {
                "recipient_email": "lowmatch@unreviewed.in",
                "company": "UnreviewedCo",
                "role_title": "Other Role",
                "subject": "Application",
                "body": "Hello",
                "attachment_path": str(resume_file),
                "status": "pending_review",
            }
        )
        with patch("smtplib.SMTP_SSL") as mock_smtp:
            res = run_daily_cloud_cycle(
                db=self.db, skip_feeds=True, no_delay=True, send_summary=True
            )
        self.assertEqual(res["sent_count"], 1)
        self.assertTrue(res["summary_sent"])
        self.assertGreaterEqual(mock_smtp.return_value.__enter__.return_value.send_message.call_count, 2)

        # Second --once-daily call on same IST day must skip cleanly without duplicate send
        res2 = run_daily_cloud_cycle(
            db=self.db, skip_feeds=True, no_delay=True, send_summary=True, once_daily=True
        )
        self.assertTrue(res2.get("skipped"))
        self.assertEqual(res2.get("sent_count"), 0)

    def test_multiplatform_urls_and_daily_portal_limits(self) -> None:
        from app.config import PLATFORM_DAILY_LIMITS
        from app.platforms_engine import PLATFORM_SPECS, build_platform_search_url

        self.assertEqual(len(PLATFORM_DAILY_LIMITS), 26)
        for new_k in ("jobrapido", "weworkremotely", "welcometothejungle", "ycombinator", "himalayas", "remotive", "remoteok", "arbeitnow"):
            self.assertIn(new_k, PLATFORM_DAILY_LIMITS)
        for key in PLATFORM_SPECS:
            url = build_platform_search_url(key, self.profile)
            self.assertTrue(url.startswith("https://"), f"Bad URL for {key}: {url}")

        usage = self.db.get_daily_usage()
        self.assertIn("portals", usage)
        self.assertEqual(len(usage["portals"]), 26)
        self.assertEqual(usage["portals"]["nexthire"]["limit"], 8)
        self.assertEqual(usage["portals"]["uplers"]["limit"], 8)
        self.assertEqual(usage["portals"]["snaphunt"]["limit"], 8)
        self.assertEqual(usage["portals"]["workindia"]["limit"], 8)
        self.assertEqual(usage["portals"]["indeed"]["limit"], 8)
        self.assertEqual(usage["portals"]["naukrigulf"]["limit"], 6)
        self.assertEqual(usage["portals"]["hirist"]["limit"], 8)

    def test_hr_phone_and_hiring_posts_extractor(self) -> None:
        from app.linkedin_engine import build_linkedin_hiring_posts_url
        from app.personalizer import extract_hr_phones

        text = (
            "Hiring .NET 8 Developer! Call Priya at +91 9876543210 or 08800112233, "
            "or email talent [at] mycorp [dot] in, support@hirist.tech, logo@2x.png. Year 2026, Pin 201301."
        )
        phones = extract_hr_phones(text)
        self.assertEqual(phones, ["+91 9876543210", "+91 8800112233"])
        self.assertEqual(extract_hr_emails(text), ["talent@mycorp.in"])

        li_url = build_linkedin_hiring_posts_url(self.profile)
        self.assertIn("linkedin.com/search/results/content/", li_url)

    def test_multi_source_harvester_and_instagram_metadata(self) -> None:
        from app.contact_harvester import (
            HARVEST_SOURCES,
            build_harvest_queries,
            extract_post_metadata_and_contacts,
            harvest_public_web_contacts,
        )

        dotnet_profile = self.db.update_profile(
            {
                "target_role": "ASP.NET Core Developer",
                "tech_stack": "C#, ASP.NET Core 8, .NET 8, SQL Server 2022, Web API",
            }
        )
        self.assertEqual(
            set(HARVEST_SOURCES),
            {"nexthire", "hirist", "apna", "glassdoor", "linkedin", "instagram"},
        )
        queries = build_harvest_queries(dotnet_profile)
        sources_in_queries = {src for src, _ in queries}
        self.assertEqual(sources_in_queries, set(HARVEST_SOURCES))

        # Instagram reel/video HTML with og:description caption + phone + obfuscated email
        ig_html = """
        <html>
          <head>
            <title>TechCareers India (@techcareers_in) • Instagram reel</title>
            <meta property="og:title" content="Hiring ASP.NET Core Developer in Noida" />
            <meta property="og:description" content="5,210 likes - @techcareers_in: Urgent opening for .NET 8 / C# Developer (3+ yrs). Send CV to hr.noida [at] dotnetlabs [dot] in or call +91 9811223344." />
          </head>
          <body>Instagram reel caption text</body>
        </html>
        """
        meta = extract_post_metadata_and_contacts(ig_html, "https://www.instagram.com/reel/Cxyz123/")
        self.assertEqual(meta["emails"], ["hr.noida@dotnetlabs.in"])
        self.assertEqual(meta["phones"], ["+91 9811223344"])

        # Harvest via mocked search results: generic Naukri spam must be rejected for site:linkedin queries
        fake_results = [
            {
                "title": "NextHire - Hiring .NET Developer",
                "url": "https://www.nexthire.in/jobs/dotnet-dev-1",
                "snippet": "Immediate ASP.NET Core 8 Developer opening. Share CV at careers@nexthireclient.in",
            },
            {
                "title": "Instagram Video - IT Hiring",
                "url": "https://www.instagram.com/reel/DemoReel99/",
                "snippet": "Hiring C# / .NET Software Developer. Email resume@instahire.co.in",
            },
            {
                "title": "131522 Hiring Jobs on Naukri",
                "url": "https://www.naukri.com/hiring-jobs",
                "snippet": "Generic fallback spam spam@naukri-promo.in",
            },
        ]
        with patch("app.contact_harvester._search_bing_rss", return_value=fake_results), patch(
            "app.contact_harvester._search_duckduckgo_html", return_value=[]
        ):
            res = harvest_public_web_contacts(
                self.db, sources=["nexthire", "instagram"], fetch_pages=False
            )
        self.assertEqual(res["found_emails"], 2)
        self.assertIn("careers@nexthireclient.in", res["emails"])
        self.assertIn("resume@instahire.co.in", res["emails"])
        queued = self.db.list_emails()
        queued_addrs = {e["recipient_email"] for e in queued}
        self.assertIn("careers@nexthireclient.in", queued_addrs)
        self.assertIn("resume@instahire.co.in", queued_addrs)
        self.assertNotIn("spam@naukri-promo.in", queued_addrs)

        # HN Algolia hiring comments must drop 'wants to be hired' seekers and keep real employers
        from app.contact_harvester import harvest_hn_hiring_contacts
        fake_hn = MagicMock()
        fake_hn.raise_for_status = lambda: None
        fake_hn.json.return_value = {
            "hits": [
                {
                    "objectID": "101",
                    "comment_text": "Location: London | Willing to relocate: No | Technologies: C#, ASP.NET | Email: hireme@dev.co",
                },
                {
                    "objectID": "102",
                    "comment_text": "CloudFin | Senior .NET Core Developer | Remote (India/Global) | Send CV to hiring@cloudfin.io",
                },
            ]
        }
        with patch("app.contact_harvester.requests.get", return_value=fake_hn):
            hn_cnt, hn_ems = harvest_hn_hiring_contacts(self.db, self.profile)
        self.assertEqual(hn_cnt, 1)
        self.assertEqual(hn_ems, ["hiring@cloudfin.io"])

    def test_search_all_platforms_survives_single_portal_timeout(self) -> None:
        from unittest.mock import MagicMock
        from app.platforms_engine import build_platform_search_url, search_all_platforms

        # Clean query/slug normalization check ("ASP.NET Core" stays intact, slug uses asp-dotnet)
        dotnet_profile = {"target_role": "ASP.NET Core Developer", "tech_stack": "C#, .NET 8"}
        indeed_url = build_platform_search_url("indeed", dotnet_profile)
        self.assertIn("ASP.NET", indeed_url)
        self.assertNotIn("ASPdotnet", indeed_url)

        mock_page = MagicMock()
        mock_page.goto.side_effect = TimeoutError("Simulated portal timeout")
        res = search_all_platforms(mock_page, FakeWorker(), self.db, platforms=["hirist", "indeed"], max_per_platform=5)
        self.assertEqual(res["total_found"], 0)
        self.assertEqual(set(res["summary"].keys()), {"hirist", "indeed"})

    def test_saved_portal_login_detector_accuracy(self) -> None:
        from app.human_browser import LOGIN_PORTAL_TARGETS, get_saved_portal_logins

        data_dir = Path(self.tmp.name) / "d"
        prof_dir = Path(self.tmp.name) / "p"
        data_dir.mkdir(parents=True, exist_ok=True)
        prof_dir.mkdir(parents=True, exist_ok=True)

        # Fake cloud_session.json: LinkedIn + Naukri + Hirist auth cookies vs pure analytics cookie on Indeed
        session_payload = {
            "cookies": [
                {"domain": ".linkedin.com", "name": "li_at", "value": "x"},
                {"domain": ".naukri.com", "name": "NKWAP", "value": "y"},
                {"domain": ".hirist.tech", "name": "hirist_session", "value": "z"},
                {"domain": ".indeed.com", "name": "_ga", "value": "ga123"},
            ]
        }
        (data_dir / "cloud_session.json").write_text(json.dumps(session_payload), encoding="utf-8")

        statuses = get_saved_portal_logins(data_dir=data_dir, profile_dir=prof_dir)
        by_key = {s["key"]: s for s in statuses}
        self.assertEqual(len(statuses), len(LOGIN_PORTAL_TARGETS))
        self.assertEqual(len(statuses), 25)
        self.assertTrue(by_key["linkedin"]["logged_in"])
        self.assertTrue(by_key["naukri"]["logged_in"])
        self.assertTrue(by_key["hirist"]["logged_in"])
        # Analytics-only cookie (_ga) must NOT falsely report Indeed as logged in
        self.assertFalse(by_key["indeed"]["logged_in"])
        self.assertFalse(by_key["instagram"]["logged_in"])

    def test_login_session_allows_adding_more_tabs_without_conflict(self) -> None:
        class MergeFakeWorker(FakeWorker):
            def __init__(self) -> None:
                super().__init__()
                self.merged: list[tuple[str, str]] = []

            def add_login_tabs_if_active(self, items: list[tuple[str, str]]) -> bool:
                self.merged.extend(items)
                return True

        worker = MergeFakeWorker()
        state = AppState(db=self.db, worker=worker)
        server = run_server(host="127.0.0.1", port=0, state=state)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            req = Request(
                f"http://127.0.0.1:{port}/api/browser/login",
                data=json.dumps({"platform": "hirist"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with _open(req) as resp:
                res = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(res["ok"])
            self.assertEqual(res["added_tabs"], 1)
            self.assertEqual(worker.merged[0][0], "Hirist.tech")

            # Also verify POST /api/cloud/import-session route
            worker.import_storage_state_b64 = lambda b64: 4
            req_imp = Request(
                f"http://127.0.0.1:{port}/api/cloud/import-session",
                data=json.dumps({"session_b64": "ZmFrZQ=="}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with _open(req_imp) as resp:
                imp_res = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(imp_res["ok"])
            self.assertEqual(imp_res["imported_cookies"], 4)
        finally:
            server.shutdown()
            server.server_close()

    def test_spaced_email_deobfuscation_and_cross_env_resume_fallback(self) -> None:
        from app.config import RESUMES_DIR

        emails = extract_hr_emails("Reach us at jobs @ acmecorp.io or info@nexthire-ai.com")
        self.assertEqual(emails, ["jobs@acmecorp.io"])

        sample_pdf = RESUMES_DIR / "test_cross_env_resume.pdf"
        sample_pdf.write_bytes(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n")
        try:
            self.db.update_profile(
                {
                    "email": "sender@gmail.com",
                    "gmail_mode": "smtp",
                    "gmail_app_password": "",
                    "resume_path": "/home/runner/work/repo/data/resumes/test_cross_env_resume.pdf",
                    "resume_name": "test_cross_env_resume.pdf",
                }
            )
            eid = self.db.add_email_item(
                {
                    "recipient_email": "jobs@acmecorp.io",
                    "company": "Acme",
                    "role_title": ".NET Developer",
                    "subject": "App",
                    "body": "Body",
                    "attachment_path": "/home/runner/work/repo/data/resumes/test_cross_env_resume.pdf",
                    "status": "approved",
                }
            )
            res = dispatch_single_email(self.db, eid)
            # Should fail at missing SMTP password rather than missing Resume PDF
            self.assertFalse(res["ok"])
            self.assertNotIn("resume pdf is required", res["error"].lower())
        finally:
            if sample_pdf.exists():
                sample_pdf.unlink()

    def test_qa_rejection_preferred_geo_and_4day_followup(self) -> None:
        from app.gmail_engine import queue_due_followups
        from app.human_browser import get_saved_portal_logins
        from app.personalizer import is_preferred_geo

        prof = self.db.get_profile()
        # QA / Tester role with C# must NOT score high for a Software Developer
        qa_score, _, _ = compute_job_match(prof, "C# Automation Tester", "C#, Selenium", "QA automation testing role")
        self.assertLess(qa_score, 45)

        # Geo rules: India & Remote Gulf/Germany/UK/US/Vietnam OK; foreign-locked or Canada onsite blocked
        self.assertTrue(is_preferred_geo("Noida / Gurgaon (Hybrid)", ".NET Developer"))
        self.assertTrue(is_preferred_geo("Remote - Germany / UK", ".NET Backend Engineer", "Fully remote across Europe and global"))
        self.assertTrue(is_preferred_geo("Dubai, UAE", "Senior .NET Engineer", "Remote work from anywhere"))
        self.assertFalse(is_preferred_geo("Remote (US Only)", ".NET Developer", "US Citizens / US work authorization required"))
        self.assertFalse(is_preferred_geo("Canada", "Senior .NET Developer", "Canada"))

        # 4-day follow-up queue creation
        eid = self.db.add_email_item(
            {
                "recipient_email": "hr@noida-dotnet.in",
                "company": "NoidaSoft",
                "role_title": "ASP.NET Core Developer",
                "subject": "Application for ASP.NET Core Developer at NoidaSoft",
                "body": "Initial body",
                "status": "sent",
            }
        )
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE email_queue SET sent_at = datetime('now', 'localtime', '-5 days') WHERE id = ?",
                (eid,),
            )
        q_cnt = queue_due_followups(self.db, days_wait=4, max_followups=3)
        self.assertEqual(q_cnt, 1)
        emails = self.db.list_emails()
        self.assertTrue(any(e["subject"].startswith("Re:") and e["status"] == "approved" for e in emails))

        # Cloudflare/WAF/tracking cookies must NOT mark unauthenticated portals as logged_in
        d_dir = Path(self.tmp.name) / "d2"
        p_dir = Path(self.tmp.name) / "p2"
        d_dir.mkdir(parents=True, exist_ok=True)
        p_dir.mkdir(parents=True, exist_ok=True)
        (d_dir / "cloud_session.json").write_text(
            json.dumps(
                {
                    "cookies": [
                        {"domain": ".glassdoor.co.in", "name": "cf_clearance", "value": "abc"},
                        {"domain": ".hirist.com", "name": "PHPSESSID", "value": "anon"},
                        {"domain": ".naukrigulf.com", "name": "isJsLoggedIn", "value": "0"},
                        {"domain": ".cutshort.io", "name": "cutshort_authentication", "value": "tok"},
                    ]
                }
            ),
            encoding="utf-8",
        )
        by_k = {s["key"]: s for s in get_saved_portal_logins(data_dir=d_dir, profile_dir=p_dir)}
        self.assertFalse(by_k["glassdoor"]["logged_in"])
        self.assertFalse(by_k["hirist"]["logged_in"])
        self.assertFalse(by_k["naukrigulf"]["logged_in"])
        self.assertTrue(by_k["cutshort"]["logged_in"])

    def test_cutshort_shine_slugs_expired_cookies_and_naukri_qa_safeguards(self) -> None:
        import time
        from app.human_browser import get_saved_portal_logins, is_login_wall
        from app.naukri_engine import _resolve_chatbot_answer
        from app.platforms_engine import build_platform_search_url

        dotnet_prof = {
            "target_role": "ASP.NET Core Developer / .NET Software Engineer",
            "tech_stack": "C#, ASP.NET Core 8, .NET 8, SQL Server 2022, Web API",
            "experience_years": "3",
            "notice_period": "Immediate / 15 Days",
            "current_ctc": "3 LPA",
            "expected_ctc": "6-11 LPA",
            "preferred_locations": "Noida, Gurgaon, Hybrid, Remote",
        }
        self.assertEqual(build_platform_search_url("cutshort", dotnet_prof), "https://cutshort.io/jobs/dotnet-jobs")
        shine_url = build_platform_search_url("shine", dotnet_prof)
        self.assertIn("dotnet-developer-jobs", shine_url)

        # Deterministic HR Q&A must answer profile-verified questions & refuse unknown skills
        self.assertEqual(_resolve_chatbot_answer("How many years of experience do you have in C# / .NET?", dotnet_prof), "3")
        self.assertEqual(_resolve_chatbot_answer("What is your notice period in days?", dotnet_prof), "15")
        self.assertEqual(_resolve_chatbot_answer("What is your expected CTC in lacs?", dotnet_prof), "8")
        self.assertEqual(_resolve_chatbot_answer("Are you comfortable relocating to Noida?", dotnet_prof), "Yes")
        self.assertEqual(_resolve_chatbot_answer("Please select the city you are currently residing or willing to relocate to", dotnet_prof), "Noida")
        self.assertEqual(_resolve_chatbot_answer("How many years of experience in SAP ABAP do you have?", dotnet_prof), "")

        # Persist & deduplicate missing questions cleanly
        qid1 = self.db.record_missing_question("naukri", "Conduent", ".NET Developer", "https://naukri.com/1", "Do you have healthcare EDI 837 experience?")
        qid2 = self.db.record_missing_question("naukri", "Conduent", ".NET Developer", "https://naukri.com/1", "Do you have healthcare EDI 837 experience?")
        self.assertEqual(qid1, qid2)
        self.assertEqual(len(self.db.list_missing_questions()), 1)

        # Expired LinkedIn li_at cookie must NOT report logged_in=True
        d_exp = Path(self.tmp.name) / "d_exp"
        p_exp = Path(self.tmp.name) / "p_exp"
        d_exp.mkdir(parents=True, exist_ok=True)
        p_exp.mkdir(parents=True, exist_ok=True)
        (d_exp / "cloud_session.json").write_text(
            json.dumps(
                {
                    "cookies": [
                        {"domain": ".linkedin.com", "name": "li_at", "value": "old", "expires": int(time.time()) - 3600},
                        {"domain": ".naukri.com", "name": "nauk_at", "value": "live", "expires": int(time.time()) + 3600},
                    ]
                }
            ),
            encoding="utf-8",
        )
        statuses = {s["key"]: s for s in get_saved_portal_logins(data_dir=d_exp, profile_dir=p_exp)}
        self.assertFalse(statuses["linkedin"]["logged_in"])
        self.assertTrue(statuses["naukri"]["logged_in"])

        # Login wall URL safeguard
        fake_page = MagicMock()
        fake_page.url = "https://www.shine.com/pages/myshine/job-apply-flow?job-apply-flow=true"
        self.assertIsNotNone(is_login_wall(fake_page))

    def test_sqlite_cookie_expiry_and_session_hydration(self) -> None:
        import sqlite3
        import time
        from app.human_browser import BrowserWorker, DATA_DIR, get_saved_portal_logins

        d_sql = Path(self.tmp.name) / "d_sql"
        p_sql = Path(self.tmp.name) / "p_sql"
        net_dir = p_sql / "Default" / "Network"
        d_sql.mkdir(parents=True, exist_ok=True)
        net_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(net_dir / "Cookies")
        conn.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT, expires_utc INTEGER)")
        now_filetime = int((time.time() + 11644473600.0) * 1_000_000)
        # Expired LinkedIn cookie in Chrome SQLite DB + valid Naukri cookie
        conn.execute("INSERT INTO cookies VALUES ('.linkedin.com', 'li_at', 'stale', ?)", (now_filetime - 3600 * 1_000_000,))
        conn.execute("INSERT INTO cookies VALUES ('.naukri.com', 'nauk_at', 'fresh', ?)", (now_filetime + 3600 * 1_000_000,))
        conn.commit()
        conn.close()

        statuses = {s["key"]: s for s in get_saved_portal_logins(data_dir=d_sql, profile_dir=p_sql)}
        self.assertFalse(statuses["linkedin"]["logged_in"])
        self.assertTrue(statuses["naukri"]["logged_in"])

        # _hydrate_context_from_saved_session must skip expired cookies and inject live ones
        state_file = d_sql / "cloud_session.json"
        state_file.write_text(
            json.dumps(
                {
                    "cookies": [
                        {"domain": ".linkedin.com", "name": "li_at", "value": "old", "expires": time.time() - 60},
                        {"domain": ".naukri.com", "name": "nauk_at", "value": "ok", "expires": time.time() + 3600},
                    ]
                }
            ),
            encoding="utf-8",
        )
        worker = BrowserWorker.__new__(BrowserWorker)
        worker._context = MagicMock()
        with patch("app.human_browser.DATA_DIR", d_sql):
            worker._hydrate_context_from_saved_session()
        worker._context.add_cookies.assert_called_once()
        added = worker._context.add_cookies.call_args[0][0]
        self.assertEqual([c["name"] for c in added], ["nauk_at"])

    def test_false_positive_cookies_live_verification_and_scheduler_multiplatform_apply(self) -> None:
        from app.human_browser import _inspect_live_portal_auth, get_saved_portal_logins
        from app.scheduler import DailyCloudScheduler

        # 1. Observed CDN/Analytics/Guest false-positive cookies must NOT mark logged_in=True
        d_fp = Path(self.tmp.name) / "d_fp"
        p_fp = Path(self.tmp.name) / "p_fp"
        d_fp.mkdir(parents=True, exist_ok=True)
        p_fp.mkdir(parents=True, exist_ok=True)
        (d_fp / "cloud_session.json").write_text(
            json.dumps(
                {
                    "cookies": [
                        {"domain": "www.nexthire.in", "name": "hcdn", "value": "1"},
                        {"domain": "apna.co", "name": "GCLB", "value": "x"},
                        {"domain": "platform.uplers.com", "name": "l", "value": "en"},
                        {"domain": "platform.uplers.com", "name": "source", "value": "web"},
                        {"domain": ".www.snaphunt.com", "name": "_cfuvid", "value": "abc"},
                        {"domain": "www.foundit.in", "name": "uniqueUserId", "value": "u1"},
                        {"domain": "www.hirist.com", "name": "filter", "value": "{}"},
                        {"domain": ".wellfound.com", "name": "notice_behavior", "value": "implied"},
                        {"domain": "www.instahyre.com", "name": "csrftoken", "value": "tok"},
                        {"domain": ".naukrigulf.com", "name": "isJsLoggedIn", "value": "1"},
                    ]
                }
            ),
            encoding="utf-8",
        )
        statuses = {s["key"]: s for s in get_saved_portal_logins(data_dir=d_fp, profile_dir=p_fp, db=self.db)}
        for k in ("nexthire", "apna", "uplers", "snaphunt", "foundit", "hirist", "wellfound", "instahyre", "naukrigulf"):
            self.assertFalse(statuses[k]["logged_in"], f"{k} must not false-positive")

        # 2. Live DB verification overrides ambiguous session cookies (e.g. Shine guest sessionid)
        (d_fp / "cloud_session.json").write_text(
            json.dumps({"cookies": [{"domain": "www.shine.com", "name": "sessionid", "value": "guest"}]}),
            encoding="utf-8",
        )
        self.db.set_portal_verification("shine", False, "Sign in / Login prompt visible")
        shine_st = {s["key"]: s for s in get_saved_portal_logins(data_dir=d_fp, profile_dir=p_fp, db=self.db)}["shine"]
        self.assertFalse(shine_st["logged_in"])
        self.assertEqual(shine_st["verified_state"], "login_needed")

        self.db.set_portal_verification("shine", True, "Shine dashboard confirmed live")
        shine_live = {s["key"]: s for s in get_saved_portal_logins(data_dir=d_fp, profile_dir=p_fp, db=self.db)}["shine"]
        self.assertTrue(shine_live["logged_in"])
        self.assertEqual(shine_live["verified_state"], "verified")

        # 3. _inspect_live_portal_auth distinguishes login redirect vs live dashboard & ignores footer reCAPTCHA badge
        from app.human_browser import detect_human_gate

        badge_page = MagicMock()
        badge_page.url = "https://in.jobrapido.com/?w=software+developer&l=india"
        badge_page.locator.return_value.inner_text.return_value = "18 jobs found. Protected by reCAPTCHA privacy policy."
        self.assertIsNone(detect_human_gate(badge_page))

        fake_page = MagicMock()
        fake_page.url = "https://www.shine.com/myshine/mydashboard/"
        fake_page.locator.return_value.first.inner_text.return_value = "My Shine Dashboard | Applied Jobs | Logout"
        fake_page.locator.return_value.filter.return_value.first.count.return_value = 0
        ok, reason = _inspect_live_portal_auth(fake_page, "shine")
        self.assertTrue(ok, reason)

        # 4. DailyCloudScheduler applies on verified logged-in portals (e.g. shine), not just Naukri
        class SyncFakeWorker:
            def get_status(self):
                return {"state": "idle"}

            def set_progress(self, *a, **kw):
                pass

            def should_stop(self):
                return False

            def submit(self, name, fn):
                fn(MagicMock(), self)
                return True

        sched = DailyCloudScheduler(self.db, SyncFakeWorker())  # type: ignore[arg-type]
        called_platforms: list[list[str]] = []

        def fake_mp_batch(page, worker, db, platforms=None):
            called_platforms.append(list(platforms or []))
            return {"applied": 2, "by_platform": {"shine": 2}, "blocked_portals": []}

        with (
            patch("app.human_browser.DATA_DIR", d_fp),
            patch("app.human_browser.BROWSER_PROFILE_DIR", p_fp),
            patch("cloud_runner.fetch_public_matching_jobs", return_value=([], {})),
            patch("cloud_runner.send_daily_summary_email", return_value=True),
            patch("app.contact_harvester.harvest_public_web_contacts", return_value={"found_emails": 0, "found_phones": 0}),
            patch("app.contact_harvester.harvest_via_google_browser", return_value={"found_emails": 0}),
            patch("app.naukri_engine.refresh_naukri_profile", return_value={"ok": True}),
            patch("app.naukri_engine.run_naukri_daily_batch", return_value={"applied": 1}),
            patch("app.platforms_engine.search_all_platforms", return_value={"summary": {"shine": 5}}),
            patch("app.platforms_engine.run_multiplatform_daily_batch", side_effect=fake_mp_batch),
            patch("app.linkedin_engine.search_linkedin_hiring_posts", return_value={"found": 0}),
            patch("app.linkedin_engine.search_linkedin_people", return_value={"found": 0}),
            patch("app.linkedin_engine.run_linkedin_daily_batch", return_value={"sent": 0}),
            patch("app.gmail_engine.queue_due_followups", return_value=0),
        ):
            res = sched.run_once_now()

        self.assertEqual(called_platforms, [["shine"]])
        self.assertEqual(res["portal_report"]["portal_applied"]["applied"], 3)
        self.assertEqual(res["portal_report"]["portal_applied"]["by_platform"], {"naukri": 1, "shine": 2})

    def test_learned_qa_memory_and_quota_replenishment_targets(self) -> None:
        from app.linkedin_engine import run_linkedin_daily_batch
        from app.naukri_engine import _resolve_chatbot_answer, run_naukri_daily_batch

        # 1. Resolved missing_questions answer must be learned & auto-reused
        qid = self.db.record_missing_question(
            "naukri", "Conduent", ".NET Developer", "https://naukri.com/c1", "Are you comfortable with 24x7 support?"
        )
        self.assertEqual(_resolve_chatbot_answer("Are you comfortable with 24x7 support?", self.profile, db=self.db), "")
        self.db.resolve_missing_question(qid, "Yes")
        self.assertEqual(_resolve_chatbot_answer("Are you comfortable with 24x7 support?", self.profile, db=self.db), "Yes")

        # 2. Naukri batch replenishes from page 2 until >=9/10 goal instead of stopping at 2/10
        self.db.update_profile({"min_naukri_match_score": 60, "daily_naukri_limit": 10})
        for idx in range(3):
            self.db.upsert_job(
                {
                    "source": "naukri",
                    "title": f".NET Developer {idx}",
                    "company": f"CoA-{idx}",
                    "match_score": 90,
                    "job_url": f"https://naukri.com/job-initial-{idx}",
                    "apply_type": "naukri_direct",
                    "status": "discovered",
                }
            )

        def fake_naukri_search(page, worker, db, max_jobs=20, page_num=1, query_override=""):
            ids = []
            for k in range(10):
                jid = db.upsert_job(
                    {
                        "source": "naukri",
                        "title": f".NET Core Dev p{page_num}-{k}",
                        "company": f"CoB-{page_num}-{k}",
                        "match_score": 85,
                        "job_url": f"https://naukri.com/job-p{page_num}-{query_override}-{k}",
                        "apply_type": "naukri_direct",
                        "status": "discovered",
                    }
                )
                ids.append(jid)
            return {"found": len(ids), "job_ids": ids}

        def fake_naukri_apply(page, worker, db, job_id):
            db.update_job_status(job_id, "applied", "Mock applied")
            return {"ok": True, "status": "applied"}

        class IdleWorker:
            def set_progress(self, *a, **kw):
                pass

            def should_stop(self):
                return False

        with (
            patch("app.naukri_engine.search_naukri_jobs", side_effect=fake_naukri_search),
            patch("app.naukri_engine.apply_single_job", side_effect=fake_naukri_apply),
            patch("app.naukri_engine.human_delay"),
        ):
            n_res = run_naukri_daily_batch(MagicMock(), IdleWorker(), self.db)  # type: ignore[arg-type]
        self.assertGreaterEqual(n_res["applied"], 9)

        # 3. LinkedIn batch skips unmessageable contacts & replenishes until >=6/7 goal
        self.db.update_profile({"daily_linkedin_limit": 7})
        for idx in range(3):
            self.db.upsert_linkedin_contact(
                {
                    "person_name": f"Init Lead {idx}",
                    "profile_url": f"https://linkedin.com/in/init-{idx}",
                    "relationship": "connection",
                    "status": "approved",
                }
            )

        def fake_li_search(page, worker, db, custom_query="", max_people=15, audience=""):
            ids = []
            for k in range(10):
                cid = db.upsert_linkedin_contact(
                    {
                        "person_name": f"Recruiter {audience}-{k}",
                        "profile_url": f"https://linkedin.com/in/{audience}-{k}",
                        "relationship": "connection",
                        "status": "approved",
                    }
                )
                ids.append(cid)
            return {"found": len(ids), "contact_ids": ids}

        def fake_li_send(page, worker, db, contact_id, auto_skip_unmessageable=False):
            if contact_id % 3 == 0 and auto_skip_unmessageable:
                db.update_linkedin_contact(contact_id, {"status": "skipped"})
                return {"ok": False, "skipped": True}
            db.update_linkedin_contact(contact_id, {"status": "sent", "sent_at": now_local_str()})
            return {"ok": True}

        with (
            patch("app.linkedin_engine.search_linkedin_people", side_effect=fake_li_search),
            patch("app.linkedin_engine.send_single_linkedin_outreach", side_effect=fake_li_send),
            patch("app.linkedin_engine.human_delay"),
        ):
            l_res = run_linkedin_daily_batch(MagicMock(), IdleWorker(), self.db)  # type: ignore[arg-type]
        self.assertGreaterEqual(l_res["sent"], 6)

        # 4. Greeting junk in missing_questions is filtered/auto-resolved cleanly, & portals target min(limit-1)/limit
        from app.platforms_engine import run_multiplatform_daily_batch

        self.db.record_missing_question("naukri", "Vlink", "Dot Net", "https://naukri.com/v1", "Thank you for your responses.")
        self.assertEqual(self.db.list_missing_questions(), [])
        self.assertEqual(_resolve_chatbot_answer("How many years of experience do you have?", {}), "4")

        for idx in range(2):
            self.db.upsert_job(
                {
                    "source": "shine",
                    "title": f".NET Shine {idx}",
                    "company": f"ShineCo-{idx}",
                    "match_score": 88,
                    "job_url": f"https://shine.com/j{idx}",
                    "status": "discovered",
                }
            )

        def fake_shine_search(page, worker, db, platform_key, max_jobs=14, skip_on_gate=True):
            for k in range(10):
                db.upsert_job(
                    {
                        "source": platform_key,
                        "title": f".NET Core Shine {k}",
                        "company": f"ShineCo-R-{k}",
                        "match_score": 80,
                        "job_url": f"https://shine.com/replenish-{k}",
                        "status": "discovered",
                    }
                )
            return {"found": 10}

        def fake_plat_apply(page, worker, db, job_id):
            db.update_job_status(job_id, "applied", "Mock applied")
            return {"ok": True, "status": "applied"}

        with (
            patch("app.platforms_engine.search_platform_jobs", side_effect=fake_shine_search),
            patch("app.platforms_engine.apply_platform_job", side_effect=fake_plat_apply),
            patch("app.platforms_engine.human_delay"),
        ):
            mp_res = run_multiplatform_daily_batch(MagicMock(), IdleWorker(), self.db, platforms=["shine"])  # type: ignore[arg-type]
        self.assertGreaterEqual(mp_res["by_platform"]["shine"], 7)

    def test_phase2_cooldown_expired_cleaner_funnel_and_portal_modes(self) -> None:
        from app.human_browser import get_saved_portal_logins, is_job_expired_or_closed
        from app.platforms_engine import PLATFORM_SPECS

        # 1. Portal capability modes
        self.assertEqual(PLATFORM_SPECS["shine"].mode, "direct_apply")
        self.assertEqual(PLATFORM_SPECS["jobrapido"].mode, "discovery_only")
        self.assertEqual(PLATFORM_SPECS["indeed"].mode, "captcha_gated")
        hub_map = {s["key"]: s for s in get_saved_portal_logins(db=self.db)}
        self.assertEqual(hub_map["jobrapido"]["mode"], "discovery_only")

        # 2. Expired listing detector
        exp_page = MagicMock()
        exp_page.url = "https://www.naukri.com/job-listings-123"
        exp_page.locator.return_value.first.inner_text.return_value = "Sorry, this job is no longer accepting applications."
        self.assertIsNotNone(is_job_expired_or_closed(exp_page))

        # 3. 30-day Company / HR Cooldown + Follow-up exemption
        jid = self.db.upsert_job(
            {
                "source": "naukri",
                "title": ".NET Engineer",
                "company": "FinTech Labs Pvt. Ltd.",
                "match_score": 88,
                "job_url": "https://naukri.com/fintech-1",
                "status": "discovered",
            }
        )
        self.db.update_job_status(jid, "applied", "Applied")
        self.assertTrue(self.db.is_company_or_hr_on_cooldown(company="FinTech Labs"))
        blocked_eid = self.db.add_email_item(
            {
                "recipient_email": "hr@fintechlabs.in",
                "company": "FinTech Labs",
                "role_title": ".NET Developer",
                "subject": "Application",
                "body": "Hi",
                "status": "approved",
            }
        )
        self.assertEqual(blocked_eid, 0)
        followup_eid = self.db.add_email_item(
            {
                "recipient_email": "hr@fintechlabs.in",
                "company": "FinTech Labs",
                "role_title": ".NET Developer",
                "subject": "Re: Follow up on .NET Developer",
                "body": "Hi",
                "status": "approved",
                "send_method": "smtp_followup",
            }
        )
        self.assertGreater(followup_eid, 0)

        # 4. Stale job archiver & funnel metrics
        old_jid = self.db.upsert_job(
            {
                "source": "cutshort",
                "title": "Old .NET Job",
                "company": "OldCo",
                "match_score": 75,
                "job_url": "https://cutshort.io/job/old-1",
                "status": "discovered",
            }
        )
        with self.db.connect() as conn:
            conn.execute("UPDATE jobs SET created_at = datetime('now', 'localtime', '-30 days') WHERE id = ?", (old_jid,))
        archived_cnt = self.db.archive_stale_jobs(days=21)
        self.assertEqual(archived_cnt, 1)
        funnel = self.db.get_funnel_metrics()
        self.assertEqual(funnel["jobs_expired"], 1)
        self.assertGreaterEqual(funnel["jobs_applied_total"], 1)

    def test_login_session_does_not_reopen_tabs_and_wait_survives_storage_error(self) -> None:
        from app.human_browser import BrowserWorker, has_google_account_session, prefill_login_email, run_portal_login_session

        d_g = Path(self.tmp.name) / "d_g"
        p_g = Path(self.tmp.name) / "p_g"
        d_g.mkdir(parents=True, exist_ok=True)
        p_g.mkdir(parents=True, exist_ok=True)
        self.assertFalse(has_google_account_session(data_dir=d_g, profile_dir=p_g))
        (d_g / "cloud_session.json").write_text(
            json.dumps({"cookies": [{"domain": ".google.com", "name": "SID", "value": "g1"}]}),
            encoding="utf-8",
        )
        self.assertTrue(has_google_account_session(data_dir=d_g, profile_dir=p_g))

        fake_inp = MagicMock()
        fake_inp.count.return_value = 1
        fake_inp.is_visible.return_value = True
        fake_inp.input_value.return_value = ""
        fake_loc = MagicMock()
        fake_loc.first = fake_inp
        fake_page = MagicMock()
        fake_page.locator.return_value = fake_loc
        fake_page.context.pages = [fake_page]
        self.assertTrue(prefill_login_email(fake_page, "nishantupadhya567@gmail.com"))
        fake_inp.fill.assert_called_once_with("nishantupadhya567@gmail.com", timeout=1500)

        # Record stale verified=0 for naukri, then confirm run_portal_login_session clears it when cookie arrives
        # and NEVER invokes verify_portal_logins in a loop over the login tab
        self.db.set_portal_verification("naukri", False, "Old failure")
        fake_worker = MagicMock()
        fake_worker.wait_for_human.return_value = True
        with patch("app.human_browser.verify_portal_logins") as m_ver, patch(
            "app.human_browser.get_saved_portal_logins",
            return_value=[{"key": "naukri", "cookie_logged_in": True}],
        ):
            res = run_portal_login_session(
                fake_page,
                fake_worker,
                self.db,
                [{"key": "naukri", "label": "Naukri.com", "login_url": "https://www.naukri.com/nlogin/login", "domains": ("naukri.com",)}],
                user_email="nishantupadhya567@gmail.com",
            )
        self.assertTrue(res["ready"])
        m_ver.assert_not_called()
        self.assertNotIn("naukri", self.db.get_portal_verifications())

        # wait_for_human must NOT call storage_state() in a periodic loop or exit prematurely
        w = BrowserWorker.__new__(BrowserWorker)
        w._lock = __import__("threading").Lock()
        w._resume_event = __import__("threading").Event()
        w._pending_login_tabs = __import__("queue").Queue()
        w._export_done_evt = None
        w._stop_requested = False
        w.status = {"state": "idle", "current_task": "", "message": "", "human_prompt": "", "progress": {"done": 0, "total": 0}}
        fake_ctx = MagicMock()
        fake_ctx.pages = [fake_page]
        w._context = fake_ctx
        __import__("threading").Timer(0.9, w.resume_from_human).start()
        t0 = __import__("time").monotonic()
        ok_wait = w.wait_for_human("Waiting on login")
        self.assertTrue(ok_wait)
        self.assertGreaterEqual(__import__("time").monotonic() - t0, 0.7)
        self.assertEqual(fake_ctx.storage_state.call_count, 0)

        # Clicking a batch whose tab is already open must bring it to front and clear 'Adding login tab(s)...'
        fake_existing = MagicMock()
        fake_existing.url = "https://apna.co/login"
        w2 = BrowserWorker.__new__(BrowserWorker)
        w2._lock = __import__("threading").Lock()
        w2._resume_event = __import__("threading").Event()
        w2._pending_login_tabs = __import__("queue").Queue()
        w2._export_done_evt = None
        w2._stop_requested = False
        w2.status = {"state": "waiting_human", "current_task": "Account Login Session", "message": "Waiting", "human_prompt": "Waiting", "progress": {"done": 1, "total": 1}}
        ctx2 = MagicMock()
        ctx2.pages = [fake_existing]
        w2._context = ctx2
        self.assertTrue(w2.add_login_tabs_if_active([("Apna Jobs", "https://apna.co/login")]))
        __import__("threading").Timer(0.9, w2.resume_from_human).start()
        w2.wait_for_human("Opened...")
        fake_existing.bring_to_front.assert_called_once()
        self.assertNotIn("Adding login tab(s)", w2.status["message"])

    def test_apna_live_auth_detects_token_cookies_and_localstorage(self) -> None:
        from app.human_browser import _inspect_live_portal_auth, get_saved_portal_logins

        apna_page = MagicMock()
        apna_page.url = "https://apna.co/"
        apna_page.locator.return_value.inner_text.return_value = "Jobs in Delhi NCR"
        apna_page.locator.return_value.filter.return_value.first.count.return_value = 0
        apna_page.context.cookies.return_value = [
            {"name": "authToken", "value": "jwt_tok"},
            {"name": "userId", "value": "3635359"},
        ]
        apna_page.evaluate.return_value = True
        with patch("app.human_browser.detect_human_gate", return_value=None), patch("app.human_browser.is_login_wall", return_value=None):
            ok, reason = _inspect_live_portal_auth(apna_page, "apna")
        self.assertTrue(ok)
        self.assertIn("Apna Jobs", reason)

        # False analytics-only Apna cookies (no authToken) must stay logged_in=False
        d_ap = Path(self.tmp.name) / "d_ap"
        p_ap = Path(self.tmp.name) / "p_ap"
        d_ap.mkdir(parents=True, exist_ok=True)
        p_ap.mkdir(parents=True, exist_ok=True)
        (d_ap / "cloud_session.json").write_text(
            json.dumps({"cookies": [{"domain": ".apna.co", "name": "_ga", "value": "123"}, {"domain": "www.glassdoor.co.in", "name": "gdId", "value": "abc"}]}),
            encoding="utf-8",
        )
        by_k = {s["key"]: s for s in get_saved_portal_logins(data_dir=d_ap, profile_dir=p_ap)}
        self.assertFalse(by_k["apna"]["logged_in"])
        self.assertFalse(by_k["glassdoor"]["logged_in"])

        # Hirist, Cutshort, and Shine authenticated tokens/localStorage must verify True
        with patch("app.human_browser.detect_human_gate", return_value=None), patch("app.human_browser.is_login_wall", return_value=None):
            hirist_page = MagicMock()
            hirist_page.url = "https://www.hirist.tech/my-jobs"
            hirist_page.locator.return_value.inner_text.return_value = "Jobs"
            hirist_page.context.cookies.return_value = [{"name": "hirist_seeker_enc", "value": "x" * 40}]
            ok_h, _ = _inspect_live_portal_auth(hirist_page, "hirist")
            self.assertTrue(ok_h)

            cs_page = MagicMock()
            cs_page.url = "https://cutshort.io/profile"
            cs_page.locator.return_value.inner_text.return_value = "Cutshort"
            cs_page.context.cookies.return_value = [{"name": "cutshort_authentication", "value": "tok_" + "y" * 20}]
            ok_c, _ = _inspect_live_portal_auth(cs_page, "cutshort")
            self.assertTrue(ok_c)

            sh_page = MagicMock()
            sh_page.url = "https://www.shine.com/myshine/mydashboard/"
            sh_page.locator.return_value.inner_text.return_value = "Dashboard"
            sh_page.context.cookies.return_value = [{"name": "sessionid", "value": "sess_" + "z" * 20}]
            sh_page.evaluate.return_value = True
            ok_s, _ = _inspect_live_portal_auth(sh_page, "shine")
            self.assertTrue(ok_s)

    def test_compact_gzb64_session_encode_decode(self) -> None:
        from app.human_browser import decode_storage_state_b64, encode_storage_state_b64

        payload = {
            "cookies": [
                {"name": f"li_at_{i}", "value": "v" * 220, "domain": ".linkedin.com", "path": "/"}
                for i in range(180)
            ] + [
                {"name": "ad_trk", "value": "x" * 220, "domain": ".doubleclick.net", "path": "/"}
                for _ in range(30)
            ],
            "origins": [{"origin": "https://apna.co", "localStorage": [{"name": "authToken", "value": "tok"}]}],
        }
        raw = json.dumps(payload).encode("utf-8")
        encoded = encode_storage_state_b64(raw, max_plain_b64_bytes=1000)
        self.assertTrue(encoded.startswith("gzb64:"))
        self.assertLess(len(encoded), 48000)

        decoded = json.loads(decode_storage_state_b64(encoded).decode("utf-8"))
        self.assertEqual(len(decoded["cookies"]), 180)
        self.assertTrue(all(".linkedin.com" in c["domain"] for c in decoded["cookies"]))
        self.assertEqual(decoded["origins"][0]["origin"], "https://apna.co")

    def test_prepare_daily_email_candidates_promotes_high_match_within_quota(self) -> None:
        from app.gmail_engine import prepare_daily_email_candidates

        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "test.db")
            profile = db.update_profile({"min_naukri_match_score": 60, "resume_path": ""})
            jid = db.upsert_job(
                {
                    "source": "naukri",
                    "title": "ASP.NET Core Dev",
                    "company": "PromotedCo",
                    "location": "Remote",
                    "match_score": 85,
                    "job_url": "https://example.com/j/promoted",
                    "status": "discovered",
                }
            )
            db.add_email_item(
                {
                    "job_id": jid,
                    "recipient_email": "hr@promotedco.com",
                    "company": "PromotedCo",
                    "role_title": "ASP.NET Core Dev",
                    "subject": "Subj",
                    "body": "Body",
                    "status": "pending_review",
                }
            )
            cands = prepare_daily_email_candidates(
                db,
                profile,
                [{"company": "FeedCo", "title": ".NET Engineer", "hr_email": "jobs@feedco.com"}],
                remaining=5,
            )
            emails = {c["recipient_email"] for c in cands}
            self.assertIn("hr@promotedco.com", emails)
            self.assertIn("jobs@feedco.com", emails)

    def test_external_form_submit_ignores_invalid_footer_newsletter_form(self) -> None:
        from app.naukri_engine import _collect_required_form_issues, _is_external_application_confirmed, _submit_completed_external_form
        from playwright.sync_api import sync_playwright

        html = """<!doctype html><html><body>
          <form id="app-form">
            <label for="fn">Resume &amp; Application</label>
            <input id="fn" name="full_name" required value="Nishant Upadhyay" />
            <button type="submit" id="btn-submit">Submit Application</button>
          </form>
          <footer>
            <form id="newsletter">
              <input type="email" name="news_email" required value="" />
              <button type="submit">Subscribe</button>
            </form>
          </footer>
        </body></html>"""
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_content(html)
            page.locator("#app-form").evaluate("f => f.addEventListener('submit', e => { e.preventDefault(); document.body.insertAdjacentHTML('beforeend', '<p>Application submitted</p>'); })")
            issues = _collect_required_form_issues(page)
            self.assertEqual(issues, [])
            submitted, _ = _submit_completed_external_form(page)
            self.assertTrue(submitted)
            self.assertTrue(_is_external_application_confirmed(page))
            browser.close()

    def test_closed_page_recovery_url_dedupe_tutorial_filter_and_german_confirm(self) -> None:
        from app.contact_harvester import _is_relevant_tech_post
        from app.db import canonical_job_url
        from app.human_browser import ensure_alive_page
        from app.naukri_engine import _is_external_application_confirmed
        from app.personalizer import extract_hr_emails
        from playwright.sync_api import sync_playwright

        # 1. Closed page auto-recovery via worker.recover_page
        class _DeadPage:
            def is_closed(self) -> bool:
                return True

        class _Worker:
            def recover_page(self) -> str:
                return "alive_page"

        self.assertEqual(ensure_alive_page(_DeadPage(), _Worker()), "alive_page")

        # 2. Tracking param canonicalization preserves job IDs
        u1 = "https://www.shine.com/jobs/net-dev/acme/20184741?jobtype=cr&position_in_results=4"
        u2 = "https://www.shine.com/jobs/net-dev/acme/20184741?jobtype=rs&position_in_results=9"
        self.assertEqual(canonical_job_url(u1), canonical_job_url(u2))
        self.assertIn("jk=abc123", canonical_job_url("https://in.indeed.com/viewjob?jk=abc123&utm_source=feed"))

        # 3. Tutorial/support filtering blocks W3Schools & maps@/help@/sales@
        prof = {"target_role": "ASP.NET Core Developer", "tech_stack": "C#, .NET 8"}
        self.assertFalse(
            _is_relevant_tech_post(prof, "Learn C# Tutorial free online", "C# Tutorial (C Sharp)", "https://www.w3schools.com/cs/index.php")
        )
        self.assertTrue(
            _is_relevant_tech_post(prof, "We are hiring ASP.NET Core Developer in Noida. Send resume to hr@acme.in", "Hiring .NET Dev", "https://linkedin.com/posts/acme-hiring")
        )
        self.assertEqual(extract_hr_emails("Contact help@w3schools.com sales@w3schools.com maps@delhivery.com or talent@acme.in"), ["talent@acme.in"])

        # 4. Multilingual confirmation detection (German)
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_content("<html><body><h1>Vielen Dank für deine Bewerbung!</h1></body></html>")
            self.assertTrue(_is_external_application_confirmed(page))
            browser.close()

    def test_360_geo_priority_b2b_inquiry_guard_and_honest_metrics(self) -> None:
        from app.command_360 import build_360_snapshot
        from app.naukri_engine import is_employer_inquiry_form
        from app.personalizer import compose_it_park_referral_message, geo_priority_tier
        from playwright.sync_api import sync_playwright

        # 1. Geo ranking: Noida/Greater Noida (0) < Gurgaon/Delhi (1) < India (2) < Foreign Remote (3)
        self.assertEqual(geo_priority_tier("Greater Noida, UP"), 0)
        self.assertEqual(geo_priority_tier("Sector 62, Noida"), 0)
        self.assertEqual(geo_priority_tier("Gurgaon, Haryana"), 1)
        self.assertEqual(geo_priority_tier("Bengaluru, India"), 2)
        self.assertEqual(geo_priority_tier("Remote, Europe"), 3)

        # 2. Unique IT Park referral generation
        prof = {"full_name": "Nishant Upadhyay", "experience_years": "4", "notice_period": "Immediate Joiner"}
        m1 = compose_it_park_referral_message(prof, "Coforge", "Sector 62")
        m2 = compose_it_park_referral_message(prof, "HCLTech", "Sector 135")
        self.assertNotEqual(m1, m2)
        self.assertIn("Sector 62", m1)
        self.assertIn("Sector 135", m2)

        # 3. Block employer B2B staffing inquiry forms while permitting candidate job forms
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_content("<form><h2>Request Staffing</h2><input placeholder='Official Email' /><textarea placeholder='Tell us about your project'></textarea></form>")
            self.assertTrue(bool(is_employer_inquiry_form(page)))
            page.set_content("<form><h2>Job Application</h2><input type='file' aria-label='Upload Resume' /><input placeholder='Years of experience' /></form>")
            self.assertEqual(is_employer_inquiry_form(page), "")
            browser.close()

        # 4. 360 snapshot & prep persistence keep unsubmitted jobs separate from applied
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "t360.db")
            db.upsert_job({"source": "naukri", "title": ".NET Dev", "company": "A", "status": "needs_human", "job_url": "https://x.com/1"})
            fid = db.add_or_update_followup({"company": "Mindtel", "phone": "9289321112", "fee_free_confirmed": 1, "call_status": "called"})
            self.assertGreater(fid, 0)
            db.save_prep_progress("csharp_dotnet", 30, True, "Practiced async/await")
            snap = build_360_snapshot(db)
            self.assertEqual(snap["metrics"]["portal_applied_today"], 0)
            self.assertEqual(snap["metrics"]["needs_human_unsubmitted"], 1)
            self.assertEqual(snap["metrics"]["followups_done_today"], 1)
            self.assertEqual(snap["metrics"]["prep_minutes_today"], 30)

    def test_gemini_ai_brain_tailored_email_and_custom_qa_fallback(self) -> None:
        from unittest.mock import patch
        from app.naukri_engine import _resolve_chatbot_answer
        from app.personalizer import compose_human_email

        prof = {
            "full_name": "Nishant Upadhyay",
            "email": "nishant@example.com",
            "target_role": "ASP.NET Core Developer",
            "experience_years": "4",
            "tech_stack": "C#, ASP.NET Core 8, SQL Server, Azure",
            "gemini_api_key": "fake-gemini-key",
        }

        class _FakeResp:
            status_code = 200

            def __init__(self, text: str) -> None:
                self._text = text

            def json(self) -> dict:
                return {"candidates": [{"content": {"parts": [{"text": self._text}]}}]}

        with patch("app.ai_brain.requests.post", return_value=_FakeResp('{"subject": "ASP.NET Core Backend Role at Acme", "body": "' + ("x" * 95) + '"}')):
            subj, body = compose_human_email(prof, "Priya", "Acme", ".NET 8 Developer", ["C#"], "ERP API role")
            self.assertEqual(subj, "ASP.NET Core Backend Role at Acme")
            self.assertEqual(len(body), 95)

        with patch("app.ai_brain.requests.post", return_value=_FakeResp("4 years building REST APIs in ASP.NET Core.")):
            ans = _resolve_chatbot_answer("Briefly describe your REST API experience?", prof)
            self.assertIn("REST APIs", ans)

        # Compliance/visa questions must NEVER reach AI and stay strictly blocked
        with patch("app.ai_brain.requests.post", return_value=_FakeResp("Yes")):
            self.assertEqual(_resolve_chatbot_answer("Do you require visa sponsorship?", prof), "")

        # Graceful fallback to template when AI fails/returns garbage
        with patch("app.ai_brain.requests.post", side_effect=RuntimeError("offline")):
            subj2, body2 = compose_human_email(prof, "Priya", "Acme", ".NET 8 Developer", ["C#"], "ERP API role")
            self.assertIn("Acme", subj2)
            self.assertIn("Nishant Upadhyay", body2)


if __name__ == "__main__":
    unittest.main()
