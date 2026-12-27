"""LinkedIn Connections, Followers, and Top 10 Personal Outreach Engine."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote_plus

from playwright.sync_api import Page

from .config import LINKEDIN_DELAY_RANGE
from .db import Database, now_local_str
from .human_browser import (
    BrowserWorker,
    detect_human_gate,
    human_click,
    human_delay,
    human_scroll,
    human_type,
)
from .personalizer import (
    classify_linkedin_role,
    compose_human_email,
    compose_linkedin_outreach,
    compute_job_match,
    extract_hr_emails,
    extract_hr_phones,
    parse_skills,
)


def build_linkedin_people_url(
    profile: dict[str, Any],
    custom_query: str = "",
    first_degree_only: bool = False,
) -> str:
    """Build a LinkedIn People search URL (optionally restricted to 1st-degree connections)."""
    if custom_query.strip():
        keywords = custom_query.strip()
    elif first_degree_only:
        role = (profile.get("target_role") or "").strip()
        skills = parse_skills(profile.get("tech_stack", ""))[:2]
        keywords = " ".join(p for p in [role] + skills if p) or "Recruiter OR Software"
    else:
        role = (profile.get("target_role") or "Software Developer").strip()
        skills = parse_skills(profile.get("tech_stack", ""))[:2]
        companies = parse_skills(profile.get("target_companies", ""))[:2]
        parts = ["Recruiter OR Hiring Manager", role] + skills + companies
        keywords = " ".join(p for p in parts if p)

    base = f"https://www.linkedin.com/search/results/people/?keywords={quote_plus(keywords)}&origin=GLOBAL_SEARCH_HEADER"
    if first_degree_only:
        base += "&network=%5B%22F%22%5D"
    return base


def _is_linkedin_logged_out(page: Page) -> bool:
    url = (page.url or "").lower()
    return any(marker in url for marker in ("/login", "/uas/", "/authwall", "checkpoint/challenge"))


def _ensure_linkedin_session(
    page: Page,
    worker: BrowserWorker,
    target_url: str,
    db: Database | None = None,
) -> bool:
    page.goto(target_url, wait_until="domcontentloaded", timeout=45000)
    human_delay(2.5, 4.5)
    if _is_linkedin_logged_out(page) or detect_human_gate(page):
        if db is not None:
            db.set_portal_verification("linkedin", False, "LinkedIn session expired or verification required")
            db.log_activity(
                "session_alert",
                "LinkedIn session expired or verification required",
                "warn",
                "Re-login in Chrome and Export Cloud Session to Codespace",
            )
        if not worker.wait_for_human(
            "Please sign in to LinkedIn (and complete any verification) in the open browser window, then click Resume."
        ):
            return False
        page.goto(target_url, wait_until="domcontentloaded", timeout=45000)
        human_delay(2.5, 4.0)
    if db is not None and not _is_linkedin_logged_out(page):
        db.set_portal_verification("linkedin", True, "LinkedIn authenticated session confirmed")
    return True


def _save_person_record(
    db: Database,
    profile: dict[str, Any],
    person_name: str,
    headline: str,
    profile_url: str,
    relationship: str,
) -> int:
    company = ""
    if " at " in headline:
        company = headline.split(" at ", 1)[1].split("|")[0].split(",")[0].strip()
    elif " @ " in headline:
        company = headline.split(" @ ", 1)[1].split("|")[0].strip()

    role_category = classify_linkedin_role(headline)
    is_existing = relationship in ("connection", "follower")
    note, msg = compose_linkedin_outreach(
        profile,
        person_name=person_name,
        headline=headline,
        company=company,
        role_category=role_category,
        is_existing_connection=is_existing,
    )
    return db.upsert_linkedin_contact(
        {
            "person_name": person_name,
            "headline": headline,
            "company": company,
            "profile_url": profile_url,
            "role_category": role_category,
            "relationship": relationship,
            "target_job_role": profile.get("target_role", ""),
            "connection_note": note,
            "message_text": msg,
            "status": "approved",
        }
    )


def _extract_connections_page(
    page: Page,
    worker: BrowserWorker,
    db: Database,
    profile: dict[str, Any],
    limit: int,
) -> list[int]:
    """Extract contacts directly from My Connections page."""
    if not _ensure_linkedin_session(
        page, worker, "https://www.linkedin.com/mynetwork/invite-connect/connections/", db=db
    ):
        return []
    human_scroll(page, steps=3)
    cards = page.locator("li.mn-connection-card, div.mn-connection-card__details")
    saved: list[int] = []
    for idx in range(min(cards.count(), limit)):
        if worker.should_stop():
            break
        card = cards.nth(idx)
        try:
            link = card.locator("a[href*='/in/']").first
            url = (link.get_attribute("href") or "").split("?")[0].strip()
            name_loc = card.locator(".mn-connection-card__name").first
            name = (name_loc.inner_text(timeout=1000) if name_loc.count() > 0 else link.inner_text(timeout=1000)).strip()
            occ_loc = card.locator(".mn-connection-card__occupation").first
            headline = (occ_loc.inner_text(timeout=800) if occ_loc.count() > 0 else "").strip()
        except Exception:
            continue
        if url and name:
            saved.append(_save_person_record(db, profile, name, headline, url, "connection"))
    return saved


def _extract_followers_page(
    page: Page,
    worker: BrowserWorker,
    db: Database,
    profile: dict[str, Any],
    limit: int,
) -> list[int]:
    """Extract contacts from LinkedIn Followers page."""
    if not _ensure_linkedin_session(
        page, worker, "https://www.linkedin.com/mynetwork/network-manager/people-follow/followers/", db=db
    ):
        return []
    human_scroll(page, steps=2)
    cards = page.locator("li.reusable-search__result-container, div.follows-recommendation-card, li:has(a[href*='/in/'])")
    saved: list[int] = []
    for idx in range(min(cards.count(), limit)):
        if worker.should_stop():
            break
        card = cards.nth(idx)
        try:
            link = card.locator("a[href*='/in/']").first
            url = (link.get_attribute("href") or "").split("?")[0].strip()
            raw_name = (link.inner_text(timeout=1000) or "").strip()
            name = raw_name.splitlines()[0].strip()
            hl_loc = card.locator(".entity-result__primary-subtitle, .follows-recommendation-card__subtext, span.t-14").first
            headline = (hl_loc.inner_text(timeout=800) if hl_loc.count() > 0 else "").strip()
        except Exception:
            continue
        if url and name and "linkedin member" not in name.lower():
            saved.append(_save_person_record(db, profile, name, headline, url, "follower"))
    return saved


def _extract_people_search(
    page: Page,
    worker: BrowserWorker,
    db: Database,
    profile: dict[str, Any],
    search_url: str,
    relationship: str,
    limit: int,
) -> list[int]:
    if not _ensure_linkedin_session(page, worker, search_url, db=db):
        return []
    human_scroll(page, steps=3)
    cards = page.locator("li.reusable-search__result-container, div[data-chameleon-result-urn]")
    saved: list[int] = []
    for idx in range(min(cards.count(), limit)):
        if worker.should_stop():
            break
        card = cards.nth(idx)
        try:
            link = card.locator("a[href*='/in/']").first
            url = (link.get_attribute("href") or "").split("?")[0].strip()
            raw_name = (link.inner_text(timeout=1200) or "").strip()
            name = raw_name.splitlines()[0].strip()
        except Exception:
            continue
        if not url or not name or "linkedin member" in name.lower():
            continue
        headline = ""
        try:
            hl = card.locator(".entity-result__primary-subtitle, .t-14.t-black.t-normal").first
            if hl.count() > 0:
                headline = (hl.inner_text(timeout=800) or "").strip()
        except Exception:
            pass
        saved.append(_save_person_record(db, profile, name, headline, url, relationship))
    return saved


def search_linkedin_people(
    page: Page,
    worker: BrowserWorker,
    db: Database,
    custom_query: str = "",
    max_people: int = 10,
    audience: str = "",
) -> dict[str, Any]:
    """Collect LinkedIn connections/followers (or new prospects) and draft personal messages."""
    profile = db.get_profile()
    mode = audience or profile.get("linkedin_audience") or "connections_and_followers"
    saved_ids: list[int] = []

    if mode in ("connections_and_followers", "both"):
        worker.set_progress(0, max_people, "Finding relevant 1st-degree connections...")
        if custom_query.strip():
            conn_url = build_linkedin_people_url(profile, custom_query, first_degree_only=True)
            saved_ids.extend(
                _extract_people_search(page, worker, db, profile, conn_url, "connection", max_people)
            )
        if len(saved_ids) < max_people and not worker.should_stop():
            worker.set_progress(len(saved_ids), max_people, "Scanning your LinkedIn Connections...")
            saved_ids.extend(
                _extract_connections_page(page, worker, db, profile, max_people - len(saved_ids))
            )
        if len(saved_ids) < max_people and not worker.should_stop():
            worker.set_progress(len(saved_ids), max_people, "Scanning your LinkedIn Followers...")
            saved_ids.extend(
                _extract_followers_page(page, worker, db, profile, max_people - len(saved_ids))
            )

    if mode in ("new_people", "both") and len(saved_ids) < max_people and not worker.should_stop():
        worker.set_progress(len(saved_ids), max_people, "Searching recruiters & hiring leads...")
        search_url = build_linkedin_people_url(profile, custom_query, first_degree_only=False)
        saved_ids.extend(
            _extract_people_search(
                page, worker, db, profile, search_url, "new_prospect", max_people - len(saved_ids)
            )
        )

    db.log_activity(
        "linkedin",
        f"Collected contacts ({mode})",
        "success",
        f"Saved {len(saved_ids)} contact(s)",
    )
    return {"found": len(saved_ids), "contact_ids": saved_ids}


def send_single_linkedin_outreach(
    page: Page,
    worker: BrowserWorker,
    db: Database,
    contact_id: int,
    auto_skip_unmessageable: bool = False,
) -> dict[str, Any]:
    """Visit a person's LinkedIn profile like a human and send personal message or note."""
    contact = db.get_linkedin_contact(contact_id)
    if not contact:
        return {"ok": False, "error": "Contact not found"}

    usage = db.get_daily_usage()
    if usage["linkedin"]["remaining"] <= 1:
        return {"ok": False, "error": f"Daily LinkedIn target reached ({max(0, usage['linkedin']['limit'] - 1)} of {usage['linkedin']['limit']}/day)."}

    worker.set_progress(0, 1, f"Visiting {contact['person_name']} on LinkedIn...")
    if not _ensure_linkedin_session(page, worker, contact["profile_url"], db=db):
        return {"ok": False, "login_required": True, "stopped": bool(worker.should_stop())}

    human_scroll(page, steps=2)

    # 1. Direct Message (always preferred for Connections & open-message Followers)
    try:
        msg_btn = page.locator("main button:has-text('Message'), main a:has-text('Message')").first
        if msg_btn.is_visible(timeout=2200):
            btn_html = msg_btn.inner_html(timeout=1000).lower()
            if "lock" not in btn_html:
                human_click(page, msg_btn)
                human_delay(1.2, 2.2)
                textbox = page.locator(
                    "div.msg-form__contenteditable[role='textbox'], div[role='textbox'][aria-label*='Write a message']"
                ).first
                if textbox.is_visible(timeout=2500):
                    human_type(textbox, contact["message_text"], clear_first=False)
                    human_delay(1.0, 2.0)
                    send_btn = page.locator(
                        "button.msg-form__send-button:not([disabled]), form button:has-text('Send'):not([disabled])"
                    ).first
                    if send_btn.is_visible(timeout=1500):
                        human_click(page, send_btn)
                        db.update_linkedin_contact(
                            contact_id,
                            {"status": "sent", "sent_at": now_local_str(), "error_msg": ""},
                        )
                        db.log_activity("linkedin", f"Messaged {contact['person_name']}", "success", contact["company"])
                        return {"ok": True, "mode": "direct_message"}
    except Exception:
        pass

    # 2. Fallback: Personalized Connection Request with Note (<=300 chars)
    try:
        connect_btn = page.locator("main button:has-text('Connect')").first
        if not connect_btn.is_visible(timeout=1500):
            more_btn = page.locator("main button:has-text('More')").first
            if more_btn.is_visible(timeout=1200):
                human_click(page, more_btn)
                human_delay(0.8, 1.5)
                connect_btn = page.locator("div[role='menu'] div:has-text('Connect'), div[role='menuitem']:has-text('Connect')").first

        if connect_btn.is_visible(timeout=1500):
            human_click(page, connect_btn)
            human_delay(1.0, 2.0)
            add_note_btn = page.locator("button:has-text('Add a note')").first
            if add_note_btn.is_visible(timeout=2000):
                human_click(page, add_note_btn)
                human_delay(0.6, 1.2)
                note_box = page.locator("textarea[name='message'], textarea#custom-message").first
                if note_box.is_visible(timeout=1500):
                    note = (contact.get("connection_note") or "")[:295]
                    human_type(note_box, note, clear_first=True)
                    human_delay(0.8, 1.5)
                    send_req = page.locator("button:has-text('Send'), button[aria-label*='Send']").first
                    if send_req.is_visible(timeout=1500) and send_req.is_enabled():
                        human_click(page, send_req)
                        db.update_linkedin_contact(
                            contact_id,
                            {"status": "sent", "sent_at": now_local_str(), "error_msg": ""},
                        )
                        db.log_activity("linkedin", f"Connection + Note sent to {contact['person_name']}", "success", contact["company"])
                        return {"ok": True, "mode": "connection_note"}
    except Exception as exc:
        db.update_linkedin_contact(contact_id, {"status": "needs_human", "error_msg": str(exc)})

    if auto_skip_unmessageable:
        db.update_linkedin_contact(
            contact_id,
            {"status": "skipped", "error_msg": "No Message or Connect action available"},
        )
        return {"ok": False, "skipped": True}

    proceed = worker.wait_for_human(
        f"Profile opened for {contact['person_name']}. Please send the message manually in the browser, then click Resume."
    )
    if proceed:
        db.update_linkedin_contact(
            contact_id,
            {"status": "sent", "sent_at": now_local_str(), "error_msg": ""},
        )
        db.log_activity("linkedin", f"Sent (Human assisted): {contact['person_name']}", "success", contact["company"])
        return {"ok": True, "mode": "human_assisted"}
    return {"ok": False, "stopped": True}


def run_linkedin_daily_batch(
    page: Page,
    worker: BrowserWorker,
    db: Database,
    contact_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Send personalized LinkedIn outreach up to one below the daily cap, replenishing contacts."""
    usage = db.get_daily_usage()
    remaining = usage["linkedin"]["remaining"]
    target = max(0, remaining - 1)
    if target <= 0:
        return {"sent": 0, "target": 0, "message": "Daily LinkedIn target reached (daily cap minus one)."}

    min_goal = target
    attempted_ids: set[int] = set()
    sent_count = 0
    login_blocked = False
    sweep_audiences = ["connections_and_followers", "both"]
    sweep_idx = 0

    def _collect_contacts() -> list[dict[str, Any]]:
        if contact_ids:
            raw = [db.get_linkedin_contact(cid) for cid in contact_ids]
            return [
                c for c in raw
                if c and int(c["id"]) not in attempted_ids
                and c["status"] in ("discovered", "approved", "needs_human")
            ]
        all_contacts = [
            c for c in db.list_linkedin_contacts(limit=150)
            if int(c["id"]) not in attempted_ids
            and c["status"] in ("approved", "discovered")
        ]
        return sorted(
            all_contacts,
            key=lambda c: 0 if c.get("relationship") in ("connection", "follower") else 1,
        )

    while sent_count < target and not worker.should_stop() and not login_blocked:
        pool = _collect_contacts()
        if not pool and sent_count < min_goal and not contact_ids and sweep_idx < len(sweep_audiences):
            aud = sweep_audiences[sweep_idx]
            sweep_idx += 1
            search_linkedin_people(page, worker, db, max_people=15, audience=aud)
            pool = _collect_contacts()

        if not pool:
            break

        for contact in pool:
            if sent_count >= target or worker.should_stop():
                break
            cid = int(contact["id"])
            attempted_ids.add(cid)
            worker.set_progress(sent_count, target, f"LinkedIn ({sent_count}/{target}): {contact['person_name']}")
            res = send_single_linkedin_outreach(
                page,
                worker,
                db,
                cid,
                auto_skip_unmessageable=(contact_ids is None),
            )
            if res.get("ok"):
                sent_count += 1
                if sent_count < target and not worker.should_stop():
                    human_delay(*LINKEDIN_DELAY_RANGE)
            elif res.get("login_required"):
                login_blocked = True
                break

        if contact_ids:
            break

    return {"sent": sent_count, "attempted": len(attempted_ids), "target": target, "login_required": login_blocked}


def build_linkedin_hiring_posts_url(profile: dict[str, Any], custom_query: str = "") -> str:
    """Build LinkedIn Content search URL for recent hiring posts with public emails/phones."""
    if custom_query.strip():
        keywords = custom_query.strip()
    else:
        role = (profile.get("target_role") or "ASP.NET Core Developer").split("/")[0].strip()
        skills = parse_skills(profile.get("tech_stack", ""))[:2]
        keywords = f'hiring "{role}" {" ".join(skills)} ("gmail.com" OR "send resume" OR "share cv")'
    return (
        "https://www.linkedin.com/search/results/content/"
        f"?keywords={quote_plus(keywords)}&sortBy=%22date_posted%22"
    )


def search_linkedin_hiring_posts(
    page: Page,
    worker: BrowserWorker,
    db: Database,
    custom_query: str = "",
    max_posts: int = 15,
) -> dict[str, Any]:
    """Scan public LinkedIn hiring posts to extract recruiter-published emails & phone numbers."""
    profile = db.get_profile()
    search_url = build_linkedin_hiring_posts_url(profile, custom_query)
    worker.set_progress(0, max_posts, "Scanning LinkedIn hiring posts for HR emails & phones...")
    if not _ensure_linkedin_session(page, worker, search_url, db=db):
        return {"stopped": True, "found_emails": 0}

    human_scroll(page, steps=4)
    posts = page.locator("div.feed-shared-update-v2, li.artdeco-card, div[data-urn*='activity']")
    total = min(posts.count(), max_posts)
    emails_found: list[str] = []
    phones_found: list[str] = []

    for idx in range(total):
        if worker.should_stop():
            break
        post = posts.nth(idx)
        try:
            text = (post.inner_text(timeout=1500) or "").strip()
        except Exception:
            continue
        if not text:
            continue

        post_emails = extract_hr_emails(text)
        post_phones = extract_hr_phones(text)
        if not post_emails and not post_phones:
            continue

        author_name = ""
        try:
            auth = post.locator("span.update-components-actor__name, a[href*='/in/'] span").first
            if auth.count() > 0:
                author_name = (auth.inner_text(timeout=700) or "").splitlines()[0].strip()
        except Exception:
            pass

        role_title = (profile.get("target_role") or "ASP.NET Core Developer").split("/")[0].strip()
        score, matched, missing = compute_job_match(profile, role_title, text[:800], text)

        for p in post_phones:
            if p not in phones_found:
                phones_found.append(p)

        job_id = db.upsert_job(
            {
                "source": "linkedin",
                "title": f"{role_title} (LinkedIn Post)",
                "company": author_name or "LinkedIn Hiring Post",
                "matched_skills": ", ".join(matched),
                "missing_skills": ", ".join(missing),
                "match_score": score,
                "job_url": "",
                "apply_type": "gmail_email" if post_emails else "manual",
                "hr_email": post_emails[0] if post_emails else "",
                "hr_phone": post_phones[0] if post_phones else "",
                "description": text[:2500],
                "status": "discovered",
            }
        )

        for em in post_emails:
            if em not in emails_found:
                emails_found.append(em)
            min_score = int(profile.get("min_naukri_match_score") or 60)
            subj, body = compose_human_email(
                profile,
                recipient_name=author_name,
                company=author_name or "your team",
                role_title=role_title,
                matched_skills=matched,
                job_context="I saw your hiring post on LinkedIn and wanted to share my profile right away.",
            )
            db.add_email_item(
                {
                    "job_id": job_id,
                    "recipient_email": em,
                    "recipient_name": author_name,
                    "hr_phone": post_phones[0] if post_phones else "",
                    "company": author_name or "LinkedIn Post",
                    "role_title": role_title,
                    "subject": subj,
                    "body": body,
                    "attachment_path": profile.get("resume_path", ""),
                    "status": "approved" if score >= min_score else "pending_review",
                }
            )
        worker.set_progress(idx + 1, total, f"Checked {idx + 1}/{total} posts ({len(emails_found)} emails)")

    db.log_activity(
        "linkedin",
        "Hiring posts scan",
        "success",
        f"Extracted {len(emails_found)} email(s) & {len(phones_found)} phone(s)",
    )
    return {"found_emails": len(emails_found), "found_phones": len(phones_found)}
