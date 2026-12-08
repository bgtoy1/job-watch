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

# Run 7 (Workday, 2026-12-03): every Workday site answers 429. Each gives up after short waits, Workday
# companies run after the others, and after 2 rate-limited Workday sites the rest are skipped.
calls = []
real_urlopen = fj.urllib.request.urlopen
def wd_urlopen(req, timeout=None):
    url = req.full_url
    calls.append(url)
    if "myworkdayjobs.com" in url:
        raise urllib.error.HTTPError(url, 429, "Too Many Requests", {"Retry-After": "90"}, None)
    return real_urlopen(req, timeout)
fj.urllib.request.urlopen = wd_urlopen
slept = []
real_sleep = fj.time.sleep
fj.time.sleep = lambda s: slept.append(s)
wds = [{"name": f"WD{i}", "ats": "workday", "host": f"wd{i}.wd1.myworkdayjobs.com", "tenant": "t", "site": "s"} for i in range(4)]
new, closed, status = run(companies=wds + [{"name": "Netflix", "ats": "netflix", "budget_seconds": 2},
                                           {"name": "GH Co", "ats": "greenhouse", "id": "x"}])
fj.time.sleep = real_sleep
assert status["GH Co"]["ok"] and status["Netflix"]["ok"], status
assert [n for n in status][:2] == ["GH Co", "Netflix"], list(status)  # Workday last
assert "HTTP 429" in status["WD0"]["error"] and "HTTP 429" in status["WD1"]["error"], status
assert status["WD2"].get("skipped") and status["WD3"].get("skipped"), status
assert max(slept) <= fj.WORKDAY_MAX_WAIT + 6, slept  # no 90-second Retry-After waits
wd_calls = [u for u in calls if "myworkdayjobs.com" in u]
assert len(wd_calls) <= 6, wd_calls  # 3 tries per rate-limited site, none for skipped sites
assert not closed
fj.urllib.request.urlopen = real_urlopen

# Run 8 (Workday rotation, 2026-12-04): with 5 Workday sites and workday_per_run 2, each run reads the 2
# sites tried longest ago, with browser-like headers; the others are "not due", keep their roles, close none
# and are not listed as failures. Over 3 runs every site gets a turn.
WD_JOB = {"total": 1, "jobPostings": [{"title": "Director, Strategy & Operations", "externalPath": "/job/LA/Director_R1",
                                       "locationsText": "Los Angeles, CA", "postedOn": "Posted Today", "bulletFields": ["R1"]}]}
WD_DETAIL = {"jobPostingInfo": {"jobDescription": "Pay $200,000 - $260,000", "location": "Los Angeles, CA", "canApply": True}}
seen_headers = []
def wd_ok(req, timeout=None):
    url = req.full_url
    if "myworkdayjobs.com" in url:
        seen_headers.append({k.lower(): v for k, v in req.header_items()})
        return FakeResp(json.dumps(WD_DETAIL if "/job/" in url else WD_JOB).encode())
    return fake_urlopen(req, timeout)
fj.urllib.request.urlopen = wd_ok
fj.time.sleep = lambda s: None
wds = [{"name": f"R{i}", "ats": "workday", "host": f"r{i}.wd1.myworkdayjobs.com", "tenant": "t", "site": "s"} for i in range(5)]
comps = wds + [{"name": "GH Co", "ats": "greenhouse", "id": "x"}]
read_by_run = []
for _ in range(3):
    new, closed, status = run(companies=comps, workday_per_run=2)
    read_by_run.append(sorted(n for n, st in status.items() if n.startswith("R") and st.get("ok")))
    assert not closed, closed
    resting = [n for n, st in status.items() if st.get("rotation")]
    assert len(resting) == 3 and all(status[n].get("skipped") for n in resting), status
    report = open(os.path.join(fj.REPORTS, "latest.md")).read()
    assert "not due this run" in report and "- " + resting[0] + ":" not in report.split("## Companies that failed")[1].split("##")[0], report
assert read_by_run[0] == ["R0", "R1"] and read_by_run[1] == ["R2", "R3"] and "R4" in read_by_run[2], read_by_run
assert seen_headers and all("Mozilla/5.0 (Windows" in h.get("user-agent", "") and h.get("origin", "").startswith("https://r") for h in seen_headers), seen_headers[:2]
open_now = json.load(open(os.path.join(fj.DATA, "open.json")))
assert {j["company"] for j in open_now} >= {"R0", "R1", "R2", "R3", "R4"}, open_now  # rotated sites keep their roles
fj.time.sleep = real_sleep
fj.urllib.request.urlopen = real_urlopen

# Run 9 (Workday retries and attempt log, 2026-12-05; one quick retry since 2026-12-07): a site refused with
# HTTP 429 is tried again on the next run once (WORKDAY_QUICK_RETRIES = 1), then goes to the back of the rotation. Every Workday
# attempt is logged with its time, data center, result and the runner's IP.
tmp9 = tempfile.mkdtemp()
fj.DATA, fj.REPORTS = os.path.join(tmp9, "data"), os.path.join(tmp9, "reports")
def wd_mixed(req, timeout=None):
    url = req.full_url
    if url == fj.IP_URL:
        return FakeResp(b"203.0.113.7")
    if "blocked.wd5.myworkdayjobs.com" in url:
        raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)
    return wd_ok(req, timeout)
fj.urllib.request.urlopen = wd_mixed
fj.time.sleep = lambda s: None
real_now = fj.NOW
wds = [{"name": "Blocked", "ats": "workday", "host": "blocked.wd5.myworkdayjobs.com", "tenant": "t", "site": "s"}] + \
      [{"name": f"S{i}", "ats": "workday", "host": f"s{i}.wd1.myworkdayjobs.com", "tenant": "t", "site": "s"} for i in range(3)]
tried = []
for k in range(5):
    fj.NOW = real_now + fj.dt.timedelta(hours=3 * k)
    new, closed, status = run(companies=wds + [{"name": "GH Co", "ats": "greenhouse", "id": "x"}], workday_per_run=2)
    tried.append(sorted(n for n, st in status.items() if n in ("Blocked", "S0", "S1", "S2") and not st.get("skipped")))
    report = open(os.path.join(fj.REPORTS, "latest.md")).read()
    if k < fj.WORKDAY_QUICK_RETRIES:
        assert status["Blocked"].get("retry_next_run"), status["Blocked"]
        assert "refused (HTTP 429) and tried again next run: Blocked" in report, report
    elif "Blocked" in tried[-1]:
        assert not status["Blocked"].get("retry_next_run"), (k, status["Blocked"])  # no retry once the streak passes 1
    assert not closed, closed
fj.NOW = real_now
# Runs 1-2: Blocked is tried both times (refused once, kept at the front); after the 2nd refusal it goes to the
# back, so run 3 reads two other sites; later it is simply its turn again in the normal rotation, and a refusal
# then sends it straight back (streak above 1, no quick retry).
assert fj.WORKDAY_QUICK_RETRIES == 1
assert all("Blocked" in t for t in tried[:2]), tried
assert "Blocked" not in tried[2] and len(tried[2]) == 2, tried
assert "Blocked" in tried[3] and "Blocked" not in tried[4], tried  # its next turn: refused, straight back
assert {"S0", "S1", "S2"} <= set(sum(tried, [])), tried
log = [json.loads(l) for l in open(os.path.join(fj.DATA, fj.WORKDAY_LOG))]
assert len(log) == sum(len(t) for t in tried), (len(log), tried)
b = [e for e in log if e["company"] == "Blocked"]
assert [e["result"] for e in b] == ["refused"] * len(b) and len(b) == 3 and b[0]["dc"] == "wd5" and "HTTP 429" in b[0]["error"], b
ok = [e for e in log if e["result"] == "ok"]
assert ok and all(e["ip"] == "203.0.113.7" and e["dc"] == "wd1" and e["jobs_seen"] == 1 and e["at"].endswith("Z") for e in ok), ok
assert fj.refused_streaks(os.path.join(fj.DATA, fj.WORKDAY_LOG))["Blocked"] == 3
# A success clears the streak, so a later refusal gets quick retries again.
assert fj.refused_streaks(os.path.join(fj.DATA, fj.WORKDAY_LOG))["S0"] == 0
fj.time.sleep = real_sleep
fj.urllib.request.urlopen = real_urlopen
# Run 10 (low-priority Workday sites, 2026-12-08): "priority": "low" queues a site as if tried 24 hours later,
# so larger sites get the slots first; a low-priority site still gets its turn once it is a day staler.
rot = {"Big1": "2026-12-08T10:00Z", "Big2": "2026-12-08T13:00Z", "Small": "2026-12-07T13:00Z", "Fresh": ""}
cs = [{"name": "Big1"}, {"name": "Big2"}, {"name": "Small", "priority": "low"}, {"name": "Fresh", "priority": "low"}]
order = [c["name"] for c in sorted(cs, key=lambda c: fj.rotation_key(c, rot))]
assert order == ["Fresh", "Big1", "Big2", "Small"], order  # never tried goes first; Small waits despite being oldest
rot["Small"] = "2026-12-06T09:00Z"  # more than a day staler than the others: its turn comes
order = [c["name"] for c in sorted(cs, key=lambda c: fj.rotation_key(c, rot))]
assert order[:2] == ["Fresh", "Small"], order
print("ALL BUDGET TESTS PASSED")
