# Everything I need from you — answer once, then it runs unattended

Answer inline (`3: 30`) or edit the value after each `=`. Anything you skip, I
use the stated default and record that you skipped it. I will not guess these:
every one of them has been refused or rejected by a live form already.

## 1. Facts the forms ask for and I refuse to invent

1. `notice_period_days =` **15 or 30?** (You said "15 or 30" — a form wants one number. Wrong answer here is a failed background check.)
2. `current_ctc_fixed_plus_variable =` 14.5 LPA — is that **fixed**, or fixed+variable? Split if split (e.g. `12.0 fixed + 2.5 variable`).
3. `expected_ctc =` 16 LPA — **fixed**, or total CTC? Acceptable range if a form demands a range.
4. `graduation_month =` CV says **Aug 2026**, but you are employed full-time at Philips since **Jun 2026**. Which is right, and are you "currently a student" for form purposes? (I currently send `Yes`.)
5. `github_username =` CV links **github.com/tejasabhuday**; your brief said **TejasAbhuday12**. Both exist. Which is on applications?
6. `linkedin_url =` `linkedin.com/in/tejas-abhuday-pandey-77100a250` — current?
7. `phone =` `+91 9654339771`, `email =` `tejasabhuday@gmail.com` — both correct for applications?
8. `preferred_location_order =` Bengaluru, Hyderabad, Delhi NCR, Pune, Mumbai, Chennai, Remote-India — right order? Any city to exclude?
9. `notice_negotiable =` if a job needs "immediate joiner", do I say **yes, 15 days** or skip the job?

## 2. Judgement calls I will not make for you

10. **Employer naming.** Résumé currently says **Philips** explicitly. Keep it, or "a medical-technology company"? (Naming it is stronger for ATS; your brief made Philips-internal detail confidential by default.)
11. **Experience figure sent to forms.** I set `total_experience_years = 2` from your **real dated work**: 0.5 yr full-time at Philips + 1.5 yr across Philips/Knit/GAOTek internships, all on the CV. Some forms mean *full-time only* — send **0.5** there, or **2**, or skip the field? Reply `full-time only = 0.5` / `full-time only = 2`.
12. **Service agreements.** Many India offers carry a 1–2 year bond/agreement. Accept, ask, or skip such jobs?
13. **Referral fields.** If a form asks "referred by an employee", I leave it blank. Confirm.
14. **Cover letters.** Auto-generated from evidenced achievements only. Attach when a field exists, or never?
15. **Maximum applications per day** for your safety: currently 25/run. India-ATS accounts get rate-limited; `25` or lower?

## 3. Access — the only thing that actually unlocks LinkedIn and Naukri

16. **One login, then never again.** Your Chrome session cannot be borrowed: the copied cookie jar holds 3,380 v10-encrypted rows and Chrome decrypts none of them in a second profile (verified: 0 cookies reach the browser, and the copy is wiped to 0 rows on exit). So:
    - Run `job-apply --assist-login naukri` and `--assist-login linkedin` **once** (~40 s each, you type the password, I never see or store it), after which every run is unattended and **headless**.
    - Reply `logins ready` when done, or say `skip boards` to stay on ATS-direct portals.
17. **Naukri specifics.** You say it needs no MFA and can apply directly — agreed, *once a session exists*. After login I run its apply flow headless. Also: apply to **Naukri Easy Apply only**, or every job whose apply button I can drive?
18. **Gmail monitoring (optional).** Recruiter-reply tracking needs `gmail.readonly` OAuth. Yes/no.

## 4. Things I will not do, whatever you answer

- Solve a CAPTCHA or MFA prompt. Doxel, Emergence and 6sense all showed real human-verification widgets; those stop that job, not the run.
- Invent or inflate a title, employer, skill, metric, or date. The 2.0 yrs above is a **counting** change to your existing dated CV, nothing more.
- Put Philips-internal names, endpoints, customer data or internal metrics on anything that leaves this machine.
- Claim a submission succeeded without reading a real confirmation page. Six earlier `applied` rows were false positives from exactly that — all retracted.
