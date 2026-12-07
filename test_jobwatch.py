import json
import tempfile
import time
import unittest
from pathlib import Path

import jobwatch as jw

CFG = {"filters": {}, "notify": {"max_per_run": 15, "fail_alert_after": 3, "weekly_summary": False},
       "sources": [{"type": "simplify", "name": "newgrad", "url": "x"},
                   {"type": "greenhouse", "company": "Stripe", "token": "stripe"},
                   {"type": "amazon", "name": "sea"}]}


def sj(title, loc, url, company="Acme", cat="Software", posted=None, active=True):
    return {"company_name": company, "title": title, "locations": loc, "url": url, "category": cat,
            "active": active, "is_visible": True, "date_posted": posted or time.time() - 3600}


class Loc(unittest.TestCase):
    def test_locations(self):
        import tomllib
        f = jw.Filters(tomllib.loads(Path("config.toml").read_text()))
        yes = ["Seattle, WA", "Bellevue", "US, WA, Seattle", "Seattle, US", "Bellevue, Washington, United States",
               "Washington", "Redmond, WA", "Kent, WA"]
        no = ["Kent, OH", "Redmond, OR", "Bellevue, NE", "Kirkland, QC, Canada", "Washington, DC", "Vancouver, WA",
              "Remote", "", "Everett, MA", "Auburn, Alabama", "Kirkland, Quebec"]
        for l in yes:
            self.assertTrue(f.loc_ok(l), l)
        for l in no:
            self.assertFalse(f.loc_ok(l), l)

    def test_remote_flag(self):
        cfg = {"filters": {"include_remote": True}}
        self.assertTrue(jw.Filters(cfg).loc_ok("Remote - WA"))
        self.assertFalse(jw.Filters(cfg).loc_ok("Remote - Germany"))


class Titles(unittest.TestCase):
    def test_entry_and_senior(self):
        f = jw.Filters(CFG)
        gh = {"type": "greenhouse"}
        mk = lambda t: jw.Job("s", "C", t, ["Seattle, WA"], "u")
        self.assertTrue(f.passes(mk("Software Engineer, Backend"), gh))
        self.assertFalse(f.passes(mk("Senior Software Engineer"), gh))
        self.assertFalse(f.passes(mk("Software Engineer II"), gh))
        self.assertFalse(f.passes(mk("Engineering Manager"), gh))
        self.assertFalse(f.passes(mk("Account Executive"), gh))
        self.assertTrue(f.is_entry(mk("Software Development Engineer - 2027 (US)")))
        self.assertTrue(f.is_entry(mk("Associate Software Engineer")))
        self.assertTrue(f.is_entry(mk("New Grad Software Engineer")))
        self.assertTrue(f.is_entry(mk("Software Engineer I")))
        self.assertFalse(f.is_entry(mk("Software Engineer, Backend")))
        self.assertTrue(f.passes(mk("Software Engineer, Backend"), {"type": "simplify"}))
        self.assertFalse(f.passes(mk("Software Engineer, Backend"), {"type": "greenhouse", "entry_only": True}))


class Parsers(unittest.TestCase):
    def test_simplify_inactive_and_category(self):
        data = [sj("A", ["Seattle, WA"], "u1"), sj("B", ["Seattle, WA"], "u2", active=False),
                sj("C", ["Seattle, WA"], "u3", cat="Hardware")]
        out = jw.parse_simplify(data, {"name": "simplify:newgrad", "categories": ["Software"]})
        self.assertEqual([j.title for j in out], ["A"])

    def test_greenhouse(self):
        d = {"jobs": [{"title": "SWE", "location": {"name": "Seattle, WA"}, "absolute_url": "https://x/1"}]}
        j = jw.parse_greenhouse(d, {"name": "n", "company": "Stripe"})[0]
        self.assertEqual((j.company, j.locations, j.url), ("Stripe", ["Seattle, WA"], "https://x/1"))

    def test_lever_ashby_amazon_ms_workday(self):
        l = jw.parse_lever([{"text": "SWE", "categories": {"location": "Seattle, WA"}, "hostedUrl": "u",
                             "createdAt": 1700000000000}], {"name": "n", "company": "P"})[0]
        self.assertEqual(l.posted, 1700000000)
        a = jw.parse_ashby({"jobs": [{"title": "SWE", "location": "Seattle", "jobUrl": "u",
                                      "secondaryLocations": [{"location": "Bellevue"}]},
                                     {"title": "hidden", "isListed": False}]}, {"name": "n", "company": "O"})
        self.assertEqual(len(a), 1); self.assertEqual(a[0].locations, ["Seattle", "Bellevue"])
        am = jw.parse_amazon({"jobs": [{"title": "SDE", "job_path": "/en/jobs/3177934/software-development-engineer",
                                        "normalized_location": "Seattle, Washington, USA"}]}, {"name": "n"})[0]
        self.assertEqual(am.url, "https://www.amazon.jobs/en/jobs/3177934/software-development-engineer")
        ms = jw.parse_microsoft({"operationResult": {"result": {"jobs": [
            {"jobId": "123", "title": "SWE", "properties": {"locations": ["Redmond, Washington, United States"]}}]}}},
            {"name": "n"})[0]
        self.assertTrue(ms.url.endswith("/123"))
        wd = jw.parse_workday({"jobPostings": [{"title": "SWE", "externalPath": "/job/Seattle/x_R1",
                                                "locationsText": "Seattle, WA"}]},
                              {"name": "n", "company": "T", "base": "https://t.wd1.myworkdayjobs.com/", "site": "External"})[0]
        self.assertEqual(wd.url, "https://t.wd1.myworkdayjobs.com/External/job/Seattle/x_R1")

    def test_canonical_url(self):
        self.assertEqual(jw.canonical_url("https://www.amazon.jobs/en/jobs/3177934/slug?x=1"),
                         jw.canonical_url("https://amazon.jobs/jobs/3177934"))
        self.assertEqual(jw.canonical_url("https://A.com/p/?utm_source=x&ref=y#f"), "a.com/p")

    def test_canonical_url_keeps_job_ids(self):
        c = jw.canonical_url
        # ids in ?gh_jid= on a company careers page must not collapse into one key
        self.assertNotEqual(c("https://stripe.com/jobs/search?gh_jid=5416444"),
                            c("https://stripe.com/jobs/search?gh_jid=5601879"))
        self.assertEqual(c("https://stripe.com/jobs/search?gh_jid=5416444"),
                         c("https://boards.greenhouse.io/stripe/jobs/5416444"))
        self.assertNotEqual(c("https://boards.greenhouse.io/embed/job_app?token=1"),
                            c("https://boards.greenhouse.io/embed/job_app?token=2"))
        self.assertNotEqual(c("https://careers.oracle.com/jobs/#en/sites/jobsearch/job/346357"),
                            c("https://careers.oracle.com/jobs/#en/sites/jobsearch/job/347942"))
        self.assertNotEqual(c("https://go.vansh.nyc/Ig"), c("https://go.vansh.nyc/iG"))
        self.assertEqual(c("https://x.com/job?id=7&utm_source=a"), c("https://x.com/job?utm_campaign=b&id=7"))


class NewTitles(unittest.TestCase):
    def setUp(self):
        self.f = jw.Filters(CFG)
        self.mk = lambda t: jw.Job("s", "C", t, ["Seattle, WA"], "u")

    def test_new_grad_overrides_level_words(self):
        gh = {"type": "greenhouse"}
        self.assertTrue(self.f.passes(self.mk("Software Engineer II, Early Career"), gh))
        self.assertTrue(self.f.passes(self.mk("New Graduate Engineer, Software - '26/'27 (Starlink)"), gh))
        for t in ["Engineer 3, Sensor - SSP", "Software Engineering SMTS", "Mgr, Software Development",
                  "Battery Test Engineer", "Mechanical Engineer", "Data Annotation Specialist",
                  "Software Engineer III, Payments", "Supervisor, Quality Assurance"]:
            self.assertFalse(self.f.passes(self.mk(t), gh), t)

    def test_internships_dropped_everywhere(self):
        for src in ({"type": "greenhouse"}, {"type": "simplify"}, {"type": "markdown"}):
            self.assertFalse(self.f.passes(self.mk("Software Engineer Intern"), src))
            self.assertFalse(self.f.passes(self.mk("Software Engineering Internship - Summer 2027"), src))
        self.assertTrue(self.f.passes(self.mk("Software Engineer, Internal Tools"), {"type": "greenhouse"}))

    def test_per_source_title_regex(self):
        gov = {"type": "neogov", "title_regex": r"\bit\b|information technology"}
        self.assertTrue(self.f.passes(self.mk("IT Specialist 1"), gov))
        self.assertFalse(self.f.passes(self.mk("Correctional Officer 1"), gov))

    def test_display_loc(self):
        j = jw.Job("s", "C", "SWE", ["Denver, CO; San Francisco, CA; Seattle, WA"], "u")
        self.assertEqual(self.f.display_loc(j), "Seattle, WA")

    def test_ct_key_is_loose(self):
        self.assertEqual(jw.make_ct("The Boeing Company", "Software Engineer - 2027 Start"),
                         jw.make_ct("Boeing", "Software Engineer (2027)"))


class NewParsers(unittest.TestCase):
    def test_google(self):
        page = ("x AF_initDataCallback({key: 'ds:1', hash: '2', data:[[[\"123\",\"Software Engineer II, Early Career\","
                "\"u\",null,null,null,null,\"Google\",\"en\",[[\"Kirkland, WA, USA\"]],null,null,[1795083036,0]]],"
                "null,1,20], sideChannel: {}});")
        j = jw.parse_google(jw.extract_af_data(page), {"name": "g"})[0]
        self.assertEqual((j.title, j.locations, j.posted, j.entry), ("Software Engineer II, Early Career",
                                                                     ["Kirkland, WA, USA"], 1795083036, True))
        self.assertTrue(j.url.endswith("/jobs/results/123"))

    def test_apple(self):
        s = {"searchResults": [{"positionId": "200695965", "transformedPostingTitle": "engineer-evolve",
                                "postingTitle": "Engineer, Evolve", "postingDate": "Nov 20, 2026",
                                "locations": [{"name": "Seattle"}]}]}
        page = "__staticRouterHydrationData = JSON.parse(" + json.dumps(json.dumps({"loaderData": {"search": s}})) + ");"
        j = jw.parse_apple(jw.extract_hydration(page)["loaderData"]["search"], {"name": "a"})[0]
        self.assertEqual(j.url, "https://jobs.apple.com/en-us/details/200695965/engineer-evolve")
        self.assertEqual(j.locations, ["Seattle"]); self.assertIsNotNone(j.posted)

    def test_tiktok(self):
        d = {"data": {"count": 1, "job_post_list": [{"id": "77", "title": "Backend SWE Graduate - 2027 Start",
             "recruit_type": {"en_name": "Graduate"},
             "city_info": {"en_name": "Seattle", "parent": {"en_name": "Washington", "parent": {"en_name": "USA"}}}}]}}
        j = jw.parse_tiktok(d, {"name": "t"})[0]
        self.assertEqual((j.locations, j.url, j.entry), (["Seattle, Washington"], "https://lifeattiktok.com/search/77", True))

    def test_workday_facets_and_vague_locations(self):
        f = jw.Filters({})
        facets = [{"facetParameter": "locationMainGroup", "values": [{"facetParameter": "locations", "values": [
            {"descriptor": "USA - Seattle, WA", "id": "s1"}, {"descriptor": "GBR - Bristol", "id": "b1"},
            {"descriptor": "USA - Kent, OH", "id": "k1"}]}]}, {"facetParameter": "timeType", "values": []}]
        self.assertEqual(jw.workday_area_facets(facets, f.loc_ok), {"locations": ["s1"]})
        src = {"name": "n", "company": "B", "base": "https://b.wd1.myworkdayjobs.com", "site": "X"}
        j = jw.parse_workday({"jobPostings": [{"title": "SWE", "externalPath": "/job/x", "locationsText": "2 Locations",
                                               "postedOn": "Posted 3 Days Ago"}]}, src, "Seattle-area WA", now=1e9)[0]
        self.assertTrue(f.loc_ok(j.locations[0])); self.assertEqual(j.posted, 1e9 - 3 * 86400)
        j = jw.parse_workday({"jobPostings": [{"title": "SWE", "externalPath": "/job/x", "locationsText": "2 Locations"}]},
                             src)[0]
        self.assertFalse(f.loc_ok(j.locations[0]))  # without a facet a vague location is still skipped

    def test_markdown_tables(self):
        md = "\n".join([
            "| Company | Position | Location | Salary | Posting | Age |", "|---|---|---|---|---|---|",
            '| <a href="https://amazon.com"><strong>Amazon</strong></a> | SDE - VirtSat | Redmond, WA | $1 | '
            '<a href="https://www.amazon.jobs/jobs/10612974/apply"><img src="https://i.imgur.com/x.png"></a> | 8d |',
            "", "| Company | Job Title | Location | Work Model | Date Posted |", "| ----- | --- | --- | --- | --- |",
            "| **[TikTok](https://www.tiktok.com)** | **[SWE Graduate](https://jobright.ai/jobs/info/1)** | Seattle, WA | On Site | Nov 29 |",
            "| ↳ | **[SDE, Platform](https://jobright.ai/jobs/info/2)** | Bellevue, WA</br>Austin, TX | On Site | Nov 28 |",
            "| **[Old](https://o.com)** | **[Closed role](https://o.com/j)** | Seattle, WA | 🔒 | Nov 1 |"])
        out = jw.parse_markdown(md, {"name": "m"}, now=1e9)
        self.assertEqual([(j.company, j.title) for j in out],
                         [("Amazon", "SDE - VirtSat"), ("TikTok", "SWE Graduate"), ("TikTok", "SDE, Platform")])
        self.assertEqual(out[0].url, "https://www.amazon.jobs/jobs/10612974/apply")
        self.assertEqual(out[0].posted, 1e9 - 8 * 86400)
        self.assertEqual(out[2].locations, ["Bellevue, WA", "Austin, TX"])

    def test_workable(self):
        d = {"jobs": [{"title": " SWE ", "city": "Seattle", "state": "Washington", "country": "United States",
                       "url": "https://apply.workable.com/j/387315218A", "published_on": "2026-11-24"},
                      {"title": "FDE", "city": "Washington", "state": "District of Columbia", "country": "United States",
                       "url": "https://apply.workable.com/j/0E0"}]}
        out = jw.parse_workable(d, {"name": "w", "company": "E", "token": "e"})
        f = jw.Filters({})
        self.assertEqual(out[0].title, "SWE"); self.assertTrue(f.loc_ok(out[0].locations[0]))
        self.assertFalse(f.matching_locations(out[1]))  # Washington, DC is not Washington state

    def test_neogov(self):
        page = ('<li class="list-item" data-job-id="5521070"><h3><a class="item-details-link" '
                'href="/careers/kingcounty/jobs/5521070/it-app-dev">IT Application Developer &amp; Analyst</a></h3>'
                '<ul class="list-meta">\n<li>Seattle, WA</li><li>$40 Hourly</li></ul></li>')
        j = jw.parse_neogov(page, {"name": "n", "company": "King County"})[0]
        self.assertEqual((j.title, j.locations), ("IT Application Developer & Analyst", ["Seattle, WA"]))
        self.assertEqual(j.url, "https://www.governmentjobs.com/careers/kingcounty/jobs/5521070/it-app-dev")

    def test_greenhouse_posted_and_url_dedupe(self):
        d = {"jobs": [{"title": "SWE", "location": {"name": "Seattle"}, "absolute_url": "https://x/1",
                       "first_published": "2026-07-21T19:49:28-04:00"}]}
        self.assertIsNotNone(jw.parse_greenhouse(d, {"name": "n", "company": "S"})[0].posted)
        self.assertEqual(jw.canonical_url("https://boards.greenhouse.io/spacex/jobs/8565155002"),
                         jw.canonical_url("https://job-boards.greenhouse.io/spacex/jobs/8565155002?gh_jid=1"))


class Flow(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.sent = []
        self._orig = jw.Notifier.send
        jw.Notifier.send = lambda s, title, message, url=None, priority=3, tags=None: self.sent.append(
            (title, message, url, priority))

    def tearDown(self):
        jw.Notifier.send = self._orig

    def run_with(self, results, now=None, cfg=CFG):
        self.sent.clear()
        fetcher = lambda sources: results
        return jw.run_once(cfg, self.tmp / "s.json", self.tmp / "o.md", fetcher=fetcher, now=now)

    def J(self, src, *a, **k):
        return jw.parse_simplify([sj(*a, **k)], {"name": src})[0]

    def test_seed_then_notify_only_new(self):
        a = self.J("simplify:newgrad", "SWE New Grad", ["Seattle, WA"], "https://c/1", "Acme")
        b = self.J("simplify:newgrad", "Other City", ["Austin, TX"], "https://c/x", "Acme")
        self.run_with([("simplify:newgrad", [a, b], None)])
        self.assertEqual([t for t, *_ in self.sent], ["jobwatch is live"])  # seeded, no job alerts
        self.run_with([("simplify:newgrad", [a, b], None)])
        self.assertEqual(self.sent, [])  # nothing new
        n = self.J("simplify:newgrad", "Fresh Role", ["Bellevue, WA"], "https://c/2", "Beta")
        self.run_with([("simplify:newgrad", [a, b, n], None)])
        self.assertEqual(len(self.sent), 1)
        self.assertIn("Beta: Fresh Role", self.sent[0][0])
        self.assertEqual(self.sent[0][3], 4)  # entry => high priority
        self.run_with([("simplify:newgrad", [a, b, n], None)])
        self.assertEqual(self.sent, [])  # not repeated

    def test_new_source_is_seeded_not_flooded(self):
        a = self.J("simplify:newgrad", "SWE", ["Seattle, WA"], "https://c/1")
        self.run_with([("simplify:newgrad", [a], None)])
        gh = jw.Job("greenhouse:Stripe", "Stripe", "Software Engineer", ["Seattle, WA"], "https://s/1")
        self.run_with([("simplify:newgrad", [a], None), ("greenhouse:Stripe", [gh], None)])
        self.assertEqual([t for t, *_ in self.sent], ["jobwatch is live"])

    def test_cross_source_duplicate_suppressed(self):
        a = self.J("simplify:newgrad", "Software Development Engineer", ["Seattle, WA"],
                   "https://www.amazon.jobs/en/jobs/3177934/slug", "Amazon")
        self.run_with([("simplify:newgrad", [a], None), ("amazon:sea", [], None)])
        am = jw.Job("amazon:sea", "Amazon", "Software Development Engineer", ["Seattle, Washington, USA"],
                    "https://www.amazon.jobs/en/jobs/3177934/different-slug")
        self.run_with([("simplify:newgrad", [a], None), ("amazon:sea", [am], None)])
        self.assertEqual(self.sent, [])
        am2 = jw.Job("amazon:sea", "Amazon", "Software Development Engineer", ["Seattle, Washington, USA"],
                     "https://www.amazon.jobs/en/jobs/999999/other")  # same title, different req, other source
        self.run_with([("simplify:newgrad", [a], None), ("amazon:sea", [am, am2], None)])
        self.assertEqual(self.sent, [])  # documented trade-off: cross-source same title is treated as duplicate

    def test_same_source_same_title_different_reqs_both_alert(self):
        base = jw.Job("greenhouse:Stripe", "Stripe", "Software Engineer", ["Seattle, WA"], "https://s/1")
        self.run_with([("greenhouse:Stripe", [], None)])
        self.run_with([("greenhouse:Stripe", [base, jw.Job("greenhouse:Stripe", "Stripe", "Software Engineer",
                                                           ["Seattle, WA"], "https://s/2")], None)])
        self.assertEqual(len(self.sent), 2)

    def test_old_posting_silent(self):
        a = self.J("simplify:newgrad", "SWE", ["Seattle, WA"], "https://c/1")
        self.run_with([("simplify:newgrad", [a], None)])
        old = self.J("simplify:newgrad", "Old", ["Seattle, WA"], "https://c/old", posted=time.time() - 40 * 86400)
        self.run_with([("simplify:newgrad", [a, old], None)])
        self.assertEqual(self.sent, [])

    def test_failure_alert_once_and_recovery(self):
        ok = jw.Job("greenhouse:Stripe", "Stripe", "Software Engineer", ["Seattle, WA"], "https://s/1")
        self.run_with([("greenhouse:Stripe", [ok], None)])
        for _ in range(2):
            self.run_with([("greenhouse:Stripe", None, "boom")])
            self.assertEqual(self.sent, [])
        self.run_with([("greenhouse:Stripe", None, "boom")])
        self.assertEqual(len(self.sent), 1); self.assertIn("failing", self.sent[0][0])
        self.run_with([("greenhouse:Stripe", None, "boom")])
        self.assertEqual(self.sent, [])  # only once
        self.run_with([("greenhouse:Stripe", [ok], None)])
        self.assertEqual(self.sent, [])  # recovered silently, old job not re-alerted

    def test_cap_and_open_jobs_file(self):
        self.run_with([("simplify:newgrad", [], None)])
        many = [self.J("simplify:newgrad", f"Role {i}", ["Seattle, WA"], f"https://c/{i}", f"Co{i}")
                for i in range(20)]
        self.run_with([("simplify:newgrad", many, None)])
        self.assertEqual(len(self.sent), 16)  # 15 + summary
        md = (self.tmp / "o.md").read_text()
        self.assertEqual(md.count("[apply]"), 20)
        st = json.loads((self.tmp / "s.json").read_text())
        self.assertEqual(len(st["jobs"]), 20)

    def test_changed_source_reseeds_silently(self):
        a = self.J("simplify:newgrad", "SWE", ["Seattle, WA"], "https://c/1")
        self.run_with([("simplify:newgrad", [a], None)])
        cfg2 = json.loads(json.dumps(CFG)); cfg2["sources"][0]["categories"] = ["Software", "Quant"]
        n = self.J("simplify:newgrad", "Newly visible", ["Seattle, WA"], "https://c/2", "Beta")
        self.run_with([("simplify:newgrad", [a, n], None)], cfg=cfg2)
        self.assertEqual([t for t, *_ in self.sent], ["jobwatch is live"])  # no flood after a config edit
        m = self.J("simplify:newgrad", "Really new", ["Seattle, WA"], "https://c/3", "Gamma")
        self.run_with([("simplify:newgrad", [a, n, m], None)], cfg=cfg2)
        self.assertEqual(len(self.sent), 1); self.assertIn("Really new", self.sent[0][0])

    def test_state_corruption_recovers(self):
        (self.tmp / "s.json").write_text("{not json")
        a = self.J("simplify:newgrad", "SWE", ["Seattle, WA"], "https://c/1")
        self.run_with([("simplify:newgrad", [a], None)])
        self.assertTrue((self.tmp / "s.json").exists())


class MoreSources(unittest.TestCase):
    def test_jsonfeed_mapping(self):
        data = {"listings": [
            {"company": "A", "title": "SWE", "locations": ["Seattle, WA"], "applyUrl": "https://a/1", "url": "https://x/1",
             "postedAt": "2026-11-30T13:46:00.000Z", "level": "newgrad"},
            {"company": "B", "title": "SWE", "locations": ["Seattle, WA"], "url": "https://x/2", "level": "experienced"}]}
        src = {"name": "jsonfeed:t", "list": "listings", "location_field": "locations", "posted_field": "postedAt",
               "url_fields": ["applyUrl", "url"], "only": {"level": ["newgrad"]}}
        jobs = jw.parse_jsonfeed(data, src)
        self.assertEqual(len(jobs), 1)
        self.assertEqual((jobs[0].company, jobs[0].url, jobs[0].locations), ("A", "https://a/1", ["Seattle, WA"]))
        self.assertIsNotNone(jobs[0].posted)
        # top-level array, string location, epoch-millis date
        jobs = jw.parse_jsonfeed([{"company": "C", "role": "SDE", "location": "Bellevue, WA", "url": "u",
                                   "date_added": 1796000000000}], {"name": "j", "title_field": "role",
                                                                   "posted_field": "date_added"})
        self.assertEqual((jobs[0].title, jobs[0].locations, jobs[0].posted), ("SDE", ["Bellevue, WA"], 1796000000))

    def test_yc_page(self):
        import html, json as js
        posts = [{"title": "Software Engineer (New Grad)", "url": "/companies/a/jobs/1", "location": "Seattle, WA, US / Remote",
                  "minExperience": "Any (new grads ok)", "type": "Full-time", "companyName": "Aurelian", "createdAt": "9 days"},
                 {"title": "Staff Engineer", "url": "/companies/b/jobs/2", "location": "Seattle, WA",
                  "minExperience": "8+ years", "type": "Full-time", "companyName": "B", "createdAt": "1 day"}]
        page = '<div data-page="' + html.escape(js.dumps({"props": {"jobPostings": posts}})) + '"></div>'
        jobs = jw.parse_yc(page, {"name": "yc:seattle"}, now=1800000000)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].locations, ["Seattle, WA, US", "Remote"])
        self.assertTrue(jobs[0].entry)
        self.assertEqual(jobs[0].url, "https://www.ycombinator.com/companies/a/jobs/1")
        self.assertEqual(jobs[0].posted, 1800000000 - 9 * 86400)

    def test_workday_myworkdaysite_link(self):
        src = {"name": "w", "company": "UW", "base": "https://wd5.myworkdaysite.com", "tenant": "uw", "site": "UWHires"}
        jobs = jw.parse_workday({"jobPostings": [{"title": "Dev", "locationsText": "Seattle, WA",
                                                   "externalPath": "/job/Seattle-WA/Dev_R1"}]}, src)
        self.assertEqual(jobs[0].url, "https://wd5.myworkdaysite.com/recruiting/uw/UWHires/job/Seattle-WA/Dev_R1")

    def test_level_and_summer_filters(self):
        f = jw.Filters({})
        src = {"name": "greenhouse:x", "type": "greenhouse"}
        mk = lambda t: jw.Job("s", "c", t, ["Seattle, WA"], "u")
        self.assertFalse(f.passes(mk("Distributed Systems Engineer 6 - Ads"), src))
        self.assertFalse(f.passes(mk("Distributed Systems Engineer (L5) - Traffic"), src))
        self.assertFalse(f.passes(mk("2027 Machine Learning (NLP) - Summer Associate"), src))
        self.assertTrue(f.passes(mk("Software Engineer I"), src))
        self.assertFalse(f.passes(mk("Software Engineer"), dict(src, exclude_company_regex="^c$")))


class Trends(unittest.TestCase):
    def test_classify(self):
        c = jw.classify_job
        self.assertEqual(c("Quality Assurance Engineer I"), "QA / test automation")
        self.assertEqual(c("SDET, New Grad"), "QA / test automation")
        self.assertEqual(c("Data Engineer I, SPIV"), "Data engineering / analytics")
        self.assertEqual(c("Software Engineer, Starlink Network"), "Infra / cloud / DevOps / SRE")
        self.assertEqual(c("New Grad 2027: Front-End Engineer"), "Frontend / mobile / XR")
        self.assertEqual(c("Software Development Engineer"), "General SWE / SDE")
        self.assertEqual(c("Statistical Programmer"), "General SWE / SDE")

    def test_week_counts_skip_seeded_undated_and_interns(self):
        now = 1_800_000_000
        rec = lambda title, posted=None, new=False, seen=now - 3600: {
            "company": "A", "title": title, "posted": posted, "new": new, "first_seen": seen,
            "ct": jw.make_ct("A", title)}
        jobs = {"1": rec("SWE", posted=now - 86400), "2": rec("SWE", posted=now - 86400),  # same role twice
                "3": rec("QA Engineer", new=True), "4": rec("Seeded undated"),
                "5": rec("Old", posted=now - 20 * 86400), "6": rec("SWE Intern", posted=now - 60)}
        types, comp, total, interns = jw.week_counts(jobs, now - 7 * 86400, now + 1, jw.Filters({}).intern_re)
        self.assertEqual((total, interns), (2, 1))
        self.assertEqual(types, {"General SWE / SDE": 1, "QA / test automation": 1})
        report, cur, prev, total, _ = jw.build_trends(jobs, now, jw.Filters({}).intern_re)
        self.assertIn("## Last 7 days: 2 roles", report)

    def test_weekly_summary_once_per_week(self):
        cfg, st = {"notify": {}}, {}
        mon_early = time.mktime((2026, 11, 30, 10, 0, 0, 0, 0, 0)) - time.timezone  # Mon 10:00 UTC
        self.assertFalse(jw.weekly_summary_due(cfg, st, mon_early))
        self.assertTrue(jw.weekly_summary_due(cfg, st, mon_early + 7 * 3600))   # 17:00 UTC
        self.assertFalse(jw.weekly_summary_due(cfg, st, mon_early + 30 * 3600))  # Tuesday, same week
        self.assertTrue(jw.weekly_summary_due(cfg, st, mon_early + 7 * 86400 + 7 * 3600))
        self.assertFalse(jw.weekly_summary_due({"notify": {"weekly_summary": False}}, {}, mon_early + 7 * 3600))


class Internships(unittest.TestCase):
    def setUp(self):
        self.f = jw.Filters({"filters": {"exclude_internships": False}})
        self.gh = {"name": "greenhouse:x", "type": "greenhouse"}
        self.mk = lambda t, loc="Seattle, WA": jw.Job("s", "c", t, [loc], "u")

    def test_kept_and_labelled(self):
        j = self.mk("Software Engineer Intern - Summer 2027")
        self.assertTrue(self.f.passes(j, self.gh))
        self.assertTrue(self.f.is_intern(j, self.gh))
        self.assertFalse(self.f.is_intern(self.mk("Software Engineer I"), self.gh))
        self.assertTrue(self.f.is_intern(self.mk("Software Engineer"), {"internships": True}))
        self.assertTrue(self.f.passes(self.mk("Data Science Intern"), self.gh))

    def test_still_dropped(self):
        self.assertFalse(self.f.passes(self.mk("Research Intern - PhD"), self.gh))
        self.assertFalse(self.f.passes(self.mk("Postdoctoral Researcher"), self.gh))
        self.assertFalse(self.f.passes(self.mk("Software Engineer Intern"), dict(self.gh, exclude_internships=True)))
        self.assertFalse(jw.Filters({}).passes(self.mk("Software Engineer Intern"), self.gh))  # default: drop
        self.assertFalse(self.f.passes(self.mk("Data Apprentice", "Newcastle upon Tyne, UK"), self.gh))
        self.assertTrue(self.f.passes(self.mk("Software Engineer", "Bellevue, WA"), self.gh))

    def test_simplify_skip_terms(self):
        data = [dict(sj("SWE Intern", ["Seattle, WA"], "https://a/1"), terms=["Summer 2026"]),
                dict(sj("SWE Intern", ["Seattle, WA"], "https://a/2"), terms=["Summer 2026", "Summer 2027"]),
                dict(sj("SWE Intern", ["Seattle, WA"], "https://a/3"), terms=["Summer 2027"])]
        got = jw.parse_simplify(data, {"name": "i", "skip_terms": ["Summer 2026"]})
        self.assertEqual([j.url for j in got], ["https://a/2", "https://a/3"])

    def test_flow_alerts_and_open_jobs_section(self):
        tmp = Path(tempfile.mkdtemp())
        sent = []
        orig = jw.Notifier.send
        jw.Notifier.send = lambda s, title, message, url=None, priority=3, tags=None: sent.append((title, priority))
        try:
            cfg = {"filters": {"exclude_internships": False}, "notify": {"weekly_summary": False},
                   "sources": [{"type": "greenhouse", "company": "Acme", "token": "acme"}]}
            J = lambda t, u: jw.Job("greenhouse:Acme", "Acme", t, ["Seattle, WA"], u)
            run = lambda jobs: jw.run_once(cfg, tmp / "s.json", tmp / "o.md",
                                           fetcher=lambda s: [("greenhouse:Acme", jobs, None)])
            base = [J("Software Engineer I", "https://x/1")]
            run(base)
            sent.clear()
            run(base + [J("Software Engineer Intern", "https://x/2")])
            self.assertEqual(sent, [("🏫 Intern · Acme: Software Engineer Intern", 4)])
            md = (tmp / "o.md").read_text(encoding="utf-8")
            self.assertIn("1 full-time roles and 1 internships", md)
            self.assertLess(md.index("Software Engineer I |"), md.index("## Internships"))
            self.assertGreater(md.index("Software Engineer Intern"), md.index("## Internships"))
        finally:
            jw.Notifier.send = orig


class RateLimits(unittest.TestCase):
    setUp, tearDown, run_with = Flow.setUp, Flow.tearDown, Flow.run_with

    def test_transient_errors_alert_only_after_a_day_and_once_a_week(self):
        ok = jw.Job("greenhouse:Stripe", "Stripe", "Software Engineer", ["Seattle, WA"], "https://s/1")
        t0 = 1_800_000_000
        self.run_with([("greenhouse:Stripe", [ok], None)], now=t0)
        err = "RuntimeError: https://x -> HTTP Error 429: Too Many Requests"
        for i in range(1, 12):  # an hour of rate limiting: silent
            self.run_with([("greenhouse:Stripe", None, err)], now=t0 + i * 300)
            self.assertEqual(self.sent, [])
        self.run_with([("greenhouse:Stripe", None, err)], now=t0 + 25 * 3600)
        self.assertEqual(len(self.sent), 1)
        # recovers, then fails again for a day: no second alert within the week
        self.run_with([("greenhouse:Stripe", [ok], None)], now=t0 + 26 * 3600)
        self.run_with([("greenhouse:Stripe", None, err)], now=t0 + 27 * 3600)
        self.run_with([("greenhouse:Stripe", None, err)], now=t0 + 52 * 3600)
        self.assertEqual(self.sent, [])

    def test_outage_page_not_json_is_transient(self):
        # Workday outage of 4 Dec 2026: two hours of HTML error pages must not alert
        ok = jw.Job("greenhouse:Stripe", "Stripe", "Software Engineer", ["Seattle, WA"], "https://s/1")
        t0 = 1_800_000_000
        self.run_with([("greenhouse:Stripe", [ok], None)], now=t0)
        err = ("RuntimeError: https://boeing.wd1.myworkdayjobs.com/wday/cxs/boeing/EXTERNAL_CAREERS/jobs"
               " -> not JSON (Expecting value: line 1 column 1 (char 0))")
        self.assertTrue(jw.is_transient(err))
        for i in range(1, 9):
            self.run_with([("greenhouse:Stripe", None, err)], now=t0 + i * 900)
        self.assertEqual(self.sent, [])
        self.run_with([("greenhouse:Stripe", None, err)], now=t0 + 25 * 3600)
        self.assertEqual(len(self.sent), 1)  # still alerts if it lasts a day

    def test_skipped_is_not_a_failure_and_keeps_jobs_listed(self):
        ok = jw.Job("greenhouse:Stripe", "Stripe", "Software Engineer", ["Seattle, WA"], "https://s/1")
        self.run_with([("greenhouse:Stripe", [ok], None)])
        for _ in range(10):
            self.run_with([("greenhouse:Stripe", None, "skipped: rotated out this run")])
        self.assertEqual(self.sent, [])
        state = json.loads((self.tmp / "s.json").read_text())
        self.assertEqual(state["sources"]["greenhouse:Stripe"]["fail"], 0)
        self.assertIn("https://s/1", (self.tmp / "o.md").read_text(encoding="utf-8"))

    def test_rotation_covers_every_workday_source(self):
        srcs = [{"name": f"workday:{i}", "type": "workday"} for i in range(7)] + [{"name": "gh", "type": "greenhouse"}]
        seen = set()
        for n in range(3):
            now, out = jw.rotation_split(srcs, {}, n)
            self.assertIn("gh", [s["name"] for s in now])
            self.assertTrue(2 <= sum(s["type"] == "workday" for s in now) <= 3)
            seen |= {s["name"] for s in now}
        self.assertEqual(len(seen), 8)
        self.assertEqual(jw.rotation_split(srcs, {"rotate": {"workday": 1}}, 0)[1], [])

    def test_serial_group_stops_after_rate_limit(self):
        calls = []
        orig = jw.fetch_source
        def fake(s):
            calls.append(s["name"])
            return (s["name"], None, "HTTP Error 429: Too Many Requests") if s["name"] == "b" else (s["name"], [], None)
        jw.fetch_source = fake
        try:
            res = jw.fetch_serial([{"name": n} for n in "abcd"], gap=0)
        finally:
            jw.fetch_source = orig
        self.assertEqual(calls, ["a", "b"])
        self.assertTrue(all(e.startswith("skipped") for _, _, e in res[2:]))


class SplitRuns(unittest.TestCase):
    setUp, tearDown = Flow.setUp, Flow.tearDown
    CFG = {"filters": {}, "notify": {"weekly_summary": False},
           "sources": [{"type": "greenhouse", "company": "Acme", "token": "acme"},
                       {"type": "workday", "company": "Big", "base": "https://b", "tenant": "b", "site": "s"}]}

    def J(self, src, title, url, company="Acme"):
        return jw.Job(src, company, title, ["Seattle, WA"], url)

    def fetcher(self, results):
        self.fetched = None

        def f(sources):
            self.fetched = sorted(s["name"] for s in sources)
            return [r for r in results if r[0] in self.fetched]
        return f

    def test_only_and_skip_types(self):
        res = [("greenhouse:Acme", [], None), ("workday:Big", [], None)]
        jw.run_once(self.CFG, self.tmp / "a.json", self.tmp / "o.md", fetcher=self.fetcher(res), skip_types={"workday"})
        self.assertEqual(self.fetched, ["greenhouse:Acme"])
        jw.run_once(self.CFG, self.tmp / "w.json", self.tmp / "o2.md", fetcher=self.fetcher(res),
                    only_types={"workday"}, rotate=False, state_only=True)
        self.assertEqual(self.fetched, ["workday:Big"])
        self.assertFalse((self.tmp / "o2.md").exists())  # state_only: no reports
        self.assertTrue((self.tmp / "w.json").exists())

    def test_helper_jobs_dedupe_and_reports(self):
        main, helper = self.tmp / "seen.json", self.tmp / "workday.json"
        run_main = lambda res: jw.run_once(self.CFG, main, self.tmp / "o.md", fetcher=self.fetcher(res),
                                           skip_types={"workday"}, extra_states=[helper])
        run_helper = lambda res: jw.run_once(self.CFG, helper, self.tmp / "x.md", fetcher=self.fetcher(res),
                                             only_types={"workday"}, rotate=False, extra_states=[main],
                                             state_only=True)
        run_main([("greenhouse:Acme", [], None)])
        run_helper([("workday:Big", [], None)])
        self.sent.clear()
        # the helper finds a job first ...
        wd = self.J("workday:Big", "Software Engineer I", "https://b/1", "Big")
        run_helper([("workday:Big", [wd], None)])
        self.assertEqual(len(self.sent), 1)
        self.sent.clear()
        # ... then a tracker lists the same role: no second alert, and the job is in OPEN_JOBS.md
        tr = self.J("greenhouse:Acme", "Software Engineer I", "https://t/1", "Big")
        run_main([("greenhouse:Acme", [tr], None)])
        self.assertEqual(self.sent, [])
        self.assertIn("https://b/1", (self.tmp / "o.md").read_text(encoding="utf-8"))

    def test_stale_helper_alerts_once_a_day(self):
        main, helper = self.tmp / "seen.json", self.tmp / "workday.json"
        t0 = 1_800_000_000
        jw.save_state(helper, {"jobs": {}, "seeded": [], "sources": {}})
        h = json.loads(helper.read_text()); h["saved_at"] = t0 - 3 * 3600; helper.write_text(json.dumps(h))
        run = lambda now: jw.run_once(self.CFG, main, self.tmp / "o.md", now=now,
                                      fetcher=self.fetcher([("greenhouse:Acme", [], None)]),
                                      skip_types={"workday"}, extra_states=[helper])
        run(t0)
        self.assertTrue(any("checker has stopped" in s[0] for s in self.sent))
        self.sent.clear()
        run(t0 + 3600)
        self.assertFalse(any("checker has stopped" in s[0] for s in self.sent))


if __name__ == "__main__":
    unittest.main()
