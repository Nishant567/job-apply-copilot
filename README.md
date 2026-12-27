---
title: Daily Job Apply Studio
emoji: 💼
colorFrom: indigo
colorTo: cyan
sdk: docker
app_port: 7860
pinned: false
---

# Daily Job Apply Studio

A human-paced job application and outreach dashboard for **Gmail**, **Naukri / Company Career Sites**, and **LinkedIn**.

## How to Launch
Double-click `Start Job Copilot.bat` or run:
```powershell
python run.py
```
Then open `http://127.0.0.1:8765` in your browser.

## Daily Workflow
1. **Profile & Resume tab**: Fill your Name, Gmail, Target Role, Tech Stack, Experience, Notice Period, CTC, Locations, and upload your Resume PDF.
2. **Open Browser & Log In**: Opens a persistent Chrome window so you sign into Naukri and LinkedIn once.
3. **Gmail Apply**: Add HR/recruiter emails or collect them from job descriptions, review personalized emails, and run the approved queue. Daily sends stop one below the configured cap (for a cap of 10, the target is 9), paced 35–85 seconds apart.
4. **Naukri & Company Sites**: Search matching jobs scored against your tech stack. External forms are filled from saved profile data and submitted when required fields validate; unknown required questions, login, OTP, or CAPTCHA pause for your input.
5. **LinkedIn Outreach**: Discover recruiters, hiring managers, and engineering leads, customize their referral/vacancy message, and send up to one below the configured daily cap with human delays.
