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
)


def parse_skills(raw: str) -> list[str]:
    """Split comma/newline/pipe separated skills into a clean unique list."""
    if not raw:
        return []
    parts = re.split(r"[,;\n|/]+", raw)
    seen: set[str] = set()
    result: list[str] = []
    for part in parts:
        cleaned = part.strip()
        low = cleaned.lower()
        if cleaned and low not in seen:
            seen.add(low)
            result.append(cleaned)
    return result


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
        s_low = skill.lower()
        # Match whole token when short (e.g., Go, C, R, AI) to avoid false hits
        if len(s_low) <= 3 and s_low.isalnum():
            pattern = rf"(?<![a-z0-9]){re.escape(s_low)}(?![a-z0-9])"
            is_match = bool(re.search(pattern, haystack))
        else:
            is_match = s_low in haystack
        if is_match:
            matched.append(skill)
        else:
            missing.append(skill)

    # Reward matching core skills without penalizing users who list 15-25 skills
    target_match_denominator = min(len(user_skills), 5) if user_skills else 1
    skill_score = min(70.0, (len(matched) / target_match_denominator) * 70.0) if user_skills else 35.0

    title_low = (title or "").lower()
    has_dotnet_in_title = any(k in title_low for k in (".net", "asp.net", "dotnet", "c#"))
    unrelated_title = any(
        bad in title_low
        for bad in ("qa ", "quality assurance", "tester", "data engineer", "salesforce", "sap ", "ios ", "android ", "php ", "wordpress", "hr ", "sales ")
    )

    role_tokens = [
        tok for tok in re.split(r"[\s,/+-]+", target_role)
        if len(tok) > 1 and tok not in ("developer", "engineer", "software")
    ]
    if has_dotnet_in_title:
        role_score = 35.0
        # Short job-portal cards (e.g. Indeed/WorkIndia) often omit skills in snippet;
        # a direct .NET title match is still a strong candidate.
        if len(matched) == 0 and len(haystack.strip()) < 160:
            skill_score = 40.0
    elif any(k in haystack for k in (".net", "asp.net", "dotnet", "c#")):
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
    return total, matched, missing


def extract_hr_emails(text: str) -> list[str]:
    """Extract plausible recruiter/HR email addresses from a job description or social post."""
    if not text:
        return []
    # Normalize common human obfuscations like "hr [at] company [dot] com"
    normalized = re.sub(r"\s*(?:\[at\]|\(at\)|\{at\})\s*", "@", text, flags=re.IGNORECASE)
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


def compose_human_email(
    profile: dict[str, Any],
    recipient_name: str,
    company: str,
    role_title: str,
    matched_skills: list[str] | None = None,
    job_context: str = "",
) -> tuple[str, str]:
    """Generate a natural, human-sounding job application email (subject, body)."""
    full_name = (profile.get("full_name") or "Candidate").strip()
    role = (role_title or profile.get("target_role") or "Software Developer").strip()
    exp = (profile.get("experience_years") or "").strip()
    stack_list = matched_skills or parse_skills(profile.get("tech_stack", ""))[:5]
    stack_text = ", ".join(stack_list[:5]) if stack_list else "modern full-stack development"
    notice = (profile.get("notice_period") or "").strip()
    summary = (profile.get("resume_summary") or "").strip()
    phone = (profile.get("phone") or "").strip()
    linkedin = (profile.get("linkedin_url") or "").strip()
    github = (profile.get("github_url") or "").strip()
    portfolio = (profile.get("portfolio_url") or "").strip()

    first_name = recipient_name.strip().split()[0] if recipient_name.strip() else ""
    company_clean = company.strip() or "your team"

    greetings = [
        f"Hi {first_name}," if first_name else f"Hello {company_clean} Hiring Team,",
        f"Hi {first_name}," if first_name else "Hi there,",
        f"Dear {first_name}," if first_name else f"Hello Hiring Team at {company_clean},",
    ]
    greeting = random.choice(greetings)

    exp_phrase = f" with {exp} years of hands-on experience" if exp else ""
    subjects = [
        f"Application for {role} at {company_clean} — {full_name}",
        f"{role} Opportunity at {company_clean} | {full_name}",
        f"{role} at {company_clean} — {full_name} ({stack_list[0] if stack_list else 'Tech'})",
    ]
    subject = random.choice(subjects)

    openers = [
        f"I hope you're having a good week. I noticed {company_clean} is looking for a {role}, and I wanted to reach out directly.",
        f"I came across the {role} opening at {company_clean} and felt my background aligns closely with what your team is building.",
        f"Hope this note finds you well. I am actively exploring {role} opportunities and would love to be considered at {company_clean}.",
    ]
    opener = random.choice(openers)

    body_lines = [greeting, "", opener, ""]

    core_pitch = f"I work as a {role}{exp_phrase}, focusing primarily on {stack_text}."
    if summary:
        core_pitch += f" {summary}"
    body_lines.append(core_pitch)

    if job_context.strip():
        body_lines.extend(["", f"Specifically, {job_context.strip()}"])

    availability_parts = []
    if notice:
        availability_parts.append(f"Notice period: {notice}")
    if phone:
        availability_parts.append(f"Phone: {phone}")

    body_lines.extend(["", "I have attached my resume for your review. Would you be open to a quick chat if there is a fit?"])

    if availability_parts:
        body_lines.extend(["", " | ".join(availability_parts)])

    links = [lbl for lbl in (
        f"LinkedIn: {linkedin}" if linkedin else "",
        f"GitHub: {github}" if github else "",
        f"Portfolio: {portfolio}" if portfolio else "",
    ) if lbl]
    if links:
        body_lines.append(" | ".join(links))

    closings = ["Best regards,", "Warm regards,", "Thanks & regards,"]
    body_lines.extend(["", random.choice(closings), full_name])

    return subject, "\n".join(body_lines)


def compose_linkedin_outreach(
    profile: dict[str, Any],
    person_name: str,
    headline: str,
    company: str,
    role_category: str = "",
    is_existing_connection: bool = False,
) -> tuple[str, str]:
    """Generate a <=300 char connection note and a personalized LinkedIn message."""
    first_name = person_name.strip().split()[0] if person_name.strip() else "there"
    full_name = (profile.get("full_name") or "").strip()
    role = (profile.get("target_role") or "Software Developer").strip()
    exp = (profile.get("experience_years") or "").strip()
    skills = ", ".join(parse_skills(profile.get("tech_stack", ""))[:4]) or "relevant technologies"
    company_clean = company.strip() or "your organization"
    category = role_category or classify_linkedin_role(headline)

    exp_bit = f" ({exp} yrs exp)" if exp else ""

    if is_existing_connection:
        note = (
            f"Hi {first_name}, thanks for being connected! I'm a {role}{exp_bit} ({skills}) "
            f"exploring opportunities at {company_clean}—would love to connect on any openings."
        )
        if len(note) > 295:
            note = note[:292].rstrip() + "..."
        msg = (
            f"Hi {first_name},\n\n"
            f"Hope you're doing well! Glad we're connected here on LinkedIn.\n\n"
            f"I'm currently exploring {role} opportunities{exp_bit} with hands-on experience in {skills}. "
            f"Since you're at {company_clean}, I wanted to ask personally—are there any open vacancies or referral "
            f"opportunities in your team right now? Happy to share my resume right away.\n\n"
            f"Thanks so much,\n{full_name or 'Best regards'}"
        )
        return note, msg

    if category == "recruiter":
        note_options = [
            f"Hi {first_name}, I'm a {role}{exp_bit} working with {skills}. Saw you hire at {company_clean}—would love to connect and check if there are any matching openings!",
            f"Hello {first_name}, hope you're doing well! I work on {skills} as a {role}{exp_bit}. Would be great to connect regarding any open {role} roles at {company_clean}.",
        ]
        msg = (
            f"Hi {first_name},\n\n"
            f"Hope your week is going well! I'm reaching out because I'm exploring {role} opportunities{exp_bit} "
            f"with strong experience in {skills}.\n\n"
            f"I noticed you recruit for {company_clean}—are there any current vacancies or upcoming hiring for this stack? "
            f"Happy to share my resume right away if there's a match.\n\n"
            f"Thanks,\n{full_name or 'Best regards'}"
        )
    elif category in ("hiring_manager", "founder"):
        note_options = [
            f"Hi {first_name}, really admire what your team is building at {company_clean}. I'm a {role}{exp_bit} ({skills}) and would love to connect & ask about team openings.",
            f"Hello {first_name}, I'm a {role} working with {skills}. Exploring opportunities at {company_clean}—would appreciate connecting and learning if your team is hiring!",
        ]
        msg = (
            f"Hi {first_name},\n\n"
            f"I've been following {company_clean}'s work and wanted to connect directly. I have {exp + ' years of ' if exp else ''}"
            f"experience as a {role}, primarily working with {skills}.\n\n"
            f"Are you currently hiring or open to considering someone with this background for your engineering team? "
            f"I'd really appreciate any guidance or a quick referral if a role fits.\n\n"
            f"Best,\n{full_name or 'Thanks'}"
        )
    else:
        note_options = [
            f"Hi {first_name}, saw you're at {company_clean}! I'm a {role}{exp_bit} working with {skills}. Would love to connect and ask if your team has any open referrals.",
            f"Hello {first_name}, fellow dev here ({skills}). Looking at {role} openings at {company_clean}—would love to connect and learn about team vacancies!",
        ]
        msg = (
            f"Hi {first_name},\n\n"
            f"Hope you're doing great! I noticed you're working at {company_clean}. I'm a {role}{exp_bit} "
            f"with hands-on experience in {skills}.\n\n"
            f"If your team has any open vacancies or referral opportunities right now, I'd be grateful if you could point me in the right direction or share a referral.\n\n"
            f"Cheers,\n{full_name or 'Thanks'}"
        )

    note = random.choice(note_options)
    if len(note) > 295:
        note = note[:292].rstrip() + "..."
    return note, msg
