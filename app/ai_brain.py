"""Gemini-powered AI Brain for custom JD-tailored emails, referral notes, and form screening Q&A."""

from __future__ import annotations

import json
import os
import re
from typing import Any

import requests

DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"


def resolve_gemini_api_key(profile: dict[str, Any] | None = None) -> str:
    """Return configured Gemini API key from profile or environment, or empty string if absent."""
    prof_key = str((profile or {}).get("gemini_api_key") or "").strip()
    if prof_key:
        return prof_key
    return (os.environ.get("GEMINI_API_KEY") or "").strip()


def _call_gemini(prompt: str, api_key: str, timeout: int = 18) -> str:
    """Invoke Google Gemini REST API cleanly; return plain response text or '' on any failure."""
    if not api_key or not prompt:
        return ""
    model = (os.environ.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip()
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    try:
        resp = requests.post(
            endpoint,
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
            json={
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.45, "maxOutputTokens": 650},
            },
            timeout=timeout,
        )
        if resp.status_code != 200:
            return ""
        payload = resp.json()
        candidates = payload.get("candidates") or []
        if not candidates:
            return ""
        parts = ((candidates[0].get("content") or {}).get("parts")) or []
        return "".join(str(p.get("text") or "") for p in parts).strip()
    except Exception:
        return ""


def _extract_json_object(raw: str) -> dict[str, Any] | None:
    """Parse strict or fenced JSON object from model output safely."""
    if not raw:
        return None
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE).strip()
    try:
        obj = json.loads(cleaned)
        return obj if isinstance(obj, dict) else None
    except Exception:
        m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if m:
            try:
                obj = json.loads(m.group(0))
                return obj if isinstance(obj, dict) else None
            except Exception:
                return None
    return None


def _profile_fact_block(profile: dict[str, Any]) -> str:
    """Summarize verified candidate profile facts so AI never invents claims."""
    return "\n".join(
        [
            f"- Name: {(profile.get('full_name') or 'Nishant Upadhyay').strip()}",
            f"- Target Role: {(profile.get('target_role') or 'ASP.NET Core Developer / .NET Software Engineer').strip()}",
            f"- Experience: {(profile.get('experience_years') or '4').strip()} years",
            f"- Tech Stack: {(profile.get('tech_stack') or 'C#, ASP.NET Core 8, .NET 8, SQL Server 2022, EF Core, Azure').strip()}",
            f"- Notice Period: {(profile.get('notice_period') or '').strip()}",
            f"- Current CTC: {(profile.get('current_ctc') or '').strip()} | Expected CTC: {(profile.get('expected_ctc') or '').strip()}",
            f"- Preferred Locations: {(profile.get('preferred_locations') or 'Greater Noida, Noida, Delhi-NCR, Remote').strip()}",
            f"- Summary & Real Projects: {(profile.get('resume_summary') or '').strip()}",
            f"- Phone: {(profile.get('phone') or '').strip()} | Email: {(profile.get('email') or '').strip()}",
            f"- LinkedIn: {(profile.get('linkedin_url') or '').strip()} | GitHub: {(profile.get('github_url') or '').strip()}",
        ]
    )


def generate_ai_tailored_email(
    profile: dict[str, Any],
    recipient_name: str = "",
    company: str = "",
    role_title: str = "",
    job_context: str = "",
    matched_skills: list[str] | None = None,
) -> tuple[str, str] | None:
    """Craft a unique, humanized, role-specific email via Gemini AI strictly from verified profile facts."""
    api_key = resolve_gemini_api_key(profile)
    if not api_key:
        return None

    facts = _profile_fact_block(profile)
    matched_str = ", ".join(matched_skills or [])
    prompt = f"""You write concise, sincere, non-robotic job application emails on behalf of a software engineer.
STRICT TRUTH RULES:
1. Use ONLY facts present in the Candidate Facts below. NEVER invent employers, degrees, certifications, salary figures, or projects not listed.
2. Sound like a genuine human developer (warm, direct, crisp 120-180 words), avoiding buzzwords ("thrilled", "synergy", "rockstar", "esteemed organization").
3. Tailor the pitch specifically to the Role, Company, and Job Context below (for example: ERP/SQL focus if ERP role; REST API/Microservices/Cloud focus if backend role; include AI projects ONLY if relevant to the role/context).
4. Include clean contact lines at the end (Email, Phone, Notice Period if set, LinkedIn, GitHub).

Candidate Facts:
{facts}

Target Details:
- Recipient Name: {recipient_name or 'Hiring Team'}
- Company: {company or 'Engineering Team'}
- Role Title: {role_title or profile.get('target_role', '.NET Developer')}
- Matched Skills: {matched_str or 'N/A'}
- Job Context / JD Snippet: {(job_context or '')[:900]}

Return STRICT JSON only with keys "subject" and "body" (no markdown fences):
{{"subject": "...", "body": "..."}}"""

    raw = _call_gemini(prompt, api_key)
    obj = _extract_json_object(raw)
    if not obj:
        return None
    subj = str(obj.get("subject") or "").strip()
    body = str(obj.get("body") or "").strip()
    if len(subj) < 6 or len(body) < 80:
        return None
    return subj[:180], body


def answer_custom_form_question_ai(
    question_text: str,
    profile: dict[str, Any],
    job_context: str = "",
) -> str:
    """Answer an unfamiliar screening form question strictly from verified profile facts, or '' if unsure."""
    api_key = resolve_gemini_api_key(profile)
    q = (question_text or "").strip()
    if not api_key or not q:
        return ""

    facts = _profile_fact_block(profile)
    prompt = f"""You answer job application screening questions accurately using ONLY the Candidate Facts below.
RULES:
1. NEVER lie or fabricate experience, years, degrees, visas, background checks, or skills missing from Candidate Facts.
2. If the question asks something NOT covered or uncertain, reply EXACTLY: SKIP
3. If the question expects a numeric answer (years, days, CTC in LPA), reply with ONLY the clean number (no words).
4. Otherwise reply concisely in 1 short sentence or Yes/No as appropriate.

Candidate Facts:
{facts}

Job Context: {(job_context or '')[:350]}
Question: {q}

Answer:"""

    ans = _call_gemini(prompt, api_key, timeout=12)
    cleaned = ans.strip().strip('"').strip("'")
    if not cleaned or cleaned.upper().startswith("SKIP") or "not provided" in cleaned.lower() or "cannot confirm" in cleaned.lower():
        return ""
    return cleaned[:240]


def generate_ai_referral_note(
    profile: dict[str, Any],
    company: str,
    sector: str,
    contact_name: str = "",
    role_title: str = ".NET / ASP.NET Core Developer",
) -> str | None:
    """Generate a bespoke Noida IT Park referral outreach message via Gemini AI, or None to fallback."""
    api_key = resolve_gemini_api_key(profile)
    if not api_key:
        return None

    facts = _profile_fact_block(profile)
    prompt = f"""Write a short, respectful, natural referral outreach message (max 95 words) to a team lead / engineer at {company} located in {sector}, Noida for a {role_title} opening.
Recipient: {contact_name or f'{company} Team'}
Use ONLY verified Candidate Facts below (never invent claims):
{facts}

Return plain message text only (no subject line, no quotes)."""

    msg = _call_gemini(prompt, api_key, timeout=14)
    return msg.strip() if len(msg.strip()) >= 50 else None
