"""Naukri & external company career site job finder and human-paced apply engine."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlparse

from playwright.sync_api import Page

from .config import NAUKRI_DELAY_RANGE, RESUMES_DIR
from .db import Database
from .human_browser import (
    BrowserWorker,
    detect_human_gate,
    ensure_alive_page,
    human_click,
    human_delay,
    human_scroll,
    human_type,
    is_job_expired_or_closed,
)
from .personalizer import (
    compose_human_email,
    compute_job_match,
    extract_hr_emails,
    extract_hr_phones,
    geo_priority_tier,
    parse_skills,
)


def build_naukri_search_url(
    profile: dict[str, Any],
    page_num: int = 1,
    query_override: str = "",
) -> str:
    """Build a Naukri job search URL tailored to the user's role, skills, and location."""
    role = (query_override or profile.get("target_role") or "Software Developer").split("/")[0].strip()
    skills = parse_skills(profile.get("tech_stack", ""))[:4]
    exp = re.sub(r"[^\d]", "", str(profile.get("experience_years") or ""))
    locations = parse_skills(profile.get("preferred_locations", ""))[:3]

    slug_base = re.sub(r"[^a-z0-9]+", "-", role.lower()).strip("-") or "software-developer"
    keywords = role if query_override else " ".join([role] + skills).strip()
    page_suffix = f"-{page_num}" if page_num > 1 else ""
    url = f"https://www.naukri.com/{slug_base}-jobs{page_suffix}?k={quote_plus(keywords)}"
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
    page_num: int = 1,
    query_override: str = "",
) -> dict[str, Any]:
    """Search Naukri for matching jobs, score them, and extract any HR emails."""
    profile = db.get_profile()
    search_url = build_naukri_search_url(profile, page_num=page_num, query_override=query_override)
    worker.set_progress(0, max_jobs, f"Opening Naukri job search (page {page_num})...")
    page = ensure_alive_page(page, worker)
    try:
        page.goto(search_url, wait_until="domcontentloaded", timeout=25000)
    except Exception as exc:
        if "closed" in str(exc).lower():
            try:
                page = ensure_alive_page(page, worker)
                page.goto(search_url, wait_until="domcontentloaded", timeout=25000)
                exc = None  # type: ignore[assignment]
            except Exception as retry_exc:
                exc = retry_exc
        if exc is not None:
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
            min_score = int(profile.get("min_naukri_match_score") or 60)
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
                    "status": "approved" if score >= min_score else "pending_review",
                }
            )

        worker.set_progress(idx + 1, total_cards, f"Collected {idx + 1}/{total_cards}: {title}")

    db.log_activity("naukri", "Job search completed", "success", f"Found {len(saved_ids)} jobs")
    return {"found": len(saved_ids), "job_ids": saved_ids}


def _read_field_label(el: Any) -> str:
    """Read accessible label, placeholder, enclosing label, or nearby form question text."""
    try:
        lbl = el.evaluate(
            """e => {
              const direct = e.getAttribute('aria-label') || e.getAttribute('placeholder') || '';
              if (direct && direct.trim()) return direct.trim();
              if (e.id) {
                const lab = document.querySelector(`label[for="${CSS.escape(e.id)}"]`);
                if (lab && lab.innerText.trim()) return lab.innerText.trim();
              }
              const wrap = e.closest('label, .field, .form-group, .application-question, [data-qa]');
              if (wrap) {
                const lblEl = wrap.querySelector('label, .label, .text, legend, span');
                if (lblEl && lblEl.innerText.trim()) return lblEl.innerText.trim();
              }
              return e.getAttribute('name') || '';
            }"""
        )
        return str(lbl or "").strip()[:120]
    except Exception:
        return ""


def _autofill_single_form_step(
    page: Page,
    profile: dict[str, Any],
    db: Database | None = None,
) -> int:
    """Fill visible inputs, textareas, selects, ARIA comboboxes, radios, and file uploads on current ATS view."""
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
            if loc.count() > 0 and loc.is_visible(timeout=450) and loc.is_enabled(timeout=400):
                current_val = (loc.input_value(timeout=450) or "").strip()
                if not current_val:
                    human_type(loc, val, clear_first=False)
                    filled += 1
                    human_delay(0.25, 0.55)
        except Exception:
            continue

    # Label-aware fill for remaining empty text/textarea fields (Workday, Greenhouse, Lever, Ashby)
    try:
        dyn_inputs = page.locator(
            "input:not([type='hidden']):not([type='submit']):not([type='button']):not([type='file']):not([type='search']):not([type='checkbox']):not([type='radio']), textarea"
        )
        for idx in range(min(dyn_inputs.count(), 18)):
            el = dyn_inputs.nth(idx)
            try:
                if not el.is_visible(timeout=300) or not el.is_enabled(timeout=300):
                    continue
                if el.evaluate("e => Boolean(e.closest('header, nav, [role=\"search\"]'))"):
                    continue
                if (el.input_value(timeout=300) or "").strip():
                    continue
                label = _read_field_label(el)
                if not label:
                    continue
                ans = _resolve_chatbot_answer(label, profile, db=db)
                if ans:
                    human_type(el, ans, clear_first=False)
                    filled += 1
                    human_delay(0.2, 0.45)
            except Exception:
                continue
    except Exception:
        pass

    # Standard <select> dropdowns
    try:
        selects = page.locator("select")
        for idx in range(min(selects.count(), 10)):
            sel = selects.nth(idx)
            try:
                if not sel.is_visible(timeout=350) or not sel.is_enabled(timeout=300):
                    continue
                label = _read_field_label(sel)
                ans = _resolve_chatbot_answer(label, profile, db=db)
                if not ans and any(k in label.lower() for k in ("hear", "source", "referral")):
                    ans = "LinkedIn"
                if not ans:
                    continue
                opts = sel.locator("option")
                for oi in range(min(opts.count(), 25)):
                    opt_text = (opts.nth(oi).inner_text(timeout=250) or "").strip()
                    opt_val = opts.nth(oi).get_attribute("value") or ""
                    if not opt_val:
                        continue
                    if ans.lower() in opt_text.lower():
                        sel.select_option(opt_val)
                        filled += 1
                        break
            except Exception:
                continue
    except Exception:
        pass

    # Custom ARIA comboboxes (React-Select / Lever / Workday dropdowns)
    try:
        combos = page.locator("[role='combobox'][aria-expanded='false'], button[aria-haspopup='listbox']")
        for idx in range(min(combos.count(), 6)):
            cb = combos.nth(idx)
            try:
                if not cb.is_visible(timeout=350):
                    continue
                label = _read_field_label(cb)
                ans = _resolve_chatbot_answer(label, profile, db=db)
                if not ans:
                    continue
                human_click(page, cb)
                human_delay(0.4, 0.8)
                opt = page.locator("[role='option']:visible, li[role='option']:visible").filter(
                    has_text=re.compile(re.escape(ans), re.I)
                ).first
                if opt.count() > 0 and opt.is_visible(timeout=900):
                    human_click(page, opt)
                    filled += 1
            except Exception:
                continue
    except Exception:
        pass

    # Radio fieldsets & privacy consent checkboxes inside <form>
    try:
        groups = page.locator("fieldset:has(input[type='radio']), [role='radiogroup']")
        for gi in range(min(groups.count(), 8)):
            grp = groups.nth(gi)
            try:
                if not grp.is_visible(timeout=300):
                    continue
                q_txt = (grp.locator("legend, label, span").first.inner_text(timeout=300) or "").strip()
                ans = _resolve_chatbot_answer(q_txt, profile, db=db)
                if not ans:
                    continue
                cand = grp.locator("label").filter(has_text=re.compile(rf"\b{re.escape(ans)}\b", re.I)).first
                if cand.count() > 0 and cand.is_visible(timeout=400):
                    human_click(page, cand)
                    filled += 1
            except Exception:
                continue
    except Exception:
        pass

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


def _autofill_external_company_form(
    page: Page,
    profile: dict[str, Any],
    db: Database | None = None,
) -> int:
    """Fill up to three ATS form steps and only submit after all required fields validate."""
    total_filled = _autofill_single_form_step(page, profile, db=db)
    for _ in range(2):
        required_here = _collect_required_form_issues(page)
        if required_here:
            break
        try:
            next_btn = page.locator(
                "form button:has-text('Next'):visible, form button:has-text('Continue'):visible"
            ).first
            if next_btn.count() == 0 or not next_btn.is_visible(timeout=500):
                break
            btn_txt = (next_btn.inner_text(timeout=400) or "").strip().lower()
            if "submit" in btn_txt or "apply" in btn_txt:
                break
            human_click(page, next_btn)
            human_delay(1.4, 2.2)
            step_filled = _autofill_single_form_step(page, profile, db=db)
            total_filled += step_filled
            if step_filled == 0:
                break
        except Exception:
            break
    return total_filled


def _collect_required_form_issues(page: Page) -> list[str]:
    """Return visible required controls that are missing or invalid inside application forms."""
    issues: list[str] = []
    try:
        forms = page.locator("form:visible")
        for form_idx in range(min(forms.count(), 8)):
            form = forms.nth(form_idx)
            if form.evaluate("f => Boolean(f.closest('header, footer, nav, [role=\"search\"]'))"):
                continue
            found = form.evaluate(
                """form => Array.from(form.querySelectorAll('input, select, textarea, [role="combobox"]'))
                  .filter(el => {
                    if (el.closest('header, footer, nav, [role="search"]')) return false;
                    const style = getComputedStyle(el);
                    const visible = style.display !== 'none' && style.visibility !== 'hidden';
                    const required = el.required || el.getAttribute('aria-required') === 'true';
                    const valid = typeof el.checkValidity === 'function'
                      ? el.checkValidity()
                      : Boolean(el.value || el.getAttribute('aria-valuetext'));
                    return visible && required && (!valid || (el.type === 'checkbox' && !el.checked));
                  })
                  .map(el => {
                    const label = el.getAttribute('aria-label') || el.getAttribute('placeholder') ||
                      (el.labels && el.labels[0] && el.labels[0].innerText) || el.name || el.id || 'Required field';
                    return String(label).trim().slice(0, 60);
                  })"""
            )
            for label in found or []:
                if label and label not in issues:
                    issues.append(label)
    except Exception:
        return ["Could not verify required form fields"]
    return issues[:12]


def _is_external_application_confirmed(page: Page) -> bool:
    """Recognize a positive application confirmation on common English & German employer ATS pages."""
    url = (page.url or "").lower()
    if any(
        token in url
        for token in (
            "application-submitted",
            "application_submitted",
            "thank-you-for-applying",
            "thank_you_for_applying",
            "application-confirmation",
            "application_confirmation",
            "/danke",
            "/erfolgreich",
            "/confirmation",
            "/submitted",
        )
    ):
        return True
    try:
        confirmation = page.locator(
            "text=/application submitted|application received|we have received your application|successfully applied|successfully submitted|thanks for applying|thank you for applying|thank you for submitting|application complete|your application has been submitted|vielen dank|danke f(?:ue|ü)r (?:deine|ihre) bewerbung|bewerbung eingegangen|bewerbung wurde gesendet|bewerbung erfolgreich|erfolgreich beworben|erfolgreich (?:ue|ü)bermittelt|wir haben (?:deine|ihre) bewerbung erhalten/i"
        ).first
        return confirmation.is_visible(timeout=2000)
    except Exception:
        return False


def is_employer_inquiry_form(page: Page) -> str:
    """Detect corporate B2B 'staffing enquiry / hire talent' forms so personal CVs are never submitted there."""
    try:
        form_text = (page.locator("form:visible").first.inner_text(timeout=800) or "").lower()
    except Exception:
        return ""
    if not form_text:
        return ""
    b2b_markers = (
        "official email",
        "work email",
        "business email",
        "hire talent",
        "looking to hire",
        "request staffing",
        "staffing enquiry",
        "staffing inquiry",
        "build your dream team",
        "tell us about your project",
        "number of employees",
    )
    candidate_markers = (
        "upload resume",
        "upload cv",
        "your resume",
        "attach resume",
        "attach cv",
        "apply for this job",
        "job application",
        "notice period",
        "current ctc",
        "expected ctc",
        "years of experience",
    )
    if any(m in form_text for m in b2b_markers) and not any(c in form_text for c in candidate_markers):
        return "Employer/B2B staffing enquiry form detected — skipped personal application submit"
    return ""


def _submit_completed_external_form(page: Page) -> tuple[bool, str]:
    """Submit only a visible, valid employer application form with no unanswered required fields."""
    b2b_reason = is_employer_inquiry_form(page)
    if b2b_reason:
        return False, b2b_reason
    issues = _collect_required_form_issues(page)
    if issues:
        return False, f"Required fields need answers: {', '.join(issues[:5])}"
    try:
        forms = page.locator("form:visible")
        if forms.count() == 0:
            return False, "No visible application form was detected"
        buttons = page.locator(
            "form:visible button[type='submit']:visible, form:visible input[type='submit']:visible, "
            "form:visible button:has-text('Submit'):visible, form:visible button:has-text('Apply'):visible"
        )
        for idx in range(min(buttons.count(), 12)):
            button = buttons.nth(idx)
            if not button.is_visible(timeout=300) or not button.is_enabled(timeout=300):
                continue
            text = ((button.inner_text(timeout=300) if button.evaluate("e => e.tagName") == "BUTTON" else "")
                    or button.get_attribute("value") or "").strip().lower()
            if any(word in text for word in ("next", "continue", "search", "save draft")):
                continue
            is_submit = (button.get_attribute("type") or "").lower() == "submit"
            if not is_submit and not any(word in text for word in ("submit", "apply", "send application")):
                continue
            form_context = (button.evaluate("e => (e.closest('form')?.innerText || '').toLowerCase()") or "")
            application_context = any(word in form_context for word in ("application", "resume", "curriculum vitae", "candidate", "job title"))
            explicit_apply_button = any(word in text for word in ("apply", "application", "send application"))
            if not application_context and not explicit_apply_button:
                continue
            own_form_valid = bool(button.evaluate("e => e.closest('form') ? e.closest('form').checkValidity() : true"))
            if not own_form_valid:
                return False, "The application form failed browser validation"
            human_click(page, button)
            try:
                page.wait_for_load_state("domcontentloaded", timeout=4000)
            except Exception:
                pass
            human_delay(2.0, 3.0)
            return True, "Final application submit was clicked; checking for confirmation"
    except Exception as exc:
        return False, f"Could not safely submit the form: {str(exc)[:100]}"
    return False, "No final Submit or Apply button was found"


def _is_naukri_apply_confirmed(page: Page) -> bool:
    """Return True only when Naukri displays an explicit applied confirmation signal."""
    url = (page.url or "").lower()
    if any(k in url for k in ("apply-confirmation", "applyconfirmation", "/myapply")):
        return True
    try:
        banner = page.locator(
            "text=/successfully applied|application submitted|applied to |apply confirmation|you have already applied/i"
        ).first
        if banner.is_visible(timeout=2000):
            return True
    except Exception:
        pass
    try:
        btn = page.locator("#apply-button, button[id*='apply']").first
        if btn.is_visible(timeout=700):
            txt = (btn.inner_text(timeout=500) or "").strip().lower()
            if txt in ("applied", "already applied"):
                return True
    except Exception:
        pass
    return False


def apply_single_job(
    page: Page,
    worker: BrowserWorker,
    db: Database,
    job_id: int,
) -> dict[str, Any]:
    """Open a Naukri or company career job and apply like a human, pausing only when genuinely needed."""
    job = db.get_job(job_id)
    if not job:
        return {"ok": False, "error": "Job not found"}
    if not job.get("job_url"):
        return {"ok": False, "error": "Job URL is missing"}

    usage = db.get_daily_usage()
    if usage["naukri"]["remaining"] <= 1:
        return {"ok": False, "error": f"Daily Naukri target reached ({max(0, usage['naukri']['limit'] - 1)} of {usage['naukri']['limit']}/day)."}

    profile = db.get_profile()
    worker.set_progress(0, 1, f"Opening {job['title']} at {job['company']}...")
    page = ensure_alive_page(page, worker)
    try:
        page.goto(job["job_url"], wait_until="domcontentloaded", timeout=35000)
    except Exception as exc:
        if "closed" in str(exc).lower():
            try:
                page = ensure_alive_page(page, worker)
                page.goto(job["job_url"], wait_until="domcontentloaded", timeout=35000)
                exc = None  # type: ignore[assignment]
            except Exception as retry_exc:
                exc = retry_exc
        if exc is not None:
            db.update_job_status(job_id, "needs_human", f"Timeout opening job: {str(exc)[:100]}")
            return {"ok": False, "error": str(exc)[:120]}
    human_delay(2.0, 3.8)

    gate = detect_human_gate(page)
    if gate:
        db.log_activity("session_alert", "Naukri security check", "warn", gate)
        if not worker.wait_for_human(gate):
            return {"ok": False, "gate": True, "stopped": bool(worker.should_stop())}

    # Read full JD text and check for HR emails
    try:
        jd_text = page.locator(".job-desc, .styles_JDC__dang-inner-html__h0K4t, main").first.inner_text(timeout=3000)
    except Exception:
        jd_text = ""
    if jd_text:
        found_emails = extract_hr_emails(jd_text)
        if found_emails and not job.get("hr_email"):
            min_score = int(profile.get("min_naukri_match_score") or 60)
            score_val = int(job.get("match_score") or 0)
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
                    "status": "approved" if score_val >= min_score else "pending_review",
                }
            )

    human_scroll(page, steps=2)

    # Check if already applied or expired/closed
    expired = is_job_expired_or_closed(page)
    if expired:
        db.update_job_status(job_id, "expired", expired)
        db.log_activity("naukri", f"Archived expired job: {job['title']}", "info", expired)
        return {"ok": False, "expired": True}

    if _is_naukri_apply_confirmed(page):
        db.update_job_status(job_id, "applied", "Already applied on Naukri")
        return {"ok": True, "status": "applied", "note": "Already applied"}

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
    apply_href = (apply_btn.get_attribute("href") or "").strip()
    apply_host = (urlparse(apply_href).hostname or "").lower() if apply_href else ""
    is_external = (
        any(marker in btn_text for marker in ("company site", "employer site", "external site"))
        or bool(apply_host and not (apply_host == "naukri.com" or apply_host.endswith(".naukri.com")))
    )

    # Handle popup tab if company site opens a new tab
    target_page = page
    if is_external:
        try:
            with page.context.expect_page(timeout=7000) as new_page_info:
                human_click(page, apply_btn)
            target_page = new_page_info.value
            target_page.wait_for_load_state("domcontentloaded", timeout=25000)
        except Exception:
            try:
                human_click(page, apply_btn)
            except Exception:
                pass
            human_delay(2.0, 3.5)
    else:
        human_click(page, apply_btn)
        human_delay(2.2, 3.8)

    if _is_naukri_login_required(target_page):
        db.set_portal_verification("naukri", False, "Login required on Naukri Apply")
        db.log_activity("session_alert", "Naukri session expired", "warn", "Login required on Naukri Apply")
        if not worker.wait_for_human(
            "Please log in to Naukri in the open browser window, complete the apply step if shown, and click Resume."
        ):
            return {"ok": False, "login_required": True, "stopped": bool(worker.should_stop())}

    if is_external or "naukri.com" not in (target_page.url or "").lower():
        human_delay(1.8, 3.0)
        filled = _autofill_external_company_form(target_page, profile, db=db)
        missing_qs = _collect_required_form_issues(target_page)
        for mq in missing_qs[:5]:
            db.record_missing_question("naukri", job.get("company", ""), job.get("title", ""), target_page.url or job.get("job_url", ""), mq)
        missing_note = f" | Unfilled fields: {', '.join(missing_qs[:5])}" if missing_qs else ""
        if missing_qs:
            db.log_activity("naukri", f"Missing fields on {job['company']}", "warn", ", ".join(missing_qs[:5]))
        no_form_note = " (No fillable form detected on external page)" if (filled == 0 and not missing_qs) else ""
        submitted, submit_note = _submit_completed_external_form(target_page)
        if _is_external_application_confirmed(target_page):
            db.update_job_status(job_id, "applied", "Application confirmed on company career site")
            db.log_activity("naukri", f"Applied (Company Site): {job['title']}", "success", job["company"])
            return {"ok": True, "status": "applied", "mode": "company_site"}
        if submitted:
            missing_note = f" | {submit_note}"
        db.update_job_status(
            job_id,
            "needs_human",
            f"Company site opened ({target_page.url}). Auto-filled {filled} fields.{missing_note}{no_form_note}",
        )
        proceed = worker.wait_for_human(
            f"Company career page opened ({filled} common fields auto-filled{missing_note}{no_form_note}). "
            "Please review/complete any custom questions or CAPTCHA and submit in the browser, then click Resume."
        )
        if proceed:
            if _is_external_application_confirmed(target_page):
                db.update_job_status(job_id, "applied", "Application confirmed on company career site")
                db.log_activity("naukri", f"Applied (Company Site): {job['title']}", "success", job["company"])
                return {"ok": True, "status": "applied"}
            db.update_job_status(job_id, "needs_human", "User resumed, but no application confirmation was detected")
            return {"ok": False, "needs_human": True, "error": "No application confirmation was detected after resume."}
        return {"ok": False, "needs_human": True, "stopped": bool(worker.should_stop())}

    # Check if Naukri already confirmed immediately after click
    if _is_naukri_apply_confirmed(target_page):
        db.set_portal_verification("naukri", True, "Naukri Direct Apply verified live")
        db.update_job_status(job_id, "applied", "Applied via Naukri Direct")
        db.log_activity("naukri", f"Applied: {job['title']}", "success", job["company"])
        return {"ok": True, "status": "applied"}

    # Try safe deterministic profile-backed answering on Naukri chatbot/questionnaire
    human_delay(1.2, 2.0)
    answered_cnt, unanswered_q = _try_answer_naukri_chatbot(target_page, profile, db=db, job=job)
    human_delay(1.5, 2.5)
    if _is_naukri_apply_confirmed(target_page):
        note = f"Applied via Naukri Direct (auto-answered {answered_cnt} Qs)" if answered_cnt else "Applied via Naukri Direct"
        db.set_portal_verification("naukri", True, "Naukri Direct Apply verified live")
        db.update_job_status(job_id, "applied", note)
        db.log_activity("naukri", f"Applied: {job['title']}", "success", job["company"])
        return {"ok": True, "status": "applied"}

    q_hint = f" (Stopped at question: {unanswered_q[:120]})" if unanswered_q else ""
    if unanswered_q:
        db.log_activity("naukri", f"Chatbot question noted ({job['company']})", "warn", unanswered_q[:180])

    # Pause cleanly only when confirmation wasn't reached / human question appeared
    proceed = worker.wait_for_human(
        f"Naukri application window opened for '{job['title']}'{q_hint}. If Naukri asks custom questions, answer them and submit in the browser, then click Resume."
    )
    if proceed:
        db.update_job_status(job_id, "applied", "Applied on Naukri")
        db.log_activity("naukri", f"Applied: {job['title']}", "success", job["company"])
        return {"ok": True, "status": "applied"}
    db.update_job_status(job_id, "needs_human", f"Needs manual answer{q_hint}")
    return {"ok": False, "needs_human": True, "stopped": bool(worker.should_stop())}


def _collect_unfilled_form_questions(page: Page) -> list[str]:
    """Collect visible empty form field labels/placeholders on external ATS pages for user review."""
    unfilled: list[str] = []
    try:
        inputs = page.locator(
            "input:not([type='hidden']):not([type='submit']):not([type='button']):not([type='file']):not([type='search']), select, textarea"
        )
        for idx in range(min(inputs.count(), 25)):
            el = inputs.nth(idx)
            try:
                if not el.is_visible(timeout=250):
                    continue
                if (el.get_attribute("role") or "").lower() == "searchbox":
                    continue
                # Skip navbar/site-wide search inputs
                in_nav_or_search = el.evaluate("e => Boolean(e.closest('header, nav, [role=\"search\"]'))")
                if in_nav_or_search:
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
                if label.lower().startswith("search") or "search for jobs" in label.lower():
                    continue
                if label and label not in unfilled:
                    unfilled.append(label[:60])
            except Exception:
                continue
    except Exception:
        pass
    return unfilled[:8]


def _resolve_chatbot_answer(
    q_text: str,
    profile: dict[str, Any],
    db: Database | None = None,
) -> str:
    """Return a learned or strictly profile-verified answer for HR screening questions, or '' if unknown."""
    if db is not None and hasattr(db, "find_learned_answer"):
        learned = db.find_learned_answer(q_text)
        if learned:
            return learned

    q = (q_text or "").lower()
    exp_years = re.sub(r"[^\d]", "", str(profile.get("experience_years") or "")) or "4"
    notice_raw = (profile.get("notice_period") or "15 Days").strip()
    notice_days = "15" if "15" in notice_raw else ("0" if "immediate" in notice_raw.lower() else "30")
    city = (parse_skills(profile.get("preferred_locations", "")) or ["Noida"])[0]
    curr_ctc = (profile.get("current_ctc") or "").strip()
    exp_ctc = (profile.get("expected_ctc") or "").strip()
    stack_low = (profile.get("tech_stack") or "").lower() + " " + (profile.get("target_role") or "").lower()

    # Check if asking experience in a specific named skill that might NOT be in user's stack
    exp_match = re.search(r"(?:experience|worked|hands[- ]on)\s+(?:in|on|with)\s+([a-z0-9#+. /]{2,25})", q)
    if exp_match:
        asked_skill = exp_match.group(1).strip(" ?.,:")
        dotnet_terms = (".net", "asp.net", "c#", "csharp", "mvc", "web api", "sql", "ef", "entity framework", "linq", "dapper", "azure", "microservices", "javascript", "typescript", "react", "angular", "html", "css", "rest")
        asked_ok = any(t in asked_skill for t in dotnet_terms) or any(tok in stack_low for tok in asked_skill.split() if len(tok) > 2)
        if not asked_ok:
            return ""
        return exp_years

    if any(k in q for k in ("years of experience", "how many years", "total experience", "relevant experience", "work experience", "yrs experience", "it experience")):
        return exp_years
    if any(k in q for k in ("notice period", "how soon can you join", "days to join", "joining time", "serving notice", "last working day")):
        return notice_days
    if curr_ctc and any(k in q for k in ("current ctc", "current salary", "present ctc", "current package", "current compensation", "current annual")):
        if any(u in q for u in ("inr", "per annum", "rupees")):
            m = re.search(r"\d+(?:\.\d+)?", curr_ctc)
            return str(int(float(m.group(0)) * 100000)) if m else curr_ctc
        if any(u in q for u in ("lac", "lakh", "lpa", "in numbers")):
            m = re.search(r"\d+(?:\.\d+)?", curr_ctc)
            return m.group(0) if m else curr_ctc
        return curr_ctc
    if exp_ctc and any(k in q for k in ("expected ctc", "expected salary", "expected package", "salary expectation", "expected annual")):
        if any(u in q for u in ("inr", "per annum", "rupees")):
            return "800000"
        if any(u in q for u in ("lac", "lakh", "lpa", "in numbers")):
            return "8"
        return exp_ctc
    if any(k in q for k in ("full name", "your name", "candidate name")) and profile.get("full_name"):
        return str(profile["full_name"]).strip()
    if any(k in q for k in ("email address", "email id")) and profile.get("email"):
        return str(profile["email"]).strip()
    if any(k in q for k in ("phone number", "mobile number", "contact number")) and profile.get("phone"):
        return str(profile["phone"]).strip()
    if any(k in q for k in ("linkedin",)) and profile.get("linkedin_url"):
        return str(profile["linkedin_url"]).strip()
    if any(k in q for k in ("github",)) and profile.get("github_url"):
        return str(profile["github_url"]).strip()
    if any(k in q for k in ("select the city", "city you are", "residing", "current location", "preferred location", "which city", "currently based", "where are you located")):
        return city
    if any(k in q for k in ("authorized to work", "legally authorized", "visa sponsorship", "background check", "bachelor", "graduation", "degree completed")):
        return ""
    if any(k in q for k in ("comfortable relocating", "willing to relocate", "relocate", "hybrid", "work from office", "5 days", "noida", "gurgaon", "gurugram", "delhi")):
        return "Yes"
    if any(k in q for k in ("do you have experience", "are you proficient", "have you worked")) and any(t in q for t in (".net", "asp.net", "c#", "sql", "mvc", "web api")):
        return "Yes"
    try:
        from .ai_brain import answer_custom_form_question_ai

        ai_ans = answer_custom_form_question_ai(q_text, profile)
        if ai_ans:
            return ai_ans
    except Exception:
        pass
    return ""


def _try_answer_naukri_chatbot(
    page: Page,
    profile: dict[str, Any],
    db: Database | None = None,
    job: dict[str, Any] | None = None,
) -> tuple[int, str]:
    """Safely answer deterministic Naukri/portal chatbot questions (text, contenteditable, radio, chips, select)."""
    answered = 0
    unanswered_q = ""
    noise = {"type message", "type message here...", "save", "send", "skip", "next", "submit", "apply", "hi"}
    drawer_selector = (
        ".chatbot_DrawerContentWrapper, div[class*='chatbot_Drawer' i], "
        "div[id*='chatbot' i]:has([class*='bot' i]), div[class*='apply-drawer' i], "
        "[role='dialog']:has-text('Apply')"
    )
    for _ in range(7):
        if _is_naukri_apply_confirmed(page):
            break

        drawer = None
        drawer_text = ""
        try:
            cands = page.locator(drawer_selector)
            for ci in range(min(cands.count(), 4)):
                cand = cands.nth(ci)
                if cand.is_visible(timeout=400):
                    txt = (cand.inner_text(timeout=900) or "").strip()
                    if len(txt) > len(drawer_text):
                        drawer = cand
                        drawer_text = txt
        except Exception:
            break
        if drawer is None or not drawer_text:
            # Fallback: if Naukri rendered chatbot without Drawer class, grab panel containing Type message / Save
            try:
                fallback = page.locator("div:has([placeholder*='Type message' i]):has(button:has-text('Save'))").last
                if fallback.count() > 0 and fallback.is_visible(timeout=500):
                    drawer = fallback
                    drawer_text = (fallback.inner_text(timeout=900) or "").strip()
            except Exception:
                pass
        if drawer is None or not drawer_text:
            break

        # Extract the latest bot message specifically if available, else last question line in drawer
        q_text = ""
        try:
            bot_msgs = drawer.locator("[class*='botMsg' i], [class*='bot' i] span, [class*='message' i]")
            for mi in range(bot_msgs.count() - 1, -1, -1):
                mt = (bot_msgs.nth(mi).inner_text(timeout=300) or "").strip()
                if mt and mt.lower() not in noise and "thank you for showing interest" not in mt.lower() and len(mt) > 6:
                    q_text = mt
                    break
        except Exception:
            pass
        if not q_text:
            lines = [ln.strip() for ln in drawer_text.splitlines() if ln.strip() and ln.strip().lower() not in noise]
            if not lines:
                break
            q_candidates = [ln for ln in lines if ("?" in ln or ":" in ln or len(ln) > 12) and "thank you for showing interest" not in ln.lower()]
            q_text = q_candidates[-1] if q_candidates else lines[-1]

        q_low = q_text.lower()
        if any(
            done_marker in q_low
            for done_marker in (
                "thank you for your responses",
                "thank you for applying",
                "thanks for applying",
                "application submitted",
                "response recorded",
            )
        ):
            break

        answer = _resolve_chatbot_answer(q_text, profile, db=db)
        if not answer:
            unanswered_q = q_text
            if db is not None and job is not None:
                db.record_missing_question(
                    job.get("source") or "naukri",
                    job.get("company", ""),
                    job.get("title", ""),
                    page.url or job.get("job_url", ""),
                    unanswered_q,
                )
            break

        step_done = False
        # 1. Try matching clickable radio option / chip inside the drawer first (e.g. Yes / No / 15 Days)
        try:
            options = drawer.locator(
                "label, [role='radio'], [role='option'], button[class*='chip' i], span[class*='chip' i], .ssrc__radio-btn-container label"
            )
            opt_cnt = min(options.count(), 12)
            for oi in range(opt_cnt):
                opt = options.nth(oi)
                if not opt.is_visible(timeout=250):
                    continue
                opt_txt = (opt.inner_text(timeout=250) or "").strip().lower()
                if not opt_txt or opt_txt in noise:
                    continue
                if (
                    opt_txt == answer.lower()
                    or (answer.lower() == "yes" and opt_txt.startswith("yes"))
                    or (answer == "15" and ("15" in opt_txt or "immediate" in opt_txt))
                    or (answer.lower() in opt_txt and len(answer) >= 3)
                ):
                    human_click(page, opt)
                    save_btn = drawer.locator("button:has-text('Save'), button:has-text('Next'), button:has-text('Submit'), div[class*='save' i]:has-text('Save')").last
                    try:
                        if save_btn.is_visible(timeout=600) and save_btn.is_enabled(timeout=400):
                            human_click(page, save_btn)
                    except Exception:
                        pass
                    answered += 1
                    step_done = True
                    human_delay(1.1, 2.0)
                    break
        except Exception:
            pass

        if step_done:
            continue

        # 2. Try visible <select> dropdown inside drawer
        try:
            sel_el = drawer.locator("select").last
            if sel_el.count() > 0 and sel_el.is_visible(timeout=400):
                opts = sel_el.locator("option")
                chosen_val = ""
                for oi in range(min(opts.count(), 20)):
                    ot = (opts.nth(oi).inner_text(timeout=250) or "").strip().lower()
                    if answer.lower() in ot or (answer == "15" and ("15" in ot or "immediate" in ot)):
                        chosen_val = opts.nth(oi).get_attribute("value") or ot
                        break
                if chosen_val:
                    sel_el.select_option(chosen_val)
                    answered += 1
                    human_delay(1.0, 1.8)
                    continue
        except Exception:
            pass

        # 3. Try text/number input, textarea, or contenteditable inside drawer (fallback to page chatbot input)
        try:
            inp_sel = (
                "input[placeholder*='Type message' i], input[type='text'], input[type='number'], "
                "input:not([type='hidden']):not([type='radio']):not([type='checkbox']), "
                "textarea, [contenteditable='true']"
            )
            inp = drawer.locator(inp_sel).last
            if inp.count() == 0 or not inp.is_visible(timeout=600):
                inp = page.locator("[class*='chatbot' i] [contenteditable='true'], [placeholder*='Type message' i]").last
            if not inp.is_visible(timeout=900):
                unanswered_q = q_text
                if db is not None and job is not None:
                    db.record_missing_question(job.get("source") or "naukri", job.get("company", ""), job.get("title", ""), page.url or job.get("job_url", ""), unanswered_q)
                break
            human_type(inp, answer)
            human_delay(0.3, 0.6)
            save_btn = drawer.locator("button:has-text('Save'), button:has-text('Send'), button:has-text('Next'), button[type='submit'], div[class*='save' i]:has-text('Save')").last
            if save_btn.count() == 0 or not save_btn.is_visible(timeout=500):
                save_btn = page.locator("[class*='chatbot' i] button:has-text('Save'), [class*='chatbot' i] div:text-is('Save')").last
            if save_btn.is_visible(timeout=800) and save_btn.is_enabled(timeout=500):
                human_click(page, save_btn)
            else:
                inp.press("Enter")
            answered += 1
            human_delay(1.3, 2.2)
        except Exception:
            unanswered_q = q_text
            if db is not None and job is not None:
                db.record_missing_question(job.get("source") or "naukri", job.get("company", ""), job.get("title", ""), page.url or job.get("job_url", ""), unanswered_q)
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
    """Apply to high-match Naukri jobs up to one below the daily cap, replenishing from more pages."""
    usage = db.get_daily_usage()
    remaining = usage["naukri"]["remaining"]
    target = max(0, remaining - 1)
    if target <= 0:
        return {"applied": 0, "target": 0, "message": "Daily Naukri target reached (daily cap minus one)."}

    profile = db.get_profile()
    min_score = int(profile.get("min_naukri_match_score") or 60)
    min_goal = target
    attempted_ids: set[int] = set()
    applied_count = 0
    blocked = False

    def _collect_pool(threshold: int) -> list[dict[str, Any]]:
        if job_ids:
            raw = [db.get_job(jid) for jid in job_ids]
            rows = [
                j for j in raw
                if j and int(j["id"]) not in attempted_ids
                and j["status"] in ("discovered", "queued", "needs_human")
                and int(j.get("match_score") or 0) >= threshold
            ]
        else:
            rows = [
                j for j in db.list_jobs(limit=180)
                if j["source"] == "naukri"
                and int(j["id"]) not in attempted_ids
                and j["status"] in ("queued", "discovered")
                and int(j.get("match_score") or 0) >= threshold
            ]
        return sorted(
            rows,
            key=lambda j: (
                0 if j.get("apply_type") == "naukri_direct" else 1,
                geo_priority_tier(j.get("location", ""), j.get("title", ""), j.get("description", "")),
                -int(j.get("match_score") or 0),
            ),
        )

    discovery_sweeps = [(2, ""), (3, ""), (1, "Dot Net C# Developer")]
    sweep_idx = 0

    while applied_count < target and not worker.should_stop() and not blocked:
        page = ensure_alive_page(page, worker)
        pool = _collect_pool(min_score)
        if not pool and applied_count < min_goal and not job_ids:
            # Replenish with next Naukri pages / alternate .NET query before relaxing threshold
            if sweep_idx < len(discovery_sweeps):
                pg_num, q_ovr = discovery_sweeps[sweep_idx]
                sweep_idx += 1
                search_naukri_jobs(page, worker, db, max_jobs=20, page_num=pg_num, query_override=q_ovr)
                pool = _collect_pool(min_score)
            if not pool and applied_count < min_goal:
                pool = _collect_pool(max(45, min_score - 15))

        if not pool:
            break

        for job in pool:
            if applied_count >= target or worker.should_stop():
                break
            page = ensure_alive_page(page, worker)
            jid = int(job["id"])
            attempted_ids.add(jid)
            if not job_ids and db.is_company_or_hr_on_cooldown(company=job.get("company", ""), days=30):
                db.update_job_status(jid, "skipped", "30-day company cooldown active")
                continue
            worker.set_progress(applied_count, target, f"Naukri apply ({applied_count}/{target}): {job['title']}")
            res = apply_single_job(page, worker, db, jid)
            if res.get("ok"):
                applied_count += 1
                if applied_count < target and not worker.should_stop():
                    human_delay(*NAUKRI_DELAY_RANGE)
            elif res.get("login_required") or res.get("gate"):
                # Circuit breaker: stop Naukri batch immediately on logout/gate to stay ban-proof
                blocked = True
                break

        if job_ids:
            break

    if attempted_ids == set() and applied_count == 0:
        msg = f"No high-match Naukri jobs (>= {min_score}% match) in queue. Search Naukri or lower threshold."
        db.log_activity("naukri", "High-match filter", "info", msg)
        return {"applied": 0, "attempted": 0, "message": msg}

    return {"applied": applied_count, "attempted": len(attempted_ids), "target": target, "blocked": blocked}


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
