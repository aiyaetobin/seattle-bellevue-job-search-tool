#!/usr/bin/env python3
"""jobwatch - poll job sources and push-notify you about NEW Seattle-area postings.

Standard library only (Python 3.11+). See README.md for setup.

Usage:
  python jobwatch.py                 # one run: fetch, diff against state, notify
  python jobwatch.py --loop 300      # run forever, every 300 seconds (local use)
  python jobwatch.py --check         # test every source, show how many jobs match
  python jobwatch.py --check --only google   # test only sources whose name contains "google"
  python jobwatch.py --list          # print all currently-open matching jobs
  python jobwatch.py --dry-run       # like a normal run but sends/saves nothing
  python jobwatch.py --test-notify   # send one test notification

Split runs (e.g. Workday checked from a separate server, see README "Workday checker"):
  python jobwatch.py --skip-types workday --extra-state state/workday.json
  python jobwatch.py --only-types workday --no-rotate --state state/workday.json
                     --extra-state state/seen.json --state-only
"""
from __future__ import annotations

import argparse
import hashlib
import html as htmllib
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
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
UA = "jobwatch/2.0 (personal job alert script)"
# Bump when filtering logic changes in a way that would make old jobs look new: every source is then
# re-seeded silently once instead of flooding you with alerts for jobs that were already open.
FILTER_VERSION = "4"   # bump to re-seed every source silently (e.g. after a job-key change)

ENTRY_RE_DEFAULT = (
    r"new[\s-]*(college[\s-]*)?grad|university[\s-]*grad|college[\s-]*grad|recent[\s-]*grad|\bncg\b|"
    r"early[\s-]*career|entry[\s-]*level|\bentry\b|junior|\bjr\.?\b|\bassociate\b|\bgraduate\b|\bcampus\b|"
    r"apprentice|rotation(al)?\s*program|\b(engineer|developer|sde|swe|analyst|scientist)\s*(i|1)\b(?!\w)|"
    r"\b2027\b|\b2026 start\b"
)
# Phrases strong enough that a "II"/"Senior"-looking word elsewhere should not drop the job
# (e.g. Google titles its new-grad level "Software Engineer II, Early Career").
ENTRY_STRONG_RE = r"new[\s-]*(college[\s-]*)?grad|university[\s-]*grad|early[\s-]*career|\bncg\b|\b2027\b"
SENIOR_RE_DEFAULT = (
    r"\bsenior\b|\bsr\.?\b|(?<!technical )\bstaff\b|\bprincipal\b|\blead\b|\bmanager\b|\bdirector\b|"
    r"\bhead of\b|\bvp\b|\bvice president\b|\barchitect\b|\bdistinguished\b|\bfellow\b|\bexpert\b|"
    r"\b(iii|iv|vi)\b|\bii\b|\b(2|3|4|5|v)\b$|\b(engineer|developer|scientist)\s*(2|3|4|5|6|7)\b|\(l[4-9]\)|"
    r"\b[slp]mts\b|\bmgr\b|\bsvp\b|\bchief\b|technical leader|\bsupervisor\b"
)
TITLE_RE_DEFAULT = (
    r"software|developer|programmer|\bsde\b|\bswe\b|\bsdet\b|engineer|scientist|"
    r"\bdata\b.*\b(analyst|engineer|scientist|science|analytics)\b|analytics engineer|machine learning|\bml\b|\bai\b|"
    r"\bqa\b|quality assurance|test automation|devops|\bsre\b|full[\s-]?stack|front[\s-]?end|back[\s-]?end|"
    r"\bios\b|android|\bweb\b|\bit\b|information technology|cyber|systems analyst|business intelligence|"
    r"technical staff"
)
# Engineering-but-not-CS and non-engineering titles. Applied to company job boards only.
NONCS_RE_DEFAULT = (
    r"\b(mechanical|civil|structural|chemical|electrical|propulsion|manufacturing|antenna|thermal|hvac|"
    r"facilities|construction|materials|optical|rf|rfic|analog|mixed[\s-]signal|asic|pcb|"
    r"technician|sales|account (executive|manager)|recruit\w*|marketing|counsel|attorney|paralegal|nurse|"
    r"clinical|accountant|payroll|buyer|procurement|sourcing|supply chain|logistics|warehouse|driver|"
    r"mechanic|machinist|welder|assembler|inspector|geotechnical|environmental|industrial|"
    r"process engineer|field service|data annotation|annotator|translator|linguist|language analyst|"
    r"battery|power electronics|harness|photonics|gnc|supplier|component|hardware (reliability|design)|"
    r"integration (&|and) test|systems safety|solution strategist|product developer|propulsion|"
    r"avionics|payload|cable|fiber amplifier|optics|electronic design|loads|lasers?|splunk)\b"
)
# Internship-type titles: labelled 🏫 and kept (exclude_internships = false) or dropped (true).
INTERN_RE_DEFAULT = (
    r"\bintern(s|ship|ships)?\b|\bco-?op\b|\bstudent (worker|researcher|engineer|developer)\b|"
    r"\bwork[\s-]study\b|\bsummer (associate|analyst)\b|\bapprentice(ship)?\b"
)
POSTDOC_RE = re.compile(r"\bpost-?doc(toral)?\b", re.I)  # always dropped (needs a PhD)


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
                  "ireland", "israel", "germany", "australia", "scotland", "wales", "upon tyne")
FOREIGN_CODES = {"UK", "GB"}
CURATED_TYPES = {"simplify", "markdown", "jsonfeed"}  # hand-curated new-grad lists: no title filters, all entry-level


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
        return make_ct(self.company, self.title)


def norm_company(c: str) -> str:
    c = re.sub(r"[^a-z0-9 ]", " ", (c or "").lower())
    c = re.sub(r"\b(the|inc|llc|ltd|corp|corporation|company|co|group|technologies|holdings)\b", " ", c)
    return " ".join(c.split())


def make_ct(company: str, title: str) -> str:
    """Company+title key, loose enough that the same opening seen in two sources compares equal."""
    t = re.sub(r"[^a-z0-9 ]", " ", (title or "").lower())
    t = re.sub(r"\b(20\d\d|start|us|usa|united states|remote|hybrid|onsite)\b", " ", t)
    return norm_company(company) + "|" + " ".join(t.split())


TRACKING_PARAM_RE = re.compile(r"(utm_|gh_src$|ref$|src$|source$|lever-|trk|mode$|board$|tracking|campaign|fbclid|gclid)", re.I)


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
    path = re.sub(r"/(apply|application)$", "", path)
    query = urllib.parse.parse_qsl(p.query, keep_blank_values=True)
    # Greenhouse job id: in the path on greenhouse.io, or ?gh_jid= / ?token= on a company's own careers page
    m = re.search(r"/jobs/(\d+)", path) if host.endswith("greenhouse.io") else None
    gh = m.group(1) if m else next(
        (v for k, v in query if k == "gh_jid" or (k == "token" and host.endswith("greenhouse.io"))), "")
    if gh.isdigit():
        return f"greenhouse.io/job/{gh}"
    # Many careers pages keep the job id in the query (?id=123) or the fragment (#.../job/123), and short
    # links are case-sensitive, so keep those parts and drop only tracking parameters.
    keep = sorted({(k, v) for k, v in query if not TRACKING_PARAM_RE.match(k)})
    q = "?" + urllib.parse.urlencode(keep) if keep else ""
    frag = "#" + p.fragment if "/" in p.fragment else ""
    return f"{host}{path}{q}{frag}"


# --------------------------------------------------------------------------- time helpers
def ts_iso(s):
    if not s:
        return None
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.timestamp()
    except ValueError:
        return None


def ts_fmt(s, *fmts):
    for f in fmts:
        try:
            return datetime.strptime(str(s).strip(), f).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            pass
    return None


def ts_relative(s, now=None):
    """'Posted Today' / 'Posted 3 Days Ago' / '30+ Days Ago' / '8d' / '2mo' / '5h' -> unix seconds."""
    now = now or time.time()
    s = (s or "").lower().strip()
    if not s:
        return None
    if "today" in s or "just" in s:
        return now
    if "yesterday" in s:
        return now - 86400
    m = re.search(r"(\d+)\+?\s*(h|hr|hour|d|day|w|wk|week|mo|month)s?\b", s)
    if not m:
        return None
    mult = {"h": 3600, "hr": 3600, "hour": 3600, "d": 86400, "day": 86400, "w": 7 * 86400, "wk": 7 * 86400,
            "week": 7 * 86400, "mo": 30 * 86400, "month": 30 * 86400}[m.group(2)]
    return now - int(m.group(1)) * mult


# --------------------------------------------------------------------------- http
def http_text(url, method="GET", body=None, headers=None, timeout=25, retries=3, accept="application/json"):
    data = json.dumps(body).encode() if body is not None else None
    hdrs = {"User-Agent": UA, "Accept": accept}
    if body is not None:
        hdrs["Content-Type"] = "application/json"
    hdrs.update(headers or {})
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            last = e
            if e.code not in (429, 500, 502, 503, 504):
                break
            if e.code == 429 and attempt < retries - 1:
                # Rate limited: wait as long as the site asks (capped), else back off 5s, 10s ...
                ra = (e.headers or {}).get("Retry-After", "")
                time.sleep(min(float(ra), 30) if ra.strip().isdigit() else 5 * (attempt + 1))
                continue
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
        if attempt < retries - 1:
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"{url[:120]} -> {last}")


def http_json(url, method="GET", body=None, headers=None, timeout=25, retries=3):
    txt = http_text(url, method, body, headers, timeout, retries)
    try:
        return json.loads(txt)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"{url[:120]} -> not JSON ({e})") from None


def http_html(url, headers=None, timeout=30):
    return http_text(url, headers=headers, timeout=timeout, accept="text/html,application/xhtml+xml")


def strip_html(s: str) -> str:
    s = re.sub(r"<br\s*/?>|</br>", "\n", s or "", flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s)  # markdown links -> text
    s = htmllib.unescape(s).replace("**", "").replace("__", "")
    return "\n".join(" ".join(line.split()) for line in s.split("\n")).strip()


# --------------------------------------------------------------------------- parsers
# Each parser takes already-decoded data and returns a list[Job]. They are pure so they
# can be tested without network access.
def parse_simplify(data, src):
    out = []
    cats = set(src.get("categories") or [])
    skip_terms = {t.lower() for t in src.get("skip_terms") or []}
    for x in data:
        if not x.get("active") or not x.get("is_visible", True):
            continue
        if cats and x.get("category") and x.get("category") not in cats:
            continue
        terms = {str(t).lower() for t in x.get("terms") or []}
        if skip_terms and terms and terms <= skip_terms:  # only for terms that are already over
            continue
        out.append(Job(src["name"], x.get("company_name", "?"), x.get("title", "?"),
                       list(x.get("locations") or []), x.get("url", ""),
                       x.get("date_posted"), entry=True, category=x.get("category") or ""))
    return out


def _dig(obj, path):
    for part in (path or "").split("."):
        if not part:
            continue
        obj = obj.get(part) if isinstance(obj, dict) else None
    return obj


def parse_jsonfeed(data, src):
    """A JSON job list from a GitHub tracker or similar. Field names come from the source config:
    list = "jobs" (dotted path to the array, empty if the file is the array), company/title/location/posted =
    field names, url = list of field names tried in order, and optional only = {field = [allowed values]}."""
    out = []
    only = src.get("only") or {}
    urls = src.get("url_fields") or ["url"]
    items = _dig(data, src.get("list", "")) if src.get("list") else data
    for x in items or []:
        if not isinstance(x, dict):
            continue
        if any(str(x.get(k)) not in [str(v) for v in vals] for k, vals in only.items()):
            continue
        if src.get("active_field") and not x.get(src["active_field"]):
            continue
        locs = x.get(src.get("location_field", "location"))
        locs = [str(l) for l in locs] if isinstance(locs, list) else ([str(locs)] if locs else [])
        url = next((x[k] for k in urls if x.get(k)), "")
        posted = x.get(src.get("posted_field", "posted"))
        posted = posted / (1000 if posted > 1e11 else 1) if isinstance(posted, (int, float)) else ts_iso(posted)
        out.append(Job(src["name"], str(x.get(src.get("company_field", "company")) or "?"),
                       str(x.get(src.get("title_field", "title")) or "?"), locs, url, posted,
                       entry=src.get("all_entry", True) or None))
    return out


YC_ENTRY_EXPERIENCE = {"any (new grads ok)", "1+ years"}


def parse_yc(text, src, now=None):
    """ycombinator.com/jobs/location/<city>: the job list is JSON in the page's data-page attribute."""
    m = re.search(r'data-page="([^"]+)"', text)
    if not m:
        raise ValueError("YC jobs page: data-page payload not found (layout changed?)")
    posts = json.loads(htmllib.unescape(m.group(1))).get("props", {}).get("jobPostings") or []
    out = []
    for x in posts:
        exp = (x.get("minExperience") or "").strip().lower()
        if exp not in YC_ENTRY_EXPERIENCE or x.get("type", "Full-time") != "Full-time":
            continue
        locs = [l.strip() for l in (x.get("location") or "").split("/") if l.strip()]
        out.append(Job(src["name"], x.get("companyName") or "?", x.get("title") or "?", locs,
                       "https://www.ycombinator.com" + x["url"] if str(x.get("url", "")).startswith("/") else x.get("url", ""),
                       ts_relative(x.get("createdAt"), now), entry=True if exp.startswith("any") else None))
    return out


def parse_greenhouse(data, src):
    out = []
    for j in data.get("jobs", []):
        loc = (j.get("location") or {}).get("name", "")
        out.append(Job(src["name"], src["company"], j.get("title", "?"), [loc] if loc else [],
                       j.get("absolute_url", ""), ts_iso(j.get("first_published"))))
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
                       j.get("jobUrl", ""), ts_iso(j.get("publishedAt"))))
    return out


def parse_amazon(data, src):
    out = []
    for j in data.get("jobs", []):
        path = j.get("job_path") or f"/en/jobs/{j.get('id_icims', '')}"
        locs = [j.get("normalized_location") or "", j.get("location") or ""]
        locs = [l for l in dict.fromkeys(locs) if l]
        out.append(Job(src["name"], "Amazon", j.get("title", "?"), locs,
                       "https://www.amazon.jobs" + path, ts_fmt(j.get("posted_date"), "%B %d, %Y")))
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


def workday_public_base(src):
    """Human-facing board URL. myworkdaysite.com boards live under /recruiting/<tenant>/<site>."""
    base = src["base"].rstrip("/")
    if "myworkdaysite.com" in base:
        return f"{base}/recruiting/{src['tenant']}/{src['site']}"
    return f"{base}/{src['site']}"


def parse_workday(data, src, area_label=None, now=None):
    """area_label: set when results were already restricted to Seattle-area locations by a Workday
    location facet; a vague '3 Locations' is then known to include one of them."""
    out = []
    base = src["base"].rstrip("/")
    for j in data.get("jobPostings", []):
        loc = j.get("locationsText", "")
        if area_label and (not loc or re.fullmatch(r"\d+\s+locations?", loc.strip(), re.I)):
            loc = f"{loc} incl. {area_label}".strip()
        out.append(Job(src["name"], src["company"], j.get("title", "?"), [loc] if loc else [],
                       workday_public_base(src) + j.get("externalPath", ""),
                       ts_relative(j.get("postedOn"), now)))
    return out


def parse_google(d, src):
    """d = decoded data array of the 'ds:1' block embedded in Google's careers results page."""
    out = []
    for x in (d[0] if d else None) or []:
        try:
            jid, title = x[0], x[1]
            locs = [l[0] for l in (x[9] or []) if l]
            posted = x[12][0] if len(x) > 12 and x[12] else None
        except (IndexError, TypeError):
            continue
        out.append(Job(src["name"], (x[7] if len(x) > 7 and x[7] else "Google"), title, locs,
                       f"https://www.google.com/about/careers/applications/jobs/results/{jid}", posted,
                       entry=True if "EARLY" in src.get("target_levels", ["EARLY"]) else None))
    return out


def parse_apple(search, src):
    out = []
    for x in search.get("searchResults") or []:
        pid, slug = x.get("positionId") or x.get("id", ""), x.get("transformedPostingTitle", "")
        locs = [l.get("name") or l.get("city") or "" for l in x.get("locations") or []]
        out.append(Job(src["name"], "Apple", x.get("postingTitle", "?"), [l for l in locs if l],
                       f"https://jobs.apple.com/en-us/details/{pid}/{slug}".rstrip("/"),
                       ts_fmt(x.get("postingDate"), "%b %d, %Y", "%B %d, %Y")))
    return out


def parse_tiktok(data, src):
    out = []
    for x in ((data.get("data") or {}).get("job_post_list")) or []:
        c = x.get("city_info") or {}
        parts, node = [], c
        while node and len(parts) < 2:
            parts.append(node.get("en_name") or node.get("name") or "")
            node = node.get("parent")
        rt = ((x.get("recruit_type") or {}).get("en_name") or "")
        out.append(Job(src["name"], src.get("company", "TikTok"), x.get("title", "?"),
                       [", ".join(p for p in parts if p)], f"https://lifeattiktok.com/search/{x.get('id')}",
                       None, entry=True if re.search(r"grad|campus", rt, re.I) else None))
    return out


def parse_oracle(data, src):
    out = []
    base = src["base"].rstrip("/")
    for it in data.get("items") or []:
        for r in it.get("requisitionList") or []:
            locs = [r.get("PrimaryLocation") or ""]
            for s in r.get("secondaryLocations") or []:
                locs.append(s.get("Name", "") if isinstance(s, dict) else str(s))
            out.append(Job(src["name"], src["company"], r.get("Title", "?"), [l for l in locs if l],
                           f"{base}/hcmUI/CandidateExperience/en/sites/{src['site']}/job/{r.get('Id')}",
                           ts_fmt(r.get("PostedDate"), "%Y-%m-%d")))
    return out


def parse_smartrecruiters(data, src):
    out = []
    for p in data.get("content") or []:
        l = p.get("location") or {}
        loc = ", ".join(x for x in (l.get("city"), l.get("region"), l.get("country")) if x)
        out.append(Job(src["name"], src["company"], p.get("name", "?").strip(), [loc] if loc else [],
                       f"https://jobs.smartrecruiters.com/{src['token']}/{p.get('id')}",
                       ts_iso(p.get("releasedDate"))))
    return out


def parse_workable(data, src):
    out = []
    for j in data.get("jobs") or []:
        loc = ", ".join(x for x in (j.get("city"), j.get("state"), j.get("country")) if x)
        locs = [loc] + [", ".join(x for x in (l.get("city"), l.get("region"), l.get("country")) if x)
                        for l in j.get("locations") or [] if isinstance(l, dict)]
        url = j.get("url") or j.get("application_url") or             f"https://apply.workable.com/{src['token']}/j/{j.get('shortcode', '')}"
        out.append(Job(src["name"], src["company"], (j.get("title") or "?").strip(),
                       [l for l in dict.fromkeys(locs) if l], re.sub(r"/apply/?$", "", url),
                       ts_fmt(j.get("published_on"), "%Y-%m-%d")))
    return out


def parse_neogov(page, src):
    """HTML fragment from governmentjobs.com (NEOGOV), used by WA State, King County, Seattle, ..."""
    out = []
    for block in page.split('list-item" data-job-id="')[1:]:
        a = re.search(r'<a[^>]*href="([^"]+/jobs/\d+[^"]*)"[^>]*>(.*?)</a>', block, re.S)
        if not a:
            continue
        meta = re.search(r'class="list-meta">\s*<li>(.*?)</li>', block, re.S)
        loc = strip_html(meta.group(1)) if meta else ""
        out.append(Job(src["name"], src["company"], strip_html(a.group(2)), [loc] if loc else [],
                       urllib.parse.urljoin("https://www.governmentjobs.com", htmllib.unescape(a.group(1))), None))
    return out


def parse_usajobs(data, src):
    out = []
    for it in ((data.get("SearchResult") or {}).get("SearchResultItems")) or []:
        d = it.get("MatchedObjectDescriptor") or {}
        locs = [l.get("LocationName", "") for l in d.get("PositionLocation") or []]
        out.append(Job(src["name"], d.get("OrganizationName") or "US Federal", d.get("PositionTitle", "?"),
                       [l for l in locs if l], d.get("PositionURI", ""), ts_iso(d.get("PublicationStartDate"))))
    return out


_MD_LINK = re.compile(r'href="(https?://[^"]+)"|\]\((https?://[^)\s]+)\)')


def parse_markdown(text, src, now=None):
    """GitHub-README job tables (speedyapply, jobright, ...). Columns are found from each table's header."""
    out, cols, prev_company = [], None, ""
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            cols = None  # a table ends at the first non-table line
            continue
        cells = [c.strip() for c in re.split(r"(?<!\\)\|", line.strip("|"))]
        low = [strip_html(c).lower() for c in cells]
        if "company" in low:
            find = lambda *names: next((i for i, c in enumerate(low) if any(n in c for n in names)), None)
            cols = {"company": find("company"), "title": find("position", "role", "title", "job"),
                    "loc": find("location"), "age": find("age", "date", "posted")}
            continue
        if not cols or cols["title"] is None or set(line) <= set("|-: "):
            continue
        if "🔒" in line:  # closed
            continue
        get = lambda k: cells[cols[k]] if cols.get(k) is not None and cols[k] < len(cells) else ""
        company = strip_html(get("company")).replace("🔥", "").strip()
        if company in ("↳", "") or company.startswith("↳"):
            company = prev_company
        prev_company = company
        links = [a or b for i, c in enumerate(cells) if i != cols["company"] for a, b in _MD_LINK.findall(c)]
        links = [u for u in links if not re.search(r"imgur\.com|simplify\.jobs/p/|shields\.io", u)]
        if not links:
            continue
        locs = [l.strip() for l in re.split(r"\n|;", strip_html(get("loc"))) if l.strip()]
        locs = [l for l in locs if not re.fullmatch(r"\d+\s+locations?", l, re.I)]
        age = strip_html(get("age"))
        posted = ts_relative(age, now)
        if posted is None and age:
            posted = ts_fmt(f"{age} {datetime.now(timezone.utc).year}", "%b %d %Y", "%B %d %Y")
            if posted and posted > (now or time.time()) + 86400:  # "Dec 30" seen in January
                posted -= 365 * 86400
        out.append(Job(src["name"], company, strip_html(get("title")), locs, links[0], posted, entry=True))
    return out


def extract_af_data(page, key="ds:1"):
    """Pull the JSON 'data:' array out of an AF_initDataCallback({key: 'ds:1', ...}) script block."""
    i = page.find(f"AF_initDataCallback({{key: '{key}'")
    if i < 0:
        raise RuntimeError(f"no {key} block (page layout changed?)")
    j = page.find("data:", i) + 5
    k = page.find(", sideChannel:", j)
    return json.loads(page[j:k])


def extract_hydration(page):
    m = re.search(r'__staticRouterHydrationData\s*=\s*JSON\.parse\(("(?:[^"\\]|\\.)*")\)', page)
    if not m:
        raise RuntimeError("no hydration data (page layout changed?)")
    return json.loads(json.loads(m.group(1)))


# --------------------------------------------------------------------------- fetchers
def fetch_simplify(src):
    return parse_simplify(http_json(src["url"], timeout=90), src)


def fetch_jsonfeed(src):
    return parse_jsonfeed(http_json(src["url"], timeout=90), src)


def fetch_yc(src):
    return parse_yc(http_text(src.get("url", "https://www.ycombinator.com/jobs/location/seattle"),
                              accept="text/html"), src)


def fetch_eightfold(src):
    """Eightfold career sites. api = "pcsx" (newer tenants, e.g. Starbucks) or "v2" (e.g. Netflix)."""
    base, jobs, seen = src["base"].rstrip("/"), [], set()
    delay, first = src.get("page_delay", 3.0), True  # Eightfold allows ~1 request / 3s after a short burst
    for loc in src.get("locations", ["Seattle, WA"]):
        for q in src.get("queries", [""]):
            for page in range(src.get("max_pages", 3)):
                if not first:
                    time.sleep(delay)
                first = False
                qs = {"domain": src["domain"], "query": q, "location": loc, "start": page * 10}
                if src.get("api", "pcsx") == "pcsx":
                    data = http_json(f"{base}/api/pcsx/search?" + urllib.parse.urlencode(qs))
                    posts = (data.get("data") or {}).get("positions") or []
                else:
                    qs["num"] = 10
                    data = http_json(f"{base}/api/apply/v2/jobs?" + urllib.parse.urlencode(qs))
                    posts = data.get("positions") or []
                for p in posts:
                    if p.get("id") in seen:
                        continue
                    seen.add(p.get("id"))
                    locs = p.get("standardizedLocations") or p.get("locations") or [p.get("location", "")]
                    url = p.get("canonicalPositionUrl") or (base + p["positionUrl"] if p.get("positionUrl")
                                                            else f"{base}/careers/job/{p.get('id')}")
                    jobs.append(Job(src["name"], src["company"], p.get("name") or p.get("posting_name") or "?",
                                    [str(l) for l in locs if l], url,
                                    p.get("postedTs") or p.get("t_create") or None))
                if len(posts) < 10:
                    break
    return jobs


def fetch_jibe(src):
    """Jibe (Google Cloud Talent) career sites: <base>/api/jobs?location=...  (DocuSign, PNNL, ...)."""
    base, jobs = src["base"].rstrip("/"), []
    for q in src.get("queries", [""]):
        for page in range(1, src.get("max_pages", 3) + 1):
            qs = {"location": src.get("location", "Seattle, WA"), "stretch": src.get("radius_miles", 30),
                  "stretchUnit": "MILES", "page": page, "limit": 100}
            if q:
                qs["keywords"] = q
            data = http_json(f"{base}/api/jobs?" + urllib.parse.urlencode(qs))
            got = data.get("jobs") or []
            for x in got:
                d = x.get("data") or {}
                loc = ", ".join(v for v in (d.get("city"), d.get("state")) if v) or d.get("full_location") or ""
                jobs.append(Job(src["name"], src["company"], d.get("title") or "?", [loc],
                                f"{base}/jobs/{d.get('slug') or d.get('req_id')}",
                                ts_iso(str(d.get("posted_date") or "").replace("+0000", "+00:00"))))
            if len(got) < 100:
                break
    return jobs


def fetch_atlassian(src):
    """Atlassian publishes every opening in one JSON list."""
    jobs = []
    for x in http_json("https://www.atlassian.com/endpoint/careers/listings"):
        post = x.get("portalJobPost") or {}
        jobs.append(Job(src["name"], "Atlassian", x.get("title") or "?", list(x.get("locations") or []),
                        f"https://www.atlassian.com/company/careers/details/{x.get('id')}",
                        ts_fmt(post.get("updatedDate"), "%Y-%m-%d %I:%M %p")))
    return jobs


def fetch_rippling(src):
    """Rippling ATS public board."""
    jobs = []
    for x in http_json(f"https://api.rippling.com/platform/api/ats/v1/board/{src['token']}/jobs"):
        loc = (x.get("workLocation") or {}).get("label") or ""
        jobs.append(Job(src["name"], src["company"], x.get("name") or "?", [loc] if loc else [], x.get("url") or ""))
    return jobs


def fetch_markdown(src):
    return parse_markdown(http_text(src["url"], timeout=60, accept="text/plain"), src)


def fetch_greenhouse(src):
    return parse_greenhouse(http_json(f"https://boards-api.greenhouse.io/v1/boards/{src['token']}/jobs"), src)


def fetch_lever(src):
    return parse_lever(http_json(f"https://api.lever.co/v0/postings/{src['token']}?mode=json"), src)


def fetch_ashby(src):
    return parse_ashby(http_json(f"https://api.ashbyhq.com/posting-api/job-board/{src['token']}"), src)


def fetch_workable(src):
    return parse_workable(http_json(f"https://apply.workable.com/api/v1/widget/accounts/{src['token']}"), src)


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


def workday_area_facets(facets, loc_ok):
    """Find Workday location facet values that are in the Seattle area -> {facetParameter: [ids]}."""
    found = {}

    def walk(values, param):
        for v in values or []:
            if v.get("values"):
                walk(v["values"], v.get("facetParameter") or param)
            elif v.get("id") and loc_ok(v.get("descriptor", "")):
                found.setdefault(param, []).append(v["id"])

    for f in facets or []:
        if re.search(r"location", f.get("facetParameter", ""), re.I):
            walk(f.get("values"), f.get("facetParameter"))
    return found


def fetch_workday(src):
    jobs = []
    url = f"{src['base'].rstrip('/')}/wday/cxs/{src['tenant']}/{src['site']}/jobs"
    loc_ok = src["_filters"].loc_ok if src.get("_filters") else Filters({}).loc_ok
    for q in src.get("queries", ["software"]):
        first = http_json(url, "POST", {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": q})
        has_loc_facet = any(re.search(r"location", f.get("facetParameter", ""), re.I)
                            for f in first.get("facets") or [])
        facets = workday_area_facets(first.get("facets"), loc_ok) if src.get("location_facets", True) else {}
        if has_loc_facet and src.get("location_facets", True) and not facets:
            continue  # this board has no Seattle-area jobs for this query right now
        if not facets:  # board without location facets: old behaviour, filter on locationsText only
            jobs += parse_workday(first, src)
            pages, body, label = range(1, src.get("max_pages", 2)), {"appliedFacets": {}}, None
        else:
            pages, body, label = range(src.get("max_pages", 5)), {"appliedFacets": facets}, "Seattle-area WA"
        for page in pages:
            data = http_json(url, "POST", {**body, "limit": 20, "offset": page * 20, "searchText": q})
            got = parse_workday(data, src, label)
            jobs += got
            if len(got) < 20:
                break
    return jobs


def fetch_google(src):
    jobs = []
    for q in src.get("queries", [""]):
        params = [("location", l) for l in src.get("locations", ["Seattle, WA, USA", "Kirkland, WA, USA"])]
        params += [("target_level", t) for t in src.get("target_levels", ["EARLY"])]
        params += [("sort_by", "date")] + ([("q", q)] if q else [])
        for page in range(1, src.get("max_pages", 3) + 1):
            qs = urllib.parse.urlencode(params + [("page", page)])
            d = extract_af_data(http_html("https://www.google.com/about/careers/applications/jobs/results?" + qs))
            got = parse_google(d, src)
            jobs += got
            total = d[2] if len(d) > 2 and isinstance(d[2], int) else 0
            if not got or page * max(len(got), 20) >= total:
                break
    return jobs


def fetch_apple(src):
    jobs = []
    for q in src.get("queries", ["software", "engineer"]):
        for loc in src.get("locations", ["seattle-SEA"]):
            for page in range(1, src.get("max_pages", 2) + 1):
                qs = urllib.parse.urlencode({"location": loc, "sort": "newest", "search": q, "page": page})
                s = extract_hydration(http_html("https://jobs.apple.com/en-us/search?" + qs))
                got = parse_apple((s.get("loaderData") or {}).get("search") or {}, src)
                jobs += got
                if len(got) < 20:
                    break
    return jobs


def fetch_tiktok(src):
    jobs = []
    for q in src.get("queries", [""]):
        for offset in range(0, src.get("max_results", 600), 100):
            data = http_json("https://api.lifeattiktok.com/api/v1/public/supplier/search/job/posts", "POST",
                             {"keyword": q, "limit": 100, "offset": offset,
                              "location_code_list": src.get("location_codes", ["CT_157"])},
                             {"website-path": src.get("website_path", "tiktok")})
            got = parse_tiktok(data, src)
            jobs += got
            if len(got) < 100 or offset + 100 >= ((data.get("data") or {}).get("count") or 0):
                break
    return jobs


def fetch_oracle(src):
    jobs = []
    for q in src.get("queries", ["software"]):
        finder = (f"findReqs;siteNumber={src['site']},keyword={q},sortBy=POSTING_DATES_DESC,"
                  f"limit={src.get('limit', 50)}")
        if src.get("location_id"):  # some tenants ignore free-text location; filter by their location id
            finder += f",locationId={src['location_id']}"
        url = (f"{src['base'].rstrip('/')}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?"
               f"onlyData=true&expand=requisitionList.secondaryLocations&finder={urllib.parse.quote(finder, safe='=;,')}")
        jobs += parse_oracle(http_json(url), src)
    return jobs


def fetch_smartrecruiters(src):
    jobs = []
    for city in src.get("cities", ["Seattle", "Bellevue", "Redmond", "Kirkland"]):
        qs = urllib.parse.urlencode({"city": city, "limit": 100})
        jobs += parse_smartrecruiters(http_json(
            f"https://api.smartrecruiters.com/v1/companies/{src['token']}/postings?{qs}"), src)
    return jobs


def fetch_neogov(src):
    jobs = []
    for q in src.get("queries", [""]):
        for page in range(1, src.get("max_pages", 2) + 1):
            qs = urllib.parse.urlencode({"agency": src["agency"], "keywords": q, "sort": "PostingDate",
                                         "isDescendingSort": "true", "page": page})
            got = parse_neogov(http_html("https://www.governmentjobs.com/careers/home/index?" + qs,
                                         headers={"X-Requested-With": "XMLHttpRequest"}), src)
            jobs += got
            if len(got) < 10:
                break
    return jobs


def fetch_usajobs(src):
    hdr = {"Host": "data.usajobs.gov", "User-Agent": os.environ["USAJOBS_USER_AGENT"],
           "Authorization-Key": os.environ["USAJOBS_API_KEY"]}
    jobs = []
    for q in src.get("queries", ["software", "computer scientist", "information technology"]):
        qs = urllib.parse.urlencode({"Keyword": q, "LocationName": src.get("location", "Seattle, Washington"),
                                     "Radius": src.get("radius", 35), "ResultsPerPage": 100,
                                     "SortField": "opendate", "SortDirection": "desc", "DatePosted": 30})
        jobs += parse_usajobs(http_json("https://data.usajobs.gov/api/search?" + qs, headers=hdr), src)
    return jobs


FETCHERS = {"simplify": fetch_simplify, "markdown": fetch_markdown, "greenhouse": fetch_greenhouse,
            "lever": fetch_lever, "ashby": fetch_ashby, "amazon": fetch_amazon, "microsoft": fetch_microsoft,
            "workday": fetch_workday, "google": fetch_google, "apple": fetch_apple, "tiktok": fetch_tiktok,
            "oracle": fetch_oracle, "smartrecruiters": fetch_smartrecruiters, "neogov": fetch_neogov,
            "usajobs": fetch_usajobs, "workable": fetch_workable, "jsonfeed": fetch_jsonfeed, "yc": fetch_yc,
            "eightfold": fetch_eightfold, "jibe": fetch_jibe, "atlassian": fetch_atlassian, "rippling": fetch_rippling}


def normalize_sources(cfg, quiet=False):
    out = []
    filters = Filters(cfg)
    for s in cfg.get("sources", []):
        s = dict(s)
        if s.get("enabled", True) is False:
            continue
        missing = [e for e in s.get("requires_env", []) if not os.environ.get(e)]
        if missing:
            if not quiet:
                print(f"[source skipped] {s['type']}:{s.get('name') or s.get('company')}: set {', '.join(missing)}",
                      file=sys.stderr)
            continue
        s.setdefault("name", s.get("company") or s["type"])
        s["name"] = f"{s['type']}:{s['name']}"
        s["_filters"] = filters
        out.append(s)
    return out


def source_sig(src, cfg):
    pub = {k: v for k, v in src.items() if not k.startswith("_")}
    blob = json.dumps([pub, cfg.get("filters", {}), FILTER_VERSION], sort_keys=True, default=str)
    return hashlib.sha1(blob.encode()).hexdigest()[:12]


def fetch_source(src):
    t = time.time()
    try:
        jobs = FETCHERS[src["type"]](src)
        print(f"  fetched {src['name']}: {len(jobs)} in {time.time() - t:.1f}s", file=sys.stderr)
        return src["name"], jobs, None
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
        self.noncs_re = re.compile(f.get("exclude_noncs_regex", NONCS_RE_DEFAULT), re.I)
        self.entry_re = re.compile(f.get("entry_regex", ENTRY_RE_DEFAULT), re.I)
        self.strong_re = re.compile(ENTRY_STRONG_RE, re.I)
        self.intern_re = re.compile(f.get("intern_regex", INTERN_RE_DEFAULT), re.I)
        self.drop_interns = f.get("exclude_internships", True)
        self.drop_phd_interns = f.get("exclude_phd_internships", True)
        self.extra_exclude = [re.compile(x, re.I) for x in f.get("exclude_extra", [])]
        self._src_re = {}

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
            if codes & (US_OTHER_CODES | FOREIGN_CODES) or is_dc or any(w in l for w in FOREIGN_TOKENS) \
                    or any(re.search(r"\b" + n + r"\b", l) for n in US_OTHER_NAMES):
                return False
            return True
        if self.statewide and re.fullmatch(
                r"(washington|wa|washington state|washington, (united states|usa|us)|us, wa)", l):
            return True
        return self.remote and "remote" in l and bool(re.search(r"\bwa\b|washington|\bus\b|united states", l))

    def matching_locations(self, job: Job):
        return [l for l in job.locations if self.loc_ok(l)]

    def display_loc(self, job: Job) -> str:
        """Just the Seattle-area part of 'Denver, CO; San Francisco, CA; Seattle, WA' style strings."""
        parts = []
        for l in self.matching_locations(job):
            bits = [b.strip() for b in re.split(r"[;|]| or ", l) if b.strip()]
            parts += [b for b in bits if self.loc_ok(b)] or [l]
        return "; ".join(dict.fromkeys(parts[:2]))

    def _per_source(self, src, key):
        """Optional per-source overrides of title_regex / exclude_title_regex / exclude_noncs_regex."""
        if key not in src:
            return None
        ck = (key, src[key])
        if ck not in self._src_re:
            self._src_re[ck] = re.compile(src[key], re.I) if src[key] else None
        return self._src_re[ck]

    def passes(self, job: Job, src: dict) -> bool:
        if not self.matching_locations(job):
            return False
        if POSTDOC_RE.search(job.title):
            return False
        if self.is_intern(job, src):
            if self.drop_interns or src.get("exclude_internships"):
                return False
            if self.drop_phd_interns and re.search(r"\bph\.?d\b|doctoral", job.title, re.I):
                return False
        elif src.get("internships_only"):
            return False
        if any(r.search(job.title) for r in self.extra_exclude):
            return False
        if src.get("exclude_company_regex") and re.search(src["exclude_company_regex"], job.company or "", re.I):
            return False
        if src.get("apply_title_filters", src.get("type") not in CURATED_TYPES):
            title_re = self._per_source(src, "title_regex") or self.title_re
            senior_re = self._per_source(src, "exclude_title_regex") if "exclude_title_regex" in src \
                else self.senior_re
            noncs_re = self._per_source(src, "exclude_noncs_regex") if "exclude_noncs_regex" in src \
                else self.noncs_re
            if not title_re.search(job.title):
                return False
            if noncs_re and noncs_re.search(job.title):
                return False
            if senior_re and senior_re.search(job.title) and not self.strong_re.search(job.title):
                return False
            if src.get("entry_only") and not self.is_entry(job):
                return False
        return True

    def is_intern(self, job: Job, src: dict | None = None) -> bool:
        """Internship sources (internships = true) mark everything as one; elsewhere decide from the title."""
        return bool((src or {}).get("internships")) or bool(self.intern_re.search(job.title))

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
    return {"version": 2, "jobs": {}, "seeded": [], "sources": {}}


def save_state(path: Path, state):
    state["saved_at"] = int(time.time())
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


def age_text(posted, now):
    if not posted:
        return ""
    h = max(0, (now - posted) / 3600)
    return "posted just now" if h < 1 else f"posted {h:.0f}h ago" if h < 48 else f"posted {h / 24:.0f}d ago"


# --------------------------------------------------------------------------- core
def process(cfg, state, results, filters, notifier, now, srcs_by_name, extra_jobs=None):
    """Diff fetched results against state. Returns (pending_notifications, open_rows, seeded, fail_alerts).
    extra_jobs: records from another jobwatch's state (read-only), so a job it already found isn't re-alerted."""
    jobs = state["jobs"]
    ct_index = {}
    for k, r in list((extra_jobs or {}).items()) + list(jobs.items()):
        ct_index.setdefault(make_ct(r["company"], r["title"]), r["source"])
    pending, open_rows = [], []
    seeded_counts, fail_alerts = {}, []
    notify_cfg = cfg.get("notify", {})
    fail_after = notify_cfg.get("fail_alert_after", 6)
    transient_hours = notify_cfg.get("transient_alert_hours", 24)

    for name, fetched, err in results:
        st = state["sources"].setdefault(name, {"fail": 0, "alerted": False})
        src = srcs_by_name[name]
        if err:
            if not err.startswith(SKIPPED):  # rotated out / throttled this run: not a failure
                st["fail"] += 1
                st.setdefault("fail_since", now)
                print(f"[source failed] {name}: {err}", file=sys.stderr)
                # Rate limits and timeouts usually clear up by themselves: only alert if one lasts
                # transient_alert_hours. Other errors (404, changed API) alert after fail_after runs.
                # Either way, at most one alert per source per week, even if it keeps flapping.
                due = (now - st["fail_since"] >= transient_hours * 3600) if is_transient(err) \
                    else st["fail"] >= fail_after
                if due and not st["alerted"] and now - st.get("alerted_at", 0) > 7 * 86400:
                    st["alerted"], st["alerted_at"] = True, now
                    fail_alerts.append((name, err))
            # keep showing last known jobs for this source
            for k, r in jobs.items():
                if r["source"] == name and now - r["last_seen"] < 3 * 86400:
                    open_rows.append(r)
            continue
        st["fail"], st["alerted"] = 0, False
        st.pop("fail_since", None)
        sig = source_sig(src, cfg)
        # A new source, or one whose settings/filters changed, is seeded silently: everything it
        # returns right now is recorded as already-open, so you aren't flooded with old jobs.
        first_time = name not in state["seeded"] or st.get("sig") != sig
        max_age = src.get("max_age_days", cfg.get("filters", {}).get("max_age_days", 14)) * 86400
        matched = [j for j in fetched if filters.passes(j, src)]
        for j in matched:
            if not j.url:
                continue
            k1, k2 = j.k_url(), j.k_ct()
            intern = filters.is_intern(j, src)
            entry = filters.is_entry(j) and not intern
            loc = filters.display_loc(j)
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
                   "last_seen": int(now), "posted": j.posted, "new": not first_time, "intern": intern}
            jobs[k1] = rec
            ct_index.setdefault(k2, name)
            open_rows.append(rec)
            if first_time:
                seeded_counts[name] = seeded_counts.get(name, 0) + 1
            elif not duplicate and not too_old:
                pending.append(rec)
        if first_time:
            if name not in state["seeded"]:
                state["seeded"].append(name)
            seeded_counts.setdefault(name, 0)
        st["sig"] = sig

    # prune stale records (60 days unseen)
    for k in [k for k, r in jobs.items() if now - r["last_seen"] > 60 * 86400]:
        del jobs[k]
    return pending, open_rows, seeded_counts, fail_alerts


def send_notifications(cfg, notifier, pending, seeded_counts, fail_alerts, now=None):
    now = now or time.time()
    cap = cfg.get("notify", {}).get("max_per_run", 15)
    other_prio = cfg.get("notify", {}).get("non_entry_priority", 3)
    pending.sort(key=lambda r: (not r["entry"], -(r.get("posted") or r["first_seen"])))
    intern_prio = cfg.get("notify", {}).get("intern_priority", 4)
    for r in pending[:cap]:
        if r.get("intern"):
            star, prio, tag = "🏫 Intern · ", intern_prio, "school"
        elif r["entry"]:
            star, prio, tag = "🎓 ", 4, "mortar_board"
        else:
            star, prio, tag = "", other_prio, "briefcase"
        extra = "  ·  ".join(x for x in (r["loc"], age_text(r.get("posted"), now),
                                          "via " + r["source"].split(":")[0]) if x)
        notifier.send(f"{star}{r['company']}: {r['title']}", extra, r["url"], priority=prio, tags=[tag])
    if len(pending) > cap:
        notifier.send(f"+{len(pending) - cap} more new jobs", "See OPEN_JOBS.md in your repo for the full list.",
                      priority=3, tags=["inbox_tray"])
    total_seeded = sum(seeded_counts.values())
    if seeded_counts:
        notifier.send("jobwatch is live",
                      f"Tracking {total_seeded} currently-open matching roles from "
                      f"{len(seeded_counts)} new or changed source(s). You'll be alerted only for new ones. "
                      "Open roles are listed in OPEN_JOBS.md.", priority=2, tags=["white_check_mark"])
    if len(fail_alerts) == 1:
        name, err = fail_alerts[0]
        notifier.send(f"jobwatch source failing: {name}", err[:200], priority=3, tags=["warning"])
    elif fail_alerts:
        notifier.send(f"jobwatch: {len(fail_alerts)} sources failing",
                      "\n".join(f"{n}: {e[:90]}" for n, e in fail_alerts[:10]), priority=3, tags=["warning"])


def write_open_jobs(path: Path, rows):
    seen, uniq = set(), []
    for r in rows:
        if r["url"] not in seen:
            seen.add(r["url"]); uniq.append(r)
    uniq.sort(key=lambda r: (not r["entry"], -(r.get("posted") or r["first_seen"])))
    full = [r for r in uniq if not r.get("intern")]
    interns = [r for r in uniq if r.get("intern")]
    esc = lambda s: str(s).replace("|", "\\|")
    head = ["| | Company | Title | Location | Posted | First seen (UTC) | Link |", "|---|---|---|---|---|---|---|"]

    def table(rows, mark):
        out = []
        for r in rows[:800]:
            ts = time.strftime("%Y-%m-%d", time.gmtime(r["first_seen"]))
            posted = time.strftime("%Y-%m-%d", time.gmtime(r["posted"])) if r.get("posted") else ""
            out.append(f"| {mark(r)} | {esc(r['company'])} | {esc(r['title'])} | "
                       f"{esc(r['loc'])} | {posted} | {ts} | [apply]({r['url']}) |")
        return out

    lines = ["# Open matching jobs", "",
             f"_{len(full)} full-time roles and {len(interns)} internships. 🎓 = looks entry-level / new-grad. "
             "Newest first within each group._", "", "## Full-time", ""]
    lines += head + table(full, lambda r: "🎓" if r["entry"] else "")
    lines += ["", "## Internships", "",
              "_Most want students returning to school; check each posting's eligibility (graduation date, "
              "enrollment) before applying._", ""]
    lines += head + table(interns, lambda r: "🏫")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------- trends
# Rough job-type buckets, matched on the title in this order (first match wins).
JOB_TYPES = [
    ("Data engineering / analytics", r"\bdata (engineer|analyst|scien)|analytics|business intelligence|\bbi\b"),
    ("ML / AI / applied science", r"machine learning|\bml\b|\bai\b|applied scien|research scien|deep learning|"
                                  r"\bllms?\b|computer vision|perception|\bnlp\b"),
    ("Security", r"secur|cyber"),
    ("QA / test automation", r"\bqa\b|quality (assurance|engineer)|\btest(ing)?\b|\bsdet\b|\bverification\b"),
    ("Embedded / firmware / hardware", r"embedded|firmware|hardware|fpga|asic|electrical|silicon|\brf\b|robotics"),
    ("Infra / cloud / DevOps / SRE", r"infrastructure|devops|\bsre\b|reliability|cloud|platform|network|"
                                     r"systems engineer|kubernetes|release|build engineer"),
    ("Frontend / mobile / XR", r"front[\s-]?end|\bui\b|\bios\b|android|mobile|\bxr\b|\bvr\b|\bweb\b"),
    ("Solutions / support / sales eng", r"solutions|support|customer|sales|technical account|implementation|consult"),
    ("General SWE / SDE", r"software|developer|\bsde\b|\bswe\b|programmer|engineer"),
]
_JOB_TYPES_RE = [(n, re.compile(rx, re.I)) for n, rx in JOB_TYPES]


def classify_job(title: str) -> str:
    for name, rx in _JOB_TYPES_RE:
        if rx.search(title or ""):
            return name
    return "Other"


def week_counts(jobs, start, end, intern_re=None):
    """Unique roles (by company+title) that appeared in [start, end): a real posting date in the window,
    or, for sources without dates, first seen in the window as a genuinely new (non-seeded) job."""
    uniq, interns = {}, set()
    for r in jobs.values():
        when = r.get("posted") or (r["first_seen"] if r.get("new") else None)
        if not when or not start <= when < end:
            continue
        key = r.get("ct") or make_ct(r["company"], r["title"])
        if r.get("intern") or (intern_re and intern_re.search(r["title"])):
            interns.add(key)
            continue
        uniq.setdefault(key, r)
    types, companies = {}, {}
    for r in uniq.values():
        t = classify_job(r["title"])
        types[t] = types.get(t, 0) + 1
        companies[r["company"]] = companies.get(r["company"], 0) + 1
    return types, companies, len(uniq), len(interns)


def _rank(d):
    return sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))


def build_trends(jobs, now, intern_re=None, weeks=4):
    """Markdown report: this week's job-type ranking vs last week, a few weeks of history, top companies."""
    wk = 7 * 86400
    hist = [week_counts(jobs, now - (i + 1) * wk, now - i * wk, intern_re) for i in range(weeks)]
    (cur, comp, total, icur), (prev, _, ptotal, iprev) = hist[0], hist[1]
    lines = ["# Job-type trends", "",
             f"_Updated {time.strftime('%Y-%m-%d %H:%M', time.gmtime(now))} UTC. Unique full-time roles "
             "(internships excluded) that were posted, or first appeared, in each 7-day window. Roles from "
             "sources without posting dates only count once jobwatch has seen them appear as new._", "",
             f"## Last 7 days: {total} roles (previous 7 days: {ptotal})", "",
             f"Plus **{icur} internships** (previous 7 days: {iprev}), listed separately in OPEN_JOBS.md.", "",
             "| # | Job type | Roles | Share | Prev. week | Change |", "|---|---|---|---|---|---|"]
    for i, (t, n) in enumerate(_rank(cur), 1):
        p = prev.get(t, 0)
        lines.append(f"| {i} | {t} | {n} | {100 * n / max(total, 1):.0f}% | {p} | {n - p:+d} |")
    gone = [t for t in prev if t not in cur]
    for t in sorted(gone):
        lines.append(f"| - | {t} | 0 | 0% | {prev[t]} | {-prev[t]:+d} |")
    names = [n for n, _ in JOB_TYPES] + ["Other"]
    lines += ["", f"## Last {weeks} weeks (newest first)", "",
              "| Job type | " + " | ".join("this wk" if i == 0 else f"{i} wk ago" for i in range(weeks)) + " |",
              "|---|" + "---|" * weeks]
    for t in names:
        row = [h[0].get(t, 0) for h in hist]
        if any(row):
            lines.append(f"| {t} | " + " | ".join(map(str, row)) + " |")
    lines.append("| **Total full-time** | " + " | ".join(str(h[2]) for h in hist) + " |")
    lines.append("| Internships | " + " | ".join(str(h[3]) for h in hist) + " |")
    lines += ["", "## Most active companies, last 7 days", ""]
    lines += [f"- {c}: {n}" for c, n in _rank(comp)[:10]] or ["- (none yet)"]
    return "\n".join(lines) + "\n", cur, prev, total, icur


def weekly_summary_due(cfg, state, now):
    """True once per ISO week, at/after the configured weekday + UTC hour (default Monday 16:00 UTC = 8am PT)."""
    n = cfg.get("notify", {})
    if not n.get("weekly_summary", True):
        return False
    days = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    day = days.index(str(n.get("weekly_summary_day", "mon"))[:3].lower())
    t = time.gmtime(now)
    week = time.strftime("%G-W%V", t)
    if state.get("summary_week") == week:
        return False
    if (t.tm_wday, t.tm_hour) < (day, n.get("weekly_summary_hour_utc", 16)):
        return False
    state["summary_week"] = week
    return True


def send_weekly_summary(notifier, cur, prev, total, interns=0):
    top = _rank(cur)[:5]
    if not top:
        msg = "No new matching roles in the last 7 days."
    else:
        msg = "\n".join(f"{i}. {t}: {n} ({n - prev.get(t, 0):+d})" for i, (t, n) in enumerate(top, 1))
    notifier.send(f"jobwatch weekly: {total} new roles + {interns} internships",
                  msg + "\nFull breakdown in TRENDS.md.",
                  priority=2, tags=["bar_chart"])


SKIPPED = "skipped"
SERIAL_TYPES = {"workday"}  # one shared platform: fetch its sites one at a time, not in a burst
# "not JSON" is usually an HTML maintenance/error page served during a platform outage (e.g. Workday
# going down for a couple of hours), so it gets the same 24h grace as 5xx errors. A site that has moved
# for good still alerts, just a day later.
TRANSIENT_RE = re.compile(r"429|too many requests|timed out|timeout|HTTP Error 5\d\d|urlopen error|"
                          r"temporar|connection (reset|refused|aborted)|not JSON", re.I)


def is_transient(err: str) -> bool:
    return bool(TRANSIENT_RE.search(err or ""))


def fetch_serial(sources, gap=1.0):
    """Fetch one by one. After a rate-limit answer, skip the rest of the group for this run instead of
    hammering a platform that has asked us to slow down."""
    out, throttled = [], False
    for i, src in enumerate(sources):
        if throttled:
            out.append((src["name"], None, f"{SKIPPED}: platform rate-limited earlier in this run"))
            continue
        if i:
            time.sleep(gap)
        r = fetch_source(src)
        out.append(r)
        throttled = bool(r[2] and re.search(r"429|too many requests", r[2], re.I))
    return out


def fetch_all(sources, workers=16):
    serial, rest = {}, []
    for src in sources:
        (serial.setdefault(src["type"], []) if src["type"] in SERIAL_TYPES else rest).append(src)
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(fetch_serial, group) for group in serial.values()]
        res = list(ex.map(fetch_source, rest))
        for f in futs:
            res += f.result()
    order = {src["name"]: i for i, src in enumerate(sources)}
    return sorted(res, key=lambda r: order[r[0]])


def rotation_split(sources, cfg, run_n):
    """[rotate] workday = 3 -> each run fetches a third of the Workday sources (so each is still checked
    every 15 minutes on a 5-minute schedule). Returns (fetch_now, rotated_out_names)."""
    rot = cfg.get("rotate", {"workday": 3})
    groups = {}
    for src in sources:
        if int(rot.get(src["type"], 1)) > 1:
            groups.setdefault(src["type"], []).append(src)
    out = set()
    for t, group in groups.items():
        k = int(rot[t])
        out |= {src["name"] for i, src in enumerate(group) if i % k != run_n % k}
    return [src for src in sources if src["name"] not in out], sorted(out)


def load_extra_jobs(paths):
    """Jobs and save times from other jobwatch state files (missing files are skipped)."""
    jobs, saved = {}, {}
    for p in paths or []:
        p = Path(p)
        if p.exists():
            st = load_state(p)
            jobs.update(st["jobs"])
            saved[str(p)] = st.get("saved_at", 0)
    return jobs, saved


def check_helper_stale(cfg, state, notifier, saved, skip_types, now):
    """When some source types are left to another checker, alert (at most daily) if it stopped saving."""
    hours = cfg.get("notify", {}).get("helper_stale_hours", 2)
    stale = [p for p, t in saved.items() if now - t > hours * 3600] if saved else ["(no state file yet)"]
    if stale and now - state.get("stale_alert_at", 0) > 86400:
        state["stale_alert_at"] = now
        notifier.send(f"jobwatch: the {'/'.join(sorted(skip_types))} checker has stopped",
                      f"No update from it for over {hours}h ({', '.join(stale)}). Check that the computer running it is on "
                      "(and logged in), or remove "
                      "the JOBWATCH_SKIP_TYPES repository variable so GitHub checks those sites again.",
                      priority=3, tags=["warning"])


def run_once(cfg, state_path, open_path, dry_run=False, fetcher=fetch_all, now=None, trends_path=None,
             only_types=None, skip_types=None, rotate=True, extra_states=(), state_only=False):
    now = now if now is not None else time.time()
    sources = normalize_sources(cfg)
    if only_types:
        sources = [x for x in sources if x["type"] in only_types]
    if skip_types:
        sources = [x for x in sources if x["type"] not in skip_types]
    by_name = {s["name"]: s for s in sources}
    filters = Filters(cfg)
    state = load_state(state_path)
    extra_jobs, extra_saved = load_extra_jobs(extra_states)
    notifier = Notifier(dry_run=dry_run)
    if not notifier.configured() and not dry_run:
        print("warning: NTFY_TOPIC / DISCORD_WEBHOOK_URL not set; alerts are only printed.", file=sys.stderr)
    t = time.time()
    if rotate:
        run_n = state.get("run_n", 0)
        state["run_n"] = run_n + 1
        fetch_now, rotated = rotation_split(sources, cfg, run_n)
    else:
        fetch_now, rotated = sources, []
    results = fetcher(fetch_now) + [(n, None, f"{SKIPPED}: rotated out this run") for n in rotated]
    pending, open_rows, seeded, fails = process(cfg, state, results, filters, notifier, now, by_name, extra_jobs)
    send_notifications(cfg, notifier, pending, seeded, fails, now)
    if skip_types and extra_states:
        check_helper_stale(cfg, state, notifier, extra_saved, skip_types, now)
    if not state_only:
        # Reports cover this run's jobs plus those the other checker found (still open in the last 3 days).
        own = {r["url"] for r in open_rows}
        open_rows += [r for r in extra_jobs.values() if now - r["last_seen"] < 3 * 86400 and r["url"] not in own
                      and r["source"].split(":")[0] in (skip_types or ())]
        report, cur, prev, total, interns = build_trends({**extra_jobs, **state["jobs"]}, now, filters.intern_re)
        if weekly_summary_due(cfg, state, now):
            send_weekly_summary(notifier, cur, prev, total, interns)
    if not dry_run:
        save_state(state_path, state)
        if not state_only:
            write_open_jobs(open_path, open_rows)
            Path(trends_path or Path(open_path).with_name("TRENDS.md")).write_text(report, encoding="utf-8")
    ok = sum(1 for _, _, e in results if not e)
    skipped = sum(1 for _, _, e in results if e and e.startswith(SKIPPED))
    print(f"done in {time.time() - t:.0f}s: {ok}/{len(results) - skipped} sources ok ({skipped} skipped), "
          f"{len(pending)} new, "
          f"{sum(seeded.values())} seeded")
    return pending


def select(sources, only):
    return [s for s in sources if not only or only.lower() in s["name"].lower()]


def cmd_check(cfg, only=None):
    filters = Filters(cfg)
    sources = select(normalize_sources(cfg), only)
    by_name = {s["name"]: s for s in sources}
    bad = 0
    for name, jobs, err in fetch_all(sources):
        if err:
            bad += 1
            print(f"FAIL  {name}: {err}")
            continue
        m = [j for j in jobs if filters.passes(j, by_name[name])]
        i = sum(1 for j in m if filters.is_intern(j, by_name[name]))
        e = sum(1 for j in m if filters.is_entry(j) and not filters.is_intern(j, by_name[name]))
        warn = "   <- 0 fetched: check token/site" if not jobs else ""
        print(f"OK    {name}: {len(jobs)} fetched, {len(m)} match ({e} entry-level, {i} internships){warn}")
    print(f"\n{len(sources) - bad}/{len(sources)} sources OK")


def cmd_list(cfg, only=None):
    filters = Filters(cfg)
    rows = []
    sources = select(normalize_sources(cfg), only)
    by_name = {s["name"]: s for s in sources}
    for name, jobs, err in fetch_all(sources):
        if err:
            print(f"# {name} failed: {err}", file=sys.stderr)
            continue
        rows += [("🏫" if filters.is_intern(j, by_name[name]) else "🎓" if filters.is_entry(j) else "  ", j)
                 for j in jobs if filters.passes(j, by_name[name])]
    seen = set()
    for mark, j in sorted(rows, key=lambda x: (x[0] != "🎓", x[0] == "🏫", -(x[1].posted or 0))):
        if j.k_url() in seen:
            continue
        seen.add(j.k_url())
        print(f"{mark} {j.company:22.22} {j.title:55.55} "
              f"{filters.display_loc(j)[:28]:28} {j.url}")


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=str(HERE / "config.toml"))
    ap.add_argument("--state", default=str(HERE / "state" / "seen.json"))
    ap.add_argument("--open-jobs", default=str(HERE / "OPEN_JOBS.md"))
    ap.add_argument("--loop", type=int, metavar="SECONDS")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--only", metavar="TEXT", help="with --check/--list: only sources whose name contains TEXT")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--test-notify", action="store_true")
    types = lambda v: {t.strip() for t in v.split(",") if t.strip()}
    ap.add_argument("--only-types", type=types, metavar="T1,T2", help="only fetch sources of these types")
    ap.add_argument("--skip-types", type=types, metavar="T1,T2",
                    default=types(os.environ.get("JOBWATCH_SKIP_TYPES", "")),
                    help="don't fetch these types (default: $JOBWATCH_SKIP_TYPES), e.g. when a helper checks them")
    ap.add_argument("--no-rotate", action="store_true", help="ignore [rotate]: fetch every source each run")
    ap.add_argument("--extra-state", action="append", default=[], metavar="PATH",
                    help="another jobwatch state file: used to avoid duplicate alerts and in the reports")
    ap.add_argument("--state-only", action="store_true",
                    help="save state only: don't write OPEN_JOBS.md / TRENDS.md or send the weekly digest")
    a = ap.parse_args(argv)
    cfg = tomllib.loads(Path(a.config).read_text(encoding="utf-8"))
    if a.test_notify:
        n = Notifier()
        n.send("jobwatch test", "If you can read this, notifications work.", "https://github.com", 3, ["tada"])
        return 0 if n.configured() else 1
    if a.check:
        cmd_check(cfg, a.only); return 0
    if a.list:
        cmd_list(cfg, a.only); return 0
    while True:
        try:
            run_once(cfg, Path(a.state), Path(a.open_jobs), a.dry_run, only_types=a.only_types,
                     skip_types=a.skip_types, rotate=not a.no_rotate, extra_states=a.extra_state,
                     state_only=a.state_only)
        except Exception as e:  # keep a local --loop alive through transient errors
            if not a.loop:
                raise
            print(f"run failed: {e}", file=sys.stderr)
        if not a.loop:
            return 0
        time.sleep(a.loop)


if __name__ == "__main__":
    sys.exit(main())
