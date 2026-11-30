import json
import tempfile
import time
import unittest
from pathlib import Path

import jobwatch as jw

CFG = {"filters": {}, "notify": {"max_per_run": 15, "fail_alert_after": 3},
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
        self.assertEqual(jw.canonical_url("https://A.com/p/?utm=1#f"), "a.com/p")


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

    def test_state_corruption_recovers(self):
        (self.tmp / "s.json").write_text("{not json")
        a = self.J("simplify:newgrad", "SWE", ["Seattle, WA"], "https://c/1")
        self.run_with([("simplify:newgrad", [a], None)])
        self.assertTrue((self.tmp / "s.json").exists())


if __name__ == "__main__":
    unittest.main()
