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
3. **Gmail Apply (10/Day)**: Add HR/Recruiter emails or auto-collect them from job descriptions, review personalized emails, and click **Send Today's 10 Gmail Applies** (paced 35–85 seconds apart).
4. **Naukri & Company Sites**: Search matching jobs scored against your tech stack, and apply at a human pace (auto-filling common fields on external career sites and pausing cleanly whenever login, OTP, or CAPTCHA needs your input).
5. **LinkedIn Top 10 People**: Discover top recruiters, hiring managers, and engineering leads, customize their unique referral/vacancy message, and send up to 10/day with human delays.
