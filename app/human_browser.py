"""Human-like Playwright persistent browser manager with safe human-in-the-loop pauses."""

from __future__ import annotations

import base64
import gzip
import json
import os
import queue
import random
import re
import shutil
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

from playwright.sync_api import BrowserContext, Locator, Page, sync_playwright
from playwright_stealth import Stealth

from .config import BROWSER_PROFILE_DIR, DATA_DIR, ensure_directories

HUMAN_GATE_MARKERS = (
    "verify you are human",
    "i'm not a robot",
    "recaptcha",
    "hcaptcha",
    "cloudflare",
    "security verification",
    "enter otp",
    "one time password",
    "two-step verification",
    "checkpoint/challenge",
)

LOGIN_PORTAL_TARGETS: list[dict[str, Any]] = [
    # Batch 1 (5 Core India + Social)
    {"key": "naukri", "label": "Naukri.com", "mode": "direct_apply", "login_url": "https://www.naukri.com/nlogin/login", "verify_url": "https://www.naukri.com/mnjuser/homepage", "domains": ("naukri.com",), "auth_names": ("nauk_at", "NKWAP", "nauk_sid"), "group": "batch1"},
    {"key": "linkedin", "label": "LinkedIn", "mode": "direct_apply", "login_url": "https://www.linkedin.com/login", "verify_url": "https://www.linkedin.com/feed/", "domains": ("linkedin.com",), "auth_names": ("li_at",), "group": "batch1"},
    {"key": "hirist", "label": "Hirist.tech", "mode": "direct_apply", "login_url": "https://www.hirist.tech/", "verify_url": "https://www.hirist.tech/my-jobs", "domains": ("hirist.tech", "hirist.com"), "auth_names": ("hirist_seeker_enc", "hirist_ck1", "chatsdktoken", "hirist_session"), "group": "batch1"},
    {"key": "instahyre", "label": "Instahyre", "mode": "direct_apply", "login_url": "https://www.instahyre.com/login/", "verify_url": "https://www.instahyre.com/candidate/opportunities/", "domains": ("instahyre.com",), "auth_names": ("sessionid",), "group": "batch1"},
    {"key": "cutshort", "label": "Cutshort", "mode": "direct_apply", "login_url": "https://cutshort.io/", "verify_url": "https://cutshort.io/profile", "domains": ("cutshort.io",), "auth_names": ("cutshort_authentication",), "group": "batch1"},
    # Batch 2 (5 Top Indian Boards + NextHire)
    {"key": "nexthire", "label": "NextHire", "mode": "discovery_only", "login_url": "https://www.nexthire.in/", "verify_url": "https://www.nexthire.in/", "domains": ("nexthire.in", "nexthire.co", "mynexthire.com"), "auth_names": (), "group": "batch2"},
    {"key": "apna", "label": "Apna Jobs", "mode": "direct_apply", "login_url": "https://apna.co/login", "verify_url": "https://apna.co/", "domains": ("apna.co",), "auth_names": ("authToken", "refreshToken", "userId"), "group": "batch2"},
    {"key": "glassdoor", "label": "Glassdoor India", "mode": "captcha_gated", "login_url": "https://www.glassdoor.co.in/profile/login_input.htm", "verify_url": "https://www.glassdoor.co.in/member/home/index.htm", "domains": ("glassdoor.co.in", "glassdoor.com"), "auth_names": (), "group": "batch2"},
    {"key": "workindia", "label": "WorkIndia", "mode": "direct_apply", "login_url": "https://www.workindia.in/login/", "verify_url": "https://www.workindia.in/", "domains": ("workindia.in",), "auth_names": (), "group": "batch2"},
    {"key": "shine", "label": "Shine.com", "mode": "direct_apply", "login_url": "https://www.shine.com/myshine/login/", "verify_url": "https://www.shine.com/myshine/mydashboard/", "domains": ("shine.com",), "auth_names": ("sessionid",), "group": "batch2"},
    # Batch 3 (5 Remote/Startup/IT Platforms)
    {"key": "uplers", "label": "Uplers", "mode": "direct_apply", "login_url": "https://platform.uplers.com/", "verify_url": "https://platform.uplers.com/", "domains": ("uplers.com",), "auth_names": (), "group": "batch3"},
    {"key": "snaphunt", "label": "Snaphunt", "mode": "direct_apply", "login_url": "https://www.snaphunt.com/jobseeker", "verify_url": "https://snaphunt.com/", "domains": ("snaphunt.com",), "auth_names": (), "group": "batch3"},
    {"key": "foundit", "label": "Foundit (Monster)", "mode": "direct_apply", "login_url": "https://www.foundit.in/rio/login", "verify_url": "https://www.foundit.in/seeker/dashboard", "domains": ("foundit.in",), "auth_names": (), "group": "batch3"},
    {"key": "timesjobs", "label": "TimesJobs", "mode": "direct_apply", "login_url": "https://www.timesjobs.com/candidate/login.html", "verify_url": "https://www.timesjobs.com/candidate/MyHome.html", "domains": ("timesjobs.com",), "auth_names": (), "group": "batch3"},
    {"key": "wellfound", "label": "Wellfound", "mode": "direct_apply", "login_url": "https://wellfound.com/login", "verify_url": "https://wellfound.com/jobs", "domains": ("wellfound.com",), "auth_names": (), "group": "batch3"},
    # Batch 4 (6 Global, Gulf, Aggregator & Instagram)
    {"key": "indeed", "label": "Indeed India", "mode": "captcha_gated", "login_url": "https://secure.indeed.com/auth", "verify_url": "https://in.indeed.com/", "domains": ("indeed.com",), "auth_names": (), "group": "batch4"},
    {"key": "weekday", "label": "Weekday", "mode": "direct_apply", "login_url": "https://jobs.weekday.works/", "verify_url": "https://jobs.weekday.works/", "domains": ("weekday.works",), "auth_names": (), "group": "batch4"},
    {"key": "naukrigulf", "label": "NaukriGulf", "mode": "direct_apply", "login_url": "https://www.naukrigulf.com/jobseeker/login", "verify_url": "https://www.naukrigulf.com/mnjuser/homepage", "domains": ("naukrigulf.com",), "auth_names": ("nauk_at", "NG_AT"), "group": "batch4"},
    {"key": "gulftalent", "label": "GulfTalent", "mode": "captcha_gated", "login_url": "https://www.gulftalent.com/candidates/login", "verify_url": "https://www.gulftalent.com/candidates", "domains": ("gulftalent.com",), "auth_names": (), "group": "batch4"},
    {"key": "instagram", "label": "Instagram Jobs", "mode": "discovery_only", "login_url": "https://www.instagram.com/accounts/login/", "verify_url": "https://www.instagram.com/", "domains": ("instagram.com",), "auth_names": ("sessionid", "ds_user_id"), "group": "batch4"},
    {"key": "jobrapido", "label": "JobRapido", "mode": "discovery_only", "login_url": "https://in.jobrapido.com/login", "verify_url": "https://in.jobrapido.com/favouritejobs", "domains": ("jobrapido.com",), "auth_names": (), "group": "batch4"},
    # Batch 5 (4 Startup & Remote-First Boards)
    {"key": "weworkremotely", "label": "We Work Remotely", "mode": "direct_apply", "login_url": "https://weworkremotely.com/users/sign_in", "verify_url": "https://weworkremotely.com/", "domains": ("weworkremotely.com",), "auth_names": (), "group": "batch5"},
    {"key": "welcometothejungle", "label": "Welcome to the Jungle", "mode": "direct_apply", "login_url": "https://www.welcometothejungle.com/en/signin", "verify_url": "https://www.welcometothejungle.com/en/me/profile", "domains": ("welcometothejungle.com",), "auth_names": (), "group": "batch5"},
    {"key": "ycombinator", "label": "YC Work at a Startup", "mode": "direct_apply", "login_url": "https://account.ycombinator.com/?continue=https%3A%2F%2Fwww.workatastartup.com%2F", "verify_url": "https://www.workatastartup.com/jobs", "domains": ("workatastartup.com", "ycombinator.com"), "auth_names": (), "group": "batch5"},
    {"key": "himalayas", "label": "Himalayas", "mode": "direct_apply", "login_url": "https://himalayas.app/login", "verify_url": "https://himalayas.app/jobs", "domains": ("himalayas.app",), "auth_names": (), "group": "batch5"},
]

_ANALYTICS_COOKIE_PREFIXES = (
    "_ga", "_gid", "_gat", "_fb", "_gcl", "__utm", "cf_", "__cf", "_cfuvid", "awsalb", "_vwo", "wzrk",
    "amcv", "s_", "_hj", "ajs_", "optimizely", "didomi", "optanon", "cookieconsent", "_optional",
    "_cl", "ak_bmsc", "bm_", "_abck", "g_state", "__stripe", "intercom-", "csrf", "_csrf", "xsrf",
    "__gads", "__gpi", "__eoi", "__rtbh", "__hs", "hubspot", "_uet", "_rdt_", "_pin_", "_tt_",
    "mp_", "_dd_", "rl_", "ki_", "fccdcf", "fcnec", "ph_phc", "cw_conversation", "tawk", "twk_",
    "g_enabled", "referer_", "landing_", "_sp_", "_t_ds", "_clarity", "otgeous", "first_landed",
    "pwa_", "newparser", "profilecom", "chatboton", "ispiqa", "isuae", "uuidab", "msuid", "ctk",
    "fpid", "surf", "lv", "pref", "rq", "indeed_rcc", "wellfound_default_consent", "_wellfound",
    "candidate_constant", "datr", "dpr", "ig_did", "mid", "ps_", "wd", "jsessionid", "bscookie",
    "li_theme", "timezone", "lang", "li_sugr", "lidc", "lms_", "sdui_", "aam_uuid", "bcookie",
    "dfpfpt", "fptctx", "analyticssync", "usermatch", "_guid", "rt", "phpsessid",
    "next_locale", "device_id", "guest_", "visitor_", "anonymous", "csrftoken",
    "_cs_", "cto_", "mboost", "countryc", "countryn", "aka_location",
)
_NON_AUTH_EXACT_NAMES = {
    "l", "source", "hcdn", "gclb", "j", "ps", "test", "lang", "uniqueuserid", "msuid",
    "uuidab", "reghash", "city", "state", "clientid", "appversion", "puppeteer", "resmanexp",
    "expreco", "topempexp", "filter", "filtercat", "proxy_sessionid", "tawkconnectiontime",
    "notice_behavior", "cssid", "cs_fe_uuid", "isjsloggedin", "howtort", "__obref", "gdid", "asst", "fa-id", "indeedctk",
}
_FALSE_FLAG_VALUES = {"0", "false", "null", "undefined", "guest", "no"}


def _read_cookie_pairs(
    data_dir: Path | None = None,
    profile_dir: Path | None = None,
) -> list[tuple[str, str]]:
    """Read valid non-expired (domain, cookie_name) pairs from saved storage_state or Chromium cookie DB."""
    data_dir = data_dir or DATA_DIR
    profile_dir = profile_dir or BROWSER_PROFILE_DIR
    pairs: list[tuple[str, str]] = []
    now_epoch = time.time()
    state_file = data_dir / "cloud_session.json"
    if state_file.is_file():
        try:
            payload = json.loads(state_file.read_text(encoding="utf-8"))
            for c in payload.get("cookies") or []:
                dom = str(c.get("domain") or "").lower().lstrip(".")
                name = str(c.get("name") or "")
                val = str(c.get("value") or "").strip().lower()
                exp = c.get("expires")
                if isinstance(exp, (int, float)) and exp > 0 and exp < now_epoch:
                    continue
                if dom and name and val not in _FALSE_FLAG_VALUES:
                    pairs.append((dom, name))
        except Exception:
            pass

    for rel in ("Default/Network/Cookies", "Default/Cookies"):
        cookie_db = profile_dir / rel
        if not cookie_db.is_file():
            continue
        tmp_copy = None
        try:
            fd, tmp_path = tempfile.mkstemp(suffix=".db")
            os.close(fd)
            tmp_copy = Path(tmp_path)
            shutil.copy2(cookie_db, tmp_copy)
            conn = sqlite3.connect(tmp_copy, timeout=2.0)
            for host_key, name, val, exp_utc in conn.execute(
                "SELECT host_key, name, value, expires_utc FROM cookies"
            ).fetchall():
                dom = str(host_key or "").lower().lstrip(".")
                val_low = str(val or "").strip().lower()
                if isinstance(exp_utc, (int, float)) and exp_utc > 0:
                    exp_epoch = (exp_utc / 1_000_000.0) - 11644473600.0
                    if exp_epoch < now_epoch:
                        continue
                if dom and name and val_low not in _FALSE_FLAG_VALUES:
                    pairs.append((dom, str(name)))
            conn.close()
            break
        except Exception:
            pass
        finally:
            if tmp_copy and tmp_copy.exists():
                try:
                    tmp_copy.unlink()
                except OSError:
                    pass
    return pairs


def get_saved_portal_logins(
    data_dir: Path | None = None,
    profile_dir: Path | None = None,
    db: Any | None = None,
) -> list[dict[str, Any]]:
    """Return login/session status for all job portals, preferring live DOM verification over cookies."""
    pairs = _read_cookie_pairs(data_dir=data_dir, profile_dir=profile_dir)
    verifications: dict[str, dict[str, Any]] = {}
    if db is not None and hasattr(db, "get_portal_verifications"):
        try:
            verifications = db.get_portal_verifications()
        except Exception:
            verifications = {}

    statuses: list[dict[str, Any]] = []
    for target in LOGIN_PORTAL_TARGETS:
        domains = target["domains"]
        auth_names = tuple(n.lower() for n in target["auth_names"])
        matching = [
            name
            for dom, name in pairs
            if any(dom == d or dom.endswith(f".{d}") for d in domains)
        ]
        non_analytics = [
            name
            for name in matching
            if not name.lower().startswith(_ANALYTICS_COOKIE_PREFIXES)
            and name.lower() not in _NON_AUTH_EXACT_NAMES
        ]
        if auth_names:
            cookie_logged_in = any(name.lower() in auth_names for name in matching)
        else:
            cookie_logged_in = len(non_analytics) >= 1

        ver = verifications.get(target["key"])
        if ver is not None:
            logged_in = bool(ver["verified"])
            verified_state = "verified" if logged_in else "login_needed"
            verify_reason = ver.get("reason") or ("Live login confirmed" if logged_in else "Login required")
            checked_at = ver.get("checked_at") or ""
        else:
            logged_in = cookie_logged_in
            verified_state = "cookie_only" if cookie_logged_in else "login_needed"
            verify_reason = (
                "Cookie present — run Verify Real Logins to confirm live session"
                if cookie_logged_in
                else "No active login cookie found"
            )
            checked_at = ""

        statuses.append(
            {
                "key": target["key"],
                "label": target["label"],
                "mode": target.get("mode", "direct_apply"),
                "login_url": target["login_url"],
                "group": target["group"],
                "logged_in": logged_in,
                "cookie_logged_in": cookie_logged_in,
                "verified": ver["verified"] if ver is not None else None,
                "verified_state": verified_state,
                "verify_reason": verify_reason,
                "checked_at": checked_at,
                "cookie_count": len(matching),
            }
        )
    return statuses


def _inspect_live_portal_auth(page: Page, portal_key: str) -> tuple[bool, str]:
    """Determine strictly from live DOM/URL whether the user is genuinely logged into a portal."""
    gate = detect_human_gate(page)
    if gate:
        return False, gate
    wall = is_login_wall(page)
    if wall:
        return False, wall

    url = (page.url or "").lower()
    if any(tok in url for tok in ("/login", "/signin", "/signup", "/register", "/auth", "accounts/login")):
        return False, "Redirected to Login page."

    try:
        snippet = (page.locator("body").inner_text(timeout=2000) or "")[:4500].lower()
    except Exception:
        snippet = ""

    if not snippet.strip():
        return False, "Empty or blocked page response."

    positive_markers = (
        "logout",
        "log out",
        "sign out",
        "my profile",
        "view profile",
        "update profile",
        "my shine",
        "my dashboard",
        "applied jobs",
        "my applications",
        "saved jobs",
        "complete your profile",
        "account settings",
        "nishant",
    )
    negative_markers = (
        "candidate login",
        "jobseeker login",
        "sign in to",
        "log in to",
        "login / register",
        "register now",
        "already registered?",
        "new to ",
        "continue with google",
        "sign in with google",
        "create account",
        "enter your active email id",
    )

    has_positive = any(m in snippet for m in positive_markers)
    has_negative = any(m in snippet for m in negative_markers)

    # Also check visible nav Sign-in / Login CTA buttons when no logout marker is present
    has_signin_cta = False
    if not has_positive:
        try:
            cta = page.locator(
                "a:visible, button:visible"
            ).filter(has_text=re.compile(r"^(sign\s?in|log\s?in|login|candidate login|register)$", re.I)).first
            if cta.count() > 0 and cta.is_visible(timeout=500):
                has_signin_cta = True
        except Exception:
            pass

    if portal_key == "linkedin" and "/feed" in url and "authwall" not in url and not has_signin_cta:
        return True, "LinkedIn feed confirmed live."
    if portal_key == "naukri" and "mnjuser/homepage" in url and not has_signin_cta:
        return True, "Naukri candidate homepage confirmed live."
    if portal_key == "shine" and "myshine/mydashboard" in url and not has_negative and not has_signin_cta:
        return True, "Shine dashboard confirmed live."
    if portal_key == "apna":
        apna_cookies = _context_cookie_map(page, ["https://apna.co"])
        try:
            apna_auth = bool(
                page.evaluate(
                    "() => { try { const raw = localStorage.getItem('APNA_SHARED_STORE:AUTH'); const parsed = raw ? JSON.parse(raw) : {}; return Boolean(parsed && parsed.state && parsed.state.isUserAuthenticated && parsed.state.userAuthToken); } catch { return false; } }"
                )
            )
        except Exception:
            apna_auth = False
        if apna_auth or (len(apna_cookies.get("authToken", "")) >= 12 and len(apna_cookies.get("userId", "")) >= 2):
            return True, "Apna Jobs authenticated session confirmed live."
    if portal_key == "hirist":
        hirist_cookies = _context_cookie_map(page, ["https://www.hirist.com", "https://www.hirist.tech"])
        if len(hirist_cookies.get("hirist_seeker_enc", "")) >= 20 or len(hirist_cookies.get("HIRIST_CK1", "")) >= 20:
            return True, "Hirist.tech seeker session confirmed live."
    if portal_key == "cutshort":
        cs_cookies = _context_cookie_map(page, ["https://cutshort.io"])
        if len(cs_cookies.get("cutshort_authentication", "")) >= 10:
            return True, "Cutshort authenticated session confirmed live."
    if portal_key == "shine":
        shine_cookies = _context_cookie_map(page, ["https://www.shine.com"])
        try:
            shine_auth = bool(
                page.evaluate(
                    "() => { try { const ud = localStorage.getItem('userData'); const acc = localStorage.getItem('access'); const p = ud ? JSON.parse(ud) : {}; return Boolean((p && p.candidate_id) && acc && acc.length > 20); } catch { return false; } }"
                )
            )
        except Exception:
            shine_auth = False
        if shine_auth and len(shine_cookies.get("sessionid", "")) >= 10:
            return True, "Shine.com authenticated session confirmed live."

    if has_positive and not has_negative:
        return True, "Live authenticated session confirmed."
    if has_signin_cta or has_negative:
        return False, "Login / Sign-in prompt visible — not logged in."
    if has_positive:
        return True, "Account profile cues visible."
    return False, "No logged-in profile/logout indicator found."


def _context_cookie_map(page: Page, urls: list[str]) -> dict[str, str]:
    """Return {cookie_name: value} across target origins safely."""
    out: dict[str, str] = {}
    for u in urls:
        try:
            for c in page.context.cookies(u):
                name = str(c.get("name") or "")
                val = str(c.get("value") or "").strip()
                if name and val:
                    out[name] = val
        except Exception:
            continue
    return out


def verify_portal_logins(
    page: Page,
    worker: "BrowserWorker",
    db: Any,
    portal_keys: list[str] | None = None,
) -> dict[str, Any]:
    """Visit each portal cleanly and record true live login status (not just cookies)."""
    target_map = {t["key"]: t for t in LOGIN_PORTAL_TARGETS}
    keys = [k for k in (portal_keys or [t["key"] for t in LOGIN_PORTAL_TARGETS]) if k in target_map]
    results: dict[str, dict[str, Any]] = {}

    for idx, key in enumerate(keys, start=1):
        if worker.should_stop():
            break
        spec = target_map[key]
        label = spec["label"]
        verify_url = spec.get("verify_url") or spec["login_url"]
        worker.set_progress(idx - 1, len(keys), f"Verifying live login on {label}...")
        verified = False
        reason = "Verification failed"
        try:
            page.goto(verify_url, wait_until="domcontentloaded", timeout=25000)
            human_delay(1.8, 2.6)
            verified, reason = _inspect_live_portal_auth(page, key)
            if not verified and "empty or blocked" in reason.lower():
                human_delay(1.8, 2.4)
                verified, reason = _inspect_live_portal_auth(page, key)
            if not verified and key == "naukri" and "empty or blocked" in reason.lower():
                page.goto("https://www.naukri.com/mnjuser/profile", wait_until="domcontentloaded", timeout=25000)
                human_delay(2.0, 2.8)
                verified, reason = _inspect_live_portal_auth(page, key)
        except Exception as exc:
            if "timeout" in str(exc).lower():
                verified, reason = _inspect_live_portal_auth(page, key)
            else:
                verified = False
                reason = f"Load timeout/error: {str(exc).splitlines()[0][:100]}"

        if db is not None and hasattr(db, "set_portal_verification"):
            db.set_portal_verification(key, verified, reason)
        results[key] = {"label": label, "verified": verified, "reason": reason}
        worker.set_progress(idx, len(keys), f"Checked {label}: {'Logged in' if verified else 'Login needed'}")

    verified_count = sum(1 for r in results.values() if r["verified"])
    if db is not None and hasattr(db, "log_activity"):
        db.log_activity(
            "login_check",
            "Verified real portal logins",
            "success",
            f"{verified_count}/{len(results)} logged in",
        )
    return {
        "checked": len(results),
        "verified_count": verified_count,
        "results": results,
    }


def has_google_account_session(
    data_dir: Path | None = None,
    profile_dir: Path | None = None,
) -> bool:
    """Return True if an authenticated Google Account cookie exists in the saved Playwright profile."""
    auth_names = {"sid", "hsid", "ssid", "lsid", "__secure-1psid", "__secure-3psid"}
    for dom, name in _read_cookie_pairs(data_dir=data_dir, profile_dir=profile_dir):
        if (dom == "google.com" or dom.endswith(".google.com")) and name.lower() in auth_names:
            return True
    return False


def prefill_login_email(page: Page, email: str) -> bool:
    """Safely pre-fill an empty visible email/username input on a login page without submitting."""
    clean_email = (email or "").strip()
    if not clean_email:
        return False
    selectors = (
        "input[type='email']:visible",
        "input[autocomplete='username']:visible",
        "input[name*='email' i]:visible",
        "input[id*='email' i]:visible",
        "input[placeholder*='email' i]:visible",
    )
    for sel in selectors:
        try:
            inp = page.locator(sel).first
            if inp.count() > 0 and inp.is_visible(timeout=400):
                current = (inp.input_value(timeout=400) or "").strip()
                if not current:
                    inp.fill(clean_email, timeout=1500)
                return True
        except Exception:
            continue
    return False


def run_portal_login_session(
    page: Page,
    worker: "BrowserWorker",
    db: Any,
    chosen: list[dict[str, Any]],
    user_email: str = "",
) -> dict[str, Any]:
    """Open chosen portal login tabs once (plus Google SSO if needed), pre-fill email, wait, and save cookies cleanly."""
    tab_items: list[tuple[str, str, tuple[str, ...]]] = [
        (t["label"], t["login_url"], tuple(t.get("domains") or ())) for t in chosen
    ]
    include_google = len(tab_items) > 1 and not has_google_account_session()
    if include_google:
        tab_items = [("Google Account", "https://accounts.google.com/", ("accounts.google.com",))] + tab_items

    open_urls: list[str] = []
    try:
        open_urls = [str(getattr(p, "url", "") or "").lower() for p in page.context.pages]
    except Exception:
        open_urls = []

    to_open: list[tuple[str, str]] = []
    for lbl, url, doms in tab_items:
        already_open = len(open_urls) > 1 and any(
            any(d in existing_u for d in doms) for existing_u in open_urls if doms
        )
        if not already_open:
            to_open.append((lbl, url))

    if not to_open:
        to_open = [(lbl, url) for lbl, url, _ in tab_items[:1]]

    labels = ", ".join(lbl for lbl, _ in to_open)
    worker.set_progress(0, len(to_open), f"Opening login tab(s): {labels}...")
    last_focus_page = page
    try:
        page.goto(to_open[-1][1], wait_until="domcontentloaded", timeout=35000)
        prefill_login_email(page, user_email)
    except Exception:
        pass
    worker.set_progress(1, len(to_open), f"Opened 1/{len(to_open)} tabs")

    for idx, (_lbl, u) in enumerate(reversed(to_open[:-1]), start=2):
        human_delay(0.35, 0.7)
        p_extra = page.context.new_page()
        last_focus_page = p_extra
        try:
            p_extra.goto(u, wait_until="domcontentloaded", timeout=30000)
            prefill_login_email(p_extra, user_email)
        except Exception:
            pass
        worker.set_progress(idx, len(to_open), f"Opened {idx}/{len(to_open)} tabs")

    try:
        last_focus_page.bring_to_front()
    except Exception:
        pass

    worker.wait_for_human(
        f"Opened {labels} in Chrome. Log in peacefully, then click Resume (or click Check Real Logins when done)."
    )
    try:
        page.context.storage_state(path=str(DATA_DIR / "cloud_session.json"))
    except Exception:
        pass
    worker._persist_session_snapshot()

    # Do NOT cycle through all batch URLs again inside one tab; only clear stale verified=0 if cookies arrived.
    if db is not None and hasattr(db, "clear_failed_portal_verification"):
        try:
            raw_cookies = {s["key"]: s for s in get_saved_portal_logins(db=None)}
            for t in chosen:
                if raw_cookies.get(t["key"], {}).get("cookie_logged_in"):
                    db.clear_failed_portal_verification(t["key"])
        except Exception:
            pass
    return {"ready": True, "opened": [t["key"] for t in chosen]}


def human_delay(min_s: float = 1.2, max_s: float = 3.2) -> None:
    """Sleep for a natural randomized duration."""
    duration = random.uniform(min_s, max_s)
    time.sleep(duration)


def human_scroll(page: Page, steps: int = 3) -> None:
    """Scroll down in varied increments with reading pauses."""
    for _ in range(steps):
        delta = random.randint(260, 640)
        page.mouse.wheel(0, delta)
        human_delay(0.7, 1.8)


def human_type(locator: Locator, text: str, clear_first: bool = True) -> None:
    """Type text character-by-character with bounded timeouts so obscured fields never hang 30s."""
    try:
        locator.scroll_into_view_if_needed(timeout=4500)
    except Exception:
        pass
    locator.click(timeout=5000)
    human_delay(0.2, 0.5)
    if clear_first:
        try:
            locator.fill("", timeout=2500)
        except Exception:
            try:
                locator.press("Control+A")
                locator.press("Backspace")
            except Exception:
                pass
        human_delay(0.15, 0.35)
    for ch in text:
        locator.type(ch, delay=random.randint(35, 115))
        if random.random() < 0.06:
            time.sleep(random.uniform(0.12, 0.35))


def human_click(page: Page, locator: Locator) -> None:
    """Move cursor toward element with bounded timeouts before clicking."""
    try:
        locator.scroll_into_view_if_needed(timeout=4500)
    except Exception:
        pass
    human_delay(0.25, 0.7)
    try:
        box = locator.bounding_box(timeout=2500)
    except Exception:
        box = None
    if box:
        x = box["x"] + box["width"] * random.uniform(0.3, 0.7)
        y = box["y"] + box["height"] * random.uniform(0.3, 0.7)
        page.mouse.move(x, y, steps=random.randint(6, 15))
        human_delay(0.12, 0.35)
        page.mouse.click(x, y)
    else:
        locator.click(timeout=5000)


def detect_human_gate(page: Page) -> str | None:
    """Detect login walls, OTP prompts, or CAPTCHAs without ever bypassing them."""
    url = (page.url or "").lower()
    if any(k in url for k in ("checkpoint/challenge", "/uas/login", "authwall")):
        return "Login or security verification required in browser window."
    try:
        raw_snippet = page.locator("body").inner_text(timeout=2000)
        snippet = raw_snippet[:3000].lower() if isinstance(raw_snippet, str) else ""
    except Exception:
        snippet = ""
    cleaned_snippet = re.sub(r"protected by recaptcha\b", "", snippet)
    for marker in HUMAN_GATE_MARKERS:
        if marker in cleaned_snippet:
            return f"Human verification needed ({marker}). Please complete it in the browser window."
    return None


def is_job_expired_or_closed(page: Page) -> str | None:
    """Detect closed, expired, or 404 job listings cleanly so dead jobs are auto-archived."""
    url = (page.url or "").lower()
    if any(tok in url for tok in ("/404", "job-expired", "expired-job", "not-found")):
        return "Job URL indicates expired or removed listing."
    try:
        raw_text = page.locator("main, h1, body").first.inner_text(timeout=1800)
        snippet = raw_text[:3000].lower() if isinstance(raw_text, str) else ""
    except Exception:
        snippet = ""
    closed_markers = (
        "no longer accepting applications",
        "no longer accepting responses",
        "this job has expired",
        "job has expired",
        "job you are looking for has expired",
        "this position has been filled",
        "position has been filled",
        "this job is closed",
        "job is no longer available",
        "opening has been closed",
        "this job posting is no longer active",
    )
    for marker in closed_markers:
        if marker in snippet:
            return f"Listing closed/expired ({marker})."
    return None


def is_login_wall(page: Page) -> str | None:
    """Detect portal login redirects or apply-blocking Sign-in/OTP modals safely."""
    url = (page.url or "").lower()
    login_url_markers = (
        "/nlogin",
        "/uas/login",
        "authwall",
        "/rio/login",
        "/candidate/login",
        "/jobseeker/login",
        "/candidates/login",
        "/myshine/login",
        "/job-apply-flow",
        "/accounts/login",
    )
    if any(m in url for m in login_url_markers) or url.rstrip("/").endswith("/login"):
        return "Portal redirected to Login page."
    try:
        modal = page.locator(
            "[role='dialog'], .modal, [class*='login' i], [class*='auth' i], form[name='login-form']"
        ).filter(has_text=re.compile(r"sign in|log\s?in to|candidate login|continue with google|enter otp|one time password|mobile number", re.I)).first
        if modal.count() > 0 and modal.is_visible(timeout=600):
            return "Portal opened a Login / OTP modal on Apply."
    except Exception:
        pass
    try:
        snippet = page.locator("body").inner_text(timeout=1200)[:2000].lower()
        if any(m in snippet for m in ("sign in to apply", "already on shine ?", "login to apply", "enter your active email id")):
            return "Sign-in / OTP required to submit application."
    except Exception:
        pass
    return None


_CLOUD_COOKIE_DOMAINS = (
    "naukri",
    "linkedin",
    "hirist",
    "instahyre",
    "cutshort",
    "apna",
    "shine",
    "foundit",
    "indeed",
    "glassdoor",
    "workindia",
    "timesjobs",
    "wellfound",
    "weekday",
    "uplers",
    "snaphunt",
    "naukrigulf",
    "gulftalent",
    "jobrapido",
    "nexthire",
    "weworkremotely",
    "welcometothejungle",
    "ycombinator",
    "himalayas",
    "google",
    "instagram",
    "github",
    "angel.co",
)


def encode_storage_state_b64(raw_bytes: bytes, max_plain_b64_bytes: int = 44000) -> str:
    """Encode Playwright storage_state JSON compactly (gzb64: when large) for 48 KB GitHub Secrets."""
    plain_b64 = base64.b64encode(raw_bytes).decode("ascii")
    if len(plain_b64) <= max_plain_b64_bytes:
        return plain_b64
    payload = json.loads(raw_bytes.decode("utf-8"))
    cookies = payload.get("cookies") or []
    kept = [
        c for c in cookies
        if any(dom in str(c.get("domain") or "").lower() for dom in _CLOUD_COOKIE_DOMAINS)
    ]
    compact_payload = {"cookies": kept or cookies, "origins": payload.get("origins") or []}
    compact_bytes = json.dumps(compact_payload, separators=(",", ":")).encode("utf-8")
    compressed = gzip.compress(compact_bytes, compresslevel=9)
    return "gzb64:" + base64.b64encode(compressed).decode("ascii")


def decode_storage_state_b64(session_b64: str) -> bytes:
    """Decode plain base64 or gzb64: Playwright storage_state payload into UTF-8 JSON bytes."""
    text = (session_b64 or "").strip()
    if text.startswith("gzb64:"):
        compressed = base64.b64decode(text[len("gzb64:"):].strip())
        return gzip.decompress(compressed)
    return base64.b64decode(text)


class BrowserWorker:
    """Single-thread owner of Playwright persistent Chrome context and task execution."""

    def __init__(self) -> None:
        ensure_directories()
        self._task_queue: queue.Queue[tuple[str, Callable[[Page, "BrowserWorker"], Any]]] = queue.Queue()
        self._thread = threading.Thread(target=self._run_loop, name="BrowserWorker", daemon=True)
        self._lock = threading.Lock()
        self._resume_event = threading.Event()
        self._pending_login_tabs: queue.Queue[tuple[str, str]] = queue.Queue()
        self._export_done_evt: threading.Event | None = None
        self._stop_requested = False

        self.status: dict[str, Any] = {
            "state": "idle",  # idle | running | waiting_human | error
            "current_task": "",
            "message": "Ready",
            "human_prompt": "",
            "progress": {"done": 0, "total": 0},
            "last_result": None,
        }
        self._playwright = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._thread.start()

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self.status)

    def _set_status(self, **kwargs: Any) -> None:
        with self._lock:
            self.status.update(kwargs)

    def set_progress(self, done: int, total: int, message: str = "") -> None:
        with self._lock:
            self.status["progress"] = {"done": done, "total": total}
            if message:
                self.status["message"] = message

    def should_stop(self) -> bool:
        return self._stop_requested

    def request_stop(self) -> None:
        self._stop_requested = True
        self._resume_event.set()
        self._set_status(message="Stopping current task safely...")

    def resume_from_human(self) -> None:
        self._set_status(state="running", human_prompt="", message="Resuming after human check...")
        self._resume_event.set()

    def add_login_tabs_if_active(self, items: list[tuple[str, str]]) -> bool:
        """Queue additional portal login tabs into an already-open Account Login Session."""
        with self._lock:
            is_login_wait = (
                self.status.get("state") == "waiting_human"
                and self.status.get("current_task") == "Account Login Session"
            )
            if not is_login_wait or self._context is None:
                return False
            try:
                if not self._context.pages:
                    return False
            except Exception:
                return False
            labels = ", ".join(lbl for lbl, _ in items)
            self.status["message"] = f"Adding login tab(s): {labels}..."
            self.status["human_prompt"] = (
                f"Opened {labels} in Chrome. Sign in to any portals you want, then click Resume (or close Chrome when done)."
            )
        for item in reversed(items):
            self._pending_login_tabs.put(item)
        return True

    def wait_for_human(self, prompt: str) -> bool:
        """Pause worker safely until user clicks Resume/Stop or closes Chrome, opening extra login tabs if queued."""
        self._resume_event.clear()
        self._set_status(state="waiting_human", human_prompt=prompt, message=prompt)
        closed_polls = 0
        while not self._resume_event.wait(timeout=0.4):
            # Drain any newly requested login tabs into the same open browser window (focusing existing tabs if already open)
            drained_any = False
            focus_page: Page | None = None
            existing_pages: list[Any] = []
            if self._context is not None:
                try:
                    existing_pages = list(self._context.pages)
                except Exception:
                    existing_pages = []
            while not self._pending_login_tabs.empty():
                try:
                    _label, url = self._pending_login_tabs.get_nowait()
                except queue.Empty:
                    break
                drained_any = True
                if self._context is not None:
                    host_hint = url.split("://", 1)[-1].split("/", 1)[0].lstrip("www.").lower()
                    matched_page = None
                    if host_hint:
                        for ep in existing_pages:
                            try:
                                if host_hint in str(getattr(ep, "url", "") or "").lower():
                                    matched_page = ep
                                    break
                            except Exception:
                                continue
                    if matched_page is not None:
                        focus_page = matched_page
                        continue
                    try:
                        extra_page = self._context.new_page()
                        try:
                            extra_page.goto(url, wait_until="domcontentloaded", timeout=12000)
                        except Exception:
                            pass
                        existing_pages.append(extra_page)
                        focus_page = extra_page
                    except Exception:
                        pass

            if drained_any:
                if focus_page is not None:
                    try:
                        focus_page.bring_to_front()
                    except Exception:
                        pass
                with self._lock:
                    self.status["message"] = self.status.get("human_prompt", self.status["message"])

            if self._context is not None:
                # Only exit if all Chrome windows were genuinely closed; never poll storage_state() periodically
                # because Playwright's storage_state() spins up temporary Chrome renderer/worker processes per origin.
                try:
                    pages = self._context.pages
                    if not pages:
                        closed_polls += 1
                        if closed_polls >= 2:
                            break
                    else:
                        closed_polls = 0
                except Exception as exc:
                    if "closed" in str(exc).lower():
                        closed_polls += 1
                        if closed_polls >= 2:
                            break
                    continue

                export_evt = getattr(self, "_export_done_evt", None)
                if export_evt is not None:
                    self._export_done_evt = None
                    try:
                        self._context.storage_state(path=str(DATA_DIR / "cloud_session.json"))
                    except Exception:
                        pass
                    export_evt.set()
        return not self._stop_requested

    def submit(self, task_name: str, fn: Callable[[Page, "BrowserWorker"], Any]) -> bool:
        with self._lock:
            if self.status["state"] in ("running", "waiting_human"):
                return False
            self._stop_requested = False
            self.status.update(
                {
                    "state": "running",
                    "current_task": task_name,
                    "message": f"Starting {task_name}...",
                    "human_prompt": "",
                    "progress": {"done": 0, "total": 0},
                }
            )
        self._task_queue.put((task_name, fn))
        return True

    def export_storage_state_b64(self) -> str:
        """Export current persistent browser cookies/session safely from BrowserWorker thread."""
        state_file = DATA_DIR / "cloud_session.json"
        tmp_file = DATA_DIR / "cloud_session.tmp.json"
        done_evt = threading.Event()
        err_box: list[str] = []

        def _do_export(page: Page, _worker: "BrowserWorker") -> dict[str, Any]:
            try:
                page.context.storage_state(path=str(tmp_file))
                os.replace(tmp_file, state_file)
                return {"exported": True}
            except Exception as exc:
                err_box.append(str(exc))
                return {"exported": False}
            finally:
                done_evt.set()

        # If worker is currently idle, submit export task; if waiting_human, trigger a single on-demand snapshot
        with self._lock:
            cur_state = self.status["state"]
        if cur_state == "idle" or cur_state == "error":
            if self.submit("Export Cloud Session", _do_export):
                done_evt.wait(timeout=25.0)
        elif cur_state == "waiting_human":
            evt = threading.Event()
            self._export_done_evt = evt
            evt.wait(timeout=12.0)
        if err_box:
            raise RuntimeError(err_box[0])
        if not state_file.is_file() or state_file.stat().st_size == 0:
            raise RuntimeError("Open Browser & Log In first (or click Resume if login tab is open), then export.")
        return encode_storage_state_b64(state_file.read_bytes())

    def import_storage_state_b64(self, session_b64: str) -> int:
        """Import base64 or gzb64: Playwright storage_state JSON into persistent profile & cloud_session.json."""
        raw = decode_storage_state_b64(session_b64)
        payload = json.loads(raw.decode("utf-8"))
        cookies = payload.get("cookies") or []
        if not isinstance(cookies, list) or not cookies:
            raise ValueError("No cookies found inside session data.")

        state_file = DATA_DIR / "cloud_session.json"
        tmp_file = DATA_DIR / "cloud_session.tmp.json"
        tmp_file.write_bytes(raw)
        os.replace(tmp_file, state_file)

        # If browser worker is idle, apply cookies immediately into persistent browser_profile
        with self._lock:
            busy = self.status["state"] in ("running", "waiting_human")
        if not busy:
            done_evt = threading.Event()

            def _do_import(page: Page, _worker: "BrowserWorker") -> dict[str, Any]:
                try:
                    page.context.add_cookies(cookies)
                    page.context.storage_state(path=str(state_file))
                    return {"imported": len(cookies)}
                finally:
                    done_evt.set()

            if self.submit("Import Cloud Session", _do_import):
                done_evt.wait(timeout=20.0)
        elif self._context is not None:
            try:
                # Best effort when waiting_human on login session
                self._context.add_cookies(cookies)
            except Exception:
                pass
        return len(cookies)

    def _ensure_browser(self) -> Page:
        if self._context is not None and self._page is not None:
            try:
                if not self._page.is_closed() and self._context.pages:
                    self._page.evaluate("1")
                    return self._page
            except Exception:
                pass
            self._close_browser()

        self._playwright = sync_playwright().start()
        headless = os.environ.get("HEADLESS_BROWSER", "").lower() in ("1", "true", "yes")
        is_xvfb = os.environ.get("DISPLAY", "").startswith(":")
        in_docker = Path("/.dockerenv").is_file() or os.environ.get("DOCKER_CONTAINER", "").lower() in ("1", "true")
        sandbox_args = ["--no-sandbox", "--disable-setuid-sandbox"] if in_docker else []
        if is_xvfb:
            launch_kwargs: dict[str, Any] = {
                "user_data_dir": str(BROWSER_PROFILE_DIR),
                "headless": headless,
                "no_viewport": True,
                "ignore_default_args": ["--enable-automation"],
                "args": [
                    "--disable-blink-features=AutomationControlled",
                    "--disable-dev-shm-usage",
                    "--disable-gpu",
                    "--window-position=8,8",
                    "--window-size=1320,835",
                    "--hide-crash-restore-bubble",
                    *sandbox_args,
                ],
            }
        else:
            launch_kwargs = {
                "user_data_dir": str(BROWSER_PROFILE_DIR),
                "headless": headless,
                "viewport": {"width": 1320, "height": 860},
                "ignore_default_args": ["--enable-automation"],
                "args": [
                    "--disable-blink-features=AutomationControlled",
                    "--start-maximized",
                    "--hide-crash-restore-bubble",
                    *sandbox_args,
                ],
            }
        # Prefer real Chrome or Edge so sessions and browser fingerprint look completely natural
        for channel in ("chrome", "msedge", None):
            try:
                kwargs = dict(launch_kwargs)
                if channel:
                    kwargs["channel"] = channel
                self._context = self._playwright.chromium.launch_persistent_context(**kwargs)
                break
            except Exception:
                if channel is None:
                    raise
        assert self._context is not None
        self._hydrate_context_from_saved_session()
        Stealth().apply_stealth_sync(self._context)
        self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
        return self._page

    def _hydrate_context_from_saved_session(self) -> None:
        """Restore non-expired cookies from cloud_session.json into persistent browser context."""
        if self._context is None:
            return
        state_file = DATA_DIR / "cloud_session.json"
        if not state_file.is_file():
            return
        try:
            payload = json.loads(state_file.read_text(encoding="utf-8"))
            now_epoch = time.time()
            valid_cookies = [
                c for c in (payload.get("cookies") or [])
                if isinstance(c, dict)
                and c.get("name")
                and c.get("domain")
                and not (isinstance(c.get("expires"), (int, float)) and c["expires"] > 0 and c["expires"] < now_epoch)
            ]
            if valid_cookies:
                self._context.add_cookies(valid_cookies)
        except Exception:
            pass

    def _persist_session_snapshot(self) -> None:
        """Save current browser context cookies to cloud_session.json safely."""
        if self._context is None:
            return
        try:
            self._context.storage_state(path=str(DATA_DIR / "cloud_session.json"))
        except Exception:
            pass

    def recover_page(self) -> Page:
        """Return an open responsive Page, opening a new tab or relaunching Chromium if closed."""
        if self._context is not None:
            try:
                for p in list(self._context.pages):
                    if not p.is_closed():
                        self._page = p
                        return self._page
                self._page = self._context.new_page()
                return self._page
            except Exception:
                pass
        self._close_browser()
        return self._ensure_browser()

    def _close_browser(self) -> None:
        try:
            if self._context:
                self._context.close()
        except Exception:
            pass
        try:
            if self._playwright:
                self._playwright.stop()
        except Exception:
            pass
        self._context = None
        self._page = None
        self._playwright = None

    def _run_loop(self) -> None:
        while True:
            task_name, fn = self._task_queue.get()
            try:
                page = self._ensure_browser()
                result = fn(page, self)
                self._persist_session_snapshot()
                self._set_status(
                    state="idle",
                    current_task="",
                    human_prompt="",
                    message=f"Completed {task_name}",
                    last_result=result,
                )
            except Exception as exc:
                short_err = str(exc).splitlines()[0][:180]
                self._set_status(
                    state="error",
                    current_task="",
                    human_prompt="",
                    message=f"{task_name} paused: {short_err}",
                    last_result={"error": short_err},
                )
            finally:
                self._task_queue.task_done()


def ensure_alive_page(page: Any, worker: Any | None = None) -> Any:
    """Return page if open, otherwise recover a live Playwright Page cleanly."""
    if page is not None:
        try:
            closed = page.is_closed() if hasattr(page, "is_closed") else False
            if closed is not True:
                return page
        except Exception:
            pass
    if worker is not None and hasattr(worker, "recover_page"):
        try:
            recovered = worker.recover_page()
            if recovered is not None:
                return recovered
        except Exception:
            pass
    if page is not None:
        try:
            ctx = getattr(page, "context", None)
            if ctx is not None:
                for p in list(ctx.pages):
                    if not p.is_closed():
                        return p
                return ctx.new_page()
        except Exception:
            pass
    return page
