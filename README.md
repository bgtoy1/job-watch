# Job watch

Checks target companies' own job boards every 3 hours and records matching roles.

- `watchlist.json`: companies to check and the title, level, location and pay filters
- `fetch_jobs.py`: the checker (Python standard library only)
- `.github/workflows/check-jobs.yml`: runs the checker every 3 hours, and right after `fetch_jobs.py`, `watchlist.json` or the probe files change
- `probe.py` + `probe_targets.json`: one-off discovery for companies whose job system isn't known yet. Runs after the checker only when `probe_targets.json` changes; results in `reports/probe.md` and `data/probe.json`

Trial readers: companies marked `"trial": true` in `watchlist.json` use new readers. Each run reports what they found (section "Trial readers" in `reports/latest.md`, with sample postings in `data/company_status.json`) but doesn't log their roles until the flag is removed.

Closing rule (2026-11-17): a role is logged as closed only after it is missing from two successful runs in a row (`close_after_misses` in `watchlist.json`), and a run that reads far fewer postings than the last one (under 60%) doesn't count. Search-based readers sometimes return a partial list; Paramount's Finance Leadership Development Program was wrongly logged as closed this way. Tracking parameters (`utm_…`, `feedId`) are stripped from job URLs so a posting keeps the same key. Companies removed from the watchlist have their open roles marked `untracked` rather than closed.

Venture portfolio boards (2026-11-17): `getro` reads venture firms' portfolio job boards (a16z, Upfront Ventures). Roles there belong to many companies, so each title carries the company name in parentheses, e.g. "Director, Business Operations (Luma AI)".

Extra controls in `watchlist.json` (2026-11-17): `filters.level_optional_companies` lists companies whose titles carry no level (Stripe), so the level word isn't required there; a company's `pinned` list holds posting IDs to follow whatever the filters say (Stripe 8155580).

Rate limits: on HTTP 429 or 503 the checker waits (the server's Retry-After, or 15–60 seconds) and retries up to three more times; Netflix and Microsoft requests are spaced 3 seconds apart.

Time budgets (2026-12-03): runs failed from Dec 1 when rate-limit waits (Microsoft, Netflix) pushed the checker past the workflow's 40-minute limit, which kills the run before anything is saved. Each company now has a time budget (`company_budget_seconds`, 300; Microsoft 720 and Netflix 480 via `budget_seconds`) and the whole run has one (`run_budget_minutes`, 32). When a budget runs out the reader stops, the run finishes and saves, and the company is reported as failed or "cut short"; companies cut short or skipped never close roles. Companies that were slow last run go last. The workflow limit is now 75 minutes as a backstop, the log prints one line per company with its time, and the save step rebases and retries the push. Test: `python3 test_budget.py`.

Workday retries and attempt log (2026-12-05): a Workday site refused with HTTP 429 keeps its place at the front of the rotation, so the next run (3 hours later, from a different GitHub machine) tries it again; after its second refusal in a row it goes to the back as usual (one quick retry, `WORKDAY_QUICK_RETRIES = 1`, since 2026-12-07; it was 2), and while the refusal streak lasts a site refused on a later turn goes straight to the back with no retry, so a site that is always refused can't crowd out the others. The first week's log showed refusals are per site (Adobe and Yahoo refused from every machine and time of day, while other wd5 sites read fine), and the extra retries had left Zillow, GoodRx and ServiceTitan unchecked for more than a day. Every Workday attempt is appended to `data/workday_log.jsonl`: run time, attempt time, company, Workday data center (`wd1`, `wd5`…), result (`ok`, `refused`, `failed`), seconds, postings read and the runner's public IP (looked up once per run at api.ipify.org; blank if that fails). After a week this shows whether refusals follow the time of day, the data center or the machine. Test: `python3 test_budget.py` (run 9).

Large companies and priorities (2026-12-08): companies marked `"tier": "large"` in `watchlist.json` must post a Director-or-above title (`filters.director_level`: Director, Head of, VP, General Manager, Chief of Staff). Principal, Lead and Senior Manager titles there are kept only at companies whose bands for those levels reach the target (`filters.sub_director_ok_companies`: Netflix, Snap, Airbnb, Atlassian, Google / YouTube, OpenAI) or when the posting's own pay reaches `target_pay_top` ($220K). Smaller companies stay on the list with `"priority": "low"`: they run after the others, so a run short on time skips them first, and on Workday they queue as if tried 24 hours later (`LOW_PRIORITY_DELAY_HOURS`), so the larger Workday sites are read about daily and the smaller ones (Cast & Crew, GoodRx, ServiceTitan, Workiva, IMAX) about every 2 days. Lionsgate added on trial (SuccessFactors at jobs.lionsgate.com; the reader now accepts job links with a site prefix such as `/Lionsgate/job/...`). The probe looks for the job systems of Intuit, Warner Music Group, Mattel, Roku, TikTok, Yum! Brands / Taco Bell, Autodesk, CAA, Expedia Group, Chipotle, Fanatics and Activision Blizzard. Tests: `python3 test_offline.py`, `python3 test_readers.py`, `python3 test_budget.py` (run 10).

Results after each run:

- `reports/latest.md`: new and closed roles since the last run, companies that failed, all open matches
- `data/open.json`: open matches, newest first
- `data/events.jsonl`: history of new and closed roles
- `data/company_status.json`: whether each company was checked successfully

Phone alerts: add a repository secret `NTFY_TOPIC` with your ntfy topic name.

Run it locally: `python3 fetch_jobs.py` (or `python3 fetch_jobs.py "Netflix" "Yahoo"` for specific companies).
Test without network: `python3 test_offline.py` and `python3 test_readers.py`.
