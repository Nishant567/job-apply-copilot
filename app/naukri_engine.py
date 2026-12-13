"""Naukri & external company career site job finder and human-paced apply engine."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

from playwright.sync_api import Page

from .config import NAUKRI_DELAY_RANGE, RESUMES_DIR
from .db import Database
from .human_browser import (
    BrowserWorker,
    detect_human_gate,
    human_click,
    human_delay,
    human_scroll,
    human_type,
)
from .personalizer import (
    compose_human_email,
    compute_job_match,
    extract_hr_emails,
    extract_hr_phones,
    parse_skills,
)


def build_naukri_search_url(profile: dict[str, Any]) -> str:
    """Build a Naukri job search URL tailored to the user's role, skills, and location."""
    role = (profile.get("target_role") or "Software Developer").strip()
    skills = parse_skills(profile.get("tech_stack", ""))[:4]
    exp = re.sub(r"[^\d]", "", str(profile.get("experience_years") or ""))
    locations = parse_skills(profile.get("preferred_locations", ""))[:3]

    slug_base = re.sub(r"[^a-z0-9]+", "-", role.lower()).strip("-") or "software-developer"
    keywords = " ".join([role] + skills).strip()
    url = f"https://www.naukri.com/{slug_base}-jobs?k={quote_plus(keywords)}"
    if exp:
        url += f"&experience={exp}"
    if locations:
        url += f"&l={quote_plus(', '.join(locations))}"
    return url


def _is_naukri_login_required(page: Page) -> bool:
    url = (page.url or "").lower()
    if "naukri.com/nlogin" in url:
        return True
    try:
        login_drawer = page.locator(".login-layer, form[name='login-form'], input[placeholder*='Enter your active Email ID']").first
        return login_drawer.is_visible(timeout=800)
    except Exception:
        return False


def search_naukri_jobs(
    page: Page,
    worker: BrowserWorker,
    db: Database,
    max_jobs: int = 20,
) -> dict[str, Any]:
    """Search Naukri for matching jobs, score them, and extract any HR emails."""
    profile = db.get_profile()
    search_url = build_naukri_search_url(profile)
    worker.set_progress(0, max_jobs, "Opening Naukri job search...")
    try:
        page.goto(search_url, wait_until="domcontentloaded", timeout=25000)
    except Exception as exc:
        msg = "Naukri search timed out — retrying or skipping safely"
        db.log_activity("naukri", "Job search timeout", "warn", str(exc)[:160])
        return {"found": 0, "error": msg}
    human_delay(2.0, 3.8)

    gate = detect_human_gate(page)
    if gate:
        if not worker.wait_for_human(f"Naukri check needed: {gate}"):
            return {"stopped": True, "found": 0}

    human_scroll(page, steps=4)

    cards = page.locator(".srp-jobtuple-wrapper, article.jobTuple, div[data-job-id]")
    total_cards = min(cards.count(), max_jobs)
    saved_ids: list[int] = []

    for idx in range(total_cards):
        if worker.should_stop():
            break
        card = cards.nth(idx)
        try:
            title_loc = card.locator("a.title, a[title]").first
            title = (title_loc.inner_text(timeout=1500) or "").strip()
            href = (title_loc.get_attribute("href") or "").strip()
        except Exception:
            continue
        if not title:
            continue

        def _safe_text(selector: str) -> str:
            try:
                loc = card.locator(selector).first
                if loc.count() > 0:
                    return (loc.inner_text(timeout=1000) or "").strip()
            except Exception:
                pass
            return ""

        company = _safe_text("a.comp-name, .comp-name, .subTitle")
        location = _safe_text(".locWdth, .location, span[title*='Location']")
        exp_req = _safe_text(".expwdth, .experience")
        salary = _safe_text(".sal-wrap, .salary")

        skill_items: list[str] = []
        try:
            tags = card.locator("ul.tags-gt li, .tag-li")
            for t_i in range(min(tags.count(), 10)):
                txt = (tags.nth(t_i).inner_text(timeout=500) or "").strip()
                if txt:
                    skill_items.append(txt)
        except Exception:
            pass
        skills_str = ", ".join(skill_items)
        snippet = _safe_text(".job-desc, .job-description")

        score, matched, missing = compute_job_match(profile, title, skills_str, snippet)
        emails = extract_hr_emails(snippet)
        phones = extract_hr_phones(snippet)
        apply_type = "gmail_email" if emails else "naukri_direct"

        job_id = db.upsert_job(
            {
                "source": "naukri",
                "title": title,
                "company": company,
                "location": location,
                "experience_req": exp_req,
                "salary": salary,
                "skills_found": skills_str,
                "matched_skills": ", ".join(matched),
                "missing_skills": ", ".join(missing),
                "match_score": score,
                "job_url": href,
                "apply_type": apply_type,
                "hr_email": emails[0] if emails else "",
                "hr_phone": phones[0] if phones else "",
                "description": snippet,
                "status": "discovered",
            }
        )
        saved_ids.append(job_id)

        if emails:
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
                    "recipient_email": emails[0],
                    "hr_phone": phones[0] if phones else "",
                    "company": company,
                    "role_title": title,
                    "subject": subj,
                    "body": body,
                    "attachment_path": profile.get("resume_path", ""),
                    "status": "pending_review",
                }
            )

        worker.set_progress(idx + 1, total_cards, f"Collected {idx + 1}/{total_cards}: {title}")

    db.log_activity("naukri", "Job search completed", "success", f"Found {len(saved_ids)} jobs")
    return {"found": len(saved_ids), "job_ids": saved_ids}


def _autofill_external_company_form(page: Page, profile: dict[str, Any]) -> int:
    """Fill common ATS / company career form fields like a human. Returns count filled."""
    filled = 0
    city_val = (parse_skills(profile.get("preferred_locations", "")) or ["Noida"])[0]
    field_mappings = [
        ("input[name*='name' i]:not([name*='company' i]), input[placeholder*='Full Name' i], input[autocomplete='name']", profile.get("full_name", "")),
        ("input[type='email'], input[name*='email' i], input[placeholder*='Email' i]", profile.get("email", "")),
        ("input[type='tel'], input[name*='phone' i], input[name*='mobile' i], input[placeholder*='Phone' i]", profile.get("phone", "")),
        ("input[name*='linkedin' i], input[placeholder*='LinkedIn' i]", profile.get("linkedin_url", "")),
        ("input[name*='github' i], input[placeholder*='GitHub' i]", profile.get("github_url", "")),
        ("input[name*='portfolio' i], input[name*='website' i]", profile.get("portfolio_url", "")),
        ("input[name*='experience' i], input[placeholder*='Experience' i]", profile.get("experience_years", "")),
        ("input[name*='notice' i], input[placeholder*='Notice' i]", profile.get("notice_period", "")),
        ("input[name*='current' i][name*='ctc' i], input[placeholder*='Current CTC' i], input[placeholder*='Current Salary' i]", profile.get("current_ctc", "")),
        ("input[name*='expected' i][name*='ctc' i], input[placeholder*='Expected CTC' i], input[placeholder*='Expected Salary' i]", profile.get("expected_ctc", "")),
        ("input[name*='city' i], input[name*='location' i], input[placeholder*='Current Location' i]", city_val),
    ]

    for selector, value in field_mappings:
        val = (value or "").strip()
        if not val:
            continue
        try:
            loc = page.locator(selector).first
            if loc.count() > 0 and loc.is_visible(timeout=500):
                current_val = (loc.input_value(timeout=500) or "").strip()
                if not current_val:
                    human_type(loc, val, clear_first=False)
                    filled += 1
                    human_delay(0.3, 0.8)
        except Exception:
            continue

    resume_path = (profile.get("resume_path") or "").strip()
    if resume_path and not Path(resume_path).is_file():
        alt = RESUMES_DIR / Path(resume_path).name
        if alt.is_file():
            resume_path = str(alt)
    elif not resume_path and (profile.get("resume_name") or "").strip():
        alt = RESUMES_DIR / Path(str(profile["resume_name"])).name
        if alt.is_file():
            resume_path = str(alt)
    if resume_path and Path(resume_path).is_file():
        try:
            file_inputs = page.locator("input[type='file']")
            if file_inputs.count() > 0:
                file_inputs.first.set_input_files(resume_path)
                filled += 1
                human_delay(0.6, 1.2)
        except Exception:
            pass

    return filled


def apply_single_job(
    page: Page,
    worker: BrowserWorker,
    db: Database,
    job_id: int,
) -> dict[str, Any]:
    """Open a Naukri or company career job and apply like a human, pausing if needed."""
    job = db.get_job(job_id)
    if not job:
        return {"ok": False, "error": "Job not found"}
    if not job.get("job_url"):
        return {"ok": False, "error": "Job URL is missing"}

    usage = db.get_daily_usage()
    if usage["naukri"]["remaining"] <= 0:
        return {"ok": False, "error": f"Daily Naukri limit reached ({usage['naukri']['limit']}/day)."}

    profile = db.get_profile()
    worker.set_progress(0, 1, f"Opening {job['title']} at {job['company']}...")
    page.goto(job["job_url"], wait_until="domcontentloaded", timeout=45000)
    human_delay(2.5, 4.5)

    gate = detect_human_gate(page)
    if gate:
        if not worker.wait_for_human(gate):
            return {"ok": False, "stopped": True}

    # Read full JD text and check for HR emails
    try:
        jd_text = page.locator(".job-desc, .styles_JDC__dang-inner-html__h0K4t, main").first.inner_text(timeout=3000)
    except Exception:
        jd_text = ""
    if jd_text:
        found_emails = extract_hr_emails(jd_text)
        if found_emails and not job.get("hr_email"):
            subj, body = compose_human_email(
                profile,
                recipient_name="",
                company=job.get("company", ""),
                role_title=job.get("title", ""),
                matched_skills=parse_skills(job.get("matched_skills", "")),
            )
            db.add_email_item(
                {
                    "job_id": job_id,
                    "recipient_email": found_emails[0],
                    "company": job.get("company", ""),
                    "role_title": job.get("title", ""),
                    "subject": subj,
                    "body": body,
                    "attachment_path": profile.get("resume_path", ""),
                    "status": "pending_review",
                }
            )

    human_scroll(page, steps=2)

    # Check if already applied
    try:
        already = page.locator("text=/already applied|applied on/i").first
        if already.is_visible(timeout=700):
            db.update_job_status(job_id, "applied", "Already applied on Naukri")
            return {"ok": True, "status": "applied", "note": "Already applied"}
    except Exception:
        pass

    # Look for Apply on Company Site vs Direct Apply
    apply_btn = page.locator(
        "#apply-button, button:has-text('Apply on company site'), button:has-text('Apply'), a:has-text('Apply on company site')"
    ).first

    try:
        if not apply_btn.is_visible(timeout=2500):
            db.update_job_status(job_id, "needs_human", "Apply button not found automatically")
            return {"ok": False, "error": "Apply button not visible"}
    except Exception:
        db.update_job_status(job_id, "needs_human", "Apply button not found")
        return {"ok": False, "error": "Apply button not found"}

    btn_text = (apply_btn.inner_text(timeout=1000) or "").lower()
    is_external = "company site" in btn_text

    # Handle popup tab if company site opens a new tab
    target_page = page
    if is_external:
        try:
            with page.context.expect_page(timeout=8000) as new_page_info:
                human_click(page, apply_btn)
            target_page = new_page_info.value
            target_page.wait_for_load_state("domcontentloaded", timeout=30000)
        except Exception:
            human_click(page, apply_btn)
            human_delay(2.5, 4.5)
    else:
        human_click(page, apply_btn)
        human_delay(2.0, 3.5)

    if _is_naukri_login_required(target_page):
        if not worker.wait_for_human(
            "Please log in to Naukri in the open browser window, complete the apply step if shown, and click Resume."
        ):
            return {"ok": False, "stopped": True}

    if is_external or "naukri.com" not in (target_page.url or "").lower():
        human_delay(2.0, 3.5)
        filled = _autofill_external_company_form(target_page, profile)
        missing_qs = _collect_unfilled_form_questions(target_page)
        missing_note = f" | Unfilled fields: {', '.join(missing_qs[:5])}" if missing_qs else ""
        if missing_qs:
            db.log_activity("naukri", f"Missing fields on {job['company']}", "warn", ", ".join(missing_qs[:5]))
        db.update_job_status(
            job_id,
            "needs_human",
            f"Company site opened ({target_page.url}). Auto-filled {filled} fields.{missing_note}",
        )
        proceed = worker.wait_for_human(
            f"Company career page opened ({filled} common fields auto-filled{missing_note}). "
            "Please review/complete any custom questions or CAPTCHA and submit in the browser, then click Resume."
        )
        if proceed:
            db.update_job_status(job_id, "applied", "Applied via company career site")
            db.log_activity("naukri", f"Applied (Company Site): {job['title']}", "success", job["company"])
            return {"ok": True, "status": "applied"}
        return {"ok": False, "stopped": True}

    # Check if Naukri chatbot/questionnaire opened -> safely auto-answer known profile fields first
    human_delay(1.5, 2.5)
    _, unanswered_q = _try_answer_naukri_chatbot(target_page, profile)
    human_delay(1.0, 2.0)
    try:
        success_banner = target_page.locator("text=/successfully applied|application submitted/i").first
        if success_banner.is_visible(timeout=2000):
            db.update_job_status(job_id, "applied", "Applied via Naukri Direct")
            db.log_activity("naukri", f"Applied: {job['title']}", "success", job["company"])
            return {"ok": True, "status": "applied"}
    except Exception:
        pass

    q_hint = f" (Stopped at question: {unanswered_q[:120]})" if unanswered_q else ""
    if unanswered_q:
        db.log_activity("naukri", f"Chatbot question noted ({job['company']})", "warn", unanswered_q[:180])

    # If chatbot questions appeared, pause cleanly for user to confirm/answer
    proceed = worker.wait_for_human(
        f"Naukri application window opened for '{job['title']}'{q_hint}. If Naukri asks custom questions, answer them and submit in the browser, then click Resume."
    )
    if proceed:
        db.update_job_status(job_id, "applied", "Applied on Naukri")
        db.log_activity("naukri", f"Applied: {job['title']}", "success", job["company"])
        return {"ok": True, "status": "applied"}
    db.update_job_status(job_id, "needs_human", f"Needs manual answer{q_hint}")
    return {"ok": False, "stopped": bool(worker.should_stop())}


def _collect_unfilled_form_questions(page: Page) -> list[str]:
    """Collect visible empty form field labels/placeholders on external ATS pages for user review."""
    unfilled: list[str] = []
    try:
        inputs = page.locator("input:not([type='hidden']):not([type='submit']):not([type='button']):not([type='file']), select, textarea")
        for idx in range(min(inputs.count(), 25)):
            el = inputs.nth(idx)
            try:
                if not el.is_visible(timeout=250):
                    continue
                val = (el.input_value(timeout=250) or "").strip()
                if val:
                    continue
                label = (
                    el.get_attribute("aria-label")
                    or el.get_attribute("placeholder")
                    or el.get_attribute("name")
                    or ""
                ).strip()
                if label and label not in unfilled:
                    unfilled.append(label[:60])
            except Exception:
                continue
    except Exception:
        pass
    return unfilled[:8]


def _try_answer_naukri_chatbot(page: Page, profile: dict[str, Any]) -> tuple[int, str]:
    """Safely answer deterministic Naukri chatbot questions from profile; return (answered, unanswered_question)."""
    exp_years = re.sub(r"[^\d]", "", str(profile.get("experience_years") or "")) or "3"
    notice_raw = (profile.get("notice_period") or "15 Days").strip()
    notice_days = "15" if "15" in notice_raw else ("0" if "immediate" in notice_raw.lower() else "30")
    city = (parse_skills(profile.get("preferred_locations", "")) or ["Noida"])[0]
    curr_ctc = (profile.get("current_ctc") or "").strip()
    exp_ctc = (profile.get("expected_ctc") or "").strip()

    answered = 0
    unanswered_q = ""
    for _ in range(5):
        try:
            if page.locator("text=/successfully applied|application submitted/i").first.is_visible(timeout=600):
                break
        except Exception:
            pass

        try:
            drawer_text = page.locator(".chatbot_DrawerContentWrapper, [class*='chatbot'], [class*='apply-drawer']").last.inner_text(timeout=1200).lower()
        except Exception:
            break
        if not drawer_text:
            break

        # Take the last visible prompt line from the chatbot
        lines = [ln.strip() for ln in drawer_text.splitlines() if ln.strip() and "type message" not in ln and ln != "save"]
        q_text = lines[-1] if lines else drawer_text[-220:]

        answer = ""
        if any(k in q_text for k in ("years of experience", "how many years", "total experience", "relevant experience")):
            answer = exp_years
        elif "notice period" in q_text or "how soon can you join" in q_text or "days to join" in q_text:
            answer = notice_days
        elif curr_ctc and any(k in q_text for k in ("current ctc", "current salary", "present ctc", "current package")):
            answer = curr_ctc
        elif exp_ctc and any(k in q_text for k in ("expected ctc", "expected salary", "expected package")):
            answer = exp_ctc
        elif any(k in q_text for k in ("current location", "preferred location", "which city", "currently based")):
            answer = city
        elif any(k in q_text for k in ("comfortable relocating", "relocate", "immediate joiner", "available to join", "hybrid", "work from office")):
            answer = "Yes"
        else:
            unanswered_q = q_text
            break

        try:
            inp = page.locator("input[placeholder*='Type message' i], input[placeholder*='Enter' i], textarea[placeholder*='Type' i]").last
            if not inp.is_visible(timeout=900):
                unanswered_q = q_text
                break
            human_type(inp, answer)
            save_btn = page.locator("button:has-text('Save'), button:has-text('Send'), button[type='submit']").last
            if save_btn.is_visible(timeout=800):
                human_click(page, save_btn)
                answered += 1
                human_delay(1.2, 2.2)
            else:
                inp.press("Enter")
                answered += 1
                human_delay(1.2, 2.2)
        except Exception:
            unanswered_q = q_text
            break
    return answered, unanswered_q


def refresh_naukri_profile(page: Page, worker: BrowserWorker, db: Database) -> dict[str, Any]:
    """Visit Naukri profile and click Save on Headline/Summary so recruiters see 'Active Today'."""
    worker.set_progress(0, 1, "Refreshing Naukri profile freshness...")
    try:
        page.goto("https://www.naukri.com/mnjuser/profile", wait_until="domcontentloaded", timeout=25000)
        human_delay(2.0, 3.2)
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:140]}

    if _is_naukri_login_required(page) or detect_human_gate(page):
        return {"ok": False, "reason": "Naukri profile refresh skipped (login/verification needed)"}

    try:
        edit_btn = page.locator(".resumeHeadline .edit, span.edit.icon, [data-ga-track*='Resume Headline'] .edit").first
        if not edit_btn.is_visible(timeout=2500):
            return {"ok": False, "reason": "Profile edit button not visible"}
        human_click(page, edit_btn)
        human_delay(1.0, 1.8)
        save_btn = page.locator("form[name='resumeHeadlineForm'] button[type='submit'], button:has-text('Save')").first
        if save_btn.is_visible(timeout=2000):
            human_click(page, save_btn)
            human_delay(1.2, 2.0)
            db.log_activity("naukri", "Refreshed Naukri profile", "success", "Updated Active Today timestamp")
            return {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:140]}
    return {"ok": False, "reason": "Save button not found"}


def run_naukri_daily_batch(
    page: Page,
    worker: BrowserWorker,
    db: Database,
    job_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Apply only to high-match Naukri jobs up to daily limit with human pacing."""
    usage = db.get_daily_usage()
    remaining = usage["naukri"]["remaining"]
    if remaining <= 0:
        return {"applied": 0, "message": "Daily Naukri limit already reached."}

    profile = db.get_profile()
    min_score = int(profile.get("min_naukri_match_score") or 60)

    if job_ids:
        candidates = [db.get_job(jid) for jid in job_ids]
        candidates = [
            j for j in candidates
            if j and j["status"] in ("discovered", "queued", "needs_human")
            and int(j.get("match_score") or 0) >= min_score
        ]
    else:
        candidates = [
            j for j in db.list_jobs(limit=80)
            if j["source"] == "naukri"
            and j["status"] in ("queued", "discovered")
            and int(j.get("match_score") or 0) >= min_score
        ]

    if not candidates:
        msg = f"No high-match Naukri jobs (>= {min_score}% match) in queue. Search Naukri or lower threshold."
        db.log_activity("naukri", "High-match filter", "info", msg)
        return {"applied": 0, "attempted": 0, "message": msg}

    batch = candidates[:remaining]
    applied_count = 0
    for idx, job in enumerate(batch):
        if worker.should_stop():
            break
        res = apply_single_job(page, worker, db, int(job["id"]))
        if res.get("ok"):
            applied_count += 1
        if idx < len(batch) - 1 and not worker.should_stop():
            human_delay(*NAUKRI_DELAY_RANGE)

    return {"applied": applied_count, "attempted": len(batch)}


def extract_contacts_from_url(
    page: Page,
    worker: BrowserWorker,
    db: Database,
    target_url: str,
    max_subpages: int = 12,
) -> dict[str, Any]:
    """Visit a Naukri/job page (e.g. naukri.com/stealth) and extract published HR emails & phones."""
    profile = db.get_profile()
    url = (target_url or "").strip()
    if not url:
        return {"found_emails": 0, "found_phones": 0, "error": "URL is required"}

    worker.set_progress(0, max_subpages, f"Scanning {url} for published HR contacts...")
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    human_delay(2.5, 4.0)

    gate = detect_human_gate(page)
    if gate:
        if not worker.wait_for_human(gate):
            return {"stopped": True, "found_emails": 0}

    human_scroll(page, steps=3)

    queued_emails: list[str] = []
    found_phones: list[str] = []

    def _scan_text(text: str, title: str, company: str, link_url: str) -> None:
        emails = extract_hr_emails(text)
        phones = extract_hr_phones(text)
        for p in phones:
            if p not in found_phones:
                found_phones.append(p)
        if not emails and not phones:
            return
        score, matched, missing = compute_job_match(profile, title, text[:800], text[:2000])
        job_id = db.upsert_job(
            {
                "source": "naukri" if "naukri.com" in link_url.lower() else "company",
                "title": title,
                "company": company,
                "matched_skills": ", ".join(matched),
                "missing_skills": ", ".join(missing),
                "match_score": score,
                "job_url": link_url,
                "apply_type": "gmail_email" if emails else "manual",
                "hr_email": emails[0] if emails else "",
                "hr_phone": phones[0] if phones else "",
                "description": text[:2500],
                "status": "discovered",
            }
        )
        for em in emails:
            if em not in queued_emails:
                queued_emails.append(em)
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
                    "recipient_email": em,
                    "hr_phone": phones[0] if phones else "",
                    "company": company,
                    "role_title": title,
                    "subject": subj,
                    "body": body,
                    "attachment_path": profile.get("resume_path", ""),
                    "status": "pending_review",
                }
            )

    try:
        page_text = page.locator("body").inner_text(timeout=3000)
        page_title = (page.title() or profile.get("target_role") or "Job Opening").strip()
        _scan_text(page_text, page_title, "", url)
    except Exception:
        pass

    # Follow visible job cards on listing pages like naukri.com/stealth or search pages
    job_links: list[tuple[str, str, str]] = []
    try:
        cards = page.locator(".srp-jobtuple-wrapper, article.jobTuple, a[href*='job-listings-']")
        for idx in range(min(cards.count(), max_subpages)):
            c = cards.nth(idx)
            a = c.locator("a.title, a[href*='job-listings-']").first if c.locator("a.title, a[href*='job-listings-']").count() > 0 else c
            href = (a.get_attribute("href") or "").strip()
            title = (a.inner_text(timeout=800) or "").strip() or (profile.get("target_role") or "Developer")
            comp = ""
            try:
                cl = c.locator("a.comp-name, .comp-name").first
                if cl.count() > 0:
                    comp = (cl.inner_text(timeout=600) or "").strip()
            except Exception:
                pass
            if href.startswith("http"):
                job_links.append((href, title, comp))
    except Exception:
        pass

    for idx, (j_url, j_title, j_comp) in enumerate(job_links[:max_subpages]):
        if worker.should_stop():
            break
        try:
            page.goto(j_url, wait_until="domcontentloaded", timeout=35000)
            human_delay(1.8, 3.2)
            body_text = page.locator("main, .job-desc, body").first.inner_text(timeout=2500)
            _scan_text(body_text, j_title, j_comp, j_url)
        except Exception:
            continue
        worker.set_progress(idx + 1, len(job_links), f"Scanned {idx + 1}/{len(job_links)} job pages")

    db.log_activity(
        "extractor",
        f"URL scan: {url}",
        "success",
        f"Found {len(queued_emails)} email(s) & {len(found_phones)} phone(s)",
    )
    return {"found_emails": len(queued_emails), "found_phones": len(found_phones), "emails": queued_emails, "phones": found_phones}
