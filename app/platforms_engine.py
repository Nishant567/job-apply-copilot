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
    ensure_alive_page,
    human_click,
    human_delay,
    human_scroll,
    is_job_expired_or_closed,
    is_login_wall,
)
from .naukri_engine import (
    _autofill_external_company_form,
    _collect_required_form_issues,
    _is_external_application_confirmed,
    _submit_completed_external_form,
    _try_answer_naukri_chatbot,
    is_employer_inquiry_form,
    search_naukri_jobs,
)
from .personalizer import (
    compose_human_email,
    compute_job_match,
    extract_hr_emails,
    extract_hr_phones,
    geo_priority_tier,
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
    mode: str = "direct_apply"  # direct_apply | discovery_only | captcha_gated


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
        mode="discovery_only",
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
        mode="captcha_gated",
    ),
    "shine": PlatformSpec(
        key="shine",
        label="Shine.com",
        base_url="https://www.shine.com",
        login_url="https://www.shine.com/myshine/login/",
        card_selector="article[class*='result-card'], div.jobCard_jobCard__jjUmu, div.jobCardNova_bigCard__W2xn3, li.jobCard",
        title_selector="h2 a, a[class*='result-card_hit'], a.job_title_anchor",
        company_selector="[class*='result-card_company'], div.jobCard_jobCard_cName__mYnow span, .jobCardNova_bigCardTopTitleName__M_W_m",
        location_selector="[class*='result-card_meta-item']:last-child, [class*='result-card_meta'], div.jobCard_locationIcon__zrWt2",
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
        login_url="https://www.hirist.tech/",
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
        login_url="https://cutshort.io/",
        card_selector="div:has(> div > div > div > h2 a[href*='/job/']), div:has(> div > div > h2 a[href*='/job/']), div[data-testid='job-card'], div.job-card, article",
        title_selector="h2 a[href*='/job/'], a[href*='/job/'], h2 a, h3 a",
        company_selector="a[href*='/company/'], span[class*='company']",
        location_selector="span[class*='location']",
        apply_selector="button:has-text('Apply to this job'):visible, button:has-text('Apply now'):visible, button:has-text('Apply'), button:has-text('Express Interest')",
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
        mode="captcha_gated",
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
        mode="captcha_gated",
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
        login_url="https://www.snaphunt.com/jobseeker",
        card_selector="div[class*='JobCard'], div.job-card, article",
        title_selector="a[href*='/jobs/'], h2 a, h3 a",
        company_selector="span[class*='company'], p[class*='company']",
        location_selector="span[class*='location'], p[class*='location']",
        apply_selector="button:has-text('Apply'), a:has-text('Apply')",
    ),
    "jobrapido": PlatformSpec(
        key="jobrapido",
        label="JobRapido",
        base_url="https://in.jobrapido.com",
        login_url="https://in.jobrapido.com/login",
        card_selector=".result-item, div.result-item.js-result-item",
        title_selector="h3.result-item__title, a.result-item__link",
        company_selector=".result-item__company-label, .result-item__company",
        location_selector=".result-item__location-label, .result-item__location",
        apply_selector="a.result-item__link, .result-item__cta button.jr-button--rounded, button:has-text('Apply'), a:has-text('Apply')",
        mode="discovery_only",
    ),
    "weworkremotely": PlatformSpec(
        key="weworkremotely",
        label="We Work Remotely",
        base_url="https://weworkremotely.com",
        login_url="https://weworkremotely.com/users/sign_in",
        card_selector="section.jobs li.feature, section.jobs li, li.new-listing-container",
        title_selector="span.title, h4.new-listing__header__title, a[href*='/remote-jobs/']",
        company_selector="span.company, p.new-listing__company-name",
        location_selector="span.region, p.new-listing__company-headquarters",
        apply_selector="a#job-apply-btn, a:has-text('Apply for this position'), button:has-text('Apply'), a:has-text('Apply')",
    ),
    "welcometothejungle": PlatformSpec(
        key="welcometothejungle",
        label="Welcome to the Jungle",
        base_url="https://www.welcometothejungle.com",
        login_url="https://www.welcometothejungle.com/en/signin",
        card_selector="li[data-testid='search-results-list-item-wrapper'], article[data-testid*='job'], li.ais-Hits-item",
        title_selector="h4, a[href*='/jobs/'], span[role='heading']",
        company_selector="span[class*='Company'], a[href*='/companies/']",
        location_selector="p[class*='location'], span[class*='location']",
        apply_selector="button[data-testid='job_header-button-apply'], button:has-text('Apply'), a:has-text('Apply')",
    ),
    "ycombinator": PlatformSpec(
        key="ycombinator",
        label="YC Work at a Startup",
        base_url="https://www.workatastartup.com",
        login_url="https://account.ycombinator.com/?continue=https%3A%2F%2Fwww.workatastartup.com%2F",
        card_selector="div.jobs-list > div, div[class*='JobCard'], div.company-details",
        title_selector="a[href*='/jobs/'], div.job-name a",
        company_selector="span.company-title, a[href*='/companies/'], h4",
        location_selector="p.job-details, span[class*='location']",
        apply_selector="a:has-text('Apply'), button:has-text('Apply')",
    ),
    "himalayas": PlatformSpec(
        key="himalayas",
        label="Himalayas",
        base_url="https://himalayas.app",
        login_url="https://himalayas.app/login",
        card_selector="article, div[class*='job-card']",
        title_selector="a[href*='/companies/'][href*='/jobs/'], h2 a, h3 a",
        company_selector="a[href*='/companies/']:not([href*='/jobs/']), span[class*='company']",
        location_selector="span[class*='location'], div[class*='location']",
        apply_selector="a:has-text('Apply'), button:has-text('Apply')",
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


def _canonical_platform_slug(profile: dict[str, Any], default_slug: str, platform_key: str) -> str:
    """Return platform-friendly URL slug (e.g., Cutshort 'dotnet', Shine 'dotnet-developer')."""
    blob = f"{profile.get('target_role', '')} {profile.get('tech_stack', '')}".lower()
    is_dotnet = any(k in blob for k in (".net", "asp.net", "dotnet", "c#"))
    if is_dotnet:
        if platform_key == "cutshort":
            return "dotnet"
        if platform_key == "shine":
            return "dotnet-developer"
        if platform_key == "hirist":
            return "dot-net"
    return default_slug


def build_platform_search_url(platform_key: str, profile: dict[str, Any]) -> str:
    """Build a search URL tailored to the user's role, skills, and locations."""
    primary_query, default_slug = _clean_search_terms(profile)
    slug = _canonical_platform_slug(profile, default_slug, platform_key)
    loc = (parse_skills(profile.get("preferred_locations", "")) or ["India"])[0]
    exp = re.sub(r"[^\d]", "", str(profile.get("experience_years") or "")) or "4"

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
        "jobrapido": f"https://in.jobrapido.com/?w={quote_plus(primary_query)}&l={quote_plus(loc)}&sortby=publish_date",
        "weworkremotely": f"https://weworkremotely.com/remote-jobs/search?term={quote_plus(primary_query)}",
        "welcometothejungle": f"https://www.welcometothejungle.com/en/jobs?query={quote_plus(primary_query)}",
        "ycombinator": f"https://www.workatastartup.com/jobs?query={quote_plus(primary_query)}",
        "himalayas": f"https://himalayas.app/jobs?q={quote_plus(primary_query)}",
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
    page = ensure_alive_page(page, worker)
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=22000)
    except Exception as exc:
        if "closed" in str(exc).lower():
            try:
                page = ensure_alive_page(page, worker)
                page.goto(url, wait_until="domcontentloaded", timeout=22000)
            except Exception as retry_exc:
                exc = retry_exc
            else:
                exc = None  # type: ignore[assignment]
        if exc is not None:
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
    raw_count = cards.count()
    if raw_count == 0 and platform_key in ("cutshort", "shine", "jobrapido"):
        fallback_map = {
            "cutshort": "https://cutshort.io/jobs/dotnet-jobs",
            "shine": "https://www.shine.com/job-search/dotnet-developer-jobs",
            "jobrapido": "https://in.jobrapido.com/?w=dotnet+developer&l=india&sortby=publish_date",
        }
        fallback_url = fallback_map[platform_key]
        if fallback_url != url:
            try:
                page.goto(fallback_url, wait_until="domcontentloaded", timeout=20000)
                human_delay(1.8, 3.0)
                human_scroll(page, steps=2)
                cards = page.locator(spec.card_selector)
                raw_count = cards.count()
            except Exception:
                pass
        if raw_count == 0 and platform_key == "jobrapido":
            try:
                page.goto("https://in.jobrapido.com/?w=software+developer&l=india", wait_until="domcontentloaded", timeout=20000)
                human_delay(1.8, 3.0)
                cards = page.locator(spec.card_selector)
                raw_count = cards.count()
            except Exception:
                pass

    total = min(raw_count, max_jobs * 2)
    saved_ids: list[int] = []
    seen_urls: set[str] = set()

    for idx in range(total):
        if worker.should_stop() or len(saved_ids) >= max_jobs:
            break
        card = cards.nth(idx)
        try:
            title_loc = card.locator(spec.title_selector).first
            title = (title_loc.inner_text(timeout=1200) or "").strip()
            href = (title_loc.get_attribute("href") or "").strip()
            if not href:
                link_loc = card.locator("a.result-item__link, a[href]").first
                if link_loc.count() > 0:
                    href = (link_loc.get_attribute("href") or "").strip()
            if href and not href.startswith("http"):
                href = urljoin(spec.base_url, href)
        except Exception:
            continue
        if not title:
            continue
        norm_href = href.split("?")[0].rstrip("/")
        if norm_href and norm_href in seen_urls:
            continue
        if norm_href:
            seen_urls.add(norm_href)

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
        "naukrigulf", "gulftalent", "wellfound", "weekday", "indeed", "jobrapido",
        "weworkremotely", "welcometothejungle", "ycombinator", "himalayas",
    ]
    requested = platforms or default_order
    targets = [key for key in requested if key in PLATFORM_SPECS]
    summary: dict[str, int] = {}
    for key in targets:
        if worker.should_stop():
            break
        page = ensure_alive_page(page, worker)
        res = search_platform_jobs(page, worker, db, key, max_jobs=max_per_platform, skip_on_gate=True)
        summary[key] = int(res.get("found") or 0)
        if not worker.should_stop():
            human_delay(1.5, 3.0)
    return {"summary": summary, "total_found": sum(summary.values())}


def _is_portal_apply_confirmed(page: Page) -> bool:
    """Check positive confirmation banners/states after clicking Apply on supported portals."""
    try:
        banner = page.locator(
            "text=/successfully applied|application submitted|application sent|applied successfully|thanks for applying|thank you for applying|interest expressed|you have applied|your application has been submitted/i"
        ).first
        if banner.is_visible(timeout=1800):
            return True
    except Exception:
        pass
    try:
        applied_btn = page.locator("button:has-text('Applied')").first
        if applied_btn.is_visible(timeout=800):
            txt = (applied_btn.inner_text(timeout=600) or "").strip().lower()
            if txt in ("applied", "already applied", "application sent"):
                return True
    except Exception:
        pass
    return False


def apply_platform_job(
    page: Page,
    worker: BrowserWorker,
    db: Database,
    job_id: int,
) -> dict[str, Any]:
    """Open a job from any portal and apply safely with confirmation checks & login/ban guards."""
    job = db.get_job(job_id)
    if not job:
        return {"ok": False, "error": "Job not found"}

    source = job.get("source") or "naukri"
    if source == "naukri":
        from .naukri_engine import apply_single_job
        return apply_single_job(page, worker, db, job_id)

    spec = PLATFORM_SPECS.get(source)
    portal_label = spec.label if spec else source
    usage = db.get_daily_usage()
    portal_stat = usage["portals"].get(source)
    if portal_stat and portal_stat["remaining"] <= 1:
        return {"ok": False, "error": f"Daily target reached for {source} ({max(0, portal_stat['limit'] - 1)} of {portal_stat['limit']}/day)."}

    profile = db.get_profile()
    worker.set_progress(0, 1, f"Opening {job['title']} ({portal_label})...")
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
            db.update_job_status(job_id, "needs_human", f"Page load issue on {portal_label}: {str(exc)[:100]}")
            return {"ok": False, "error": str(exc)[:120]}
    human_delay(2.0, 3.5)

    expired = is_job_expired_or_closed(page)
    if expired:
        db.update_job_status(job_id, "expired", expired)
        db.log_activity(source, f"Archived expired job: {job['title']}", "info", expired)
        return {"ok": False, "expired": True}

    gate = detect_human_gate(page)
    if gate:
        db.log_activity("session_alert", f"{portal_label} security check", "warn", gate)
        if not worker.wait_for_human(gate):
            db.update_job_status(job_id, "needs_human", gate)
            return {"ok": False, "gate": True, "stopped": bool(worker.should_stop())}

    login_err = is_login_wall(page)
    is_external_feed = source in {"remotive", "remoteok", "arbeitnow", "himalayas", "weworkremotely", "jobicy"}
    if login_err:
        if is_external_feed:
            db.update_job_status(job_id, "needs_human", f"Employer site requires account/login ({login_err})")
            return {"ok": False, "needs_human": True, "error": login_err}
        db.set_portal_verification(source, False, login_err)
        db.log_activity("session_alert", f"{portal_label} login required", "warn", login_err)
        db.update_job_status(job_id, "needs_human", login_err)
        if not worker.wait_for_human(f"{portal_label}: {login_err} Sign in in browser, then click Resume."):
            return {"ok": False, "login_required": True, "stopped": bool(worker.should_stop())}

    if _is_portal_apply_confirmed(page):
        db.set_portal_verification(source, True, f"Verified active session on {portal_label}")
        db.update_job_status(job_id, "applied", f"Already applied on {portal_label}")
        return {"ok": True, "status": "applied", "note": "Already applied"}

    try:
        full_text = page.locator("main, body").first.inner_text(timeout=2500)
        emails = extract_hr_emails(full_text)
        if emails and not job.get("hr_email"):
            min_score = int(profile.get("min_naukri_match_score") or 60)
            score_val = int(job.get("match_score") or 0)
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
                    "status": "approved" if score_val >= min_score else "pending_review",
                }
            )
    except Exception:
        pass

    human_scroll(page, steps=2)
    apply_sel = spec.apply_selector if spec else "button:has-text('Apply'), a:has-text('Apply')"
    candidates = page.locator(apply_sel)
    btn = candidates.first
    try:
        for ci in range(min(candidates.count(), 5)):
            cand = candidates.nth(ci)
            if cand.is_visible(timeout=600):
                btn = cand
                break
        if not btn.is_visible(timeout=2000):
            db.update_job_status(job_id, "needs_human", f"Apply button not found on {portal_label}")
            return {"ok": False, "error": "Apply button not visible"}
    except Exception:
        db.update_job_status(job_id, "needs_human", f"Apply button not found on {portal_label}")
        return {"ok": False, "error": "Apply button not found"}

    target_page = page
    try:
        with page.context.expect_page(timeout=6000) as pop:
            human_click(page, btn)
        target_page = pop.value
        target_page.wait_for_load_state("domcontentloaded", timeout=25000)
    except Exception:
        try:
            human_click(page, btn)
        except Exception:
            pass
    human_delay(2.5, 3.8)
    # Wait briefly if a portal modal shows an async loading spinner before rendering auth/apply form
    try:
        loader = target_page.locator("img[alt='App loader'], [role='dialog'] [class*='loader' i]").first
        if loader.count() > 0 and loader.is_visible(timeout=400):
            human_delay(1.8, 2.5)
    except Exception:
        pass

    def _cleanup_popup() -> None:
        if target_page is not page:
            try:
                if not target_page.is_closed():
                    target_page.close()
            except Exception:
                pass

    # 1. Login / OTP gate triggered by Apply click
    post_login = is_login_wall(target_page)
    post_gate = detect_human_gate(target_page)
    if post_login or post_gate:
        reason = post_login or post_gate or "Verification required"
        if post_login and is_external_feed:
            db.update_job_status(job_id, "needs_human", f"Employer site requires account/login ({reason})")
            _cleanup_popup()
            return {"ok": False, "needs_human": True, "error": reason}
        if post_login:
            db.set_portal_verification(source, False, reason)
        db.log_activity("session_alert", f"{portal_label} blocked apply", "warn", reason)
        db.update_job_status(job_id, "needs_human", reason)
        if not worker.wait_for_human(f"{portal_label} paused: {reason} Please complete it in browser, then click Resume."):
            _cleanup_popup()
            return {"ok": False, "login_required": bool(post_login), "gate": bool(post_gate), "stopped": bool(worker.should_stop())}

    # 2. Check inline/modal confirmation (e.g., 1-click Apply when logged in)
    if _is_portal_apply_confirmed(target_page):
        if source in PLATFORM_SPECS:
            db.set_portal_verification(source, True, f"Verified active session on {portal_label}")
        db.update_job_status(job_id, "applied", f"Applied cleanly on {portal_label}")
        db.log_activity(source, f"Applied: {job['title']}", "success", job.get("company", ""))
        _cleanup_popup()
        return {"ok": True, "status": "applied"}

    # 3. Handle quick chatbot/form if modal or external ATS opened
    _, unanswered_q = _try_answer_naukri_chatbot(target_page, profile, db=db, job=job)
    if _is_portal_apply_confirmed(target_page):
        if source in PLATFORM_SPECS:
            db.set_portal_verification(source, True, f"Verified active session on {portal_label}")
        db.update_job_status(job_id, "applied", f"Applied via {portal_label} after Q&A")
        db.log_activity(source, f"Applied: {job['title']}", "success", job.get("company", ""))
        _cleanup_popup()
        return {"ok": True, "status": "applied"}

    b2b_note = is_employer_inquiry_form(target_page)
    if b2b_note:
        db.update_job_status(job_id, "needs_human", b2b_note)
        _cleanup_popup()
        return {"ok": False, "needs_human": True, "error": b2b_note}

    filled = _autofill_external_company_form(target_page, profile, db=db)
    missing_qs = _collect_required_form_issues(target_page)
    for mq in missing_qs[:5]:
        db.record_missing_question(source, job.get("company", ""), job.get("title", ""), target_page.url or job.get("job_url", ""), mq)
    if unanswered_q:
        db.record_missing_question(source, job.get("company", ""), job.get("title", ""), target_page.url or job.get("job_url", ""), unanswered_q)

    submitted, submit_note = _submit_completed_external_form(target_page)
    if _is_external_application_confirmed(target_page):
        if source in PLATFORM_SPECS:
            db.set_portal_verification(source, True, f"Application confirmed on {portal_label}")
        db.update_job_status(job_id, "applied", f"Application confirmed on {portal_label}")
        db.log_activity(source, f"Applied: {job['title']}", "success", job.get("company", ""))
        _cleanup_popup()
        return {"ok": True, "status": "applied", "mode": "company_site"}

    note_parts = [f"Auto-filled {filled} fields"]
    if missing_qs:
        note_parts.append(f"Unfilled: {', '.join(missing_qs[:4])}")
    if unanswered_q:
        note_parts.append(f"Question: {unanswered_q[:100]}")
    if submitted:
        note_parts.append(submit_note)
    note = " | ".join(note_parts)
    db.update_job_status(job_id, "needs_human", note)

    proceed = worker.wait_for_human(
        f"{portal_label}: {job['title']} ({note}). Complete/Submit in browser, then click Resume."
    )
    if proceed:
        if _is_external_application_confirmed(target_page):
            db.update_job_status(job_id, "applied", f"Application confirmed on {portal_label}")
            db.log_activity(source, f"Applied: {job['title']}", "success", job.get("company", ""))
            _cleanup_popup()
            return {"ok": True, "status": "applied"}
        db.update_job_status(job_id, "needs_human", "User resumed, but no application confirmation was detected")
        _cleanup_popup()
        return {"ok": False, "needs_human": True, "error": "No application confirmation was detected after resume."}
    _cleanup_popup()
    return {"ok": False, "stopped": bool(worker.should_stop()), "needs_human": True}


def run_multiplatform_daily_batch(
    page: Page,
    worker: BrowserWorker,
    db: Database,
    platforms: list[str] | None = None,
) -> dict[str, Any]:
    """Apply to high-match jobs across all portals targeting min (limit-1)/limit per portal."""
    profile = db.get_profile()
    min_score = int(profile.get("min_naukri_match_score") or 60)
    usage = db.get_daily_usage()
    raw_allowed = list(platforms or list(usage["portals"].keys()))
    mode_rank = {"direct_apply": 0, "captcha_gated": 1, "discovery_only": 2}
    allowed_sources = sorted(
        raw_allowed,
        key=lambda s: mode_rank.get(PLATFORM_SPECS[s].mode, 1) if s in PLATFORM_SPECS else 1,
    )

    def _gather_for(src: str, threshold: int, tried_ids: set[int]) -> list[dict[str, Any]]:
        return sorted(
            [
                j for j in db.list_jobs(limit=400)
                if j["source"] == src
                and int(j["id"]) not in tried_ids
                and j["status"] in ("discovered", "queued")
                and int(j.get("match_score") or 0) >= threshold
            ],
            key=lambda j: (
                0 if str(j.get("apply_type") or "").endswith(("_apply", "_direct")) else 1,
                geo_priority_tier(j.get("location", ""), j.get("title", ""), j.get("description", "")),
                -int(j.get("match_score") or 0),
            ),
        )

    applied_count = 0
    per_source_count: dict[str, int] = {}
    blocked_sources: set[str] = set()

    for src in allowed_sources:
        if worker.should_stop() or src in blocked_sources:
            continue
        rem = usage["portals"].get(src, {}).get("remaining", 0)
        target = max(0, rem - 1)
        if target <= 0:
            continue
        min_goal = target
        src_applied = 0
        tried_ids: set[int] = set()
        searched_fresh = False

        while src_applied < target and not worker.should_stop() and src not in blocked_sources:
            page = ensure_alive_page(page, worker)
            pool = _gather_for(src, min_score, tried_ids)
            if not pool and src_applied < min_goal and not searched_fresh and src != "naukri":
                searched_fresh = True
                search_platform_jobs(page, worker, db, src, max_jobs=max(14, rem * 2), skip_on_gate=True)
                pool = _gather_for(src, min_score, tried_ids)
            if not pool and src_applied < min_goal:
                pool = _gather_for(src, max(45, min_score - 15), tried_ids)
            if not pool:
                break

            for job in pool:
                if src_applied >= target or worker.should_stop():
                    break
                page = ensure_alive_page(page, worker)
                jid = int(job["id"])
                tried_ids.add(jid)
                if db.is_company_or_hr_on_cooldown(company=job.get("company", ""), days=30):
                    db.update_job_status(jid, "skipped", "30-day company cooldown active")
                    continue
                res = apply_platform_job(page, worker, db, jid)
                if res.get("ok"):
                    applied_count += 1
                    src_applied += 1
                    per_source_count[src] = src_applied
                    if src_applied < target and not worker.should_stop():
                        human_delay(*NAUKRI_DELAY_RANGE)
                elif res.get("login_required") or res.get("gate"):
                    # Anti-ban circuit breaker: stop retrying logged-out/gated portal
                    blocked_sources.add(src)
                    break

    return {"applied": applied_count, "by_platform": per_source_count, "blocked_portals": sorted(blocked_sources)}
