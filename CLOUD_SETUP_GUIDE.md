# 100% Free Laptop-OFF Cloud Setup (Step-by-Step for Next Week)

Your resume (`data/resumes/Nishant_Upadhyay_Resume.pdf`) and full profile are already saved inside this folder!

## Step 1: Export Your Logged-In Browser Session (Before Leaving Your Laptop)
1. Open `http://127.0.0.1:8765` on your laptop right now.
2. Go to **Profile & Resume** -> click **Log In to Top Portals** (signs into Naukri, LinkedIn, Indeed, WorkIndia, Hirist, Shine, Foundit, NaukriGulf).
3. After signing in, click **Resume** on the dashboard, then click **Export Cloud Session** (it copies your `CLOUD_SESSION_B64` token to clipboard!).

## Step 2: Create Gmail 16-Digit App Password (2 Minutes)
1. Open Google Account (`myaccount.google.com/apppasswords`).
2. Create an App Password named `Job Copilot` and copy the 16 characters.

## Step 3: Upload to Free GitHub Actions (Runs Automatically at 10:00 AM IST Every Day!)
1. Create a **Private Repository** on `github.com` and upload this folder (`C:\Users\nisha\.gemini\antigravity\scratch\job-apply-copilot`).
2. In your GitHub Repo -> **Settings -> Secrets and variables -> Actions -> New repository secret**, add:
   - `GMAIL_USER` = your Gmail (`nishantupadhyay567@gmail.com` or `nishantupadhya567@gmail.com`)
   - `GMAIL_APP_PASSWORD` = your 16-character App Password
   - `CLOUD_SESSION_B64` = the session string copied in Step 1 (lets GitHub run Naukri, WorkIndia, Indeed, Hirist & LinkedIn without your laptop!)
3. Done! Even with your laptop completely off next week:
   - Every morning at **10:00 AM IST**, GitHub automatically scans jobs, extracts HR emails, sends up to **10 personalized Gmail applications with your Resume PDF**, messages your LinkedIn connections/followers, and mails you a **Daily Summary Report**!
   - From the **GitHub mobile app**, you can also tap **Actions -> Daily 24x7 Job Apply Runner -> Run workflow** anytime!

## Step 4 (Optional): Live Mobile Dashboard on Hugging Face Spaces (Free, Zero Card)
1. On `huggingface.co`, create a **New Space -> Docker (Blank) -> Private**.
2. Upload this same folder (`Dockerfile` is ready).
3. In Space **Settings -> Variables and secrets**, set `COPILOT_ACCESS_PIN` (e.g. `4829`) + `GMAIL_USER` + `GMAIL_APP_PASSWORD` so you can open & control your dashboard from your phone browser anywhere!
