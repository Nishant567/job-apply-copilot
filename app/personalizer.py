"""Human-like job matching, HR email extraction, and personalized message composer."""

from __future__ import annotations

import random
import re
from typing import Any

EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
PHONE_RE = re.compile(r"(?:\+91[\s\-]?|0)?([6-9]\d{9})\b|\+971[\s\-]?\d[\s\-\d]{7,10}\b")

IGNORED_EMAIL_DOMAINS = {
    "naukri.com",
    "linkedin.com",
    "instagram.com",
    "facebook.com",
    "fb.com",
    "meta.com",
    "google.com",
    "gstatic.com",
    "bing.com",
    "microsoft.com",
    "duckduckgo.com",
    "glassdoor.com",
    "glassdoor.co.in",
    "apna.co",
    "hirist.com",
    "hirist.tech",
    "indeed.com",
    "shine.com",
    "foundit.in",
    "timesjobs.com",
    "example.com",
    "sentry.io",
    "w3.org",
    "schema.org",
    "gmail.com.invalid",
    "dotnetfoundation.org",
    "github.com",
    "githubusercontent.com",
    "apache.org",
    "linuxfoundation.org",
    "python.org",
    "npmjs.com",
    "nuget.org",
    "nexthire-ai.com",
    "nexthireconsulting.com",
    "w3schools.com",
    "geeksforgeeks.org",
    "tutorialspoint.com",
    "javatpoint.com",
    "stackoverflow.com",
    "stackexchange.com",
    "freecodecamp.org",
    "mozilla.org",
    "mdn.mozilla.org",
    "programiz.com",
}

IGNORED_EMAIL_EXTENSIONS = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".webp",
    ".ico",
    ".css",
    ".js",
    ".woff",
    ".woff2",
)

IGNORED_EMAIL_PREFIXES = (
    "noreply",
    "no-reply",
    "donotreply",
    "do-not-reply",
    "privacy",
    "legal",
    "unsubscribe",
    "abuse",
    "postmaster",
    "mailer-daemon",
    "security",
    "notifications",
    "support",
    "helpdesk",
    "feedback",
    "accommodation",
    "hiringaccommodation",
    "accessibility",
    "diversity",
    "eeo",
    "gdpr",
    "compliance",
    "maps",
    "sales",
    "help",
    "billing",
    "marketing",
    "press",
    "media",
    "editor",
    "newsletter",
    "editorial",
)


def parse_skills(raw: str) -> list[str]:
    """Split comma/newline/pipe separated skills into a clean unique list while keeping slashes like CI/CD intact."""
    if not raw:
        return []
    parts = re.split(r"[,;\n|]+|\s+/\s+", raw)
    seen: set[str] = set()
    result: list[str] = []
    for part in parts:
        cleaned = part.strip()
        low = cleaned.lower()
        if cleaned and low not in seen:
            seen.add(low)
            result.append(cleaned)
    return result


_SKILL_ALIASES: dict[str, tuple[str, ...]] = {
    "asp.net core": ("asp.net core", "asp.net", "aspnet core"),
    ".net": (".net", ".net core", "dotnet"),
    "ef core": ("ef core", "entity framework", "entity framework core"),
    "sql server": ("sql server", "mssql", "t-sql"),
    "rest apis": ("rest api", "restful", "rest apis"),
    "azure app services": ("azure app service", "azure"),
    "azure devops": ("azure devops", "azure"),
    "ci/cd": ("ci/cd", "cicd", "ci cd"),
    "html5": ("html5", "html"),
    "css3": ("css3", "css"),
    "bootstrap": ("bootstrap",),
}


def _skill_matches_haystack(skill: str, haystack: str) -> bool:
    """Match a skill accurately, including unversioned forms like 'ASP.NET Core 8' -> 'ASP.NET Core'."""
    s_low = skill.strip().lower()
    if not s_low:
        return False

    candidates = [s_low]
    # Strip trailing major version (e.g. 'SQL Server 2022' -> 'SQL Server', '.NET 8' -> '.NET')
    base = re.sub(r"\s+\d+(?:\.\d+)?$", "", s_low).strip()
    if base and base != s_low:
        candidates.append(base)
    base_joined = re.sub(r"(?<=[a-z])\d+$", "", s_low)
    if base_joined and base_joined not in candidates:
        candidates.append(base_joined)

    for alias_key, alias_vals in _SKILL_ALIASES.items():
        if s_low == alias_key or base == alias_key or s_low.startswith(alias_key):
            for av in alias_vals:
                if av not in candidates:
                    candidates.append(av)

    for cand in candidates:
        if len(cand) <= 3 and cand.isalnum():
            if re.search(rf"(?<![a-z0-9]){re.escape(cand)}(?![a-z0-9])", haystack):
                return True
        elif cand in (".net", "c#"):
            if re.search(rf"(?<![a-z0-9]){re.escape(cand)}(?![a-z0-9])", haystack):
                return True
        elif cand in haystack:
            return True
    return False


def compute_job_match(
    profile: dict[str, Any],
    title: str,
    skills_found: str = "",
    description: str = "",
) -> tuple[int, list[str], list[str]]:
    """Score how well a job matches the user's target role and tech stack (0-100)."""
    user_skills = parse_skills(profile.get("tech_stack", ""))
    target_role = (profile.get("target_role") or "").strip().lower()
    haystack = f"{title} {skills_found} {description}".lower()

    matched: list[str] = []
    missing: list[str] = []

    for skill in user_skills:
        if _skill_matches_haystack(skill, haystack):
            matched.append(skill)
        else:
            missing.append(skill)

    # Reward matching core skills without penalizing users who list 15-25 skills
    target_match_denominator = min(len(user_skills), 5) if user_skills else 1
    skill_score = min(70.0, (len(matched) / target_match_denominator) * 70.0) if user_skills else 35.0

    title_low = (title or "").lower()
    has_dotnet_in_title = any(k in title_low for k in (".net", "asp.net", "dotnet", "c#"))
    non_dev_title = any(
        bad in title_low
        for bad in (
            "qa ",
            " qa",
            "quality assurance",
            "tester",
            "automation test",
            "test engineer",
            "sdet",
            "manual test",
            "support engineer",
            "technical support",
            "intern",
            "scrum master",
            "product manager",
            "business analyst",
            "recruiter",
            "talent acquisition",
        )
    )
    unrelated_title = non_dev_title or any(
        bad in title_low
        for bad in (
            "data engineer",
            "salesforce",
            "sap ",
            "ios ",
            "android ",
            "php ",
            "wordpress",
            "hr ",
            "sales ",
            "python",
            "java ",
            "ruby",
            "rails",
            "react",
            "golang",
            "demo engineer",
            "solutions engineer",
            "perception engineer",
            "vehicle",
            "machine learning",
            "mlops",
            "flutter",
            "react native",
            "site reliability",
            "devops engineer",
        )
    )

    role_tokens = [
        tok for tok in re.split(r"[\s,/+-]+", target_role)
        if len(tok) > 1 and tok not in ("developer", "engineer", "software")
    ]
    is_dotnet_profile = any(k in target_role for k in (".net", "asp.net", "dotnet", "c#"))
    has_dotnet_anywhere = bool(
        re.search(r"(?:^|\W)(?:\.net|asp\.net|dotnet|c#|ef core|entity framework|blazor|dapper|linq)(?:\W|$)", haystack)
    )
    if has_dotnet_in_title:
        role_score = 35.0
        # Short job-portal cards (e.g. Indeed/WorkIndia) often omit skills in snippet;
        # a direct .NET title match is still a strong candidate.
        if len(matched) <= 2 and len(haystack.strip()) < 160:
            skill_score = max(skill_score, 40.0)
    elif has_dotnet_anywhere:
        role_score = 25.0
    elif role_tokens:
        role_hits = sum(1 for tok in role_tokens if tok in title_low or tok in haystack)
        role_score = min(30.0, (role_hits / max(1, min(len(role_tokens), 2))) * 30.0)
    elif any(k in title_low for k in ("developer", "engineer", "software", "backend", "full")):
        role_score = 20.0
    else:
        role_score = 10.0

    if unrelated_title and not has_dotnet_in_title:
        role_score = max(0.0, role_score - 25.0)
        skill_score = min(skill_score, 35.0)

    total = max(5, min(99, round(skill_score + role_score)))
    # QA / Testing / Support / Non-dev roles must never pass high-match threshold even when C# appears
    if non_dev_title:
        total = min(total, 38)
    # Prevent unrelated non-.NET roles (e.g. Rails/React/Staff Infra) from passing 60% just via JS/CI/CD/REST keywords
    if is_dotnet_profile and not has_dotnet_anywhere:
        total = min(total, 54)
    return total, matched, missing


def is_preferred_geo(location: str, title: str = "", description: str = "") -> bool:
    """Keep India (Noida/Gurgaon/NCR/Hybrid) + Remote globally (Gulf, Germany, UK, US, Vietnam) cleanly."""
    loc_title = f"{location or ''} {title or ''}".lower()
    full_low = f"{loc_title} {(description or '')[:1200]}".lower()

    india_markers = (
        "india", "noida", "gurgaon", "gurugram", "delhi", "ncr", "bengaluru",
        "bangalore", "pune", "hyderabad", "chennai", "mumbai", "kolkata", "chandigarh", "wfh",
    )
    if any(m in loc_title for m in india_markers):
        return True

    worldwide_markers = ("worldwide", "anywhere", "global", "remote worldwide", "remote anywhere", "work from anywhere")
    if any(m in full_low for m in worldwide_markers):
        return True

    # Reject unrelated countries or strictly locked foreign onsite/citizenship jobs
    blocked_locks = (
        "us only", "usa only", "u.s. only", "u.s. citizens", "us citizens",
        "us work authorization", "security clearance", "eu citizens only",
        "uk only", "uk residents", "germany only", "work permit", "canada only",
        "(latam)", "latam", "brazil", "mexico", "bulgaria", "poland", "programista",
        "romania", "serbia", "ukraine", "argentina", "australia only",
        "los angeles only", "new york only", "san francisco only",
    )
    if any(b in full_low for b in blocked_locks):
        return False

    # Unrelated country mentioned directly in location/title (e.g. "Canada", "New Orleans, LA, US")
    if any(c in loc_title for c in ("canada", "new orleans", "brooklyn, nyc", "texas", "california", "ontario", "toronto")):
        return False

    is_onsite = any(o in full_low for o in ("onsite", "on-site", "in-person", "in office"))
    focus_remote_regions = (
        "gulf", "uae", "dubai", "abu dhabi", "qatar", "saudi", "riyadh", "oman", "bahrain", "kuwait",
        "germany", "berlin", "munich", "hamburg", "frankfurt",
        "uk", "united kingdom", "london",
        "vietnam", "ho chi minh", "hanoi",
        "usa", "united states", ", us", "us remote", "remote (us",
    )
    if any(r in loc_title for r in focus_remote_regions):
        return (not is_onsite) and ("remote" in full_low)

    return not is_onsite


def geo_priority_tier(location: str = "", title: str = "", description: str = "") -> int:
    """Rank jobs cleanly by user preference: 0=Noida/Greater Noida, 1=Gurgaon/Delhi/NCR, 2=India, 3=Global Remote."""
    loc_title = f"{location or ''} {title or ''}".lower()
    if any(k in loc_title for k in ("noida", "greater noida", "sector 62", "sector 63", "sector 135", "sector 142", "sector 144", "nsez")):
        return 0
    if any(k in loc_title for k in ("gurgaon", "gurugram", "delhi", "ncr", "faridabad", "ghaziabad")):
        return 1
    if any(k in loc_title for k in ("india", "bengaluru", "bangalore", "hyderabad", "pune", "chennai", "mumbai", "kolkata", "chandigarh", "remote india")):
        return 2
    full_low = f"{loc_title} {(description or '')[:600]}".lower()
    if "india" in full_low:
        return 2
    return 3


def extract_hr_emails(text: str) -> list[str]:
    """Extract plausible recruiter/HR email addresses from a job description or social post."""
    if not text:
        return []
    # Normalize common human obfuscations like "hr [at] company [dot] com" or "jobs @ company.com"
    normalized = re.sub(r"\s*(?:\[at\]|\(at\)|\{at\}|@)\s*", "@", text, flags=re.IGNORECASE)
    normalized = re.sub(r"\s*(?:\[dot\]|\(dot\)|\{dot\})\s*", ".", normalized, flags=re.IGNORECASE)
    found: list[str] = []
    seen: set[str] = set()
    for match in EMAIL_RE.findall(normalized):
        email = match.strip().strip(".").lower()
        if "@" not in email:
            continue
        local, domain = email.split("@", 1)
        if not local or not domain or "." not in domain:
            continue
        if domain in IGNORED_EMAIL_DOMAINS:
            continue
        if any(domain.endswith(ext) for ext in IGNORED_EMAIL_EXTENSIONS):
            continue
        if any(local.startswith(prefix) for prefix in IGNORED_EMAIL_PREFIXES):
            continue
        if email not in seen:
            seen.add(email)
            found.append(email)
    return found


def extract_hr_phones(text: str) -> list[str]:
    """Extract plausible Indian/Gulf recruiter mobile numbers published in job postings."""
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for match in PHONE_RE.finditer(text):
        raw = match.group(0).strip()
        digits = re.sub(r"\D", "", raw)
        if len(digits) == 11 and digits.startswith("0") and digits[1] in "6789":
            digits = digits[1:]
        if len(digits) == 10 and digits[0] in "6789":
            formatted = f"+91 {digits}"
        elif len(digits) == 12 and digits.startswith("91") and digits[2] in "6789":
            formatted = f"+91 {digits[2:]}"
        elif digits.startswith("971") and 11 <= len(digits) <= 13:
            formatted = f"+{digits}"
        else:
            continue
        if formatted not in seen:
            seen.add(formatted)
            found.append(formatted)
    return found


def classify_linkedin_role(headline: str) -> str:
    """Categorize a LinkedIn contact based on their headline."""
    h = (headline or "").lower()
    if any(k in h for k in ("recruit", "talent", "hr", "human resource", "hiring specialist", "staffing")):
        return "recruiter"
    if any(k in h for k in ("founder", "ceo", "cto", "co-founder", "vp engineering", "head of")):
        return "founder"
    if any(k in h for k in ("manager", "lead", "director", "architect", "principal")):
        return "hiring_manager"
    return "engineer"


_PORTAL_PLACEHOLDER_COMPANIES = {
    "hirist",
    "hirist.tech",
    "nexthire",
    "apna",
    "apna jobs",
    "glassdoor",
    "glassdoor india",
    "linkedin",
    "linkedin post",
    "instagram",
    "instagram post / reel",
    "naukri",
    "naukri.com",
    "indeed",
    "indeed india",
    "shine",
    "shine.com",
    "foundit",
    "workindia",
    "cutshort",
    "instahyre",
    "your team",
    "hiring team",
}

_NOISY_TITLE_RE = re.compile(r"\s*(?:·\s*GitHub|\|\s*LinkedIn|•\s*Instagram.*|-\s*Hirist(?:\.tech)?|\|\s*Naukri.*)\s*$", re.IGNORECASE)


def _clean_company_label(company: str) -> str:
    """Return a clean employer name, or empty string if only a job-board placeholder."""
    clean = re.sub(r"\s+", " ", (company or "").strip().strip("-|:,"))
    if not clean or clean.lower() in _PORTAL_PLACEHOLDER_COMPANIES:
        return ""
    return clean


def _clean_role_title(role_title: str, fallback_role: str) -> str:
    """Clean noisy scraped page titles into a realistic job role title."""
    cleaned = _NOISY_TITLE_RE.sub("", (role_title or "").strip())
    cleaned = re.sub(r"\s*\((?:NextHire|Hirist\.tech|Apna Jobs|Glassdoor India|LinkedIn Post|Instagram Post / Reel)\)\s*$", "", cleaned, flags=re.IGNORECASE).strip()
    low = cleaned.lower()
    is_noisy = (
        not cleaned
        or len(cleaned) > 65
        or any(bad in low for bad in ("github", "login", "sign in", "403 error", "page isn't working", "platform ·", "bing", "duckduckgo"))
    )
    if is_noisy:
        return fallback_role
    return cleaned


def _format_competency_bullets(skills: list[str]) -> list[str]:
    """Group technical skills into crisp, human-readable bullets like Nishant's Sent emails."""
    clean_skills = [s.strip() for s in skills if s.strip()]
    if not clean_skills:
        return []
    if len(clean_skills) <= 5:
        return [f"  - Core Stack: {', '.join(clean_skills)}"]

    lang_fw, arch_db, cloud_ui = [], [], []
    for s in clean_skills:
        sl = s.lower()
        if any(k in sl for k in ("c#", ".net", "asp.net", "ef core", "entity framework", "dapper", "linq", "mvc", "winforms", "devexpress", "react", "node", "python", "java")):
            lang_fw.append(s)
        elif any(k in sl for k in ("api", "microservice", "sql", "postgres", "mysql", "mongo", "redis", "architecture")):
            arch_db.append(s)
        else:
            cloud_ui.append(s)

    bullets: list[str] = []
    if lang_fw:
        bullets.append(f"  - Languages & Frameworks: {', '.join(lang_fw[:6])}")
    if arch_db:
        bullets.append(f"  - Architecture & Databases: {', '.join(arch_db[:5])}")
    if cloud_ui:
        bullets.append(f"  - Cloud, DevOps & Frontend: {', '.join(cloud_ui[:6])}")
    if not bullets:
        bullets.append(f"  - Core Stack: {', '.join(clean_skills[:8])}")
    return bullets


def compose_human_email(
    profile: dict[str, Any],
    recipient_name: str,
    company: str,
    role_title: str,
    matched_skills: list[str] | None = None,
    job_context: str = "",
    use_ai: bool = True,
) -> tuple[str, str]:
    """Generate a natural, human-written job application email (Gemini AI when configured, template fallback)."""
    if use_ai:
        try:
            from .ai_brain import generate_ai_tailored_email

            ai_res = generate_ai_tailored_email(
                profile,
                recipient_name=recipient_name,
                company=company,
                role_title=role_title,
                job_context=job_context,
                matched_skills=matched_skills,
            )
            if ai_res:
                return ai_res
        except Exception:
            pass

    full_name = (profile.get("full_name") or "Candidate").strip()
    raw_target = (profile.get("target_role") or "Software Developer").strip()
    primary_role = re.split(r"\s*/\s*", raw_target)[0].strip() or "Software Developer"
    exp = (profile.get("experience_years") or "").strip()
    notice = (profile.get("notice_period") or "").strip()
    summary = (profile.get("resume_summary") or "").strip()
    sender_email = (profile.get("email") or "").strip()
    phone = (profile.get("phone") or "").strip()
    linkedin = (profile.get("linkedin_url") or "").strip()
    github = (profile.get("github_url") or "").strip()
    portfolio = (profile.get("portfolio_url") or "").strip()

    all_profile_skills = parse_skills(profile.get("tech_stack", ""))
    prioritized_skills = list(dict.fromkeys((matched_skills or []) + all_profile_skills))
    if not prioritized_skills:
        prioritized_skills = ["modern software development"]

    company_clean = _clean_company_label(company)
    target_opening = _clean_role_title(role_title, primary_role)

    first_name = recipient_name.strip().split()[0] if recipient_name.strip() else ""
    if first_name and first_name.lower() not in ("team", "hr", "hiring", "recruiter", "sir", "madam"):
        greeting = random.choice([f"Hi {first_name},", f"Hello {first_name},", f"Dear {first_name},"])
    elif company_clean:
        greeting = random.choice([f"Hi {company_clean} Team,", f"Dear {company_clean} Hiring Team,"])
    else:
        greeting = random.choice(["Hi Hiring Team,", "Dear Hiring Team,"])

    if company_clean:
        subjects = [
            f"Application for {target_opening} at {company_clean} — {full_name}",
            f"{target_opening} Role – {company_clean} | {full_name}",
            f"{target_opening} Application ({company_clean}) — {full_name}",
        ]
    else:
        subjects = [
            f"Application for {target_opening} Role — {full_name}",
            f"{target_opening} Application | {full_name}",
        ]
    subject = random.choice(subjects)

    ctx_clean = re.sub(
        r"^(?:Specifically,?\s*|I came across\s*|I saw\s*|I noticed\s*|I found\s*)",
        "",
        (job_context or "").strip(),
        flags=re.IGNORECASE,
    ).strip().rstrip(".")
    if company_clean and ctx_clean:
        openers = [
            f"I saw {ctx_clean} for the {target_opening} opening at {company_clean} and wanted to send my resume over directly.",
            f"I came across {ctx_clean} regarding the {target_opening} role at {company_clean}—my backend experience aligns closely with what your team is hiring for.",
        ]
        opener = random.choice(openers)
    elif company_clean:
        openers = [
            f"I'm reaching out regarding the {target_opening} opening at {company_clean} and wanted to share my profile directly.",
            f"I noticed {company_clean} is hiring for a {target_opening} and felt my production experience would be a strong fit for the team.",
        ]
        opener = random.choice(openers)
    elif ctx_clean:
        opener = f"I came across {ctx_clean} for a {target_opening} role and wanted to share my resume directly for consideration."
    else:
        opener = f"I'm reaching out regarding {target_opening} opportunities on your engineering team and wanted to share my resume directly."

    exp_clean = exp.rstrip("+").strip()
    exp_phrase = f" with {exp_clean}+ years of production experience" if exp_clean else ""
    has_exp_in_summary = bool(summary and re.search(r"\b\d+\+?\s*years?\b", summary, re.IGNORECASE))

    def _article(phrase: str) -> str:
        first_ch = (phrase or "").lstrip()[:1].lower()
        return "an" if first_ch in ("a", "e", "i", "o") else "a"

    if summary and has_exp_in_summary:
        pitch = (
            f"I'm {_article(summary)} {summary}"
            if summary.lower().startswith(("asp.net", ".net", "software", "full", "backend", "senior"))
            else f"As {_article(raw_target)} {raw_target}, {summary}"
        )
    elif summary:
        pitch = f"I'm {_article(raw_target)} {raw_target}{exp_phrase}, focused on clean architecture, reliable APIs, and database performance. {summary}"
    else:
        pitch = f"I'm {_article(raw_target)} {raw_target}{exp_phrase}, focused on building scalable backend services, clean APIs, and high-throughput SQL databases."

    body_lines = [greeting, "", opener, "", pitch]

    # Add crisp JD-aligned hook if matched skills are known and not redundant
    top_jd_skills = [s.strip() for s in (matched_skills or []) if s.strip()][:3]
    if top_jd_skills:
        body_lines.extend(["", f"My day-to-day backend delivery in {', '.join(top_jd_skills)} aligns closely with what you're looking for."])

    bullets = _format_competency_bullets(prioritized_skills)
    if bullets:
        body_lines.extend(["", "Key technical competencies:", ""])
        body_lines.extend(bullets)

    closings_cta = [
        "I've attached my resume for a quick look. Happy to connect for a brief call if this fits what your team is looking for.",
        "Please find my resume attached—I would be glad to share more details or hop on a quick call if there is a fit.",
    ]
    body_lines.extend(["", random.choice(closings_cta)])

    contact_lines = []
    if sender_email:
        contact_lines.append(f"  - Email: {sender_email}")
    if phone:
        contact_lines.append(f"  - Phone: {phone}")
    if notice:
        contact_lines.append(f"  - Notice Period: {notice}")
    if linkedin:
        contact_lines.append(f"  - LinkedIn: {linkedin}")
    if github:
        contact_lines.append(f"  - GitHub: {github}")
    if portfolio:
        contact_lines.append(f"  - Portfolio: {portfolio}")
    if contact_lines:
        body_lines.append("")
        body_lines.extend(contact_lines)

    signoff = random.choice(["Best regards,", "Warm regards,", "Thanks & regards,"])
    body_lines.extend(["", signoff, full_name])
    return subject, "\n".join(body_lines)


def compose_followup_email(
    profile: dict[str, Any],
    recipient_name: str,
    company: str,
    role_title: str,
    original_subject: str = "",
) -> tuple[str, str]:
    """Compose a polite, concise 4-day follow-up email referencing the initial application."""
    full_name = (profile.get("full_name") or "Nishant Upadhyay").strip()
    raw_target = (profile.get("target_role") or "ASP.NET Core Developer").split("/")[0].strip()
    notice = (profile.get("notice_period") or "Immediate / 15 Days").strip()
    exp = (profile.get("experience_years") or "4").strip().rstrip("+")
    company_clean = _clean_company_label(company)
    target_opening = _clean_role_title(role_title, raw_target)

    first_name = recipient_name.strip().split()[0] if recipient_name.strip() else ""
    if first_name and first_name.lower() not in ("team", "hr", "hiring", "recruiter", "sir", "madam"):
        greeting = f"Hi {first_name},"
    elif company_clean:
        greeting = f"Hi {company_clean} Team,"
    else:
        greeting = "Hi Hiring Team,"

    subj = f"Re: {original_subject.strip()}" if original_subject.strip() else f"Following up: {target_opening} Application — {full_name}"
    if subj.lower().startswith("re: re:"):
        subj = subj[4:]

    at_co = f" at {company_clean}" if company_clean else ""
    body = "\n".join([
        greeting,
        "",
        f"Hope you're having a good week. I'm following up briefly on my application for the {target_opening} role{at_co} sent a few days ago.",
        "",
        f"With {exp}+ years building production ASP.NET Core, C#, and SQL Server systems (notice period: {notice}), I'd appreciate a quick 10-minute chat if the position is still active. My resume is attached again for convenience.",
        "",
        "Best regards,",
        full_name,
    ])
    return subj, body


def compose_linkedin_outreach(
    profile: dict[str, Any],
    person_name: str,
    headline: str,
    company: str,
    role_category: str = "",
    is_existing_connection: bool = False,
) -> tuple[str, str]:
    """Generate a <=300 char connection note and a genuinely human LinkedIn message."""
    first_name = person_name.strip().split()[0] if person_name.strip() else "there"
    full_name = (profile.get("full_name") or "").strip()
    role = (profile.get("target_role") or "Software Developer").split("/")[0].strip()
    exp = (profile.get("experience_years") or "").strip()
    skills = ", ".join(parse_skills(profile.get("tech_stack", ""))[:4]) or "relevant technologies"
    company_clean = _clean_company_label(company)
    at_company = f"at {company_clean}" if company_clean else "on your team"
    company_Possessive = f"{company_clean}'s" if company_clean else "your team's"
    category = role_category or classify_linkedin_role(headline)

    exp_bit = f" ({exp}+ yrs exp)" if exp else ""
    role_article = "an" if role[:1].lower() in ("a", "e", "i", "o") else "a"

    if is_existing_connection:
        note = (
            f"Hi {first_name}, glad we're connected! I'm {role_article} {role}{exp_bit} ({skills}) "
            f"exploring new roles {at_company}—would love to hear if your team is hiring."
        )
        if len(note) > 295:
            note = note[:292].rstrip() + "..."
        msg = (
            f"Hi {first_name},\n\n"
            f"Good to be connected here! I'm currently exploring {role} roles{exp_bit} "
            f"working with {skills}.\n\n"
            f"I wanted to ask directly—do you know of any open vacancies or referral opportunities "
            f"{at_company} right now? Happy to send over my resume if anything aligns.\n\n"
            f"Thanks,\n{full_name or 'Best regards'}"
        )
        return note, msg

    if category == "recruiter":
        note_options = [
            f"Hi {first_name}, I'm {role_article} {role}{exp_bit} ({skills}). Noticed you hire {at_company}—would love to connect and keep in touch on matching backend/.NET openings.",
            f"Hi {first_name}, working with {skills} as {role_article} {role}{exp_bit}. Would be great to connect regarding upcoming {role} roles {at_company}.",
        ]
        msg = (
            f"Hi {first_name},\n\n"
            f"I'm exploring {role} opportunities{exp_bit} with hands-on production work across {skills}.\n\n"
            f"Since you recruit {at_company}, are there any current or upcoming openings for this stack? "
            f"Happy to share my resume right away if there is a match.\n\n"
            f"Best,\n{full_name or 'Thanks'}"
        )
    elif category in ("hiring_manager", "founder"):
        note_options = [
            f"Hi {first_name}, following {company_Possessive} engineering work. I'm {role_article} {role}{exp_bit} ({skills})—would love to connect and learn about team openings.",
            f"Hi {first_name}, I'm {role_article} {role}{exp_bit} working with {skills}. Exploring backend roles {at_company} and would appreciate connecting.",
        ]
        msg = (
            f"Hi {first_name},\n\n"
            f"I've been following {company_Possessive} work and wanted to reach out directly. "
            f"I have {exp + '+ years of ' if exp else ''}experience as {role_article} {role}, mainly across {skills}.\n\n"
            f"Are you currently hiring for your engineering team or open to a quick chat/referral if a role fits?\n\n"
            f"Thanks,\n{full_name or 'Best'}"
        )
    else:
        note_options = [
            f"Hi {first_name}, fellow dev here ({skills}). Exploring {role} roles {at_company}—would love to connect and learn about team openings!",
            f"Hi {first_name}, I'm {role_article} {role}{exp_bit} working with {skills}. Would love to connect and ask if {company_Possessive} team has any open referrals.",
        ]
        msg = (
            f"Hi {first_name},\n\n"
            f"Fellow developer here—I'm {role_article} {role}{exp_bit} working primarily with {skills}.\n\n"
            f"Wanted to check if there are any open {role} vacancies or referral opportunities {at_company} right now. "
            f"Happy to share my resume if anything is open!\n\n"
            f"Thanks,\n{full_name or 'Cheers'}"
        )

    note = random.choice(note_options)
    if len(note) > 295:
        note = note[:292].rstrip() + "..."
    return note, msg


def compose_it_park_referral_message(
    profile: dict[str, Any],
    company: str,
    sector: str,
    contact_name: str = "",
    role_title: str = ".NET / ASP.NET Core Developer",
    use_ai: bool = True,
) -> str:
    """Generate a distinct, non-generic IT Park referral / hiring-team outreach note."""
    if use_ai:
        try:
            from .ai_brain import generate_ai_referral_note

            ai_msg = generate_ai_referral_note(
                profile,
                company=company,
                sector=sector,
                contact_name=contact_name,
                role_title=role_title,
            )
            if ai_msg:
                return ai_msg
        except Exception:
            pass

    full_name = (profile.get("full_name") or "Nishant Upadhyay").strip()
    exp = (profile.get("experience_years") or "4").strip().rstrip("+")
    notice = (profile.get("notice_period") or "").strip()
    notice_note = f" ({notice})" if notice else ""
    greeting = f"Hi {contact_name.strip().split()[0]}," if contact_name.strip() else f"Hi {company} Team,"
    sec = (sector or "Noida IT Park").strip()

    templates = [
        (
            f"{greeting}\n\n"
            f"I live close by in Greater Noida and am targeting {role_title} teams around {sec} ({company}). "
            f"Across {exp}+ years at Tenet Health Edutech and FASPI Enterprises, I have built 15+ ASP.NET Core 8 REST APIs, "
            f"cut SQL Server 2022 query latency by 60% on Cliniminds LMS (1,000+ users), and handled WinForms/DevExpress ERP modules.\n\n"
            f"Would you know if your {sec} team has an active .NET opening or employee referral slot right now{notice_note}? "
            f"Happy to share my resume cleanly.\n\nBest,\n{full_name}"
        ),
        (
            f"{greeting}\n\n"
            f"Reaching out directly to engineers and hiring leads in {sec} ({company}). I bring {exp}+ years of hands-on "
            f"production experience in C#, .NET 8, ASP.NET Core Web API, EF Core/Dapper, SQL Server optimization, and Azure DevOps CI/CD.\n\n"
            f"If your {company} squad in {sec} is hiring backend .NET developers{notice_note}, could I request a quick referral or screening pointer? "
            f"Appreciate your time.\n\nRegards,\n{full_name}"
        ),
        (
            f"{greeting}\n\n"
            f"Seeing {company}'s engineering presence in {sec}, I wanted to connect as a local Greater Noida .NET Engineer ({exp}+ yrs). "
            f"My recent work spans 8 ASP.NET Core microservices (Redis caching, 5,000+ daily requests), SQL Server performance tuning, "
            f"and enterprise ERP reporting systems.\n\n"
            f"Are there any open .NET / C# positions at {company} ({sec}) where a referral could help{notice_note}?\n\nThanks,\n{full_name}"
        ),
    ]
    idx = sum(ord(ch) for ch in f"{company}{sec}") % len(templates)
    return templates[idx]
