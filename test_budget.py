"""Offline test of the time budgets (2026-12-03): a company stuck on rate limits is cut off without
stalling the run, its roles are kept but never closed, and companies past the run budget are skipped."""
import io, json, os, sys, tempfile, time, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fetch_jobs as fj

GH = {"jobs": [{"id": 1, "title": "Director, Strategy & Operations", "location": {"name": "Los Angeles, CA"},
                "absolute_url": "https://gh/1", "first_published": "2026-11-08T10:00:00Z",
                "content": "The base salary range is $197,000 - $290,000 USD."}]}
NFX_PAGE = {"count": 100, "positions": [{"id": 790, "name": "Director, Finance & Strategy", "locations": ["Los Angeles, California"],
                                         "t_create": 1762500000, "canonicalPositionUrl": "https://nfx/790"}]}
mode = {"netflix": "ok"}


class FakeResp(io.BytesIO):
    headers = {}
    status = 200
    def __enter__(self): return self
    def __exit__(self, *a): return False


def fake_urlopen(req, timeout=None):
    url = req.full_url
    if "greenhouse" in url:
        return FakeResp(json.dumps(GH).encode())
    if "netflix" in url:
        if mode["netflix"] == "429" or (mode["netflix"] == "late429" and "start=0" not in url):
            raise urllib.error.HTTPError(url, 429, "Too Many Requests", {"Retry-After": "90"}, None)
        return FakeResp(json.dumps(NFX_PAGE).encode())
    raise AssertionError(url)


fj.urllib.request.urlopen = fake_urlopen
fj.SLOW_SITE_PAUSE = 0
tmp = tempfile.mkdtemp()
fj.DATA, fj.REPORTS = os.path.join(tmp, "data"), os.path.join(tmp, "reports")
wl = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "watchlist.json")))
wl["companies"] = [{"name": "Netflix", "ats": "netflix", "budget_seconds": 2},
                   {"name": "GH Co", "ats": "greenhouse", "id": "x"}]
wl["search_terms"] = ["strategy"]
wl_path = os.path.join(tmp, "watchlist.json")


def run(**overrides):
    w = dict(wl, **overrides)
    json.dump(w, open(wl_path, "w"))
    return fj.run(watchlist_path=wl_path)


# Run 1: everything works; both roles are new.
new, closed, status = run()
assert {j["company"] for j in new} == {"Netflix", "GH Co"}, new
assert status["Netflix"]["ok"] and not status["Netflix"].get("budget_hit"), status

# Runs 2 and 3: Netflix answers 429 with Retry-After 90 on every page. Without budgets each request
# would wait 90s several times; with a 2s budget the company stops at once and the run carries on.
mode["netflix"] = "429"
for _ in range(2):
    t0 = time.time()
    new, closed, status = run()
    assert time.time() - t0 < 10, "budget did not stop the rate-limit waits"
    assert not status["Netflix"]["ok"] and "time budget" in status["Netflix"]["error"], status["Netflix"]
    assert status["GH Co"]["ok"], status
    assert not closed, "a company stopped by its budget must not close roles"

# Run 4: first page reads, later pages hit 429: the role read is kept, nothing closes.
mode["netflix"] = "late429"
new, closed, status = run()
assert status["Netflix"].get("budget_hit"), status["Netflix"]
assert not closed, closed

# Run 5: run budget already used up: every company is skipped, nothing closes, and the run still saves.
new, closed, status = run(run_budget_minutes=0)
assert all(s.get("skipped") for s in status.values()), status
assert not closed
assert json.load(open(os.path.join(fj.DATA, "company_status.json")))["companies"]["GH Co"]["skipped"]
report = open(os.path.join(fj.REPORTS, "latest.md")).read()
assert "run time budget" in report, report

# Run 6: back to normal; both roles still open (never falsely closed).
mode["netflix"] = "ok"
new, closed, status = run()
assert not closed and not new
open_now = json.load(open(os.path.join(fj.DATA, "open.json")))
assert {j["company"] for j in open_now} == {"Netflix", "GH Co"}, open_now
print("ALL BUDGET TESTS PASSED")
