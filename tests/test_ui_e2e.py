"""End-to-end Playwright browser UI & responsive layout tests."""

from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from playwright.sync_api import sync_playwright

from app.db import Database
from app.server import AppState, run_server


class FakeWorker:
    def get_status(self) -> dict:
        return {
            "state": "idle",
            "current_task": "",
            "message": "Ready",
            "human_prompt": "",
            "progress": {"done": 0, "total": 0},
        }

    def submit(self, name: str, fn) -> bool:
        return True

    def resume_from_human(self) -> None:
        return None

    def request_stop(self) -> None:
        return None


class UiE2ETests(unittest.TestCase):
    def test_dashboard_ui_flows_and_responsive_layout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "ui_test.db")
            server = run_server("127.0.0.1", 0, AppState(db=db, worker=FakeWorker()))
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            base_url = f"http://127.0.0.1:{port}"

            try:
                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=True)
                    context = browser.new_context(viewport={"width": 1280, "height": 840})
                    page = context.new_page()

                    errors: list[str] = []
                    page.on("pageerror", lambda err: errors.append(f"pageerror: {err}"))
                    page.on(
                        "console",
                        lambda msg: errors.append(f"console.{msg.type}: {msg.text}")
                        if msg.type == "error"
                        else None,
                    )

                    page.goto(base_url, wait_until="networkidle")
                    self.assertIn("Daily Job Apply Studio", page.title())
                    page.wait_for_selector("#funnel-metrics-strip .funnel-pill")
                    self.assertTrue(page.is_visible("#btn-run-autopilot"))
                    self.assertTrue(page.is_visible("#funnel-metrics-strip"))

                    # Hidden elements must actually stay invisible when [hidden] is set
                    self.assertFalse(page.is_visible("#human-alert"), "human-alert should be hidden")
                    self.assertFalse(page.is_visible("#btn-stop-inline"), "btn-stop-inline should be hidden")
                    self.assertFalse(page.is_visible("#toast-region"), "toast-region should be hidden")
                    self.assertFalse(page.is_visible("#panel-naukri"), "inactive tab panel should be hidden")

                    # Test Custom Questions Trainer UI & inline persistence
                    db.record_missing_question("naukri", "Conduent", ".NET Dev", "https://naukri.com/x", "Do you have Azure DevOps CI/CD experience?")
                    page.reload(wait_until="networkidle")
                    page.click("#tab-naukri")
                    self.assertTrue(page.is_visible("#qa-trainer-card"))
                    page.fill("#qa-trainer-card input", "Yes")
                    page.click("button[data-action='save-qa']")
                    page.locator("#qa-trainer-card").wait_for(state="hidden", timeout=4000)
                    self.assertFalse(page.is_visible("#qa-trainer-card"))
                    page.click("#tab-gmail")

                    # Check no horizontal overflow on desktop and no tablist overflow at 900px
                    overflow_desktop = page.evaluate(
                        "document.documentElement.scrollWidth > window.innerWidth"
                    )
                    self.assertFalse(overflow_desktop, "Horizontal overflow on desktop")

                    page.set_viewport_size({"width": 900, "height": 800})
                    tablist_overflow = page.evaluate(
                        "document.querySelector('.tablist').scrollWidth > document.querySelector('.tablist').clientWidth"
                    )
                    self.assertFalse(tablist_overflow, "Tablist should fit without scrolling at 900px")
                    page.set_viewport_size({"width": 1280, "height": 840})

                    # Switch to Profile & Resume tab and test Login Hub + validation + saving
                    page.click("#tab-profile")
                    self.assertTrue(page.is_visible("#login-hub-grid"))
                    self.assertTrue(page.is_visible(".wizard-card"))
                    self.assertTrue(page.is_visible("#btn-verify-logins"))
                    self.assertEqual(page.locator("[data-login-portal]").count(), 25)
                    self.assertEqual(page.locator(".mode-badge").count(), 25)
                    page.click("#form-profile button[type='submit']")
                    self.assertEqual(page.get_attribute("#pf-full-name", "aria-invalid"), "true")

                    page.fill("#pf-full-name", "Nishant Upadhyay")
                    page.fill("#pf-email", "nishant@example.com")
                    page.fill("#pf-role", "Full-Stack Developer")
                    page.fill("#pf-stack", "React, Node.js, Python, SQL")
                    page.locator("#pf-lim-linkedin").fill("6")
                    page.locator("#pf-lim-linkedin").dispatch_event("input")
                    self.assertEqual(page.inner_text("#val-lim-linkedin"), "6 / day")
                    page.click("#form-profile button[type='submit']")
                    page.wait_for_timeout(300)

                    # Reload and ensure persisted
                    page.reload(wait_until="networkidle")
                    page.click("#tab-profile")
                    self.assertEqual(page.input_value("#pf-role"), "Full-Stack Developer")

                    # Gmail modal: add HR email & verify table row + edit modal + new harvester UI
                    page.click("#tab-gmail")
                    self.assertTrue(page.is_visible("#harvest-source-select"))
                    self.assertTrue(page.is_visible("#btn-harvest-contacts"))
                    page.select_option("#harvest-source-select", "instagram")
                    page.click("#btn-harvest-contacts")
                    page.wait_for_timeout(150)

                    page.click("#btn-add-hr-emails")
                    page.fill("#inp-hr-bulk", "hr@acme.in | Acme Tech | Full-Stack Developer | Priya")
                    page.click("#form-hr-emails button[type='submit']")
                    page.wait_for_selector("text=hr@acme.in")

                    page.click("button[data-action='edit-email']")
                    page.fill("#edit-subject", "Custom Subject for Acme")
                    page.click("#form-edit-message button[type='submit']")
                    page.wait_for_selector("text=Custom Subject for Acme")

                    # Naukri tab: paste manual job, search, & pagination check
                    page.click("#tab-naukri")
                    page.click("#btn-add-manual-job")
                    page.fill("#inp-job-title", "Python React Engineer")
                    page.fill("#inp-job-company", "NovaSoft")
                    page.fill("#inp-job-desc", "Looking for React and Python engineer.")
                    page.click("#form-manual-job button[type='submit']")
                    page.wait_for_selector("text=Python React Engineer")
                    self.assertTrue(page.is_visible("#jobs-pagination"))
                    page.fill("#job-search-input", "NovaSoft")
                    self.assertTrue(page.is_visible("text=Python React Engineer"))
                    page.fill("#job-search-input", "")

                    # LinkedIn tab: add person
                    page.click("#tab-linkedin")
                    page.click("#btn-add-linkedin-person")
                    page.fill("#inp-li-name", "Ananya Sharma")
                    page.fill("#inp-li-url", "https://www.linkedin.com/in/ananya-test")
                    page.fill("#inp-li-company", "Razorpay")
                    page.fill("#inp-li-headline", "Technical Recruiter")
                    page.click("#form-linkedin-person button[type='submit']")
                    page.wait_for_selector("text=Ananya Sharma")

                    # 360 Plan tab: follow-up call, IT park referral, & interview prep
                    page.click("#tab-360")
                    self.assertTrue(page.is_visible("#metrics-360-strip"))
                    self.assertTrue(page.is_visible("#prep-modules-grid"))
                    page.fill("#fu-company", "Mindtel Testing")
                    page.fill("#fu-phone", "9289321112")
                    page.click("#form-add-followup-360 button[type='submit']")
                    page.wait_for_selector("text=Mindtel Testing")

                    page.fill("#ref-company", "Sector63Cloud")
                    page.click("#form-add-referral-360 button[type='submit']")
                    page.wait_for_selector("text=Sector63Cloud")

                    page.click("[data-prep-card='csharp_dotnet'] button[data-action='save-prep-360']")
                    page.wait_for_timeout(200)
                    self.assertIn("20", page.inner_text("#metrics-360-strip"))

                    # Activity Log tab + Theme toggle
                    page.click("#tab-logs")
                    page.wait_for_selector("text=Updated job profile")
                    page.click("#btn-theme-toggle")
                    self.assertEqual(page.get_attribute("html", "data-theme"), "dark")

                    # Mobile viewport check (390x844)
                    page.set_viewport_size({"width": 390, "height": 844})
                    page.wait_for_timeout(200)
                    overflow_mobile = page.evaluate(
                        "document.documentElement.scrollWidth > window.innerWidth"
                    )
                    self.assertFalse(overflow_mobile, "Horizontal overflow on mobile")

                    self.assertEqual(errors, [], f"Browser errors occurred: {errors}")
                    browser.close()
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
