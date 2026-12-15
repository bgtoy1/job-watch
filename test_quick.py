"""Offline tests for the 2026-12-15 changes: quick and full reads (Netflix, Microsoft), rate-limit-aware
spacing, reading Workday sites while Workday accepts the run, the Workday time window, and the gap check
for the hourly schedule. Run: python3 test_quick.py"""
import io, json, os, sys, tempfile, urllib.error, urllib.parse
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fetch_jobs as fj

HERE = os.path.dirname(os.path.abspath(__file__))


class FakeResp(io.BytesIO):
    headers = {}
    status = 200
    def __enter__(self): return self
    def __exit__(self, *a): return False


# A fake clock: requests and sleeps move it forward, so time budgets can be tested without waiting.
clock = {"t": 1_000_000.0}
fj.time.time = lambda: clock["t"]
slept = []
def fake_sleep(s):
    slept.append(s)
    clock["t"] += s
fj.time.sleep = fake_sleep

# Netflix board: 40 postings, 10 a page, newest first. Posting 25 (page 3) is a matching Director role.
board = {"ids": list(range(1, 41)), "429_once": False}
nfx_calls = []
def netflix_page(url):
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    start = int(q["start"][0])
    nfx_calls.append(start)
    if board["429_once"]:
        board["429_once"] = False
        raise urllib.error.HTTPError(url, 429, "Too Many Requests", {"Retry-After": "1"}, None)
    ids = board["ids"][start:start + 10]
    pos = [{"id": i, "name": "Director, Finance & Strategy" if i == 25 else f"Software Engineer {i}",
            "locations": ["Los Angeles, California"], "t_create": 1765000000 - i,
            "canonicalPositionUrl": f"https://nfx/{i}"} for i in ids]
    return {"count": len(board["ids"]), "positions": pos}

# Workday: every request takes 60 fake seconds; "machine" decides whether Workday refuses the run.
machine = {"refused": False}
WD_JOB = {"total": 1, "jobPostings": [{"title": "Director, Strategy & Operations", "externalPath": "/job/LA/Director_R1",
                                       "locationsText": "Los Angeles, CA", "postedOn": "Posted Today", "bulletFields": ["R1"]}]}
WD_DETAIL = {"jobPostingInfo": {"jobDescription": "Pay $200,000 - $260,000", "location": "Los Angeles, CA", "canApply": True}}


def urlopen(req, timeout=None):
    url = req.full_url
    clock["t"] += 1
    if url == fj.IP_URL:
        return FakeResp(b"203.0.113.9")
    if "netflix" in url:
        return FakeResp(json.dumps(netflix_page(url)).encode())
    if "myworkdayjobs.com" in url:
        clock["t"] += 59
        if machine["refused"]:
            raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)
        return FakeResp(json.dumps(WD_DETAIL if "/job/" in url else WD_JOB).encode())
    if "greenhouse" in url:
        return FakeResp(json.dumps({"jobs": []}).encode())
    raise AssertionError(url)


fj.urllib.request.urlopen = urlopen
tmp = tempfile.mkdtemp()
fj.DATA, fj.REPORTS = os.path.join(tmp, "data"), os.path.join(tmp, "reports")
wl = json.load(open(os.path.join(HERE, "watchlist.json")))
wl["search_terms"] = ["finance"]
wl_path = os.path.join(tmp, "watchlist.json")
real_now = fj.NOW
NFX = {"name": "Netflix", "ats": "netflix", "quick_read": True, "budget_seconds": 600}
GH = {"name": "GH Co", "ats": "greenhouse", "id": "x"}


def run(hours, companies, **overrides):
    fj.NOW = real_now + fj.dt.timedelta(hours=hours)
    json.dump(dict(wl, companies=companies, **overrides), open(wl_path, "w"))
    return fj.run(watchlist_path=wl_path)


# --- Quick and full reads -----------------------------------------------------------------------------
# Run A (no history): a full read pages through the whole board (4 pages) and finds posting 25.
nfx_calls.clear()
new, closed, status = run(0, [NFX, GH])
assert status["Netflix"]["read"] == "full" and status["Netflix"]["ok"], status["Netflix"]
assert nfx_calls == [0, 10, 20, 30], nfx_calls
assert [j["id"] for j in new] == ["25"], new
fr = json.load(open(os.path.join(fj.DATA, fj.FULL_READS_FILE)))
assert fr["Netflix"]["jobs_seen"] == 40, fr

# Run B (3 hours later): a quick read, 2 pages only. Posting 25 is on page 3, so it is not seen, but a quick
# read never closes roles: it stays open.
nfx_calls.clear()
new, closed, status = run(3, [NFX, GH])
assert status["Netflix"]["read"] == "quick" and nfx_calls == [0, 10], (status["Netflix"], nfx_calls)
assert not closed and not new
assert "Quick read, newest postings only" in open(os.path.join(fj.REPORTS, "latest.md")).read()
assert any(j["id"] == "25" for j in json.load(open(os.path.join(fj.DATA, "open.json"))))

# Run C: a new posting appears at the top; the quick read finds it at once.
board["ids"] = [99] + board["ids"]
real_page = netflix_page
def netflix_page_new(url):
    d = real_page(url)
    for p in d["positions"]:
        if p["id"] == 99:
            p["name"] = "Senior Director, Strategy & Operations"
    return d
netflix_page = netflix_page_new
new, closed, status = run(6, [NFX, GH])
assert status["Netflix"]["read"] == "quick" and [j["id"] for j in new] == ["99"], new

# Runs D and E: posting 25 is taken down. Quick reads leave it open; it closes only after two full reads
# miss it (close_after_misses = 2), about 20 hours apart.
board["ids"].remove(25)
new, closed, status = run(9, [NFX, GH])
assert status["Netflix"]["read"] == "quick" and not closed
new, closed, status = run(21, [NFX, GH])  # 21 hours after the last full read: full read due
assert status["Netflix"]["read"] == "full" and not closed, status["Netflix"]  # first miss
new, closed, status = run(24, [NFX, GH])
assert status["Netflix"]["read"] == "quick" and not closed
new, closed, status = run(42, [NFX, GH])
assert status["Netflix"]["read"] == "full" and [j["id"] for j in closed] == ["25"], (status["Netflix"], closed)

# Run F: a full read cut short by its budget is not recorded, so the next run does a full read again.
before = json.load(open(os.path.join(fj.DATA, fj.FULL_READS_FILE)))["Netflix"]
new, closed, status = run(63, [dict(NFX, budget_seconds=3), GH])
assert status["Netflix"]["read"] == "full" and status["Netflix"].get("budget_hit"), status["Netflix"]
assert json.load(open(os.path.join(fj.DATA, fj.FULL_READS_FILE)))["Netflix"] == before
assert "not complete, tried again next run" in open(os.path.join(fj.REPORTS, "latest.md")).read()
new, closed, status = run(66, [NFX, GH])
assert status["Netflix"]["read"] == "full" and status["Netflix"]["ok"] and not status["Netflix"].get("budget_hit")

# A company run by hand always gets a full read.
new, closed, status = fj.run(watchlist_path=wl_path, only={"Netflix"})
assert status["Netflix"]["read"] == "full", status

# --- Rate-limit-aware spacing ---------------------------------------------------------------------------
# Requests start 1 second apart and slow to 3 seconds after the site answers HTTP 429.
slept.clear()
fj.NOW = real_now + fj.dt.timedelta(hours=90)
fj._BUDGET["deadline"], fj._RATE["limited"] = None, False
fj.fetch_netflix(dict(NFX, _quick=True), ["finance"])
assert slept == [fj.SLOW_SITE_PAUSE_FAST] * 2, slept
slept.clear()
fj._RATE["limited"] = False
board["429_once"] = True
fj.fetch_netflix(dict(NFX, _quick=True), ["finance"])
assert fj._RATE["limited"] and slept == [1, fj.SLOW_SITE_PAUSE, fj.SLOW_SITE_PAUSE], slept  # Retry-After wait, then 3 s apart

# --- Microsoft (Eightfold) quick read: 2 pages per term ----------------------------------------------------
pcsx_calls = []
def pcsx_text(url, body=None, headers=None, form=False):
    pcsx_calls.append(url)
    start = int(urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["start"][0])
    return json.dumps({"data": {"count": 100, "positions": [
        {"id": start + k, "name": f"Role {start + k}", "locations": ["Redmond, WA"], "postedTs": 1765000000}
        for k in range(10)]}})
real_http_text = fj.http_text
fj.http_text = pcsx_text
MS = {"name": "Microsoft", "ats": "eightfold_pcsx", "host": "apply.careers.microsoft.com", "domain": "microsoft.com",
      "terms": ["strategy", "finance", "planning"], "max_start": 100}
got = fj.fetch_eightfold_pcsx(dict(MS, _quick=True), [])
assert len(pcsx_calls) == 6 and len(got) == 20, (len(pcsx_calls), len(got))  # 3 terms x 2 pages (ids repeat)
pcsx_calls.clear()
fj.fetch_eightfold_pcsx(MS, [])
assert len(pcsx_calls) == 30, len(pcsx_calls)  # full read: 3 terms x 10 pages (max_start 100)
fj.http_text = real_http_text

# --- Workday: read while Workday accepts the run ----------------------------------------------------------
# 10 Workday sites, about 2-3 fake minutes each. A good run keeps reading them, oldest first, until its
# Workday time (here 8 minutes) is used, instead of stopping at 3; the rest wait their turn.
tmp2 = tempfile.mkdtemp()
fj.DATA, fj.REPORTS = os.path.join(tmp2, "data"), os.path.join(tmp2, "reports")
wds = [{"name": f"W{i}", "ats": "workday", "host": f"w{i}.wd1.myworkdayjobs.com", "tenant": "t", "site": "s"}
       for i in range(10)]
new, closed, status = run(0, wds + [GH], workday_minutes=8)
read1 = [n for n in status if n.startswith("W") and status[n]["ok"]]
waiting = [n for n in status if n.startswith("W") and status[n].get("rotation")]
assert 3 <= len(read1) <= 5 and len(read1) + len(waiting) == 10, (read1, waiting)
assert read1 == [f"W{i}" for i in range(len(read1))], read1
report = open(os.path.join(fj.REPORTS, "latest.md")).read()
assert f"Workday this run: {len(read1)} sites read, 0 refused" in report, report
# Next run picks up where the last one stopped.
new, closed, status = run(2, wds + [GH], workday_minutes=8)
read2 = [n for n in status if n.startswith("W") and status[n]["ok"]]
assert read2[0] == f"W{len(read1)}", (read1, read2)
# A refused run: 2 refusals, then the rest wait; the refused sites go first next run.
machine["refused"] = True
new, closed, status = run(4, wds + [GH], workday_minutes=8)
refused = [n for n in status if n.startswith("W") and not status[n].get("rotation") and "HTTP 429" in status[n].get("error", "")]
assert len(refused) == fj.WORKDAY_429_LIMIT and all(status[n].get("retry_next_run") for n in refused), status
assert sum(1 for n in status if n.startswith("W") and status[n].get("rotation")) == 10 - len(refused)
machine["refused"] = False
new, closed, status = run(6, wds + [GH], workday_minutes=8)
read4 = [n for n in status if n.startswith("W") and status[n]["ok"]]
assert read4[:len(refused)] == refused, (refused, read4)
assert not closed

# The Workday time shrinks to leave room for the slow sites: with a 10-minute run budget and Netflix's
# 600-second full read due, Workday gets at most about 0 minutes after the quick boards.
tmp3 = tempfile.mkdtemp()
fj.DATA, fj.REPORTS = os.path.join(tmp3, "data"), os.path.join(tmp3, "reports")
new, closed, status = run(0, wds + [GH, NFX], workday_minutes=12, run_budget_minutes=10)
assert not any(status[n]["ok"] for n in status if n.startswith("W")), status
assert status["Netflix"]["ok"] and status["Netflix"]["read"] == "full", status["Netflix"]
# With Netflix on a quick read (150 s kept back) the same run reads Workday sites.
new, closed, status = run(3, wds + [GH, NFX], workday_minutes=12, run_budget_minutes=10)
assert status["Netflix"]["read"] == "quick" and any(status[n]["ok"] for n in status if n.startswith("W")), status

# --- Gap check for the hourly schedule ---------------------------------------------------------------------
json.dump(dict(wl, min_gap_minutes=80), open(wl_path, "w"))
last = json.load(open(os.path.join(fj.DATA, "company_status.json")))["run"]
t_last = fj.dt.datetime.strptime(last, "%Y-%m-%dT%H:%MZ").replace(tzinfo=fj.dt.timezone.utc)
fj.NOW = t_last + fj.dt.timedelta(minutes=50)
assert fj.too_soon(wl_path)
fj.NOW = t_last + fj.dt.timedelta(minutes=81)
assert not fj.too_soon(wl_path)
json.dump(dict(wl, min_gap_minutes=0), open(wl_path, "w"))
fj.NOW = t_last + fj.dt.timedelta(minutes=5)
assert not fj.too_soon(wl_path)  # off when min_gap_minutes is 0
fj.NOW = real_now

# The script skips a run that starts too soon when GitHub's schedule or the outside scheduler
# (workflow_dispatch with scheduled = "yes") starts it; nothing is read and nothing is written.
import shutil, subprocess
tmp4 = tempfile.mkdtemp()
shutil.copy(os.path.join(HERE, "fetch_jobs.py"), tmp4)
json.dump(dict(wl, min_gap_minutes=80), open(os.path.join(tmp4, "watchlist.json"), "w"))
os.makedirs(os.path.join(tmp4, "data"))
recent = real_now.strftime("%Y-%m-%dT%H:%MZ")
json.dump({"run": recent, "companies": {}}, open(os.path.join(tmp4, "data", "company_status.json"), "w"))
for env in ({"GITHUB_EVENT_NAME": "schedule"}, {"GITHUB_EVENT_NAME": "workflow_dispatch", "SCHEDULED_TRIGGER": "yes"}):
    r = subprocess.run([sys.executable, "-I", os.path.join(tmp4, "fetch_jobs.py")], env=dict(os.environ, **env),
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "skipping this scheduled run" in r.stdout, (env, r.stdout, r.stderr)
assert sorted(os.listdir(os.path.join(tmp4, "data"))) == ["company_status.json"]

# The real watchlist turns the new settings on.
real_wl = json.load(open(os.path.join(HERE, "watchlist.json")))
by = {c["name"]: c for c in real_wl["companies"]}
assert by["Netflix"].get("quick_read") and by["Microsoft"].get("quick_read")
assert real_wl.get("workday_minutes") and real_wl.get("min_gap_minutes") and "workday_per_run" not in real_wl
print("ALL QUICK-READ AND WORKDAY TESTS PASSED")
