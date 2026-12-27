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
fj.SLOW_SITE_PAUSE_FAST = 0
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
# Order since 2026-12-15: quick boards, then Workday, then the slow sites (Netflix), so the slow sites can't
# use up the Workday time.
assert list(status)[0] == "GH Co" and list(status)[-1] == "Netflix", list(status)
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
    assert "waiting their turn" in report and "- " + resting[0] + ":" not in report.split("## Companies that failed")[1].split("##")[0], report
assert read_by_run[0] == ["R0", "R1"] and read_by_run[1] == ["R2", "R3"] and "R4" in read_by_run[2], read_by_run
assert seen_headers and all("Mozilla/5.0 (Windows" in h.get("user-agent", "") and h.get("origin", "").startswith("https://r") for h in seen_headers), seen_headers[:2]
open_now = json.load(open(os.path.join(fj.DATA, "open.json")))
assert {j["company"] for j in open_now} >= {"R0", "R1", "R2", "R3", "R4"}, open_now  # rotated sites keep their roles
fj.time.sleep = real_sleep
fj.urllib.request.urlopen = real_urlopen

# Run 9 (Workday refusals and attempt log; rule changed 2026-12-15): Workday accepts or refuses a whole run
# by machine. When every Workday site tried is refused, the run stops after WORKDAY_429_LIMIT refusals and the
# refused sites keep their place (first in line next run, not listed as failures). When another site reads fine
# in the same run, the refused site is blocked on its own and goes to the back. Every attempt is logged.
tmp9 = tempfile.mkdtemp()
fj.DATA, fj.REPORTS = os.path.join(tmp9, "data"), os.path.join(tmp9, "reports")
machine = {"refused": False}
def wd_mixed(req, timeout=None):
    url = req.full_url
    if url == fj.IP_URL:
        return FakeResp(b"203.0.113.7")
    if "myworkdayjobs.com" in url and (machine["refused"] or "blocked.wd5" in url):
        raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)
    return wd_ok(req, timeout)
fj.urllib.request.urlopen = wd_mixed
fj.time.sleep = lambda s: None
real_now = fj.NOW
wds = [{"name": "Blocked", "ats": "workday", "host": "blocked.wd5.myworkdayjobs.com", "tenant": "t", "site": "s"}] + \
      [{"name": f"S{i}", "ats": "workday", "host": f"s{i}.wd1.myworkdayjobs.com", "tenant": "t", "site": "s"} for i in range(3)]
comps9 = wds + [{"name": "GH Co", "ats": "greenhouse", "id": "x"}]
# 9a: the machine is refused: Blocked and S0 are refused, the rest wait; both refused sites keep their place.
machine["refused"] = True
fj.NOW = real_now
new, closed, status = run(companies=comps9)
assert "HTTP 429" in status["Blocked"]["error"] and "HTTP 429" in status["S0"]["error"], status
assert status["Blocked"].get("retry_next_run") and status["S0"].get("retry_next_run"), status
assert status["S1"].get("rotation") and status["S2"].get("rotation"), status
report = open(os.path.join(fj.REPORTS, "latest.md")).read()
failed_part = report.split("## Companies that failed")[1].split("##")[0]
assert "- Blocked:" not in failed_part and "- S0:" not in failed_part, report  # machine problem, not a failure
assert "first in line next run: Blocked, S0" in report, report
rot = json.load(open(os.path.join(fj.DATA, fj.ROTATION_FILE)))
assert "Blocked" not in rot and "S0" not in rot, rot  # never read: still first in line
assert not closed
# 9b: a good machine: Blocked (refused on its own) goes to the back; S0, S1, S2 all read in the same run.
machine["refused"] = False
fj.NOW = real_now + fj.dt.timedelta(hours=2)
new, closed, status = run(companies=comps9)
assert all(status[n]["ok"] for n in ("S0", "S1", "S2")), status
assert "HTTP 429" in status["Blocked"]["error"] and not status["Blocked"].get("retry_next_run"), status["Blocked"]
rot = json.load(open(os.path.join(fj.DATA, fj.ROTATION_FILE)))
assert rot["Blocked"] == fj.NOW.strftime("%Y-%m-%dT%H:%MZ"), rot  # back of the queue
assert rot["Blocked"] == rot["S0"], rot  # queued with the sites read this run, not kept in front
log = [json.loads(l) for l in open(os.path.join(fj.DATA, fj.WORKDAY_LOG))]
assert [e["result"] for e in log] == ["refused", "refused", "refused", "ok", "ok", "ok"], log
assert all(e["ip"] == "203.0.113.7" for e in log) and log[0]["dc"] == "wd5" and log[3]["jobs_seen"] == 1, log
fj.NOW = real_now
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
# Run 11 (unsticking the Workday queue, 2026-12-26). Sites A and B were refused on the last run (streak 1);
# C, D and E read fine on their recent attempts.
tmp11 = tempfile.mkdtemp()
fj.DATA, fj.REPORTS = os.path.join(tmp11, "data"), os.path.join(tmp11, "reports")
os.makedirs(fj.DATA)
names = ["A", "B", "C", "D", "E"]
wds11 = [{"name": n, "ats": "workday", "host": f"{n.lower()}.wd1.myworkdayjobs.com", "tenant": "t", "site": "s"} for n in names]
comps11 = wds11 + [{"name": "GH Co", "ats": "greenhouse", "id": "x"}]
def seed(log_rows, rot):
    with open(os.path.join(fj.DATA, fj.WORKDAY_LOG), "w") as f:
        for company, result in log_rows:
            f.write(json.dumps({"ts": "2026-12-20T00:00Z", "company": company, "result": result}) + "\n")
    json.dump(rot, open(os.path.join(fj.DATA, fj.ROTATION_FILE), "w"))
history = [(n, "ok") for n in ("C", "D", "E") for _ in range(3)] + [("A", "refused"), ("B", "refused")]
rot11 = {"A": "2026-12-20T01:00Z", "B": "2026-12-20T02:00Z", "C": "2026-12-20T03:00Z",
         "D": "2026-12-20T04:00Z", "E": "2026-12-20T05:00Z"}
refuse = {"hosts": set()}
def wd11(req, timeout=None):
    url = req.full_url
    if url == fj.IP_URL:
        return FakeResp(b"203.0.113.7")
    if "myworkdayjobs.com" in url and any(h in url for h in refuse["hosts"]):
        raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)
    return wd_ok(req, timeout)
fj.urllib.request.urlopen = wd11
fj.time.sleep = lambda s: None
fj.NOW = real_now
# 11a: A and B are blocked on their own; the machine is fine. After 2 refusals the run tries check site C,
# which reads, so the run carries on and reads D and E as well; A and B go to the back.
refuse["hosts"] = {"a.wd1", "b.wd1"}
seed(history, rot11)
new, closed, status = run(companies=comps11)
assert all(status[n]["ok"] for n in ("C", "D", "E")), status
assert status["C"].get("check_site") and not status["A"].get("retry_next_run"), status
rot = json.load(open(os.path.join(fj.DATA, fj.ROTATION_FILE)))
now = fj.NOW.strftime("%Y-%m-%dT%H:%MZ")
assert rot["A"] == now and rot["B"] == now, rot
log = [json.loads(l) for l in open(os.path.join(fj.DATA, fj.WORKDAY_LOG))][len(history):]
assert [(e["company"], e["result"]) for e in log] == [("A", "refused"), ("B", "refused"), ("C", "ok"), ("D", "ok"), ("E", "ok")], log
assert log[2].get("check_site") and not log[3].get("check_site"), log
assert "check site read fine" in open(os.path.join(fj.REPORTS, "latest.md")).read()
# 11b: the whole machine is refused. A and B (second refusal in a row) go to the back instead of holding the
# front; check site C is refused too, so the run stops; C (first refusal) keeps its place; D and E wait.
refuse["hosts"] = {".wd1."}
seed(history, rot11)
new, closed, status = run(companies=comps11)
assert [n for n in names if "HTTP 429" in status[n].get("error", "") and not status[n].get("rotation")] == ["A", "B", "C"], status
assert status["D"].get("rotation") and status["E"].get("rotation"), status
assert status["A"].get("refused_streak") == 2 and not status["A"].get("retry_next_run"), status["A"]
assert status["C"].get("retry_next_run"), status["C"]
rot = json.load(open(os.path.join(fj.DATA, fj.ROTATION_FILE)))
assert rot["A"] == now and rot["B"] == now and rot["C"] == rot11["C"], rot
order = [c["name"] for c in sorted(wds11, key=lambda c: fj.rotation_key(c, rot))]
assert order[:3] == ["C", "D", "E"], order  # next run starts with C, D, E, not A and B again
report = open(os.path.join(fj.REPORTS, "latest.md")).read()
failed_part = report.split("## Companies that failed")[1].split("##")[0]
assert "- A:" not in failed_part and "sent to the back of the queue: A (2 in a row), B (2 in a row)" in report, report
assert not closed
# 11c: with no site that has a good record (empty log), no check site is tried: the run stops after 2.
seed([], {})
new, closed, status = run(companies=comps11)
assert [n for n in names if "HTTP 429" in status[n].get("error", "") and not status[n].get("rotation")] == ["A", "B"], status
fj.NOW = real_now
fj.time.sleep = real_sleep
fj.urllib.request.urlopen = real_urlopen
# 11d: chronic refusers (8 of their last 10 attempts refused) queue as if tried 48 hours later.
hist = {"Chip": ["refused"] * 8 + ["ok", "refused"], "Ok": ["ok"] * 10, "Few": ["refused"] * 3}
assert fj.chronic_refusers(hist) == {"Chip"}, fj.chronic_refusers(hist)
rot = {"Chip": "2026-12-20T00:00Z", "Ok": "2026-12-21T00:00Z"}
cs = [{"name": "Chip"}, {"name": "Ok"}]
assert [c["name"] for c in sorted(cs, key=lambda c: fj.rotation_key(c, rot, {"Chip"}))] == ["Ok", "Chip"]
rot["Chip"] = "2026-12-18T23:00Z"  # more than 2 days staler: its turn comes
assert [c["name"] for c in sorted(cs, key=lambda c: fj.rotation_key(c, rot, {"Chip"}))] == ["Chip", "Ok"]
assert fj.pick_control([{"name": "Few"}, {"name": "Ok"}], hist)["name"] == "Ok"
assert fj.refused_streak(["ok", "refused", "refused"]) == 2 and fj.refused_streak(["refused", "ok"]) == 0
print("ALL BUDGET TESTS PASSED")
