"""Multi-source post & HR contact harvester across NextHire, Hirist, Apna, Glassdoor, LinkedIn & Google/Instagram."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from html import unescape
from typing import Any
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

import requests
from bs4 import BeautifulSoup
from playwright.sync_api import Page

from .db import Database
from .human_browser import BrowserWorker, detect_human_gate, human_delay, human_scroll
from .personalizer import (
    compose_human_email,
    compute_job_match,
    extract_hr_emails,
    extract_hr_phones,
    is_preferred_geo,
    parse_skills,
)

HARVEST_SOURCES: tuple[str, ...] = (
    "nexthire",
    "hirist",
    "apna",
    "glassdoor",
    "linkedin",
    "instagram",
)

SOURCE_LABELS: dict[str, str] = {
    "nexthire": "NextHire",
    "hirist": "Hirist.tech",
    "apna": "Apna Jobs",
    "glassdoor": "Glassdoor India",
    "linkedin": "LinkedIn Post",
    "instagram": "Instagram Post / Reel",
}

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


def _core_tech_keyword(profile: dict[str, Any]) -> str:
    """Pick a concise primary tech keyword phrase without symbols (#) that search engines strip."""
    role = (profile.get("target_role") or "dotnet developer").lower()
    stack = (profile.get("tech_stack") or "").lower()
    if any(k in f"{role} {stack}" for k in (".net", "asp.net", "dotnet", "c#")):
        return "dotnet developer"
    skills = [s for s in parse_skills(profile.get("tech_stack", "")) if "#" not in s][:2]
    clean_role = (profile.get("target_role") or "software developer").split("/")[0].strip()
    return " ".join([clean_role] + skills).strip() or "software developer"


def build_harvest_queries(
    profile: dict[str, Any],
    sources: list[str] | None = None,
    custom_query: str = "",
) -> list[tuple[str, str]]:
    """Build clean, high-recall Google/Web search queries for posts & HR contact details."""
    targets = [s for s in (sources or HARVEST_SOURCES) if s in SOURCE_LABELS]
    if not targets:
        targets = list(HARVEST_SOURCES)

    tech_kw = custom_query.strip() or _core_tech_keyword(profile)
    loc = (parse_skills(profile.get("preferred_locations", "")) or ["India"])[0]

    query_templates: dict[str, list[str]] = {
        "nexthire": [
            f'site:nexthire.in OR site:nexthire.co OR site:mynexthire.com {tech_kw}',
            f'"nexthire" hiring {tech_kw} (noida OR gurgaon OR remote) "@gmail.com"',
        ],
        "hirist": [
            f'site:hirist.tech {tech_kw} {loc}',
            f'site:hirist.tech hiring dotnet (noida OR gurgaon OR remote) "send resume" OR "@gmail.com"',
            f'("asp.net core" OR "dotnet developer") ("send resume" OR "share resume" OR "share cv") ("@gmail.com" OR "hr@" OR "careers@") (noida OR gurgaon OR delhi OR bengaluru OR hyderabad)',
        ],
        "apna": [
            f'site:apna.co {tech_kw} {loc}',
            f'site:apna.co software developer hiring (noida OR gurgaon OR delhi)',
        ],
        "glassdoor": [
            f'site:glassdoor.co.in {tech_kw} {loc}',
            f'site:glassdoor.co.in dotnet developer (noida OR gurgaon OR remote)',
        ],
        "linkedin": [
            f'site:linkedin.com/posts hiring {tech_kw} (noida OR gurgaon OR remote) "@gmail.com"',
            f'site:linkedin.com/posts hiring "asp.net" OR "dotnet" ("send resume" OR "hr@" OR "careers@") (india OR gulf OR germany OR uk OR vietnam)',
            f'("c# .net" OR ".net developer") ("send your resume" OR "mail your cv") ("@gmail.com" OR "hr@" OR "talent@") india',
        ],
        "instagram": [
            f'site:instagram.com/p/ hiring developer (noida OR gurgaon OR remote) "@gmail.com"',
            f'site:instagram.com/reel/ hiring "software developer" OR "it jobs" "@gmail.com"',
        ],
    }
    queries: list[tuple[str, str]] = []
    for src in targets:
        for q in query_templates.get(src, []):
            queries.append((src, q))
    return queries


def build_google_search_url(query: str, recent_month: bool = True) -> str:
    """Build a Google Search URL with optional past-month recency filter."""
    url = f"https://www.google.com/search?q={quote_plus(query)}&num=12"
    if recent_month:
        url += "&tbs=qdr:m"
    return url


def _is_relevant_tech_post(profile: dict[str, Any], text: str, title: str = "", url: str = "") -> bool:
    """Filter out unrelated spam or non-hiring docs/tutorial/repo pages while keeping genuine tech job posts."""
    combined = f"{title} {text}".lower()
    url_low = (url or "").lower()
    hiring_signals = (
        "hiring",
        "vacancy",
        "opening",
        "openings",
        "career",
        "careers",
        "recruit",
        "recruiting",
        "apply",
        "send resume",
        "share resume",
        "send cv",
        "share cv",
        "send your cv",
        "mail your cv",
        "job description",
        "walk-in",
        "immediate joiner",
        "who's hiring",
        "looking for",
    )
    has_hiring_signal = any(sig in combined for sig in hiring_signals)
    if not has_hiring_signal:
        return False

    # Docs/tutorials/repos often carry generic contact emails without actually hiring
    blocked_non_job_markers = (
        "github.com/",
        "dotnetfoundation.org",
        "learn.microsoft.com",
        "w3schools.com",
        "geeksforgeeks.org",
        "tutorialspoint.com",
        "javatpoint.com",
        "stackoverflow.com",
        "freecodecamp.org",
        "/tutorial",
        "/docs/",
    )
    if any(marker in url_low for marker in blocked_non_job_markers):
        return False

    # Reject generic marketing site homepages carrying only generic contact addresses
    parsed_path = urlparse(url or "").path.strip("/")
    if not parsed_path and not any(sig in combined for sig in ("send resume", "share resume", "apply now", "we are hiring", "we're hiring", "job opening")):
        return False

    if any(
        kw in combined
        for kw in (".net", "dotnet", "asp.net", "c#", "software developer", "software engineer", "backend", "full stack", "fullstack", "web api", "sql server", "developer")
    ):
        return True
    score, matched, _ = compute_job_match(profile, title or "Developer", "", text)
    return score >= 45 or len(matched) >= 2


def extract_post_metadata_and_contacts(html: str, url: str = "") -> dict[str, Any]:
    """Extract post title, caption/description (including Instagram og:description & JSON-LD), emails & phones."""
    if not html:
        return {"title": "", "company": "", "text": "", "emails": [], "phones": []}

    soup = BeautifulSoup(html, "html.parser")
    snippets: list[str] = []

    title = (soup.title.get_text(" ", strip=True) if soup.title else "").strip()
    og_title = soup.find("meta", property="og:title")
    if og_title and og_title.get("content"):
        title = title or str(og_title["content"]).strip()
        snippets.append(str(og_title["content"]).strip())

    for attr_key, attr_val in (
        ("property", "og:description"),
        ("name", "description"),
        ("name", "twitter:description"),
    ):
        tag = soup.find("meta", attrs={attr_key: attr_val})
        if tag and tag.get("content"):
            snippets.append(unescape(str(tag["content"]).strip()))

    company = ""
    for script in soup.find_all("script", type="application/ld+json"):
        raw_json = (script.string or script.get_text() or "").strip()
        if not raw_json:
            continue
        try:
            payload = json.loads(raw_json)
            items = payload if isinstance(payload, list) else [payload]
            for obj in items:
                if not isinstance(obj, dict):
                    continue
                if obj.get("description"):
                    snippets.append(BeautifulSoup(str(obj["description"]), "html.parser").get_text(" ", strip=True))
                org = obj.get("hiringOrganization")
                if isinstance(org, dict) and org.get("name") and not company:
                    company = str(org["name"]).strip()
                if obj.get("title") and not title:
                    title = str(obj["title"]).strip()
        except Exception:
            continue

    mailto_emails: list[str] = []
    for a in soup.find_all("a", href=True):
        href = str(a["href"])
        if href.lower().startswith("mailto:"):
            addr = href.split(":", 1)[1].split("?", 1)[0].strip()
            if addr:
                mailto_emails.append(addr)

    # Extract Next.js SSR JSON payloads (used by Apna, Hirist, etc.)
    next_data = soup.find("script", id="__NEXT_DATA__")
    if next_data and (next_data.string or next_data.get_text()):
        snippets.append((next_data.string or next_data.get_text())[:4000])

    # Extract embedded JSON captions often present in Instagram/LinkedIn SSR payloads
    for caption_match in re.findall(r'"caption"\s*:\s*"([^"]{10,800})"', html):
        snippets.append(caption_match.replace("\\n", " "))

    body_text = soup.get_text(" ", strip=True)[:5000]
    combined_text = "\n".join(snippets + mailto_emails + [body_text]).strip()

    emails = extract_hr_emails(combined_text)
    phones = extract_hr_phones(combined_text)

    if not company:
        ig_author = re.search(r"instagram\.com/([A-Za-z0-9._]+)/", url)
        li_author = re.search(r"linkedin\.com/(?:posts|in)/([A-Za-z0-9-]+)", url)
        if ig_author and ig_author.group(1) not in ("p", "reel", "tv"):
            company = f"@{ig_author.group(1)}"
        elif li_author:
            company = li_author.group(1).replace("-", " ").title()[:40]

    return {
        "title": title[:160],
        "company": company[:100],
        "text": combined_text[:3000],
        "emails": emails,
        "phones": phones,
    }


def _http_get_text(url: str, timeout: int = 12) -> str:
    resp = requests.get(
        url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-IN,en-US;q=0.9,en;q=0.8",
        },
        timeout=timeout,
    )
    resp.raise_for_status()
    return resp.text


def _search_duckduckgo_lite(query: str, max_results: int = 10) -> list[dict[str, str]]:
    """Fetch public web search results via DuckDuckGo Lite endpoint."""
    lite_url = f"https://lite.duckduckgo.com/lite/?q={quote_plus(query)}"
    try:
        html = _http_get_text(lite_url, timeout=12)
    except Exception:
        return []
    soup = BeautifulSoup(html, "html.parser")
    results: list[dict[str, str]] = []
    for a in soup.select("a.result-link")[:max_results]:
        href = (a.get("href") or "").strip()
        if "uddg=" in href:
            qs = parse_qs(urlparse(href).query)
            if qs.get("uddg"):
                href = unquote(qs["uddg"][0])
        if not href.startswith("http"):
            continue
        row = a.find_parent("tr")
        snip = ""
        if row:
            nxt = row.find_next_sibling("tr")
            if nxt:
                snip = nxt.get_text(" ", strip=True)
        results.append({"title": a.get_text(" ", strip=True), "url": href, "snippet": snip})
    return results


def _search_bing_rss(query: str, max_results: int = 10) -> list[dict[str, str]]:
    """Fetch public web search results via Bing RSS (clean XML, zero login)."""
    rss_url = f"https://www.bing.com/search?q={quote_plus(query)}&format=rss"
    try:
        xml_text = _http_get_text(rss_url, timeout=12)
        root = ET.fromstring(xml_text)
    except Exception:
        return []

    results: list[dict[str, str]] = []
    for item in root.findall(".//item")[:max_results]:
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        desc = (item.findtext("description") or "").strip()
        if link.startswith("http"):
            results.append({"title": title, "url": link, "snippet": desc})
    return results


def _search_duckduckgo_html(query: str, max_results: int = 10) -> list[dict[str, str]]:
    """Fetch public web search results via DuckDuckGo HTML endpoint."""
    ddg_url = f"https://html.duckduckgo.com/html/?q={quote_plus(query)}"
    try:
        html = _http_get_text(ddg_url, timeout=12)
    except Exception:
        return []

    soup = BeautifulSoup(html, "html.parser")
    results: list[dict[str, str]] = []
    for block in soup.select("div.result")[:max_results]:
        a = block.select_one("a.result__a")
        if not a:
            continue
        href = (a.get("href") or "").strip()
        if "uddg=" in href:
            qs = parse_qs(urlparse(href).query)
            if qs.get("uddg"):
                href = unquote(qs["uddg"][0])
        if not href.startswith("http"):
            continue
        snip_el = block.select_one(".result__snippet")
        results.append(
            {
                "title": a.get_text(" ", strip=True),
                "url": href,
                "snippet": snip_el.get_text(" ", strip=True) if snip_el else "",
            }
        )
    return results


def _persist_harvested_lead(
    db: Database,
    profile: dict[str, Any],
    source: str,
    title: str,
    company: str,
    url: str,
    text: str,
    emails: list[str],
    phones: list[str],
) -> tuple[bool, list[str], list[str]]:
    """Store discovered job/post and queue genuine HR emails without duplicating recipients."""
    if not emails and not phones:
        return False, [], []
    if not _is_relevant_tech_post(profile, text, title, url=url):
        return False, [], []

    clean_title = title.strip() or (profile.get("target_role") or "ASP.NET Core Developer").split("/")[0].strip()
    src_label = SOURCE_LABELS.get(source, source.title())
    score, matched, missing = compute_job_match(profile, clean_title, "", text[:2500])

    resolved_company = (company or "").strip()
    if not resolved_company and emails:
        dom = emails[0].split("@", 1)[1].lower()
        root_name = dom.split(".")[0]
        if dom not in ("gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "proton.me", "icloud.com") and len(root_name) >= 3:
            resolved_company = root_name.replace("-", " ").title()

    job_id = db.upsert_job(
        {
            "source": source,
            "title": f"{clean_title[:110]} ({src_label})" if src_label.lower() not in clean_title.lower() else clean_title[:130],
            "company": resolved_company or src_label,
            "matched_skills": ", ".join(matched),
            "missing_skills": ", ".join(missing),
            "match_score": score,
            "job_url": url,
            "apply_type": "gmail_email" if emails else "manual",
            "hr_email": emails[0] if emails else "",
            "hr_phone": phones[0] if phones else "",
            "description": text[:2800],
            "status": "discovered",
        }
    )

    min_score = int(profile.get("min_naukri_match_score") or 60)
    queued_emails: list[str] = []
    for em in emails[:2]:
        subj, body = compose_human_email(
            profile,
            recipient_name="",
            company=resolved_company,
            role_title=clean_title,
            matched_skills=matched,
            job_context=f"your recent hiring post on {src_label}",
        )
        db.add_email_item(
            {
                "job_id": job_id,
                "recipient_email": em,
                "hr_phone": phones[0] if phones else "",
                "company": resolved_company or src_label,
                "role_title": clean_title,
                "subject": subj,
                "body": body,
                "attachment_path": profile.get("resume_path", ""),
                "status": "approved" if score >= min_score else "pending_review",
            }
        )
        queued_emails.append(em)

    return True, queued_emails, phones


_SOURCE_URL_MARKERS: dict[str, tuple[str, ...]] = {
    "nexthire": ("nexthire",),
    "hirist": ("hirist.",),
    "apna": ("apna.co",),
    "glassdoor": ("glassdoor.",),
    "linkedin": ("linkedin.com",),
    "instagram": ("instagram.com",),
}


def _url_matches_source(url: str, source: str, query: str) -> bool:
    """Reject search-engine fallback spam (e.g. Bing returning naukri.com for site:linkedin.com)."""
    markers = _SOURCE_URL_MARKERS.get(source)
    if not markers or f"site:" not in query.lower():
        return True
    u_low = (url or "").lower()
    return any(m in u_low for m in markers)


def harvest_hn_hiring_contacts(
    db: Database,
    profile: dict[str, Any] | None = None,
    max_items: int = 40,
) -> tuple[int, list[str]]:
    """Extract genuine .NET/C#/Backend employer hiring emails from official Ask HN 'Who is hiring?' threads."""
    prof = profile or db.get_profile()
    min_score = int(prof.get("min_naukri_match_score") or 60)
    hdr = {"User-Agent": "DailyJobApplyStudio/1.0"}

    # Locate the latest official "Ask HN: Who is hiring?" story threads so we skip candidate bio threads
    story_ids: list[str] = []
    try:
        st_resp = requests.get(
            "https://hn.algolia.com/api/v1/search_by_date",
            params={"query": "Ask HN: Who is hiring", "tags": "story", "hitsPerPage": 10},
            headers=hdr,
            timeout=12,
        )
        st_resp.raise_for_status()
        for s in st_resp.json().get("hits") or []:
            st_title = (s.get("title") or "").lower()
            if "who is hiring" in st_title and s.get("objectID"):
                story_ids.append(str(s["objectID"]))
                if len(story_ids) >= 2:
                    break
    except Exception:
        return 0, []

    hits: list[dict[str, Any]] = []
    seen_oids: set[str] = set()
    if story_ids:
        for sid in story_ids[:2]:
            for q in (".net", "C#", "asp.net", "backend", "sql", "remote"):
                try:
                    cm = requests.get(
                        "https://hn.algolia.com/api/v1/search",
                        params={"query": q, "tags": f"comment,story_{sid}", "hitsPerPage": 25},
                        headers=hdr,
                        timeout=12,
                    )
                    cm.raise_for_status()
                    for h in cm.json().get("hits") or []:
                        oid = str(h.get("objectID") or "")
                        if oid and oid not in seen_oids:
                            seen_oids.add(oid)
                            hits.append(h)
                except Exception:
                    continue
    else:
        try:
            resp = requests.get(
                "https://hn.algolia.com/api/v1/search_by_date",
                params={"query": "dotnet hiring", "tags": "comment", "hitsPerPage": 40},
                headers=hdr,
                timeout=12,
            )
            resp.raise_for_status()
            hits = resp.json().get("hits") or []
        except Exception:
            return 0, []

    queued_emails: list[str] = []
    for h in hits[:max_items]:
        raw_html = h.get("comment_text") or ""
        if not raw_html or ("@" not in raw_html and "[at]" not in raw_html.lower() and "(at)" not in raw_html.lower()):
            continue
        txt = BeautifulSoup(raw_html, "html.parser").get_text(" ", strip=True)
        low = txt.lower()
        # Exclude job-seeker 'Who wants to be hired?' posts and reply spam
        if any(
            bad in low
            for bad in (
                "willing to relocate",
                "technologies:",
                "seeking work",
                "looking for my next",
                "available for hire",
                "hireme@",
                "seeking full-time",
                "resume:",
                "i have something for you",
            )
        ):
            continue
        has_dotnet = bool(re.search(r"(?:^|\W)(?:\.net|c#|asp\.net|dotnet)(?:\W|$)", low))
        has_backend = any(k in low for k in ("backend", "full-stack", "fullstack", "full stack", "sql server", "azure"))
        if not (has_dotnet or has_backend):
            continue
        # Keep India (Noida/Gurgaon/Hybrid) + Worldwide + Remote (Gulf/Germany/UK/US/Vietnam) via shared geo rule
        if not is_preferred_geo("", "", txt):
            continue
        emails = extract_hr_emails(txt)
        emails = [e for e in emails if not e.startswith(("hireme@", "me@"))]
        if not emails:
            continue

        head = txt.split("|")[0].strip()
        company = head[:45] if len(txt.split("|")) >= 2 and len(head) <= 45 else ""
        parts = [p.strip() for p in txt.split("|")]
        role_title = parts[1][:60] if len(parts) >= 2 and 3 <= len(parts[1]) <= 60 else (prof.get("target_role") or "ASP.NET Core Developer").split("/")[0].strip()
        score, matched, missing = compute_job_match(prof, role_title, "", txt[:2500])
        hn_url = f"https://news.ycombinator.com/item?id={h.get('objectID')}"
        job_id = db.upsert_job(
            {
                "source": "hackernews",
                "title": f"{role_title} (HN Hiring)",
                "company": company or "HN Tech Company",
                "matched_skills": ", ".join(matched),
                "missing_skills": ", ".join(missing),
                "match_score": score,
                "job_url": hn_url,
                "apply_type": "gmail_email",
                "hr_email": emails[0],
                "description": txt[:2500],
                "status": "discovered",
            }
        )
        subj, body = compose_human_email(
            prof,
            recipient_name="",
            company=company,
            role_title=role_title,
            matched_skills=matched,
            job_context="your hiring post on Hacker News",
        )
        db.add_email_item(
            {
                "job_id": job_id,
                "recipient_email": emails[0],
                "company": company or "HN Tech Company",
                "role_title": role_title,
                "subject": subj,
                "body": body,
                "attachment_path": prof.get("resume_path", ""),
                "status": "approved" if (score >= min_score or has_dotnet) else "pending_review",
            }
        )
        if emails[0] not in queued_emails:
            queued_emails.append(emails[0])

    return len(queued_emails), queued_emails


def harvest_public_web_contacts(
    db: Database,
    sources: list[str] | None = None,
    custom_query: str = "",
    fetch_pages: bool = True,
    max_results_per_query: int = 8,
) -> dict[str, Any]:
    """Ban-proof HTTP search & contact extractor for NextHire, Hirist, Apna, Glassdoor, LinkedIn, Instagram & HN."""
    profile = db.get_profile()
    queries = build_harvest_queries(profile, sources=sources, custom_query=custom_query)

    total_emails: list[str] = []
    total_phones: list[str] = []
    per_source_emails: dict[str, int] = {}
    search_hits = 0
    pages_fetched = 0
    seen_urls: set[str] = set()

    for source, query in queries:
        per_source_emails.setdefault(source, 0)
        raw_results = _search_bing_rss(query, max_results=max_results_per_query)
        if len(raw_results) < 3:
            raw_results.extend(_search_duckduckgo_html(query, max_results=max_results_per_query))
        if len(raw_results) < 3:
            raw_results.extend(_search_duckduckgo_lite(query, max_results=max_results_per_query))
        results = [item for item in raw_results if _url_matches_source(item.get("url", ""), source, query)]
        search_hits += len(results)

        for item in results:
            url = item["url"]
            if url in seen_urls:
                continue
            seen_urls.add(url)

            combined_text = f"{item['title']}\n{item['snippet']}"
            company = ""
            page_title = item["title"]

            emails = extract_hr_emails(combined_text)
            phones = extract_hr_phones(combined_text)

            if fetch_pages and (not emails or source in ("instagram", "linkedin", "hirist", "apna", "nexthire")):
                try:
                    html = _http_get_text(url, timeout=10)
                    pages_fetched += 1
                    meta = extract_post_metadata_and_contacts(html, url)
                    combined_text = f"{combined_text}\n{meta['text']}"
                    page_title = meta["title"] or page_title
                    company = meta["company"] or company
                    for em in meta["emails"]:
                        if em not in emails:
                            emails.append(em)
                    for ph in meta["phones"]:
                        if ph not in phones:
                            phones.append(ph)
                except Exception:
                    pass

            saved, q_emails, q_phones = _persist_harvested_lead(
                db, profile, source, page_title, company, url, combined_text, emails, phones
            )
            if saved:
                per_source_emails[source] += len(q_emails)
                for em in q_emails:
                    if em not in total_emails:
                        total_emails.append(em)
                for ph in q_phones:
                    if ph not in total_phones:
                        total_phones.append(ph)

    if sources is None or "hackernews" in sources:
        hn_cnt, hn_emails = harvest_hn_hiring_contacts(db, profile)
        per_source_emails["hackernews"] = hn_cnt
        for em in hn_emails:
            if em not in total_emails:
                total_emails.append(em)

    db.log_activity(
        "harvester",
        "Web & social post harvest",
        "success",
        f"Hits={search_hits}, Pages={pages_fetched}, Emails={len(total_emails)}, Phones={len(total_phones)}",
    )
    return {
        "found_emails": len(total_emails),
        "found_phones": len(total_phones),
        "by_source": per_source_emails,
        "search_hits": search_hits,
        "pages_fetched": pages_fetched,
        "emails": total_emails,
        "phones": total_phones,
    }


def harvest_via_google_browser(
    page: Page,
    worker: BrowserWorker,
    db: Database,
    sources: list[str] | None = None,
    custom_query: str = "",
    max_per_source: int = 8,
) -> dict[str, Any]:
    """Use Chrome + Google Search to discover hiring posts/videos (Instagram, LinkedIn, NextHire, Hirist, Apna, Glassdoor)."""
    profile = db.get_profile()
    queries = build_harvest_queries(profile, sources=sources, custom_query=custom_query)

    total_emails: list[str] = []
    total_phones: list[str] = []
    per_source_emails: dict[str, int] = {}
    google_gated = False

    for q_idx, (source, query) in enumerate(queries):
        if worker.should_stop():
            break
        per_source_emails.setdefault(source, 0)
        label = SOURCE_LABELS.get(source, source.title())
        worker.set_progress(q_idx + 1, len(queries), f"Google Searching {label} hiring posts & contacts...")

        g_url = build_google_search_url(query, recent_month=True)
        try:
            page.goto(g_url, wait_until="domcontentloaded", timeout=22000)
            human_delay(2.0, 3.8)
        except Exception:
            continue

        gate = detect_human_gate(page)
        if gate:
            google_gated = True
            db.log_activity("harvester", f"Google verification on {label}", "warn", gate)
            break

        human_scroll(page, steps=2)
        cards = page.locator("div.g, div.MjjYud")
        count = min(cards.count(), max_per_source)
        visit_targets: list[tuple[str, str, str]] = []

        for idx in range(count):
            card = cards.nth(idx)
            try:
                card_text = (card.inner_text(timeout=1000) or "").strip()
                link = card.locator("a[href^='http']").first
                href = (link.get_attribute("href") or "").strip() if link.count() > 0 else ""
                h3 = card.locator("h3").first
                title = (h3.inner_text(timeout=800) or "").strip() if h3.count() > 0 else card_text.splitlines()[0] if card_text else ""
            except Exception:
                continue
            if not href or "google.com/" in href:
                continue

            snip_emails = extract_hr_emails(card_text)
            snip_phones = extract_hr_phones(card_text)
            if snip_emails or snip_phones:
                saved, q_emails, q_phones = _persist_harvested_lead(
                    db, profile, source, title, "", href, card_text, snip_emails, snip_phones
                )
                if saved:
                    per_source_emails[source] += len(q_emails)
                    for em in q_emails:
                        if em not in total_emails:
                            total_emails.append(em)
                    for ph in q_phones:
                        if ph not in total_phones:
                            total_phones.append(ph)
            else:
                visit_targets.append((href, title, card_text))

        # Visit up to 4 promising public posts/Reels/JDs per source to inspect caption & metadata
        for href, title, snip in visit_targets[:4]:
            if worker.should_stop():
                break
            try:
                page.goto(href, wait_until="domcontentloaded", timeout=15000)
                human_delay(1.5, 2.8)
                if detect_human_gate(page):
                    continue
                html = page.content()
                meta = extract_post_metadata_and_contacts(html, href)
                combined = f"{snip}\n{meta['text']}"
                saved, q_emails, q_phones = _persist_harvested_lead(
                    db,
                    profile,
                    source,
                    meta["title"] or title,
                    meta["company"],
                    href,
                    combined,
                    meta["emails"],
                    meta["phones"],
                )
                if saved:
                    per_source_emails[source] += len(q_emails)
                    for em in q_emails:
                        if em not in total_emails:
                            total_emails.append(em)
                    for ph in q_phones:
                        if ph not in total_phones:
                            total_phones.append(ph)
            except Exception:
                continue

    # If Google was CAPTCHA-gated or returned 0 leads, supplement via public Bing/DuckDuckGo harvester
    if google_gated or len(total_emails) == 0:
        fallback = harvest_public_web_contacts(
            db, sources=sources, custom_query=custom_query, fetch_pages=True
        )
        for em in fallback["emails"]:
            if em not in total_emails:
                total_emails.append(em)
        for ph in fallback["phones"]:
            if ph not in total_phones:
                total_phones.append(ph)
        for k, v in fallback["by_source"].items():
            per_source_emails[k] = per_source_emails.get(k, 0) + v

    return {
        "found_emails": len(total_emails),
        "found_phones": len(total_phones),
        "by_source": per_source_emails,
        "google_gated": google_gated,
        "emails": total_emails,
        "phones": total_phones,
    }
