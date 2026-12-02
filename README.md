# jobwatch

Checks ~180 job sources every ~5 minutes and sends a push notification to your phone the first time a new
Seattle/Bellevue-area posting appears. Free to run on GitHub Actions. No dependencies beyond Python 3.11+.

## Setup (about 10 minutes)

1. **Phone app.** Install **ntfy** (iOS or Android). Pick a random, hard-to-guess topic name, for example:
   `python3 -c "import secrets; print('jobs-' + secrets.token_urlsafe(12))"`
   In the app, tap **+** and subscribe to that topic on the default server (ntfy.sh). Anyone who knows the topic
   name can read the alerts, so treat it like a password.
2. **GitHub repo.** Create a new repository and upload everything in this folder, including the hidden
   `.github/workflows/jobwatch.yml`. A **public** repo gets unlimited free Action minutes. A private repo has a
   monthly free-minute cap: if you use private, change the cron in `jobwatch.yml` to `*/30 * * * *` (check
   GitHub's current limits).
3. **Secret.** Repo → Settings → Secrets and variables → Actions → New repository secret →
   name `NTFY_TOPIC`, value = your topic. (Optional: `DISCORD_WEBHOOK_URL` for Discord alerts too.)
4. **First run.** Repo → Actions tab → enable workflows → *jobwatch* → *Run workflow*. Open the run log. The
   first run saves everything that is already open **without** sending alerts, then sends one "jobwatch is
   live" notification. Every open role is listed in `OPEN_JOBS.md` in the repo.
   `TRENDS.md` ranks the job types posted in the last 7 days against previous weeks, and every Monday
   around 8am Pacific you get one quiet "jobwatch weekly" notification with the top 5 (turn it off or move it with
   `weekly_summary*` under `[notify]` in `config.toml`).
5. **Check sources.** In the run log, look for lines starting `[source failed]`. Those sources have a wrong
   token or a changed API: fix or disable them in `config.toml` (`enabled = false`). To test from your own
   computer: `python jobwatch.py --check`.

From then on you get one notification per new matching job. Entry-level looking titles (🎓) are sent at higher
priority. Tap a notification to open the application page.

## Running it on your own computer instead

```
export NTFY_TOPIC=your-topic
python jobwatch.py --check          # test every source
python jobwatch.py --list           # print everything open now
python jobwatch.py --test-notify    # send a test alert
python jobwatch.py --loop 300       # check every 5 minutes, forever
```

## What it watches (~190 sources, every 5 minutes)

| Group | Sources | Why |
|---|---|---|
| Internship trackers (10) | SimplifyJobs Summer 2027 (incl. off-season terms), vanshb03, speedyapply (SWE + AI), jobright (SWE + Data), zapply, ApplyGuy, aprameyak, kevin-2023-code | Same idea as the new-grad trackers, for internships. Plus Google's "Intern & Apprentice" filter, Salesforce's Futureforce internship site, Amazon/Apple intern searches, and intern titles on every company board below. |
| New-grad trackers (12) | SimplifyJobs, vanshb03, speedyapply (SWE + AI), jobright (SWE + Data), zapply (SWE, Data, IT), ApplyGuy, aprameyak, kevin-2023-code | Hand-curated or scraped new-grad lists. The only route for employers with no public feed (**Meta, Microsoft, ByteDance, Uber**). kevin-2023-code includes **LinkedIn-sourced** postings. Whichever list adds a job first triggers the alert. |
| Startups | Y Combinator jobs board, Seattle (only roles marked "new grads ok" / "1+ years") | YC startups rarely appear in the trackers. |
| Big employers, direct | Amazon, Google ("Early career" filter), Apple, TikTok, Oracle, Atlassian, Netflix, Starbucks, DocuSign, JPMorgan Chase | Read live from the company's own site, so usually faster than the trackers. |
| Company job boards | ~125 Greenhouse / Lever / Ashby / SmartRecruiters / Rippling boards (Stripe, SpaceX, OpenAI, Anthropic, Snowflake, Databricks, Plaid, Nintendo, xAI, Superhuman, Rivet, Overland AI, MORSE, Stoke Space, ...) | Every board was checked to have Seattle-area openings. |
| Workday sites | T-Mobile, Boeing, Blue Origin, NVIDIA, Salesforce, Adobe, Expedia, Zillow, Nordstrom, F5, Remitly, Visa, Sonos, Snap, Cisco, CrowdStrike, Workday, HPE, Chewy, University of Washington, Seattle Children's | jobwatch finds each site's Seattle-area location filter automatically, so "3 Locations" postings aren't skipped. |
| Government | WA State, King County, City of Seattle, City of Bellevue, Snohomish County (governmentjobs.com), USAJOBS (optional, needs a free key) | Public-sector IT. Federal roles include Pathways Recent Graduates. |

Employers were found by mining Simplify's and open-jobs-data's Seattle postings, sniffing careers pages for their job-board
links, and testing each board, rather than guessing.

## Customising `config.toml`

* **Locations:** `cities` list. A city only matches if it isn't clearly in another state ("Kent, OH" and
  "Redmond, OR" are rejected).
* **Titles:** company job boards are filtered by `title_regex` / `exclude_title_regex` / `exclude_noncs_regex`
  (the defaults keep software/data/ML/QA/IT titles and drop senior, staff, lead, manager, "II" and above, and non-CS
  engineering such as mechanical, RF or battery roles). Titles that say new grad / early career / university grad /
  2027 are kept even if they contain a level word ("Software Engineer II, Early Career" is Google's new-grad level).
  Internships, co-ops and apprenticeships are **kept** and labelled 🏫: they alert as "🏫 Intern · Company: Title"
  (priority `intern_priority` under `[notify]`, default 4 = high) and get their own section at the bottom of
  `OPEN_JOBS.md`. Most want students who return to school afterwards, so check each posting's eligibility. PhD
  internships and postdocs are dropped (`exclude_phd_internships`). Set `exclude_internships = true` to drop all
  internships again. Simplify-format sources can set `skip_terms = ["Summer 2026"]` to ignore past terms. Any source can set its own
  `title_regex`. Set `entry_only = true` on a noisy source to alert only on entry-level titles.
* **Failure alerts:** a source that breaks (404, changed API) alerts after 6 failed runs in a row. Rate limits
  and timeouts usually clear up on their own, so they only alert if they last 24 hours (`transient_alert_hours`).
  Each source alerts at most once a week, and one run's failures arrive as a single notification. Workday sites
  share one rate limit, so each run checks a third of them, one at a time (`[rotate] workday = 3`).
* **Quieter alerts:** 🎓 titles arrive at high priority. Set `non_entry_priority = 2` under `[notify]` to make the
  plain "Software Engineer" alerts silent (they still reach the phone, without sound).
* **Add a company:** find its job board address.
  `boards.greenhouse.io/<token>` or `job-boards.greenhouse.io/<token>` → `type = "greenhouse"`;
  `jobs.lever.co/<token>` → `lever`; `jobs.ashbyhq.com/<token>` → `ashby`;
  `jobs.smartrecruiters.com/<token>` → `smartrecruiters`; `apply.workable.com/<token>` → `workable`;
  `<tenant>.wd<N>.myworkdayjobs.com/<site>` → `workday`; `governmentjobs.com/careers/<agency>` → `neogov`;
  `ats.rippling.com/<token>` → `rippling`. Eightfold (`type = "eightfold"`), Jibe (`jibe`) and Oracle sites need a
  `base` URL; copy the Starbucks / DocuSign / JPMorgan blocks. Any tracker that publishes a JSON list can be added with
  `type = "jsonfeed"` and field names (see the ApplyGuy and kevin-2027 blocks).
  Copy an existing block and change the values, then run `python jobwatch.py --check --only <name>`.
* Editing a source or the filters **re-seeds it silently** on the next run: jobs already open aren't alerted.

## Known limits (read this)

* The **tracker feeds** are updated by maintainers and scrapers, so they can lag the company's own page by hours.
  Direct sources (everything except the trackers) are checked live every run.
* **Meta and Microsoft** come only through the trackers. Meta has no public job feed. Microsoft's new careers site
  rate-limits scripts (`microsoft` source left disabled). For those two, also create the company's own job alert
  (metacareers.com, jobs.careers.microsoft.com → "Get job alerts").
* **Google** is read from its public results page and **Apple** from its search page. If either changes its page
  layout, the source fails and you get one "source failing" alert after 6 failed runs.
* **Not automatable** (login, no feed, or their terms forbid scripts): LinkedIn, Handshake, Indeed, Glassdoor,
  ZipRecruiter, Dice, Wellfound, Built In Seattle, hiring.cafe, WorkSource WA. Turn on their own alerts:
  * **LinkedIn**: search "software engineer", Seattle area, Experience = Entry level, Date posted = Past 24 hours →
    *Set alert*, frequency **Daily or instant**. Often the first place smaller companies post.
  * **Handshake**: saved search for Seattle full-time jobs, with alerts. Some employers recruit new grads only there.
  * **Built In Seattle** and **hiring.cafe**: create an email alert for entry-level engineering in Seattle.
  * **Microsoft** (careers.microsoft.com → job alerts) and **Meta** (metacareers.com → job alerts): their sites block
    scripts, so the trackers above are the only automatic route.
* **Checked and not worth adding**: Hacker News "Who is hiring" (almost no Seattle new-grad posts), The Muse API
  (shut down), Indeed RSS (shut down), paid job APIs (SerpApi, JSearch, Adzuna: lag a day behind the ATS boards
  polled here). Costco, Alaska Airlines, PACCAR, Expeditors, Valve, Redfin and Avalara have no public job feed.
* GitHub's scheduler often runs late, especially at busy hours (a "5 minute" schedule is often 10–20 minutes).
  For the fastest alerts, run `python jobwatch.py --loop 120` on a computer that stays on, **instead of** the
  GitHub workflow. Running both, each with its own state, sends every alert twice.
* GitHub pauses scheduled workflows in a repo with no activity for 60 days. New-job commits count as activity;
  if alerts stop, re-enable the workflow in the Actions tab.
* The same job reported by two different sources is de-duplicated by URL, and by company+title across sources.
  Two different openings with an identical title at one company seen in two sources can be merged into one alert.
* Jobs whose posting date is older than `max_age_days` are recorded silently rather than alerted.
