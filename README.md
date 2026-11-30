# jobwatch

Checks ~90 job sources every ~5 minutes and sends a push notification to your phone the first time a new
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

## What it watches (~110 sources, every 5 minutes)

| Group | Sources | Why |
|---|---|---|
| New-grad trackers | SimplifyJobs New-Grad-Positions, vanshb03 New-Grad-2027, speedyapply 2027-SWE-College-Jobs, jobright New-Grad | Hand-curated new-grad lists. The only route for employers with no public feed (**Meta, Microsoft, ByteDance, Uber, Atlassian**). Four lists means whichever adds a job first triggers the alert. |
| Big employers, direct | Amazon, Google (its "Early career" filter), Apple, TikTok, Oracle | Read live from the company's own site, so usually faster than the trackers. |
| Company job boards | ~75 Greenhouse / Lever / Ashby / SmartRecruiters boards (Stripe, SpaceX/Starlink, OpenAI, Anthropic, Snowflake, Databricks, DoorDash, Pinterest, Palantir, AI2, Shield AI, Okta, Twitch, Zoox, Baseten, CoreWeave ...) | Every board was checked to have Seattle-area openings. Extra employers were found by cross-checking the [open-jobs-data](https://github.com/ConorsCode/open-jobs-data) dataset. |
| Workday sites | T-Mobile, Boeing, Blue Origin, NVIDIA, Salesforce (+ new-grad site), Adobe, Expedia, Zillow, Nordstrom, F5, Remitly, Visa, Sonos, Snap, Cisco, CrowdStrike, Workday, HPE | jobwatch finds each site's Seattle-area location filter automatically, so "3 Locations" postings aren't skipped. |
| Government | WA State, King County, City of Seattle, City of Bellevue, Snohomish County (governmentjobs.com), USAJOBS (optional, needs a free key) | Public-sector IT. Federal roles include Pathways Recent Graduates. |

Most of the extra employers were found by mining every Seattle-area posting in Simplify's data (current and closed)
and testing each employer's job board, rather than guessing.

## Customising `config.toml`

* **Locations:** `cities` list. A city only matches if it isn't clearly in another state ("Kent, OH" and
  "Redmond, OR" are rejected).
* **Titles:** company job boards are filtered by `title_regex` / `exclude_title_regex` / `exclude_noncs_regex`
  (the defaults keep software/data/ML/QA/IT titles and drop senior, staff, lead, manager, "II" and above, and non-CS
  engineering such as mechanical, RF or battery roles). Titles that say new grad / early career / university grad /
  2027 are kept even if they contain a level word ("Software Engineer II, Early Career" is Google's new-grad level).
  Internships, co-ops and postdocs are dropped everywhere (`exclude_internships`). Any source can set its own
  `title_regex`. Set `entry_only = true` on a noisy source to alert only on entry-level titles.
* **Quieter alerts:** 🎓 titles arrive at high priority. Set `non_entry_priority = 2` under `[notify]` to make the
  plain "Software Engineer" alerts silent (they still reach the phone, without sound).
* **Add a company:** find its job board address.
  `boards.greenhouse.io/<token>` or `job-boards.greenhouse.io/<token>` → `type = "greenhouse"`;
  `jobs.lever.co/<token>` → `lever`; `jobs.ashbyhq.com/<token>` → `ashby`;
  `jobs.smartrecruiters.com/<token>` → `smartrecruiters`; `apply.workable.com/<token>` → `workable`;
  `<tenant>.wd<N>.myworkdayjobs.com/<site>` → `workday`; `governmentjobs.com/careers/<agency>` → `neogov`.
  Copy an existing block and change the values, then run `python jobwatch.py --check --only <name>`.
* Editing a source or the filters **re-seeds it silently** on the next run: jobs already open aren't alerted.

## Known limits (read this)

* The **tracker feeds** are updated by maintainers and scrapers, so they can lag the company's own page by hours.
  Direct sources (everything in groups 2–5 above) are checked live every run.
* **Meta and Microsoft** come only through the trackers. Meta has no public job feed. Microsoft's new careers site
  rate-limits scripts (`microsoft` source left disabled). For those two, also create the company's own job alert
  (metacareers.com, jobs.careers.microsoft.com → "Get job alerts").
* **Google** is read from its public results page and **Apple** from its search page. If either changes its page
  layout, the source fails and you get one "source failing" alert after 6 failed runs.
* **Not automatable** (login or no feed): LinkedIn, Handshake, Built In Seattle, Dice, Robert Half, Insight Global.
  Turn on their own email/app alerts. LinkedIn and Handshake are worth it: some employers only post there.
* GitHub's scheduler often runs late, especially at busy hours (a "5 minute" schedule is often 10–20 minutes).
  For the fastest alerts, run `python jobwatch.py --loop 120` on a computer that stays on, **instead of** the
  GitHub workflow. Running both, each with its own state, sends every alert twice.
* GitHub pauses scheduled workflows in a repo with no activity for 60 days. New-job commits count as activity;
  if alerts stop, re-enable the workflow in the Actions tab.
* The same job reported by two different sources is de-duplicated by URL, and by company+title across sources.
  Two different openings with an identical title at one company seen in two sources can be merged into one alert.
* Jobs whose posting date is older than `max_age_days` are recorded silently rather than alerted.
