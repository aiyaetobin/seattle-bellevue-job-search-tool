#!/usr/bin/env python3
"""jobwatch - poll job sources and push-notify you about NEW Seattle-area postings.

Standard library only (Python 3.11+). See README.md for setup.

Usage:
  python jobwatch.py                 # one run: fetch, diff against state, notify
  python jobwatch.py --loop 300      # run forever, every 300 seconds (local use)
  python jobwatch.py --check         # test every source, show how many jobs match
  python jobwatch.py --list          # print all currently-open matching jobs
  python jobwatch.py --dry-run       # like a normal run but sends/saves nothing
  python jobwatch.py --test-notify   # send one test notification
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
UA = "jobwatch/1.0 (personal job alert script)"
ENTRY_RE_DEFAULT = (
    r"new[\s-]*grad|university[\s-]*grad|early[\s-]*career|entry[\s-]*level|junior|\bjr\.?\b|"
    r"\bassociate\b|\bgraduate\b|\bcampus\b|apprentice|rotational|"
    r"\b(engineer|developer|sde|swe|analyst)\s*(i|1)\b(?!\w)|\b2027\b"
)
SENIOR_RE_DEFAULT = (
    r"\bsenior\b|\bsr\.?\b|\bstaff\b|\bprincipal\b|\blead\b|\bmanager\b|\bdirector\b|\bhead of\b|"
    r"\bvp\b|\barchitect\b|\bdistinguished\b|\bfellow\b|\b(iii|iv|v|vi|3|4|5)\b$|\bii\b$|\b2\b$"
)
TITLE_RE_DEFAULT = (
    r"software|developer|engineer|\bsde\b|\bswe\b|\bsdet\b|data|machine learning|\bml\b|\bai\b|"
    r"\bqa\b|quality|devops|\bsre\b|reliability|full[\s-]?stack|front[\s-]?end|back[\s-]?end|"
    r"mobile|\bios\b|android|security|cloud|platform|infrastructure|analyst|solutions|support"
)


US_OTHER_CODES = set(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY "
    "NC ND OH OK OR PA RI SC SD TN TX UT VT VA WV WI WY DC QC ON BC AB".split())
US_OTHER_NAMES = [n.lower() for n in (
    "Alabama Alaska Arizona Arkansas California Colorado Connecticut Delaware Florida Georgia Hawaii Idaho "
    "Illinois Indiana Iowa Kansas Kentucky Louisiana Maine Maryland Massachusetts Michigan Minnesota "
    "Mississippi Missouri Montana Nebraska Nevada Ohio Oklahoma Oregon Pennsylvania Tennessee Texas Utah "
    "Vermont Virginia Wisconsin Wyoming").split()] + ["new york", "new jersey", "new mexico", "new hampshire",
    "north carolina", "south carolina", "north dakota", "south dakota", "rhode island", "west virginia"]
FOREIGN_TOKENS = ("canada", "quebec", "ontario", "british columbia", "united kingdom", "england", "india",
                  "ireland", "israel", "germany", "australia", "scotland")


# --------------------------------------------------------------------------- model
@dataclass
class Job:
    source: str
    company: str
    title: str
    locations: list
    url: str
    posted: float | None = None  # unix seconds, when the source tells us
    entry: bool | None = None  # None = decide from title
    category: str = ""

    def k_url(self) -> str:
        return canonical_url(self.url)

    def k_ct(self) -> str:
        title = re.sub(r"\s+", " ", self.title.strip().lower())
        return self.company.strip().lower() + "|" + title


def canonical_url(url: str) -> str:
    """Normalise a posting URL so the same job from two sources compares equal."""
    try:
        p = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return url.strip().lower()
    host = p.netloc.lower().removeprefix("www.")
    path = p.path.rstrip("/")
    m = re.search(r"/jobs?/(\d{5,})", path) if host.endswith("amazon.jobs") else None
    if m:
        return f"amazon.jobs/job/{m.group(1)}"
    return f"{host}{path}".lower()


# --------------------------------------------------------------------------- http
def http_json(url, method="GET", body=None, headers=None, timeout=25, retries=3):
    data = json.dumps(body).encode() if body is not None else None
    hdrs = {"User-Agent": UA, "Accept": "application/json"}
    if body is not None:
        hdrs["Content-Type"] = "application/json"
    hdrs.update(headers or {})
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            last = e
            if e.code not in (429, 500, 502, 503, 504):
                break
        except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError) as e:
            last = e
        time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"{url} -> {last}")


# --------------------------------------------------------------------------- parsers
# Each parser takes already-decoded JSON and returns a list[Job]. They are pure so they
# can be tested without network access.
def parse_simplify(data, src):
    out = []
    cats = set(src.get("categories") or [])
    for x in data:
        if not x.get("active") or not x.get("is_visible", True):
            continue
        if cats and x.get("category") not in cats:
            continue
        out.append(Job(src["name"], x.get("company_name", "?"), x.get("title", "?"),
                       list(x.get("locations") or []), x.get("url", ""),
                       x.get("date_posted"), entry=True, category=x.get("category", "")))
    return out


def parse_greenhouse(data, src):
    out = []
    for j in data.get("jobs", []):
        loc = (j.get("location") or {}).get("name", "")
        out.append(Job(src["name"], src["company"], j.get("title", "?"), [loc] if loc else [],
                       j.get("absolute_url", ""), None))
    return out


def parse_lever(data, src):
    out = []
    for j in data:
        cat = j.get("categories") or {}
        locs = [cat.get("location", "")] + list(cat.get("allLocations") or [])
        locs = [l for l in dict.fromkeys(locs) if l]
        created = j.get("createdAt")
        out.append(Job(src["name"], src["company"], j.get("text", "?"), locs,
                       j.get("hostedUrl", ""), created / 1000 if created else None))
    return out


def parse_ashby(data, src):
    out = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location", "")] + [
            (s.get("location") if isinstance(s, dict) else str(s))
            for s in (j.get("secondaryLocations") or [])]
        locs = [l for l in dict.fromkeys(locs) if l]
        out.append(Job(src["name"], src["company"], j.get("title", "?"), locs,
                       j.get("jobUrl", ""), None))
    return out


def parse_amazon(data, src):
    out = []
    for j in data.get("jobs", []):
        path = j.get("job_path") or f"/en/jobs/{j.get('id_icims', '')}"
        locs = [j.get("normalized_location") or "", j.get("location") or ""]
        locs = [l for l in dict.fromkeys(locs) if l]
        out.append(Job(src["name"], "Amazon", j.get("title", "?"), locs,
                       "https://www.amazon.jobs" + path, None))
    return out


def parse_microsoft(data, src):
    out = []
    jobs = (((data.get("operationResult") or {}).get("result") or {}).get("jobs")) or []
    for j in jobs:
        props = j.get("properties") or {}
        locs = props.get("locations") or props.get("primaryLocation") or []
        if isinstance(locs, str):
            locs = [locs]
        out.append(Job(src["name"], "Microsoft", j.get("title", "?"), list(locs),
                       f"https://jobs.careers.microsoft.com/global/en/job/{j.get('jobId', '')}", None))
    return out


def parse_workday(data, src):
    out = []
    base = src["base"].rstrip("/")
    for j in data.get("jobPostings", []):
        loc = j.get("locationsText", "")
        out.append(Job(src["name"], src["company"], j.get("title", "?"), [loc] if loc else [],
                       base + "/" + src["site"] + j.get("externalPath", ""), None))
    return out


# --------------------------------------------------------------------------- fetchers
def fetch_simplify(src):
    return parse_simplify(http_json(src["url"], timeout=90), src)


def fetch_greenhouse(src):
    return parse_greenhouse(http_json(f"https://boards-api.greenhouse.io/v1/boards/{src['token']}/jobs"), src)


def fetch_lever(src):
    return parse_lever(http_json(f"https://api.lever.co/v0/postings/{src['token']}?mode=json"), src)


def fetch_ashby(src):
    return parse_ashby(http_json(f"https://api.ashbyhq.com/posting-api/job-board/{src['token']}"), src)


def fetch_amazon(src):
    jobs = []
    for q in src.get("queries", ["software development engineer"]):
        for loc in src.get("locations", ["Seattle, WA", "Bellevue, WA", "Redmond, WA"]):
            qs = urllib.parse.urlencode({"base_query": q, "loc_query": loc, "country": "USA",
                                         "sort": "recent", "result_limit": 50, "offset": 0})
            jobs += parse_amazon(http_json("https://www.amazon.jobs/en/search.json?" + qs), src)
    return jobs


def fetch_microsoft(src):
    jobs = []
    for q in src.get("queries", ["software engineer"]):
        for loc in src.get("locations", ["Redmond, Washington, United States"]):
            qs = urllib.parse.urlencode({"q": q, "lc": loc, "l": "en_us", "pg": 1, "pgSz": 30,
                                         "o": "Recent", "flt": "true"})
            jobs += parse_microsoft(http_json(
                "https://gcsservices.careers.microsoft.com/search/api/v1/search?" + qs), src)
    return jobs


def fetch_workday(src):
    jobs = []
    url = f"{src['base'].rstrip('/')}/wday/cxs/{src['tenant']}/{src['site']}/jobs"
    # NOTE: the public job URL differs from the API URL; parse_workday builds it from base+site.
    for q in src.get("queries", ["software"]):
        for page in range(src.get("max_pages", 2)):
            data = http_json(url, "POST", {"appliedFacets": {}, "limit": 20, "offset": page * 20,
                                           "searchText": q})
            got = parse_workday(data, src)
            jobs += got
            if len(got) < 20:
                break
    return jobs


FETCHERS = {"simplify": fetch_simplify, "greenhouse": fetch_greenhouse, "lever": fetch_lever,
            "ashby": fetch_ashby, "amazon": fetch_amazon, "microsoft": fetch_microsoft,
            "workday": fetch_workday}


def normalize_sources(cfg):
    out = []
    for s in cfg.get("sources", []):
        s = dict(s)
        if s.get("enabled", True) is False:
            continue
        s.setdefault("name", s.get("company") or s["type"])
        s["name"] = f"{s['type']}:{s['name']}"
        out.append(s)
    return out


def fetch_source(src):
    try:
        return src["name"], FETCHERS[src["type"]](src), None
    except Exception as e:  # isolate failures per source
        return src["name"], None, f"{type(e).__name__}: {e}"


# --------------------------------------------------------------------------- filtering
class Filters:
    def __init__(self, cfg):
        f = cfg.get("filters", {})
        cities = f.get("cities") or ["seattle", "bellevue", "redmond", "kirkland"]
        self.city_re = re.compile(r"\b(" + "|".join(re.escape(c.lower()) for c in cities) + r")\b")
        self.statewide = f.get("include_statewide", True)
        self.remote = f.get("include_remote", False)
        self.title_re = re.compile(f.get("title_regex", TITLE_RE_DEFAULT), re.I)
        self.senior_re = re.compile(f.get("exclude_title_regex", SENIOR_RE_DEFAULT), re.I)
        self.entry_re = re.compile(f.get("entry_regex", ENTRY_RE_DEFAULT), re.I)
        self.extra_exclude = [re.compile(x, re.I) for x in f.get("exclude_extra", [])]

    def loc_ok(self, loc: str) -> bool:
        text = loc.strip()
        l = text.lower()
        if not l:
            return False
        is_dc = bool(re.search(r"washington,?\s*d\.?c\b|\bd\.?c\.?\b", l))
        has_wa = bool(re.search(r"\bWA\b", text)) or ("washington" in l and not is_dc)
        if self.city_re.search(l):
            # "Kent, OH" / "Redmond, OR" / "Kirkland, Quebec" are not Seattle-area.
            if has_wa:
                return True
            codes = {c for c in re.findall(r"\b([A-Z]{2})\b", text)} - {"US", "WA"}
            if codes & US_OTHER_CODES or is_dc or any(w in l for w in FOREIGN_TOKENS) \
                    or any(re.search(r"\b" + n + r"\b", l) for n in US_OTHER_NAMES):
                return False
            return True
        if self.statewide and re.fullmatch(
                r"(washington|wa|washington state|washington, (united states|usa|us)|us, wa)", l):
            return True
        return self.remote and "remote" in l and bool(re.search(r"\bwa\b|washington|\bus\b|united states", l))

    def matching_locations(self, job: Job):
        return [l for l in job.locations if self.loc_ok(l)]

    def passes(self, job: Job, src: dict) -> bool:
        if not self.matching_locations(job):
            return False
        if any(r.search(job.title) for r in self.extra_exclude):
            return False
        if src.get("apply_title_filters", src["type"] != "simplify"):
            if not self.title_re.search(job.title) or self.senior_re.search(job.title):
                return False
            if src.get("entry_only") and not self.is_entry(job):
                return False
        return True

    def is_entry(self, job: Job) -> bool:
        return True if job.entry else bool(self.entry_re.search(job.title))


# --------------------------------------------------------------------------- state
def load_state(path: Path):
    if path.exists():
        try:
            s = json.loads(path.read_text())
            s.setdefault("jobs", {}); s.setdefault("seeded", []); s.setdefault("sources", {})
            return s
        except json.JSONDecodeError:
            print(f"warning: {path} unreadable, starting fresh", file=sys.stderr)
    return {"version": 1, "jobs": {}, "seeded": [], "sources": {}}


def save_state(path: Path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True))
    tmp.replace(path)


# --------------------------------------------------------------------------- notify
class Notifier:
    def __init__(self, dry_run=False):
        self.topic = os.environ.get("NTFY_TOPIC", "").strip()
        self.server = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
        self.token = os.environ.get("NTFY_TOKEN", "").strip()
        self.discord = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
        self.dry_run = dry_run
        self.sent = 0

    def configured(self):
        return bool(self.topic or self.discord)

    def send(self, title, message, url=None, priority=3, tags=None):
        print(f"[notify] {title} | {message} | {url or ''}")
        if self.dry_run:
            return
        if self.topic:
            body = {"topic": self.topic, "title": title, "message": message, "priority": priority,
                    "tags": tags or []}
            if url:
                body["click"] = url
                body["actions"] = [{"action": "view", "label": "Apply", "url": url}]
            hdr = {"Authorization": f"Bearer {self.token}"} if self.token else {}
            try:
                http_json(self.server + "/", "POST", body, hdr, retries=3)
                self.sent += 1
            except Exception as e:
                print(f"warning: ntfy send failed: {e}", file=sys.stderr)
        if self.discord:
            try:
                req = urllib.request.Request(
                    self.discord, method="POST", headers={"Content-Type": "application/json", "User-Agent": UA},
                    data=json.dumps({"content": f"**{title}**\n{message}\n{url or ''}"}).encode())
                urllib.request.urlopen(req, timeout=20).read()
                self.sent += 1
            except Exception as e:
                print(f"warning: discord send failed: {e}", file=sys.stderr)


# --------------------------------------------------------------------------- core
def process(cfg, state, results, filters, notifier, now, srcs_by_name):
    """Diff fetched results against state. Returns (pending_notifications, open_rows, summary)."""
    jobs = state["jobs"]
    ct_index = {}
    for k, r in jobs.items():
        ct_index.setdefault(r["ct"], r["source"])
    pending, open_rows = [], []
    seeded_counts, fail_alerts = {}, []
    notify_cfg = cfg.get("notify", {})
    fail_after = notify_cfg.get("fail_alert_after", 6)

    for name, fetched, err in results:
        st = state["sources"].setdefault(name, {"fail": 0, "alerted": False})
        src = srcs_by_name[name]
        if err:
            st["fail"] += 1
            print(f"[source failed] {name}: {err}", file=sys.stderr)
            if st["fail"] >= fail_after and not st["alerted"]:
                st["alerted"] = True
                fail_alerts.append((name, err))
            # keep showing last known jobs for this source
            for k, r in jobs.items():
                if r["source"] == name and now - r["last_seen"] < 3 * 86400:
                    open_rows.append(r)
            continue
        st["fail"], st["alerted"] = 0, False
        first_time = name not in state["seeded"]
        max_age = src.get("max_age_days", cfg.get("filters", {}).get("max_age_days", 14)) * 86400
        matched = [j for j in fetched if filters.passes(j, src)]
        for j in matched:
            k1, k2 = j.k_url(), j.k_ct()
            if not j.url:
                continue
            entry = filters.is_entry(j)
            loc = "; ".join(filters.matching_locations(j)[:2])
            known = jobs.get(k1)
            if known:
                if now - known["last_seen"] > 86400:
                    known["last_seen"] = now
                open_rows.append(known)
                continue
            duplicate = ct_index.get(k2) not in (None, name)
            too_old = j.posted is not None and now - j.posted > max_age
            rec = {"company": j.company, "title": j.title, "loc": loc, "url": j.url,
                   "source": name, "ct": k2, "entry": entry, "first_seen": int(now),
                   "last_seen": int(now), "posted": j.posted}
            jobs[k1] = rec
            ct_index.setdefault(k2, name)
            open_rows.append(rec)
            if first_time:
                seeded_counts[name] = seeded_counts.get(name, 0) + 1
            elif not duplicate and not too_old:
                pending.append(rec)
        if first_time:
            state["seeded"].append(name)
            seeded_counts.setdefault(name, 0)

    # prune stale records (60 days unseen)
    for k in [k for k, r in jobs.items() if now - r["last_seen"] > 60 * 86400]:
        del jobs[k]
    return pending, open_rows, seeded_counts, fail_alerts


def send_notifications(cfg, notifier, pending, seeded_counts, fail_alerts):
    cap = cfg.get("notify", {}).get("max_per_run", 15)
    pending.sort(key=lambda r: (not r["entry"], -(r.get("posted") or r["first_seen"])))
    for r in pending[:cap]:
        star = "🎓 " if r["entry"] else ""
        notifier.send(f"{star}{r['company']}: {r['title']}",
                      f"{r['loc']}  ·  via {r['source'].split(':')[0]}", r["url"],
                      priority=4 if r["entry"] else 3, tags=["mortar_board" if r["entry"] else "briefcase"])
    if len(pending) > cap:
        notifier.send(f"+{len(pending) - cap} more new jobs", "See OPEN_JOBS.md in your repo for the full list.",
                      priority=3, tags=["inbox_tray"])
    total_seeded = sum(seeded_counts.values())
    if seeded_counts:
        notifier.send("jobwatch is live",
                      f"Tracking {total_seeded} currently-open matching roles from "
                      f"{len(seeded_counts)} new source(s). You'll be alerted only for new ones. "
                      "Open roles are listed in OPEN_JOBS.md.", priority=2, tags=["white_check_mark"])
    for name, err in fail_alerts:
        notifier.send(f"jobwatch source failing: {name}", err[:200], priority=3, tags=["warning"])


def write_open_jobs(path: Path, rows):
    seen, uniq = set(), []
    for r in rows:
        if r["url"] not in seen:
            seen.add(r["url"]); uniq.append(r)
    uniq.sort(key=lambda r: (not r["entry"], -r["first_seen"]))
    esc = lambda s: str(s).replace("|", "\\|")
    lines = ["# Open matching jobs", "",
             f"_{len(uniq)} roles. 🎓 = looks entry-level / new-grad. Newest first within each group._", "",
             "| | Company | Title | Location | First seen (UTC) | Link |", "|---|---|---|---|---|---|"]
    for r in uniq[:400]:
        ts = time.strftime("%Y-%m-%d", time.gmtime(r["first_seen"]))
        lines.append(f"| {'🎓' if r['entry'] else ''} | {esc(r['company'])} | {esc(r['title'])} | "
                     f"{esc(r['loc'])} | {ts} | [apply]({r['url']}) |")
    path.write_text("\n".join(lines) + "\n")


def fetch_all(sources, workers=6):
    with ThreadPoolExecutor(max_workers=workers) as ex:
        return list(ex.map(fetch_source, sources))


def run_once(cfg, state_path, open_path, dry_run=False, fetcher=fetch_all, now=None):
    now = now if now is not None else time.time()
    sources = normalize_sources(cfg)
    by_name = {s["name"]: s for s in sources}
    filters = Filters(cfg)
    state = load_state(state_path)
    notifier = Notifier(dry_run=dry_run)
    if not notifier.configured() and not dry_run:
        print("warning: NTFY_TOPIC / DISCORD_WEBHOOK_URL not set; alerts are only printed.", file=sys.stderr)
    results = fetcher(sources)
    pending, open_rows, seeded, fails = process(cfg, state, results, filters, notifier, now, by_name)
    send_notifications(cfg, notifier, pending, seeded, fails)
    if not dry_run:
        save_state(state_path, state)
        write_open_jobs(open_path, open_rows)
    ok = sum(1 for _, _, e in results if not e)
    print(f"done: {ok}/{len(results)} sources ok, {len(pending)} new, {sum(seeded.values())} seeded")
    return pending


def cmd_check(cfg):
    filters = Filters(cfg)
    for name, jobs, err in fetch_all(normalize_sources(cfg)):
        if err:
            print(f"FAIL  {name}: {err}")
            continue
        src = next(s for s in normalize_sources(cfg) if s["name"] == name)
        m = [j for j in jobs if filters.passes(j, src)]
        print(f"OK    {name}: {len(jobs)} fetched, {len(m)} match your filters")


def cmd_list(cfg):
    filters = Filters(cfg)
    rows = []
    sources = normalize_sources(cfg)
    by_name = {s["name"]: s for s in sources}
    for name, jobs, err in fetch_all(sources):
        if err:
            print(f"# {name} failed: {err}", file=sys.stderr)
            continue
        rows += [(filters.is_entry(j), j) for j in jobs if filters.passes(j, by_name[name])]
    seen = set()
    for entry, j in sorted(rows, key=lambda x: (not x[0], -(x[1].posted or 0))):
        if j.url in seen:
            continue
        seen.add(j.url)
        print(f"{'🎓' if entry else '  '} {j.company:22.22} {j.title:55.55} {'; '.join(filters.matching_locations(j))[:28]:28} {j.url}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(HERE / "config.toml"))
    ap.add_argument("--state", default=str(HERE / "state" / "seen.json"))
    ap.add_argument("--open-jobs", default=str(HERE / "OPEN_JOBS.md"))
    ap.add_argument("--loop", type=int, metavar="SECONDS")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--test-notify", action="store_true")
    a = ap.parse_args(argv)
    cfg = tomllib.loads(Path(a.config).read_text())
    if a.test_notify:
        n = Notifier()
        n.send("jobwatch test", "If you can read this, notifications work.", "https://github.com", 3, ["tada"])
        return 0 if n.configured() else 1
    if a.check:
        cmd_check(cfg); return 0
    if a.list:
        cmd_list(cfg); return 0
    while True:
        run_once(cfg, Path(a.state), Path(a.open_jobs), a.dry_run)
        if not a.loop:
            return 0
        time.sleep(a.loop)


if __name__ == "__main__":
    sys.exit(main())
