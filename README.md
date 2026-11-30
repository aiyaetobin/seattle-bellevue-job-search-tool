# jobwatch

Checks job sources every ~10 minutes and sends a push notification to your phone the first time a new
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

## Customising `config.toml`

* **Locations:** `cities` list. A city only matches if it isn't clearly in another state ("Kent, OH" and
  "Redmond, OR" are rejected).
* **Titles:** company job boards are filtered by `title_regex` / `exclude_title_regex` (default drops
  senior, staff, manager, "II" and above). Set `entry_only = true` on a source to alert only on entry-level titles.
* **Add a company:** find its job board address.
  `boards.greenhouse.io/<token>` or `job-boards.greenhouse.io/<token>` → `type = "greenhouse"`;
  `jobs.lever.co/<token>` → `lever`; `jobs.ashbyhq.com/<token>` → `ashby`;
  `<tenant>.wd<N>.myworkdayjobs.com/<site>` → `workday`.
  Copy an existing block and change the values, then run `--check`.

## Known limits (read this)

* The **Simplify feed** (covers Google, Meta, Apple, NVIDIA and hundreds more) is updated by its maintainers and
  scrapers, so it can lag the company's own page. Direct feeds (Amazon, Microsoft, Greenhouse, Lever, Ashby,
  Workday) are checked live, so they are faster.
* **Google, Meta, Apple** have no public job API, so they only come through the Simplify feed.
* **Workday** often shows "2 Locations" instead of a city; those jobs can't be location-filtered and are skipped.
* GitHub's scheduler can run late, especially at busy hours. For the fastest alerts run `--loop 120` on your
  own computer, or add LinkedIn / Handshake job alerts as a second source.
* GitHub pauses scheduled workflows in a repo with no activity for 60 days. New-job commits count as activity;
  if alerts stop, re-enable the workflow in the Actions tab.
* The same job reported by two different sources is de-duplicated by URL, and by company+title across sources.
  Two different openings with an identical title at one company seen in two sources can be merged into one alert.
* Jobs whose posting date is older than `max_age_days` are recorded silently rather than alerted.
