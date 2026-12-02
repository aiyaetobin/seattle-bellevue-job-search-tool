# jobwatch

Checks ~180 job sources every ~5 minutes and sends a push notification to your phone the first time a new
Seattle/Bellevue-area posting appears. Free to run on GitHub Actions. No dependencies beyond Python 3.11+.

## Setup (about 10 minutes)

1. **Phone app.** Install **ntfy** (iOS or Android). Pick a random, hard-to-guess topic name, for example:
   `python3 -c "import secrets; print('jobs-' + secrets.token_urlsafe(12))"`
   In the app, tap **+** and subscribe to that topic on the default server (ntfy.sh). Anyone who knows the topic
   name can read the alerts, so treat it like a password. See [Notifications (ntfy)](#notifications-ntfy) for
   testing it and for what each alert means.
2. **GitHub repo.** Create a new repository and upload everything in this folder, including the hidden
   `.github/workflows/jobwatch.yml`. A **public** repo gets unlimited free Action minutes. A private repo has a
   monthly free-minute cap: if you use private, run it every 30 minutes instead (in cron-job.org, step 6, and
   the cron line in `jobwatch.yml`; check GitHub's current limits).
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
6. **Reliable 5-minute schedule.** GitHub's own scheduler is unreliable (runs get delayed by up to an hour or
   skipped). Set up the free external trigger in [Scheduling with cron-job.org](#scheduling-with-cron-joborg).

From then on you get one notification per new matching job. Entry-level looking titles (🎓) are sent at higher
priority. Tap a notification to open the application page.

## Notifications (ntfy)

jobwatch sends alerts through [ntfy](https://ntfy.sh), a free push-notification service. No account is needed:
the topic name is the only key.

* **Connect it:** install the ntfy app, subscribe to your topic (setup step 1), and save the same topic name as
  the `NTFY_TOPIC` repository secret (setup step 3). Both must match exactly.
* **Test it** from any terminal. A notification should appear on your phone within seconds:
  `curl -d "test" https://ntfy.sh/YOUR_TOPIC` (or, with Python and the secret set as an environment variable,
  `python jobwatch.py --test-notify`).
* **What you get:**

  | Alert | Meaning | Priority |
  |---|---|---|
  | 🎓 Company: Title | New posting that looks new-grad / entry-level | high |
  | 🏫 Intern · Company: Title | New internship | high (`intern_priority`) |
  | Company: Title | New matching role without an entry-level keyword | normal (`non_entry_priority`) |
  | +N more new jobs | More than `max_per_run` (15) new jobs in one run; see `OPEN_JOBS.md` | normal |
  | jobwatch is live | First run, or a source/filter change was saved silently (no flood of old jobs) | low |
  | jobwatch weekly | Monday digest of the top job types (`TRENDS.md`) | low |
  | jobwatch source failing | A source has been broken for a while (see Customising) | normal |

  Tap a job alert to open the application page.
* **Other ways:** you can also open `https://ntfy.sh/YOUR_TOPIC` in a browser, or set the
  `DISCORD_WEBHOOK_URL` secret to get the same alerts in a Discord channel. For a self-hosted or protected ntfy
  server, add `NTFY_SERVER` and `NTFY_TOKEN` to the workflow's `env:` block.
* **Not getting alerts?** Check the topic matches in the app and the secret (no spaces), that ntfy
  notifications are allowed in your phone's settings, and that recent runs in the Actions tab are green.
  Remember that only *new* jobs alert: hours can go by without one.

## Scheduling with cron-job.org

GitHub's built-in `schedule:` trigger often runs late or not at all, especially on new or quiet repos. The fix
is a free external service that asks GitHub to start the workflow every 5 minutes. The workflow already
allows this (`workflow_dispatch`), and the `schedule:` line stays as a backup.

1. **Create a GitHub token.** GitHub → your avatar → Settings → Developer settings → Personal access tokens →
   **Fine-grained tokens** → Generate new token.
   * Name: `jobwatch trigger`. Expiration: the longest you are comfortable with (up to 1 year).
   * Repository access: **Only select repositories** → this repo.
   * Permissions → Repository permissions → **Actions: Read and write**. Nothing else is needed.
   * Generate, and copy the token (starts with `github_pat_`). You can't see it again.
2. **Create the cron job.** Sign up at [cron-job.org](https://cron-job.org) (free) → Create cronjob.
   * URL (replace `OWNER/REPO` with your GitHub username and repository name):
     `https://api.github.com/repos/OWNER/REPO/actions/workflows/jobwatch.yml/dispatches`
   * Schedule: every 5 minutes.
   * Advanced → Request method: **POST**.
   * Advanced → Headers (header name on the left, value on the right; no colons in the name):

     | Header | Value |
     |---|---|
     | `Authorization` | `Bearer github_pat_...` (your token) |
     | `Accept` | `application/vnd.github+json` |
     | `Content-Type` | `application/json` |
     | `X-GitHub-Api-Version` | `2022-11-28` |

   * Advanced → Request body: `{"ref":"main"}`
   * Optional: turn on cron-job.org's "notify me when the job fails" so you hear about an expired token.
3. **Test it.** Use **Test run** in cron-job.org. A good response is **HTTP 204** (no content), and a new
   *jobwatch* run appears in the repo's Actions tab with the event `workflow_dispatch`.

**Good to know**
* It runs until you turn it off or the token expires. When the token expires, cron-job.org starts showing
  **401** errors and runs stop. Generate a new token (step 1) and paste it into the `Authorization` header.
  GitHub emails you a few days before a token expires.
* If you **rename the repo** or change your username, update the URL. GitHub forwards the old name for a while,
  but stops if a repo with the old name is ever created.
* **404** usually means a typo in `OWNER/REPO` or the workflow file name, or that the token was not given access
  to this repo. **422** means the body is missing or the branch is not `main`.
* Runs never overlap: if one is still going when the next is triggered, the next one waits (GitHub keeps at
  most one waiting run and drops any extra, which is harmless).
* A **private** repo has a monthly cap on free Action minutes. Every-5-minute runs use roughly 9,000 minutes a
  month, which is more than the free private allowance, so use every 15–30 minutes there (or make the repo
  public, which has no cap).

## Workday checker (free cloud server)

Workday hosts the career sites of ~24 watched employers (Boeing, T-Mobile, NVIDIA, Salesforce, Cisco, Visa, ...)
and refuses requests from GitHub's servers. A small always-on server checks those sites instead, every 15
minutes, and pushes what it finds to `state/workday.json` in this repo. GitHub's run then skips Workday, lists
the server's jobs in `OPEN_JOBS.md`, and never alerts twice for the same role. If the server stops updating for
2 hours, you get one "checker has stopped" notification a day.

**1. Create the server (Google Cloud, free tier)**
1. Sign up at [cloud.google.com/free](https://cloud.google.com/free) (a card is required for identity; the
   e2-micro below is in the always-free tier). Set a budget alert of $1 under Billing → Budgets & alerts so any
   accidental charge is emailed to you.
2. Console → Compute Engine → VM instances → **Create instance** (enable the Compute Engine API if asked):
   * Region **us-west1 (Oregon)** (or us-central1 / us-east1, the only free-tier regions). Machine type **e2-micro**.
   * Boot disk → Change → **Debian 12**, disk type **Standard persistent disk** (not "Balanced", which is
     charged), 10–30 GB.
   * Leave networking at the default **ephemeral** external IP. Don't reserve a static IP.
   * Create.
3. When it's running, click **SSH** next to it. A terminal opens in your browser.

**2. Make a GitHub token for the server**
GitHub → Settings → Developer settings → Fine-grained tokens → Generate new token: only this repository,
Repository permissions → **Contents: Read and write**, expiration up to a year. (This is a different permission
from the cron-job.org token.)

**3. Run the setup script** in the SSH window (replace `OWNER/REPO`):
```
curl -fsSL https://raw.githubusercontent.com/OWNER/REPO/main/server/setup.sh | bash -s OWNER/REPO
```
It first checks that Workday answers this server. If it doesn't, it stops; delete the VM so nothing runs.
Otherwise it asks for your ntfy topic and the token, installs a 15-minute timer, and does a first run (you get
one "jobwatch is live" notification).

**4. Tell GitHub to skip Workday:** repo → Settings → Secrets and variables → Actions → **Variables** tab →
New repository variable: name `JOBWATCH_SKIP_TYPES`, value `workday`. To undo, delete the variable.

**Good to know**
* Check it from the SSH window: `systemctl list-timers jobwatch-workday.timer` (next run) and
  `journalctl -u jobwatch-workday -n 50` (recent output). Run it now: `sudo systemctl start jobwatch-workday`.
* When the token expires, pushes fail and you get the "checker has stopped" alert. Make a new token and run
  `printf 'https://x-access-token:NEW_TOKEN@github.com\n' > ~/.git-credentials` on the server.
* Code changes reach the server automatically: it does `git pull` before every run.
* Google's $300 trial ends after 90 days. The e2-micro stays free only if you then activate a full (paid)
  billing account; usage within the free tier still costs $0.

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
