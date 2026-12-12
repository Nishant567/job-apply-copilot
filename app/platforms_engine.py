"""Unified 15-platform job search & human-paced apply engine."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote_plus, urljoin

from playwright.sync_api import Page

from .config import NAUKRI_DELAY_RANGE, PLATFORM_DAILY_LIMITS
from .db import Database
from .human_browser import (
    BrowserWorker,
    detect_human_gate,
    human_click,
    human_delay,
    human_scroll,
)
from .naukri_engine import _autofill_external_company_form, search_naukri_jobs
from .personalizer import (
    compose_human_email,
    compute_job_match,
    extract_hr_emails,
    extract_hr_phones,
    parse_skills,
)


@dataclass(frozen=True)
class PlatformSpec:
    key: str
    label: str
    base_url: str
    login_url: str
    card_selector: str
    title_selector: str
    company_selector: str
    location_selector: str
    apply_selector: str


PLATFORM_SPECS: dict[str, PlatformSpec] = {
    "nexthire": PlatformSpec(
        key="nexthire",
        label="NextHire",
        base_url="https://www.nexthire.in",
        login_url="https://www.nexthire.in/",
        card_selector="div.job-card, article.job-listing, div[class*='job'], li:has(a[href*='job'])",
        title_selector="h2 a, h3 a, a[href*='job'], a[href*='career']",
        company_selector=".company-name, span[class*='company'], p[class*='company']",
        location_selector=".location, span[class*='location']",
        apply_selector="button:has-text('Apply'), a:has-text('Apply')",
    ),
    "indeed": PlatformSpec(
        key="indeed",
        label="Indeed India",
        base_url="https://in.indeed.com",
        login_url="https://secure.indeed.com/auth",
        card_selector="div.job_seen_beacon, li.css-1ac2h1w, td.resultContent",
        title_selector="h2.jobTitle a, a.jcs-JobTitle",
        company_selector="[data-testid='company-name'], span.companyName",
        location_selector="[data-testid='text-location'], div.companyLocation",
        apply_selector="#indeedApplyButton, button:has-text('Apply now'), a:has-text('Apply on company site')",
    ),
    "shine": PlatformSpec(
        key="shine",
        label="Shine.com",
        base_url="https://www.shine.com",
        login_url="https://www.shine.com/myshine/login/",
        card_selector="div.jobCard_jobCard__jjUmu, div.jobCardNova_bigCard__W2xn3, li.jobCard",
        title_selector="h2 a, a.job_title_anchor, strong.jobCard_pReplaceH2__xWmHg a",
        company_selector="div.jobCard_jobCard_cName__mYnow span, .jobCardNova_bigCardTopTitleName__M_W_m",
        location_selector="div.jobCard_locationIcon__zrWt2, .jobCardNova_bigCardLocation__o_F_a",
        apply_selector="button:has-text('Apply'), a:has-text('Apply')",
    ),
    "workindia": PlatformSpec(
        key="workindia",
        label="WorkIndia",
        base_url="https://www.workindia.in",
        login_url="https://www.workindia.in/login/",
        card_selector="div.JobItem, div[class*='JobCard'], article, li:has(a[href*='job'])",
        title_selector="h2 a, h3 a, a[href*='/job'], .JobTitle",
        company_selector=".CompanyName, span[class*='company'], p[class*='company']",
        location_selector=".JobLocation, span[class*='location']",
        apply_selector="button:has-text('Apply'), button:has-text('Call HR'), a:has-text('Apply')",
    ),
    "hirist": PlatformSpec(
        key="hirist",
        label="Hirist.tech",
        base_url="https://www.hirist.tech",
        login_url="https://www.hirist.tech/login",
        card_selector="div.job-card, div[data-testid='job-card'], article",
        title_selector="a[href*='/j/'], h2 a, .job-title a",
        company_selector=".company-name, span[class*='company']",
        location_selector=".location, span[class*='location']",
        apply_selector="button:has-text('Apply'), a:has-text('Apply')",
    ),
    "instahyre": PlatformSpec(
        key="instahyre",
        label="Instahyre",
        base_url="https://www.instahyre.com",
        login_url="https://www.instahyre.com/login/",
        card_selector="div.employer-block, div.opportunity-card, article",
        title_selector=".employer-job-name a, h2 a, a[href*='/job-']",
        company_selector=".company-name, .employer-name",
        location_selector=".job-locations, .location",
        apply_selector="button:has-text('Apply'), button:has-text('Interested')",
    ),
    "cutshort": PlatformSpec(
        key="cutshort",
        label="Cutshort",
        base_url="https://cutshort.io",
        login_url="https://cutshort.io/login",
        card_selector="div[data-testid='job-card'], div.job-card, article",
        title_selector="a[href*='/job/'], h2 a, h3 a",
        company_selector="a[href*='/company/'], span[class*='company']",
        location_selector="span[class*='location']",
        apply_selector="button:has-text('Apply'), button:has-text('Express Interest')",
    ),
    "foundit": PlatformSpec(
        key="foundit",
        label="Foundit (Monster)",
        base_url="https://www.foundit.in",
        login_url="https://www.foundit.in/rio/login",
        card_selector="div.cardContainer, div.srpResultCardContainer, article.job-card",
        title_selector="div.jobTitle a, a[href*='/job/'], h3 a",
        company_selector="div.companyName a, span.companyName, a[href*='/company/']",
        location_selector="div.detailsLocation, span.loc",
        apply_selector="button:has-text('Apply'), button:has-text('Quick Apply'), a:has-text('Apply')",
    ),
    "apna": PlatformSpec(
        key="apna",
        label="Apna Jobs",
        base_url="https://apna.co",
        login_url="https://apna.co/login",
        card_selector="div[data-testid='job-card'], a[href*='/job/'], article",
        title_selector="h2, h3, a[href*='/job/']",
        company_selector="p[class*='company'], span[class*='company']",
        location_selector="p[class*='location'], span[class*='location']",
        apply_selector="button:has-text('Apply'), a:has-text('Apply')",
    ),
    "timesjobs": PlatformSpec(
        key="timesjobs",
        label="TimesJobs",
        base_url="https://www.timesjobs.com",
        login_url="https://www.timesjobs.com/candidate/login.html",
        card_selector="li.clearfix.job-bx.wht-shd-bx, li.job-bx",
        title_selector="h2 a, header h2 a",
        company_selector="h3.joblist-comp-name",
        location_selector="ul.top-jd-dtl li span",
        apply_selector="a.waves-effect:has-text('Apply'), button:has-text('Apply')",
    ),
    "wellfound": PlatformSpec(
        key="wellfound",
        label="Wellfound",
        base_url="https://wellfound.com",
        login_url="https://wellfound.com/login",
        card_selector="div[data-test='StartupResult'], div[class*='styles_component__']",
        title_selector="a[href*='/jobs/'], a[data-test='JobLink']",
        company_selector="h2, a[href*='/company/']",
        location_selector="span[class*='location']",
        apply_selector="button:has-text('Apply'), a:has-text('Apply')",
    ),
    "glassdoor": PlatformSpec(
        key="glassdoor",
        label="Glassdoor India",
        base_url="https://www.glassdoor.co.in",
        login_url="https://www.glassdoor.co.in/profile/login_input.htm",
        card_selector="li[data-test='jobListing'], li.JobsList_jobListItem__wjTHv",
        title_selector="a[data-test='job-title'], a.JobCard_jobTitle__GLyJ1",
        company_selector="span[class*='EmployerProfile_compactEmployerName']",
        location_selector="div[data-test='emp-location']",
        apply_selector="button:has-text('Easy Apply'), button:has-text('Apply'), a:has-text('Apply')",
    ),
    "weekday": PlatformSpec(
        key="weekday",
        label="Weekday",
        base_url="https://jobs.weekday.works",
        login_url="https://jobs.weekday.works/",
        card_selector="div.MuiPaper-root, div[class*='job-card'], article",
        title_selector="a[href*='weekday'], h2, h3",
        company_selector="p[class*='company'], span[class*='company']",
        location_selector="p[class*='location'], span[class*='location']",
        apply_selector="button:has-text('Apply'), a:has-text('Apply')",
    ),
    "naukrigulf": PlatformSpec(
        key="naukrigulf",
        label="NaukriGulf",
        base_url="https://www.naukrigulf.com",
        login_url="https://www.naukrigulf.com/jobseeker/login",
        card_selector="div.ng-box.srp-tuple, article.job-tuple, div.tuple",
        title_selector="h2.info-position a, a.designation-title, a[title]",
        company_selector="a.info-org, p.company-name",
        location_selector="li.info-loc, span.loc",
        apply_selector="button:has-text('Apply'), a:has-text('Apply')",
    ),
    "gulftalent": PlatformSpec(
        key="gulftalent",
        label="GulfTalent",
        base_url="https://www.gulftalent.com",
        login_url="https://www.gulftalent.com/candidates/login",
        card_selector="tr.job-result, div.job-item, article",
        title_selector="a.job-title, h2 a, td a[href*='/jobs/']",
        company_selector=".company-name, td.company",
        location_selector=".location, td.location",
        apply_selector="button:has-text('Apply'), a:has-text('Apply Now')",
    ),
    "uplers": PlatformSpec(
        key="uplers",
        label="Uplers",
        base_url="https://platform.uplers.com",
        login_url="https://platform.uplers.com/",
        card_selector="div[class*='job-card'], div.job-listing, article",
        title_selector="h2 a, h3 a, a[href*='job'], a[href*='opportunity']",
        company_selector=".company-name, span[class*='company']",
        location_selector=".location, span[class*='location']",
        apply_selector="button:has-text('Apply'), a:has-text('Apply')",
    ),
    "snaphunt": PlatformSpec(
        key="snaphunt",
        label="Snaphunt",
        base_url="https://snaphunt.com",
        login_url="https://snaphunt.com/jobseekers",
        card_selector="div[class*='JobCard'], div.job-card, article",
        title_selector="a[href*='/jobs/'], h2 a, h3 a",
        company_selector="span[class*='company'], p[class*='company']",
        location_selector="span[class*='location'], p[class*='location']",
        apply_selector="button:has-text('Apply'), a:has-text('Apply')",
    ),
}


def _clean_search_terms(profile: dict[str, Any]) -> tuple[str, str]:
    """Build clean human search query and URL slug without breaking ASP.NET or C#."""
    role = (profile.get("target_role") or "ASP.NET Core Developer").split("/")[0].strip()
    skills = parse_skills(profile.get("tech_stack", ""))[:2]
    query_tokens: list[str] = []
    seen_q: set[str] = set()
    for tok in f"{role} {' '.join(skills)}".split():
        low = tok.lower()
        if low not in seen_q:
            seen_q.add(low)
            query_tokens.append(tok)
    query = " ".join(query_tokens[:5]) or "ASP.NET Core Developer"

    slug_raw = query.replace("C#", "csharp").replace("c#", "csharp").replace(".NET", "dotnet").replace(".net", "dotnet")
    slug = re.sub(r"[^a-z0-9]+", "-", slug_raw.lower()).strip("-") or "dotnet-developer"
    return query, slug


def build_platform_search_url(platform_key: str, profile: dict[str, Any]) -> str:
    """Build a search URL tailored to the user's role, skills, and locations."""
    primary_query, slug = _clean_search_terms(profile)
    loc = (parse_skills(profile.get("preferred_locations", "")) or ["India"])[0]
    exp = re.sub(r"[^\d]", "", str(profile.get("experience_years") or "")) or "3"

    url_map = {
        "nexthire": f"https://www.google.com/search?q={quote_plus('(site:nexthire.in OR site:nexthire.co OR site:mynexthire.com) ' + primary_query + ' hiring')}",
        "indeed": f"https://in.indeed.com/jobs?q={quote_plus(primary_query)}&l={quote_plus(loc)}&sort=date",
        "shine": f"https://www.shine.com/job-search/{slug}-jobs?q={quote_plus(primary_query)}&loc={quote_plus(loc)}",
        "workindia": f"https://www.workindia.in/jobs-in-{re.sub(r'[^a-z0-9]+', '-', loc.lower()).strip('-') or 'delhi'}/?q={quote_plus(primary_query)}",
        "hirist": f"https://www.hirist.tech/search/{slug}-jobs?minexp={exp}",
        "instahyre": f"https://www.instahyre.com/search-jobs/?q={quote_plus(primary_query)}",
        "cutshort": f"https://cutshort.io/jobs/{slug}-jobs",
        "foundit": f"https://www.foundit.in/srp/results?query={quote_plus(primary_query)}&locations={quote_plus(loc)}",
        "apna": f"https://apna.co/jobs?search={quote_plus(primary_query)}",
        "timesjobs": f"https://www.timesjobs.com/candidate/job-search.html?searchType=personalizedSearch&from=submit&txtKeywords={quote_plus(primary_query)}&txtLocation={quote_plus(loc)}&cboWorkExp1={exp}",
        "wellfound": f"https://wellfound.com/role/l/{slug}/india",
        "glassdoor": f"https://www.glassdoor.co.in/Job/india-{slug}-jobs-SRCH_IL.0,5_IN115_KO6,{6 + len(slug)}.htm",
        "weekday": f"https://jobs.weekday.works/?q={quote_plus(primary_query)}",
        "naukrigulf": f"https://www.naukrigulf.com/{slug}-jobs?xz=1&exp={exp}",
        "gulftalent": f"https://www.gulftalent.com/jobs/search?pos_ref={quote_plus(primary_query)}",
        "uplers": f"https://platform.uplers.com/jobs?search={quote_plus(primary_query)}",
        "snaphunt": f"https://snaphunt.com/jobs?keyword={quote_plus(primary_query)}&location={quote_plus(loc)}",
    }
    if platform_key not in url_map:
        raise ValueError(f"Unsupported platform: {platform_key}")
    return url_map[platform_key]


def search_platform_jobs(
    page: Page,
    worker: BrowserWorker,
    db: Database,
    platform_key: str,
    max_jobs: int = 12,
    skip_on_gate: bool = False,
) -> dict[str, Any]:
    """Search a single job portal, score matches, and queue any HR emails."""
    if platform_key == "naukri":
        return search_naukri_jobs(page, worker, db, max_jobs=max_jobs)

    spec = PLATFORM_SPECS.get(platform_key)
    if not spec:
        return {"found": 0, "error": f"Unknown platform: {platform_key}"}

    profile = db.get_profile()
    url = build_platform_search_url(platform_key, profile)
    worker.set_progress(0, max_jobs, f"Searching {spec.label}...")
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=22000)
    except Exception as exc:
        msg = f"{spec.label} skipped (slow or blocked response)"
        db.log_activity(platform_key, f"{spec.label} search", "warn", str(exc)[:160])
        worker.set_progress(0, max_jobs, msg)
        return {"found": 0, "skipped": True, "error": msg}
    human_delay(2.0, 3.8)

    gate = detect_human_gate(page)
    if gate:
        if skip_on_gate:
            msg = f"{spec.label} requested verification — skipped automatically"
            db.log_activity(platform_key, f"{spec.label} skipped", "warn", gate)
            worker.set_progress(0, max_jobs, msg)
            return {"found": 0, "skipped": True, "error": msg}
        if not worker.wait_for_human(f"{spec.label} check needed: {gate}"):
            return {"stopped": True, "found": 0}

    human_scroll(page, steps=3)
    cards = page.locator(spec.card_selector)
    total = min(cards.count(), max_jobs)
    saved_ids: list[int] = []

    for idx in range(total):
        if worker.should_stop():
            break
        card = cards.nth(idx)
        try:
            title_loc = card.locator(spec.title_selector).first
            title = (title_loc.inner_text(timeout=1200) or "").strip()
            href = (title_loc.get_attribute("href") or "").strip()
            if href and not href.startswith("http"):
                href = urljoin(spec.base_url, href)
        except Exception:
            continue
        if not title:
            continue

        def _txt(sel: str) -> str:
            try:
                loc = card.locator(sel).first
                if loc.count() > 0:
                    return (loc.inner_text(timeout=800) or "").strip()
            except Exception:
                pass
            return ""

        company = _txt(spec.company_selector)
        location = _txt(spec.location_selector)
        card_text = ""
        try:
            card_text = (card.inner_text(timeout=800) or "").strip()
        except Exception:
            pass

        score, matched, missing = compute_job_match(profile, title, card_text, card_text)
        emails = extract_hr_emails(card_text)
        phones = extract_hr_phones(card_text)

        job_id = db.upsert_job(
            {
                "source": platform_key,
                "title": title,
                "company": company,
                "location": location,
                "matched_skills": ", ".join(matched),
                "missing_skills": ", ".join(missing),
                "match_score": score,
                "job_url": href,
                "apply_type": "gmail_email" if emails else f"{platform_key}_apply",
                "hr_email": emails[0] if emails else "",
                "hr_phone": phones[0] if phones else "",
                "description": card_text[:2000],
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
                job_context=f"I found this {title} opening on {spec.label} and wanted to apply directly.",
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
                    "status": "approved" if score >= int(profile.get("min_naukri_match_score") or 60) else "pending_review",
                }
            )
        worker.set_progress(idx + 1, total, f"{spec.label}: {idx + 1}/{total}")

    # Deep detail-page HR contact extraction for high-priority contact-rich portals
    if platform_key in ("hirist", "apna", "glassdoor", "nexthire") and saved_ids:
        detail_candidates = [
            j for j in db.list_jobs(source=platform_key, limit=25)
            if j["id"] in saved_ids and j.get("job_url") and not j.get("hr_email")
        ][:4]
        for j in detail_candidates:
            if worker.should_stop():
                break
            try:
                page.goto(j["job_url"], wait_until="domcontentloaded", timeout=18000)
                human_delay(1.2, 2.2)
                if detect_human_gate(page):
                    continue
                detail_text = page.locator("main, article, body").first.inner_text(timeout=2000) or ""
                mailto_hrefs = page.eval_on_selector_all(
                    "a[href^='mailto:']",
                    "els => els.map(e => e.getAttribute('href') || '').join(' ')",
                )
                combined = f"{detail_text}\n{mailto_hrefs}"
                d_emails = extract_hr_emails(combined)
                d_phones = extract_hr_phones(combined)
                if not d_emails and not d_phones:
                    continue
                d_score, d_matched, d_missing = compute_job_match(
                    profile, j.get("title", ""), j.get("skills_found", ""), combined[:2500]
                )
                db.upsert_job(
                    {
                        "source": platform_key,
                        "title": j.get("title", ""),
                        "company": j.get("company", ""),
                        "location": j.get("location", ""),
                        "matched_skills": ", ".join(d_matched),
                        "missing_skills": ", ".join(d_missing),
                        "match_score": max(int(j.get("match_score") or 0), d_score),
                        "job_url": j["job_url"],
                        "apply_type": "gmail_email" if d_emails else f"{platform_key}_apply",
                        "hr_email": d_emails[0] if d_emails else "",
                        "hr_phone": d_phones[0] if d_phones else "",
                        "description": combined[:2500],
                        "status": "discovered",
                    }
                )
                for em in d_emails[:2]:
                    subj, body = compose_human_email(
                        profile,
                        recipient_name="",
                        company=j.get("company", ""),
                        role_title=j.get("title", ""),
                        matched_skills=d_matched,
                        job_context=f"I noticed this {j.get('title', 'role')} listing on {spec.label} and wanted to share my resume directly.",
                    )
                    db.add_email_item(
                        {
                            "job_id": j["id"],
                            "recipient_email": em,
                            "hr_phone": d_phones[0] if d_phones else "",
                            "company": j.get("company", ""),
                            "role_title": j.get("title", ""),
                            "subject": subj,
                            "body": body,
                            "attachment_path": profile.get("resume_path", ""),
                            "status": "approved" if d_score >= int(profile.get("min_naukri_match_score") or 60) else "pending_review",
                        }
                    )
            except Exception:
                continue

    db.log_activity(platform_key, f"{spec.label} search", "success", f"Found {len(saved_ids)} jobs")
    return {"found": len(saved_ids), "job_ids": saved_ids}


def search_all_platforms(
    page: Page,
    worker: BrowserWorker,
    db: Database,
    platforms: list[str] | None = None,
    max_per_platform: int = 10,
) -> dict[str, Any]:
    """Scan all configured job portals sequentially, skipping any blocked by CAPTCHA/Cloudflare."""
    default_order = [
        "naukri", "nexthire", "hirist", "apna", "glassdoor", "workindia", "shine",
        "instahyre", "cutshort", "uplers", "snaphunt", "foundit", "timesjobs",
        "naukrigulf", "gulftalent", "wellfound", "weekday", "indeed",
    ]
    targets = platforms or [k for k in default_order if k in PLATFORM_DAILY_LIMITS]
    summary: dict[str, int] = {}
    for key in targets:
        if worker.should_stop():
            break
        res = search_platform_jobs(page, worker, db, key, max_jobs=max_per_platform, skip_on_gate=True)
        summary[key] = int(res.get("found") or 0)
        if not worker.should_stop():
            human_delay(1.5, 3.0)
    return {"summary": summary, "total_found": sum(summary.values())}


def apply_platform_job(
    page: Page,
    worker: BrowserWorker,
    db: Database,
    job_id: int,
) -> dict[str, Any]:
    """Open a job from any portal and apply safely with human pauses."""
    job = db.get_job(job_id)
    if not job:
        return {"ok": False, "error": "Job not found"}

    source = job.get("source") or "naukri"
    if source == "naukri":
        from .naukri_engine import apply_single_job
        return apply_single_job(page, worker, db, job_id)

    spec = PLATFORM_SPECS.get(source)
    usage = db.get_daily_usage()
    portal_stat = usage["portals"].get(source)
    if portal_stat and portal_stat["remaining"] <= 0:
        return {"ok": False, "error": f"Daily limit reached for {source} ({portal_stat['limit']}/day)."}

    profile = db.get_profile()
    worker.set_progress(0, 1, f"Opening {job['title']} ({source})...")
    page.goto(job["job_url"], wait_until="domcontentloaded", timeout=45000)
    human_delay(2.5, 4.5)

    gate = detect_human_gate(page)
    if gate:
        if not worker.wait_for_human(gate):
            return {"ok": False, "stopped": True}

    try:
        full_text = page.locator("main, body").first.inner_text(timeout=2500)
        emails = extract_hr_emails(full_text)
        if emails and not job.get("hr_email"):
            subj, body = compose_human_email(
                profile, "", job.get("company", ""), job.get("title", ""), parse_skills(job.get("matched_skills", ""))
            )
            db.add_email_item(
                {
                    "job_id": job_id,
                    "recipient_email": emails[0],
                    "company": job.get("company", ""),
                    "role_title": job.get("title", ""),
                    "subject": subj,
                    "body": body,
                    "attachment_path": profile.get("resume_path", ""),
                    "status": "pending_review",
                }
            )
    except Exception:
        pass

    human_scroll(page, steps=2)
    apply_sel = spec.apply_selector if spec else "button:has-text('Apply'), a:has-text('Apply')"
    btn = page.locator(apply_sel).first
    target_page = page
    try:
        if btn.is_visible(timeout=2500):
            try:
                with page.context.expect_page(timeout=6000) as pop:
                    human_click(page, btn)
                target_page = pop.value
                target_page.wait_for_load_state("domcontentloaded", timeout=30000)
            except Exception:
                human_click(page, btn)
                human_delay(2.0, 3.5)
    except Exception:
        pass

    filled = _autofill_external_company_form(target_page, profile)
    proceed = worker.wait_for_human(
        f"Opened {job['title']} on {spec.label if spec else source} (auto-filled {filled} fields). "
        "Please complete login/OTP/Submit if prompted in the browser, then click Resume."
    )
    if proceed:
        db.update_job_status(job_id, "applied", f"Applied on {source}")
        db.log_activity(source, f"Applied: {job['title']}", "success", job.get("company", ""))
        return {"ok": True, "status": "applied"}
    return {"ok": False, "stopped": True}


def run_multiplatform_daily_batch(
    page: Page,
    worker: BrowserWorker,
    db: Database,
    platforms: list[str] | None = None,
) -> dict[str, Any]:
    """Apply to high-match jobs across all portals respecting each platform's daily limit."""
    profile = db.get_profile()
    min_score = int(profile.get("min_naukri_match_score") or 60)
    usage = db.get_daily_usage()
    allowed_sources = set(platforms or list(usage["portals"].keys()))

    candidates = [
        j for j in db.list_jobs(limit=250)
        if j["source"] in allowed_sources
        and j["status"] in ("discovered", "queued")
        and int(j.get("match_score") or 0) >= min_score
    ]

    applied_count = 0
    per_source_count: dict[str, int] = {}
    for job in candidates:
        if worker.should_stop():
            break
        src = job["source"]
        rem = usage["portals"].get(src, {}).get("remaining", 0) - per_source_count.get(src, 0)
        if rem <= 0:
            continue
        res = apply_platform_job(page, worker, db, int(job["id"]))
        if res.get("ok"):
            applied_count += 1
            per_source_count[src] = per_source_count.get(src, 0) + 1
            human_delay(*NAUKRI_DELAY_RANGE)

    return {"applied": applied_count, "by_platform": per_source_count}
