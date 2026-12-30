#!/usr/bin/env python3
"""Check target companies' own job boards for matching roles.

Reads watchlist.json, queries each company's public job-board API
(Greenhouse, Lever, Ashby, Workday, SmartRecruiters, Netflix) or, for companies
with their own career sites, a site-specific reader (Amazon, Microsoft, Apple,
Uber, Atlassian, Google, Meta, SuccessFactors, Avature, Fox, Clinch, Paylocity, Dayforce,
Oracle Recruiting Cloud, Phenom) and venture firms' Getro portfolio job boards,
keeps roles that match the title, level, location and pay filters, and compares
them with the previous run.

Companies marked "trial": true in watchlist.json are read and reported in
company_status.json (with sample postings) but their roles are not logged as
new or closed until the trial flag is removed.

Outputs (committed by the GitHub workflow):
  data/state.json     every matching role ever seen, with first_seen, last_seen, status
  data/open.json      matching roles open now, newest first
  data/events.jsonl   one line per new or closed role, with a timestamp
  data/details.json   for each open matching role: an excerpt of the listing (role summary,
                      responsibilities, qualifications) and labels such as years required, reporting
                      line, team size, quota, travel and days in office (added 2026-12-30)
  data/company_status.json  per-company result of this run (ok / error)
  reports/latest.md   human-readable summary of this run

Standard library only. Set NTFY_TOPIC to get phone alerts for new roles.
"""
import datetime as dt
import gzip
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
REPORTS = os.path.join(ROOT, "reports")
UA = "Mozilla/5.0 (compatible; personal-job-watch/1.0)"
NOW = dt.datetime.now(dt.timezone.utc)
TODAY = NOW.date()


# ---------------------------------------------------------------- HTTP

RATE_LIMIT_EXTRA_RETRIES = 3   # extra tries after HTTP 429/503 (Netflix and Microsoft rate-limit bursts)

# Time budgets (2026-12-03). Runs failed from Dec 1 when rate-limit waits pushed the run past the
# workflow's time limit, which kills the step before any results are saved. Each company now gets a
# time budget and the whole run gets one; requests stop once a budget is used up, so the run always
# finishes and saves what it read. Companies cut short don't count toward closing roles.
DEFAULT_COMPANY_BUDGET = 300   # seconds per company unless watchlist.json sets "budget_seconds"
DEFAULT_RUN_BUDGET_MIN = 32    # minutes for all companies; the rest are skipped and reported
_BUDGET = {"deadline": None, "hit": False}

# Workday (2026-12-03): from Dec 1 every *.myworkdayjobs.com site answered HTTP 429 to the checker, and the
# long rate-limit waits on 8 Workday companies used up the whole run. Workday requests now give up after two
# short waits, Workday companies are read last, and once WORKDAY_429_LIMIT of them are rate-limited in a run
# the remaining ones are skipped (reported, never closing roles).
WORKDAY_429_LIMIT = 2
WORKDAY_MAX_WAIT = 5  # seconds

# Workday rotation (2026-12-04). From Dec 1 Workday answers most requests from GitHub's servers with HTTP 429,
# while a few still get through. Instead of asking all 17 Workday sites every run, each run checks only the
# WORKDAY_PER_RUN sites that were tried longest ago (watchlist.json "workday_per_run" overrides), waits
# WORKDAY_PAUSE seconds between requests and sends browser-like headers. Each site is still checked about
# once a day. Sites not due this run are reported as such, keep their open roles and never close any.
WORKDAY_PER_RUN = None  # was 3 until 2026-12-15; None = no cap (see WORKDAY_MINUTES)
WORKDAY_PAUSE = 5.0  # seconds between Workday requests
ROTATION_FILE = "workday_rotation.json"  # in DATA: {company: last attempt "YYYY-MM-DDTHH:MMZ"}

# Workday retries and attempt log (2026-12-05). A site refused with HTTP 429 keeps its old place at the front
# of the rotation, so the next run (3 hours later, from a different GitHub machine) tries it again instead of
# waiting a day. After WORKDAY_QUICK_RETRIES refusals in a row it goes to the back as usual, so a site that is
# always refused can't crowd out the others. Every Workday attempt is appended to WORKDAY_LOG (time, site,
# Workday data center, result, the runner's public IP) to show whether refusals follow the time of day or the
# machine the run happens to get.
# Changed 2026-12-07: one quick retry instead of two. The first week of the log showed refusals are per site
# (Adobe and Yahoo refused on every attempt from 3 different machines and times of day, while UMG and WBD on the
# same wd5 data center read fine), so extra retries only took slots from sites that work: Zillow, GoodRx and
# ServiceTitan went more than a day unchecked. The streak keeps counting across turns, so a site refused on its
# quick retry, or on any later turn while its streak lasts, goes straight to the back with no retry.
WORKDAY_QUICK_RETRIES = 1  # superseded 2026-12-15 (see "read while Workday accepts the run" below); kept for reference
# Read while Workday accepts the run (2026-12-15). The attempt log (34 runs, Dec 6-15) shows Workday accepts or
# refuses a whole run at a time, by the GitHub machine the run lands on: 16 runs read every site they tried, 13
# were refused on every site and only 5 were mixed. Adobe and Yahoo, thought blocked per site on Dec 7, read fine
# on Dec 9 and Dec 10. So the cap of 3 sites a run only wasted the good runs. Now a run reads Workday sites,
# oldest first, until its Workday time (WORKDAY_MINUTES; watchlist.json "workday_minutes") is used; a refused run
# stops after WORKDAY_429_LIMIT refusals and the refused sites keep their place for the next run. A site refused
# in a run where another Workday site read fine is blocked on its own, so it goes to the back of the queue and
# can't hold up the rest. Workday now runs before Netflix and Microsoft, which used to take most of the run first.
# "workday_per_run" in watchlist.json still caps the number of sites a run tries (tests; off by default).
WORKDAY_MINUTES = 12
# Low-priority Workday sites (2026-12-08): smaller companies ("priority": "low" in watchlist.json) queue as if
# tried LOW_PRIORITY_DELAY_HOURS later than they were, so the larger companies get the scarce Workday slots
# first. With about 24 slots a day, larger sites are read about daily and low-priority ones about every 2 days.
# A site never tried still goes first.
LOW_PRIORITY_DELAY_HOURS = 24


# Unsticking the Workday queue (2026-12-26). From Dec 25 03:03 to Dec 26 20:50 UTC, 7 runs in a row tried only
# Sony Corporation of America and Chipotle: both refused, so each run stopped after 2 refusals, both kept their
# place at the front, and the other 19 sites went unread for about 2 days. Three rules fix this:
# - WORKDAY_HOLD_RUNS: a site refused in a run where nothing read keeps its front place only until it has been
#   refused that many times in a row; after that it goes to the back like any other site.
# - Check site: when a run reaches WORKDAY_429_LIMIT refusals, it tries one more site with a good recent record
#   (pick_control) before giving up. If that site reads, the machine is fine and the refusals were the sites'
#   own, so the refused sites go to the back and the run keeps reading. If it is refused too, the run stops.
# - Chronic refusers: a site refused at least CHRONIC_REFUSALS times in its last CHRONIC_WINDOW attempts
#   (Chipotle: 15 of 16) queues as if tried CHRONIC_DELAY_HOURS later, so it gets a turn about every 2 days and
#   never takes a front place from sites that usually read.
WORKDAY_HOLD_RUNS = 2
CONTROL_WINDOW = 6  # recent attempts looked at when choosing a check site
CONTROL_MIN_OK = 2  # a check site needs at least this many reads in those attempts...
CONTROL_MAX_REFUSED = 1  # ...and at most this many refusals
CHRONIC_WINDOW = 10
CHRONIC_REFUSALS = 8
CHRONIC_DELAY_HOURS = 48


def workday_history(path):
    """{company: [result, ...]} from the Workday attempt log, oldest first; manual runs left out."""
    hist = {}
    try:
        with open(path) as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("company") and not e.get("manual"):
                    hist.setdefault(e["company"], []).append(e.get("result"))
    except FileNotFoundError:
        pass
    return hist


def chronic_refusers(hist):
    """Sites refused at least CHRONIC_REFUSALS times in their last CHRONIC_WINDOW attempts."""
    return {n for n, r in hist.items() if r[-CHRONIC_WINDOW:].count("refused") >= CHRONIC_REFUSALS}


def refused_streak(results):
    """Refusals in a row at the end of a site's results."""
    n = 0
    for r in reversed(results):
        if r != "refused":
            break
        n += 1
    return n


def pick_control(candidates, hist):
    """The best check site among candidates (in queue order): most reads and fewest refusals in its last
    CONTROL_WINDOW attempts, with at least CONTROL_MIN_OK reads and at most CONTROL_MAX_REFUSED refusals.
    None if no site has that record (a new watchlist, or every site refused lately)."""
    best, best_score = None, None
    for c in candidates:
        recent = hist.get(c["name"], [])[-CONTROL_WINDOW:]
        ok, ref = recent.count("ok"), recent.count("refused")
        if ok < CONTROL_MIN_OK or ref > CONTROL_MAX_REFUSED:
            continue
        score = (ref, -ok)
        if best_score is None or score < best_score:
            best, best_score = c, score
    return best


def rotation_key(c, rotation, chronic=()):
    last = rotation.get(c["name"], "")
    delay = (LOW_PRIORITY_DELAY_HOURS if c.get("priority") == "low" else 0) + \
        (CHRONIC_DELAY_HOURS if c["name"] in chronic else 0)
    if not last or not delay:
        return last
    try:
        t = dt.datetime.strptime(last, "%Y-%m-%dT%H:%MZ") + dt.timedelta(hours=delay)
    except ValueError:
        return last
    return t.strftime("%Y-%m-%dT%H:%MZ")


WORKDAY_LOG = "workday_log.jsonl"  # in DATA, one JSON line per Workday attempt
IP_URL = "https://api.ipify.org"


def runner_ip():
    """The machine's public IP (for the Workday log); empty when the lookup fails."""
    try:
        req = urllib.request.Request(IP_URL, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=5) as r:
            ip = _body(r).decode("ascii", "replace").strip()
        return ip if re.fullmatch(r"[0-9a-fA-F.:]{3,45}", ip) else ""
    except Exception:
        return ""


def refused_streaks(path):
    """{company: number of HTTP 429 refusals in a row at the end of the Workday log}."""
    streak = {}
    try:
        with open(path) as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                name = e.get("company")
                if name:
                    streak[name] = streak.get(name, 0) + 1 if e.get("result") == "refused" else 0
    except FileNotFoundError:
        pass
    return streak


def _fast_fail(url):
    return "myworkdayjobs.com" in (url or "")


# Quick reads (2026-12-15). Netflix and Microsoft page through every search term 10 postings at a time, spaced
# out for their rate limits, so a full read takes 4-12 minutes and ran past its time budget on 5 of the 9 runs
# Dec 10-15 (and a cut-short read can't close roles). Companies marked "quick_read": true in watchlist.json now
# usually read only the newest QUICK_PAGES pages per term (results are sorted newest first): enough to catch new
# roles, and a quick read never closes roles. A full read, which can close roles, runs when the last complete one
# is more than FULL_READ_HOURS old (watchlist.json "full_read_hours"; history in data/full_reads.json); a full
# read that is cut short is simply due again next run. Running a company by hand always does a full read.
QUICK_PAGES = 2
FULL_READ_HOURS = 20
FULL_READS_FILE = "full_reads.json"  # in DATA: {company: {"at": run time, "jobs_seen": postings read}}
QUICK_RESERVE_SECONDS = 150  # time set aside for one quick read when the run plans its Workday time

# Rate-limit-aware spacing (2026-12-15): requests to Netflix and Microsoft start SLOW_SITE_PAUSE_FAST apart and
# slow to SLOW_SITE_PAUSE once the site answers HTTP 429, for the rest of that company's read.
_RATE = {"limited": False}


class BudgetExceeded(RuntimeError):
    pass


def _check_budget(wait=0.0):
    """Raise BudgetExceeded when the current company's time is used up (or would be after `wait`)."""
    d = _BUDGET["deadline"]
    if d is not None and time.time() + wait > d:
        _BUDGET["hit"] = True
        raise BudgetExceeded("time budget used up (stopped reading to keep the run within its time limit)")


def _sleep(seconds):
    _check_budget(seconds)
    time.sleep(seconds)


def _retry_wait(e, attempt):
    """Seconds to wait after a 429/503: the server's Retry-After when given (capped), else 15s, 30s, 45s..."""
    try:
        ra = int((e.headers or {}).get("Retry-After") or 0)
    except (TypeError, ValueError):
        ra = 0
    return min(ra, 90) if ra > 0 else min(15 * (attempt + 1), 60)


def _body(r):
    raw = r.read()
    if (r.headers.get("Content-Encoding") or "").lower() == "gzip" or raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return raw


def http(url, body=None, timeout=30, retries=2, headers=None):
    """GET (or POST JSON when body is given) and return parsed JSON. `headers` adds to or replaces the defaults."""
    data = json.dumps(body).encode() if body is not None else None
    headers = dict({"User-Agent": UA, "Accept": "application/json"}, **(headers or {}))
    if data is not None:
        headers["Content-Type"] = "application/json"
    last, attempt = None, -1
    fast = _fast_fail(url)
    limit = retries + (0 if fast else RATE_LIMIT_EXTRA_RETRIES)
    while attempt < retries:
        attempt += 1
        _check_budget()
        try:
            req = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(_body(r).decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code in (400, 401, 403, 404, 410, 422):
                break
            if e.code == 429:
                _RATE["limited"] = True
            if e.code in (429, 503) and attempt < limit:
                retries = max(retries, attempt + 1)  # keep going: rate limits clear after a pause
                _sleep(min(_retry_wait(e, attempt), WORKDAY_MAX_WAIT) if fast else _retry_wait(e, attempt))
                continue
        except Exception as e:  # network, JSON
            last = f"{type(e).__name__}: {e}"
        _sleep(2 * (attempt + 1))
    raise RuntimeError(f"{last} for {url}")


BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


def http_raw(url, body=None, headers=None, timeout=30, retries=1, form=False):
    """Return (status, response headers, text) for pages that are not plain JSON APIs.

    body: dict sent as JSON (or urlencoded when form=True). Raises RuntimeError
    on failure, like http().
    """
    h = {"User-Agent": BROWSER_UA, "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
         "Accept-Language": "en-US,en;q=0.9"}
    data = None
    if body is not None:
        if form:
            data = urllib.parse.urlencode(body).encode()
            h["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
    h.update(headers or {})
    last, attempt = None, -1
    fast = _fast_fail(url)
    limit = retries + (0 if fast else RATE_LIMIT_EXTRA_RETRIES)
    while attempt < retries:
        attempt += 1
        _check_budget()
        try:
            req = urllib.request.Request(url, data=data, headers=h)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, dict(r.headers), _body(r).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code in (400, 401, 403, 404, 405, 410, 422):
                break
            if e.code == 429:
                _RATE["limited"] = True
            if e.code in (429, 503) and attempt < limit:
                retries = max(retries, attempt + 1)
                _sleep(min(_retry_wait(e, attempt), WORKDAY_MAX_WAIT) if fast else _retry_wait(e, attempt))
                continue
        except Exception as e:
            last = f"{type(e).__name__}: {e}"
        _sleep(2 * (attempt + 1))
    raise RuntimeError(f"{last} for {url}")


def http_text(url, body=None, headers=None, form=False):
    return http_raw(url, body, headers, form=form)[2]


def pause(seconds=0.6):
    _sleep(seconds)


SLOW_SITE_PAUSE = 3.0  # seconds between requests to sites that rate-limit (Netflix, Microsoft), once they do
SLOW_SITE_PAUSE_FAST = 1.0  # until the site has answered HTTP 429 in this read (2026-12-15)


def slow_pause():
    pause(SLOW_SITE_PAUSE if _RATE["limited"] else SLOW_SITE_PAUSE_FAST)


def read_pages(c):
    """Pages to read per search term: QUICK_PAGES on a quick read, else no limit (the reader's own cap)."""
    return QUICK_PAGES if c.get("_quick") else 10 ** 6


# ---------------------------------------------------------------- helpers

def strip_html(s):
    s = html.unescape(s or "")
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


PAY_RE = re.compile(
    r"\$\s?(\d{2,3}(?:,\d{3})+(?:\.\d{2})?|\d{2,3}(?:\.\d+)?\s?[kK])\s*(?:USD)?\s*(?:-|–|—|to)\s*\$?\s?(\d{2,3}(?:,\d{3})+(?:\.\d{2})?|\d{2,3}(?:\.\d+)?\s?[kK])"
)


def money(x):
    x = x.replace(",", "").replace(" ", "")
    if x[-1] in "kK":
        return int(float(x[:-1]) * 1000)
    return int(float(x))


def parse_pay(text):
    """Return (low, high) of the widest annual range found in text, or None."""
    best = None
    for a, b in PAY_RE.findall(text or ""):
        lo, hi = money(a), money(b)
        if hi < 50000 or hi > 2000000 or lo > hi:
            continue  # hourly figures or noise
        if best is None or hi > best[1]:
            best = (lo, hi)
    return best


def fmt_pay(p):
    if not p:
        return ""
    return f"${round(p[0] / 1000)}–{round(p[1] / 1000)}K"


def iso_from_ms(ms):
    try:
        return dt.datetime.fromtimestamp(int(ms) / 1000, dt.timezone.utc).date().isoformat()
    except Exception:
        return ""


def iso_from_s(s):
    try:
        return dt.datetime.fromtimestamp(int(s), dt.timezone.utc).date().isoformat()
    except Exception:
        return ""


def iso_date(s):
    return (s or "")[:10]


def workday_posted(s):
    """'Posted Today' / 'Posted Yesterday' / 'Posted 3 Days Ago' / 'Posted 30+ Days Ago'."""
    s = (s or "").lower()
    if "today" in s:
        return TODAY.isoformat()
    if "yesterday" in s:
        return (TODAY - dt.timedelta(days=1)).isoformat()
    m = re.search(r"(\d+)\+?\s*days", s)
    if m:
        d = (TODAY - dt.timedelta(days=int(m.group(1)))).isoformat()
        return d + ("+" if "+" in s else "")
    return ""


TRACKING_PARAMS = re.compile(r"^(utm_\w+|feedid|source|src|ref|refid|trk|gh_src)$", re.I)


def canonical_url(url):
    """Drop tracking query parameters (utm_*, feedId, …) so the same posting always has the same URL."""
    if not url or "?" not in url:
        return url or ""
    parts = urllib.parse.urlsplit(url)
    q = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
         if not TRACKING_PARAMS.match(k)]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(q)))


def job(company, ats, jid, title, location, url, posted="", pay=None, text=""):
    return {
        "key": f"{ats}:{company['name']}:{jid}",
        "company": company["name"],
        "sector": company.get("sector", ""),
        "ats": ats,
        "id": str(jid),
        "title": (title or "").strip(),
        "location": (location or "").strip(),
        "url": url,
        "posted": posted,
        "pay": fmt_pay(pay),
        "pay_top": pay[1] if pay else None,
        "_text": text,
    }


# ---------------------------------------------------------------- fetchers

def fetch_greenhouse(c, terms):
    d = http(f"https://boards-api.greenhouse.io/v1/boards/{c['id']}/jobs?content=true")
    out = []
    for j in d.get("jobs", []):
        text = strip_html(j.get("content", ""))
        posted = iso_date(j.get("first_published") or j.get("updated_at"))
        out.append(job(c, "greenhouse", j["id"], j.get("title"),
                       (j.get("location") or {}).get("name", ""),
                       j.get("absolute_url"), posted, parse_pay(text), text))
    return out


def fetch_lever(c, terms):
    d = http(f"https://api.lever.co/v0/postings/{c['id']}?mode=json")
    out = []
    for j in d:
        cat = j.get("categories") or {}
        locs = [cat.get("location", "")] + (cat.get("allLocations") or [])
        loc = "; ".join(dict.fromkeys(l for l in locs if l))
        if j.get("workplaceType") == "remote" and "remote" not in loc.lower():
            loc = (loc + "; Remote").strip("; ")
        text = (j.get("descriptionPlain") or "") + " " + (j.get("additionalPlain") or "")
        sr = j.get("salaryRange") or {}
        pay = (int(sr["min"]), int(sr["max"])) if sr.get("min") and sr.get("max") and sr.get("interval", "").startswith("per-year") else parse_pay(text)
        out.append(job(c, "lever", j["id"], j.get("text"), loc, j.get("hostedUrl"),
                       iso_from_ms(j.get("createdAt")), pay, text))
    return out


def _ashby_board_page(c):
    """Fallback when Ashby's posting API answers 404 for a board that exists (Moonvalley's
    jobs.ashbyhq.com/moonvalley-ai, 2026-11-18): read the postings embedded in the board page."""
    page = http_text(f"https://jobs.ashbyhq.com/{c['id']}")
    m = re.search(r"window\.__appData\s*=\s*(\{.*?\});\s*</script>", page, re.S)
    if not m:
        raise RuntimeError("ashby board page: no __appData")
    app = json.loads(m.group(1))
    board = app.get("jobBoard") or {}
    if not board and not app.get("organization"):
        raise RuntimeError("ashby board page: board not found")
    jobs = []
    for p in board.get("jobPostings") or []:
        locs = [p.get("locationName") or ""] + [(x.get("locationName") or "") for x in p.get("secondaryLocations") or []]
        if p.get("workplaceType") == "Remote" or p.get("isRemote"):
            locs.append("Remote")
        jobs.append({"id": p.get("id"), "title": p.get("title"), "location": "; ".join(dict.fromkeys(l for l in locs if l)),
                     "jobUrl": f"https://jobs.ashbyhq.com/{c['id']}/{p.get('id')}",
                     "publishedAt": p.get("publishedDate") or "",
                     "compensation": {"compensationTierSummary": p.get("compensationTierSummary") or ""}})
    return {"jobs": jobs}


def fetch_ashby(c, terms):
    try:
        d = http(f"https://api.ashbyhq.com/posting-api/job-board/{c['id']}?includeCompensation=true")
    except RuntimeError as e:
        if "HTTP 404" not in str(e):
            raise
        d = _ashby_board_page(c)
    out = []
    for j in d.get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location") or ""] + [(x.get("location") or "") for x in j.get("secondaryLocations") or []]
        loc = "; ".join(dict.fromkeys(l for l in locs if l))
        if j.get("isRemote") and "remote" not in loc.lower():
            loc = (loc + "; Remote").strip("; ")
        pay = None
        comp = j.get("compensation") or {}
        for comp_part in comp.get("summaryComponents") or []:
            if comp_part.get("compensationType") == "Salary" and comp_part.get("maxValue"):
                pay = (int(comp_part.get("minValue") or 0), int(comp_part["maxValue"]))
        text = j.get("descriptionPlain") or ""
        pay = pay or parse_pay((comp.get("compensationTierSummary") or "") + " " + text)
        out.append(job(c, "ashby", j["id"], j.get("title"), loc, j.get("jobUrl"),
                       iso_date(j.get("publishedAt")), pay, text))
    return out


def workday_http(url, host, site, body=None):
    """A Workday request with browser-like headers (BROWSER_UA is defined below; read at call time)."""
    return http(url, body, headers={"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9",
                                    "Origin": f"https://{host}", "Referer": f"https://{host}/en-US/{site}"})


def fetch_workday(c, terms):
    base = f"https://{c['host']}/wday/cxs/{c['tenant']}/{c['site']}"
    seen = {}
    for term in terms:
        offset = 0
        while offset < 100:
            d = workday_http(base + "/jobs", c["host"], c["site"],
                             {"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": term})
            posts = d.get("jobPostings") or []
            for p in posts:
                path = p.get("externalPath", "")
                if path and path not in seen:
                    seen[path] = p
            pause(WORKDAY_PAUSE)
            if len(posts) < 20:
                break
            offset += 20
    out = []
    for path, p in seen.items():
        rid = (p.get("bulletFields") or [path.rsplit("_", 1)[-1]])[0]
        url = f"https://{c['host']}/en-US/{c['site']}{path}"
        out.append(job(c, "workday", rid, p.get("title"), p.get("locationsText", ""), url,
                       workday_posted(p.get("postedOn")), None, ""))
        out[-1]["_detail"] = base + path
        out[-1]["_wd"] = (c["host"], c["site"])
    return out


def workday_detail(j):
    """Fill pay, locations and start date for a Workday match (one extra call)."""
    try:
        host, site = j.get("_wd") or (urllib.parse.urlsplit(j["_detail"]).netloc, "")
        d = workday_http(j["_detail"], host, site).get("jobPostingInfo", {})
    except Exception:
        return
    text = strip_html(d.get("jobDescription", ""))
    j["_text"] = text
    pay = parse_pay(text)
    if pay:
        j["pay"], j["pay_top"] = fmt_pay(pay), pay[1]
    extra = [d.get("location", "")] + (d.get("additionalLocations") or [])
    loc = "; ".join(dict.fromkeys(x for x in [j["location"]] + extra if x))
    j["location"] = loc
    if d.get("startDate"):
        j["posted"] = iso_date(d["startDate"])
    if d.get("canApply") is False:
        j["_closed"] = True
    pause(WORKDAY_PAUSE)


def fetch_smartrecruiters(c, terms):
    out, seen = [], set()
    for term in terms:
        q = urllib.parse.quote(term)
        d = http(f"https://api.smartrecruiters.com/v1/companies/{c['id']}/postings?limit=100&q={q}")
        for j in d.get("content", []):
            if j["id"] in seen:
                continue
            seen.add(j["id"])
            loc = j.get("location") or {}
            locs = loc.get("fullLocation") or ", ".join(x for x in [loc.get("city"), loc.get("region"), loc.get("country")] if x)
            if loc.get("remote"):
                locs += "; Remote"
            out.append(job(c, "smartrecruiters", j["id"], j.get("name"), locs,
                           f"https://jobs.smartrecruiters.com/{c['id']}/{j['id']}",
                           iso_date(j.get("releasedDate"))))
        pause()
    return out


def fetch_netflix(c, terms):
    out, seen = [], set()
    base = "https://explore.jobs.netflix.net/api/apply/v2/jobs?domain=netflix.com&sort_by=new"
    for term in terms:
        start, pages = 0, 0
        while start < 200 and pages < read_pages(c):
            pages += 1
            d = http(f"{base}&query={urllib.parse.quote(term)}&start={start}&num=50")
            pos = d.get("positions") or []
            for p in pos:
                if p["id"] in seen:
                    continue
                seen.add(p["id"])
                loc = "; ".join(p.get("locations") or [p.get("location", "")])
                url = p.get("canonicalPositionUrl") or f"https://explore.jobs.netflix.net/careers/job/{p['id']}"
                out.append(job(c, "netflix", p["id"], p.get("name"), loc, url,
                               iso_from_s(p.get("t_create"))))
            slow_pause()
            if not pos or start + len(pos) >= int(d.get("count") or 0):
                break
            start += len(pos)
    return out


# ------------------------------------------- company career sites (added 2026-11-13)
# These read companies that run their own career sites instead of a standard
# job board. Each one is new and marked "trial" in watchlist.json until a run
# shows it returns real postings (see company_status.json "samples").

def _date_text(s):
    """'November 12, 2026' / 'Nov 12, 2026' / RFC 822 / ISO -> YYYY-MM-DD, else ''."""
    s = (s or "").strip()
    if re.match(r"\d{4}-\d{2}-\d{2}", s):
        return s[:10]
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%a, %d %b %Y %H:%M:%S %Z", "%a, %d %b %Y %H:%M:%S %z", "%d %B %Y"):
        try:
            return dt.datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass
    return ""


def _slug_words(s):
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")


def fetch_eightfold(c, terms):
    """Eightfold career sites (same API as Netflix), e.g. Microsoft."""
    out, seen = [], set()
    loc = urllib.parse.quote(c.get("location", "United States"))
    base = f"https://{c['host']}/api/apply/v2/jobs?domain={c['domain']}&sort_by=timestamp&location={loc}"
    for term in terms:
        start = 0
        while start < 150:
            d = http(f"{base}&query={urllib.parse.quote(term)}&start={start}&num=50")
            pos = d.get("positions") or []
            for p in pos:
                if p["id"] in seen:
                    continue
                seen.add(p["id"])
                locs = "; ".join(p.get("locations") or [p.get("location", "")])
                url = p.get("canonicalPositionUrl") or f"https://{c['host']}/careers/job/{p['id']}"
                out.append(job(c, "eightfold", p["id"], p.get("name"), locs, url, iso_from_s(p.get("t_create"))))
            pause()
            if not pos or start + len(pos) >= int(d.get("count") or 0):
                break
            start += len(pos)
    return out


def fetch_microsoft_gcs(c, terms):
    """Microsoft's older careers search API (fallback for Eightfold)."""
    out, seen = [], set()
    for term in terms:
        for pg in range(1, 6):
            d = http("https://gcsservices.careers.microsoft.com/search/api/v1/search?"
                     f"q={urllib.parse.quote(term)}&lc=United%20States&l=en_us&pg={pg}&pgSz=20&o=Recent")
            jobs = ((d.get("operationResult") or {}).get("result") or {}).get("jobs") or []
            for j in jobs:
                if j["jobId"] in seen:
                    continue
                seen.add(j["jobId"])
                props = j.get("properties") or {}
                locs = "; ".join(props.get("locations") or [props.get("primaryLocation", "")])
                flex = (props.get("workSiteFlexibility") or "").lower()
                if "100%" in flex and ("home" in flex or "remote" in flex):
                    locs += "; Remote"
                out.append(job(c, "microsoft", j["jobId"], j.get("title"), locs,
                               f"https://jobs.careers.microsoft.com/global/en/job/{j['jobId']}",
                               iso_date(j.get("postingDate"))))
            pause()
            if len(jobs) < 20:
                break
    return out


def fetch_amazon(c, terms):
    """amazon.jobs public search (covers Amazon, Prime Video, MGM, Twitch, Audible)."""
    out, seen = [], set()
    for term in terms:
        for offset in (0, 100, 200):
            d = http("https://www.amazon.jobs/en/search.json?normalized_country_code%5B%5D=USA"
                     f"&base_query={urllib.parse.quote(term)}&result_limit=100&offset={offset}&sort=recent")
            jobs = d.get("jobs") or []
            for j in jobs:
                jid = j.get("id_icims") or j.get("id")
                if jid in seen:
                    continue
                seen.add(jid)
                text = " ".join(strip_html(j.get(k, "")) for k in ("description", "basic_qualifications", "preferred_qualifications"))
                loc = j.get("normalized_location") or j.get("location") or ""
                if j.get("is_virtual") or "virtual" in loc.lower():
                    loc += "; Remote"
                out.append(job(c, "amazon", jid, j.get("title"), loc,
                               "https://www.amazon.jobs" + (j.get("job_path") or f"/en/jobs/{jid}"),
                               _date_text(j.get("posted_date")), parse_pay(text), text))
            pause()
            if len(jobs) < 100:
                break
    return out


def fetch_apple(c, terms):
    """jobs.apple.com search API (needs a CSRF token), with an HTML fallback."""
    out, seen = [], set()

    def add(p):
        pid = str(p.get("positionId") or p.get("id") or "")
        # The search list shows "200694814-0836" (role + team code); the page's embedded data shows
        # "200694814" for the same role, without a location. Count them once, by the role number.
        base_id = pid.split("-")[0]
        if not pid or base_id in seen:
            return
        seen.add(base_id)
        locs = "; ".join(x.get("name") or x.get("city") or x.get("countryName") or ""
                         for x in p.get("locations") or [] if isinstance(x, dict))
        if p.get("homeOffice"):
            locs += "; Remote"
        slug = p.get("transformedPostingTitle") or _slug_words(p.get("postingTitle"))
        out.append(job(c, "apple", pid, p.get("postingTitle"), locs,
                       f"https://jobs.apple.com/en-us/details/{pid}/{slug}",
                       _date_text(p.get("postingDate") or p.get("postDateInGMT"))))

    token_hdr = None
    for path in ("/api/v1/CSRFToken", "/api/csrfToken"):
        try:
            _, hdrs, _ = http_raw("https://jobs.apple.com" + path)
            token = {k.lower(): v for k, v in hdrs.items()}.get("x-apple-csrf-token")
            if token:
                cookie = {k.lower(): v for k, v in hdrs.items()}.get("set-cookie", "")
                token_hdr = {"x-apple-csrf-token": token, "Cookie": cookie.split(";")[0],
                             "Origin": "https://jobs.apple.com", "Referer": "https://jobs.apple.com/en-us/search"}
                api = "https://jobs.apple.com" + path.replace("CSRFToken", "search").replace("csrfToken", "role/search")
                break
        except Exception:
            continue
    for term in terms:
        for page in range(1, 4):
            got = 0
            if token_hdr:
                try:
                    body = {"query": term, "filters": {"locations": ["postLocation-USA"]},
                            "page": page, "locale": "en-us", "sort": "newest"}
                    d = json.loads(http_text(api, body, token_hdr))
                    res = (d.get("res") or d).get("searchResults") or []
                    for p in res:
                        add(p)
                    got = len(res)
                except Exception:
                    pass
                if not got:
                    token_hdr = None  # API gave nothing: read the search page instead
            if not token_hdr:
                page_html = http_text("https://jobs.apple.com/en-us/search?"
                                      f"search={urllib.parse.quote(term)}&location=united-states-USA&sort=newest&page={page}")
                # Server-rendered result list (site layout seen 2026-11-13)
                for li in re.split(r'<li data-core-accordion-item', page_html)[1:]:
                    a = re.search(r'href="/en-us/details/([\d-]+)/([^"?]*)[^"]*"[^>]*>(.*?)</a>', li, re.S)
                    if not a:
                        continue
                    d = re.search(r'class="job-posted-date"[^>]*>(.*?)<', li, re.S)
                    loc = re.search(r'id="search-store-name-container-\d+"[^>]*>(.*?)</span>', li, re.S)
                    add({"positionId": a.group(1), "postingTitle": strip_html(a.group(3)),
                         "transformedPostingTitle": a.group(2), "postingDate": strip_html(d.group(1)) if d else "",
                         "locations": [{"name": strip_html(loc.group(1))}] if loc else []})
                    got += 1
                page_html = page_html.replace('\\"', '"')
                for m in re.finditer(r'"positionId"\s*:\s*"?(\d+)"?', page_html):
                    seg = page_html[max(0, m.start() - 1500):m.end() + 1500]
                    rel = seg[seg.find(m.group(0)):]
                    get = lambda k: (re.search(rf'"{k}"\s*:\s*"((?:[^"\\]|\\.)*)"', rel) or re.search(rf'"{k}"\s*:\s*"((?:[^"\\]|\\.)*)"', seg) or [None, ""])[1]
                    title = get("postingTitle")
                    if not title:
                        continue
                    locs_m = re.search(r'"locations"\s*:\s*\[(.*?)\]', rel, re.S)
                    names = re.findall(r'"(?:name|city)"\s*:\s*"([^"]+)"', locs_m.group(1)) if locs_m else []
                    if not names:
                        continue  # no location in the embedded data: the list entry (with location) covers it
                    add({"positionId": m.group(1), "postingTitle": title, "postingDate": get("postingDate"),
                         "transformedPostingTitle": get("transformedPostingTitle"),
                         "locations": [{"name": n} for n in names], "homeOffice": '"homeOffice":true' in rel[:1500]})
                    got += 1
            pause()
            if got < 20:
                break
    return out


def fetch_uber(c, terms):
    out, seen = [], set()
    hdr = {"x-csrf-token": "x", "Origin": "https://www.uber.com", "Referer": "https://www.uber.com/us/en/careers/list/"}
    for term in terms:
        for page in range(0, 4):
            body = {"limit": 50, "page": page, "params": {"query": term, "location": [{"country": "USA"}]}}
            d = json.loads(http_text("https://www.uber.com/api/loadSearchJobsResults?localeCode=en", body, hdr))
            res = ((d.get("data") or {}).get("results")) or []
            for j in res:
                if j["id"] in seen:
                    continue
                seen.add(j["id"])
                locs = []
                for l in [j.get("location")] + (j.get("allLocations") or []):
                    if isinstance(l, dict):
                        locs.append(", ".join(x for x in [l.get("city"), l.get("region"), l.get("countryName") or l.get("country")] if x))
                out.append(job(c, "uber", j["id"], j.get("title"), "; ".join(dict.fromkeys(x for x in locs if x)),
                               f"https://www.uber.com/global/en/careers/list/{j['id']}/",
                               iso_date(j.get("creationDate")), parse_pay(j.get("description", "")), j.get("description", "")))
            pause()
            if len(res) < 50:
                break
    return out


def fetch_atlassian(c, terms):
    d = http("https://www.atlassian.com/endpoint/careers/listings")
    items = d if isinstance(d, list) else (d.get("listings") or d.get("jobs") or [])
    out = []
    for j in items:
        post = j.get("portalJobPost") or {}
        locs = j.get("locations") or post.get("locations") or []
        loc = "; ".join(x if isinstance(x, str) else (x.get("name") or "") for x in locs)
        text = strip_html(" ".join(str(j.get(k) or "") for k in ("overview", "responsibilities", "qualifications")))
        jid = j.get("id") or post.get("id")
        out.append(job(c, "atlassian", jid, j.get("title") or post.get("title"), loc,
                       f"https://www.atlassian.com/company/careers/details/{jid}",
                       iso_date(post.get("updatedDate") or j.get("updatedDate") or ""), parse_pay(text), text))
    return out


def fetch_google(c, terms):
    """Google / YouTube careers results pages (no public API; parses the HTML)."""
    out, seen = [], set()
    locs = "".join("&location=" + urllib.parse.quote(l) for l in c.get("locations", ["Los Angeles, CA, USA"]))
    levels = "&target_level=DIRECTOR&target_level=ADVANCED"
    for term in terms:
        for page in range(1, 4):
            page_html = http_text("https://www.google.com/about/careers/applications/jobs/results?"
                                  f"q={urllib.parse.quote(term)}{locs}{levels}&page={page}")
            found = 0
            for m in re.finditer(r'jobs/results/(\d{6,})-([a-z0-9\-]+)', page_html):
                jid, slug = m.group(1), m.group(2)
                if jid in seen:
                    continue
                seen.add(jid)
                found += 1
                before = page_html[max(0, m.start() - 4000):m.start()]
                titles = re.findall(r"<h3[^>]*>(.*?)</h3>", before, re.S)
                title = strip_html(titles[-1]) if titles else slug.replace("-", " ").title()
                h3 = before.rfind("<h3")
                block = page_html[max(0, m.start() - 4000) + max(h3, 0):m.start() + 500]
                places = [p.strip() for t in re.findall(r">([^<>]+)<", block) for p in html.unescape(t).split(";")
                          if re.fullmatch(r"\s*[A-Z][A-Za-z .'-]+, [A-Z]{2}, USA\s*", p)]
                loc = "; ".join(dict.fromkeys(places)) or c.get("default_location", "Los Angeles, CA (search filter)")
                out.append(job(c, "google", jid, title, loc,
                               f"https://www.google.com/about/careers/applications/jobs/results/{jid}-{slug}"))
            pause()
            if found < 10:
                break
    return out


META = "https://www.metacareers.com"
META_SEARCH_VARS = {"search_input": {"q": "", "divisions": [], "offices": [], "roles": [], "leadership_levels": [],
                                     "saved_jobs": [], "saved_searches": [], "sub_teams": [], "teams": [],
                                     "is_leadership": False, "is_remote_only": False, "sort_by_new": True,
                                     "results_per_page": None}}


def _meta_url(jid):
    return f"{META}/profile/job_details/{jid}/"


def _meta_walk(obj, found):
    """Collect dicts that look like Meta postings: a long numeric id plus a title."""
    if isinstance(obj, dict):
        jid, title = str(obj.get("id") or ""), obj.get("title")
        if re.fullmatch(r"\d{12,}", jid) and isinstance(title, str) and title.strip():
            found.append(obj)
            return
        for v in obj.values():
            _meta_walk(v, found)
    elif isinstance(obj, list):
        for v in obj:
            _meta_walk(v, found)


def _meta_loc(p):
    locs = p.get("locations") or []
    if isinstance(locs, str):
        locs = [locs]
    return "; ".join(x if isinstance(x, str) else (x.get("name") or x.get("location") or "") for x in locs)


def _meta_from_html(page):
    """Postings embedded in a metacareers page (JSON in script tags), plus bare detail links."""
    flat = page.replace('\\"', '"')
    found = []
    for m in re.finditer(r'"id"\s*:\s*"(\d{12,})"\s*,\s*"title"\s*:\s*"((?:[^"\\]|\\.)+)"(?:\s*,\s*"locations"\s*:\s*\[([^\]]*)\])?', flat):
        try:
            title = json.loads('"' + m.group(2) + '"')
        except ValueError:
            title = m.group(2)
        locs = re.findall(r'"((?:[^"\\]|\\.)+)"', m.group(3) or "")
        found.append({"id": m.group(1), "title": title, "locations": locs})
    return found


def _meta_graphql(terms):
    """Meta's career site loads search results with a GraphQL query. Find the session token and the
    query's id in the search page and its scripts, then run the query once per search term."""
    status, headers, page = http_raw(f"{META}/jobsearch/")
    lsd = re.search(r'"LSD",\[\],\{"token":"([^"]+)"', page) or re.search(r'name="lsd" value="([^"]+)"', page)
    if not lsd:
        raise RuntimeError(f"graphql: no session token on /jobsearch/ ({len(page)} bytes)")
    lsd = lsd.group(1)
    rx = re.compile(r'__d\("(Careers\w*Search\w*Query)_facebookRelayOperation",\[\],\(function\([^)]*\)\{e\.exports="(\d+)"')
    ops = dict(rx.findall(page))
    if not ops:
        srcs = [html.unescape(u) for u in re.findall(r'<script[^>]+src="([^"]+)"', page)]
        for u in list(dict.fromkeys(srcs))[:80]:
            try:
                ops.update(rx.findall(http_raw(u, retries=0)[2]))
            except Exception:
                continue
            if ops:
                break
    if not ops:
        raise RuntimeError("graphql: search query id not found in page scripts")
    name = next((n for n in ops if "Results" in n), next(iter(ops)))
    cookie = "; ".join(x.split(";")[0] for k, x in headers.items() if k.lower() == "set-cookie")
    out, seen = [], set()
    for term in terms:
        variables = json.loads(json.dumps(META_SEARCH_VARS))
        variables["search_input"]["q"] = term
        body = {"av": "0", "__user": "0", "__a": "1", "lsd": lsd, "fb_api_caller_class": "RelayModern",
                "fb_api_req_friendly_name": name, "variables": json.dumps(variables),
                "server_timestamps": "true", "doc_id": ops[name]}
        hdr = {"X-FB-LSD": lsd, "X-FB-Friendly-Name": name, "Origin": META, "Referer": f"{META}/jobsearch/"}
        if cookie:
            hdr["Cookie"] = cookie
        text = http_raw(f"{META}/graphql", body, hdr, form=True)[2]
        text = text[len("for (;;);"):] if text.startswith("for (;;);") else text
        d = json.loads(text.splitlines()[0] if text.strip() else "{}")
        if not isinstance(d, dict) or not d.get("data"):
            err = (d.get("errors") or [{}])[0].get("message", "") if isinstance(d, dict) else ""
            raise RuntimeError(f"graphql {name}: no data {err[:120]}")
        posts = []
        _meta_walk(d["data"], posts)
        for p in posts:
            if str(p["id"]) not in seen:
                seen.add(str(p["id"]))
                out.append(p)
        pause()
    return out


def fetch_meta(c, terms):
    """metacareers.com. Tries (1) job data embedded in the search page, (2) the site's own GraphQL
    search query, (3) the old /jobs search page. Postings link to /profile/job_details/<id>/."""
    posts, errors = [], []
    enc = "".join(f"&offices%5B{i}%5D={urllib.parse.quote(o)}" for i, o in enumerate(c.get("offices", [])))
    for term in terms:
        try:
            posts += _meta_from_html(http_text(f"{META}/jobsearch/?q={urllib.parse.quote(term)}{enc}"))
        except Exception as e:
            errors.append(f"jobsearch page: {str(e).split(' for ')[0][:60]}")
            break
        pause()
    if not posts:
        try:
            posts = _meta_graphql(terms)
        except Exception as e:
            errors.append(str(e).split(" for ")[0][:160])
    if not posts:
        for term in terms:
            try:
                posts += _meta_from_html(http_text(f"{META}/jobs?q={urllib.parse.quote(term)}{enc}"))
            except Exception as e:
                errors.append(f"old /jobs page: {str(e).split(' for ')[0][:60]}")
                break
            pause()
    if not posts:
        raise RuntimeError("meta " + (" | ".join(errors) or "no postings found on any route"))
    out, seen = [], set()
    for p in posts:
        jid = str(p["id"])
        if jid in seen:
            continue
        seen.add(jid)
        out.append(job(c, "meta", jid, p["title"], _meta_loc(p), _meta_url(jid)))
    return out


def fetch_successfactors(c, terms):
    """SAP SuccessFactors career sites (e.g. careers.paramount.com): RSS feed plus the paged HTML search.

    The RSS feed returns only a short, recent slice of each keyword search, so older postings drop out
    of it while still open (an older Paramount posting dropped out of the feed on 2026-11-17
    and was logged closed). The HTML search is paged in full for every term;
    the RSS feed is still read first because it carries pay and the description."""
    out, by_id = [], {}
    host = c["host"]
    max_rows = int(c.get("max_rows", 500))
    for term in terms:
        q = urllib.parse.quote(term)
        try:
            xml = http_text(f"https://{host}/services/rss/job/?locale=en_US&keywords=({q})")
            items = re.findall(r"<item>(.*?)</item>", xml, re.S)
        except Exception:
            items = []
        for it in items:
            g = lambda tag: html.unescape(strip_html((re.search(rf"<{tag}>(.*?)</{tag}>", it, re.S) or [None, ""])[1].replace("<![CDATA[", "").replace("]]>", "")))
            link = canonical_url(g("link"))  # the feed adds ?feedId=…&utm_… tracking; keep the bare job URL
            jid = (re.search(r"/(\d{6,})/?$", link) or [None, link])[1]
            if not link or jid in by_id:
                continue
            title = g("title")
            m = re.match(r"(.*?)\s*\(([^()]*)\)\s*$", title)
            title, loc = (m.group(1), m.group(2)) if m else (title, "")
            desc = g("description")
            by_id[jid] = job(c, "successfactors", jid, title, loc, link, _date_text(g("pubDate")), parse_pay(desc), desc)
            out.append(by_id[jid])
        if items:
            pause()
        start = 0
        while start < max_rows:
            try:
                page_html = http_text(f"https://{host}/search/?q={q}&startrow={start}")
            except Exception:
                if out:  # keep what the feed and earlier pages gave
                    break
                raise
            rows = re.findall(r'<tr class="data-row.*?</tr>', page_html, re.S)
            for r in rows:
                a = re.search(r'href="((?:/[A-Za-z0-9_-]+)?/job/[^"]+?/(\d+)/?)"[^>]*class="jobTitle-link[^"]*"[^>]*>(.*?)</a>', r, re.S) \
                    or re.search(r'class="jobTitle-link[^"]*"[^>]*href="((?:/[A-Za-z0-9_-]+)?/job/[^"]+?/(\d+)/?)"[^>]*>(.*?)</a>', r, re.S)
                if not a or a.group(2) in by_id:
                    continue
                loc = strip_html((re.search(r'class="jobLocation"[^>]*>(.*?)</span>', r, re.S) or [None, ""])[1])
                date = strip_html((re.search(r'class="jobDate"[^>]*>(.*?)</span>', r, re.S) or [None, ""])[1])
                by_id[a.group(2)] = job(c, "successfactors", a.group(2), strip_html(a.group(3)), loc,
                                        f"https://{host}{a.group(1)}", _date_text(date))
                out.append(by_id[a.group(2)])
            pause()
            if len(rows) < 25:
                break
            start += len(rows)
    return out


def fetch_avature(c, terms):
    """Avature career sites (e.g. jobs.ea.com, intuit.avature.net/externalCareers): search results HTML, 20 per page.

    EA's search ignores the keyword and lists every role, so the whole list is paged once."""
    out, seen = [], set()
    base = c["base"].rstrip("/")  # e.g. https://jobs.ea.com/en_US/careers
    offset = 0
    while offset < 1000:
        page_html = http_text(f"{base}/SearchJobs/?jobRecordsPerPage=20&jobOffset={offset}&listFilterMode=1")
        found = 0
        for m in re.finditer(r'href="([^"]*/[A-Za-z]*[Cc]areers/JobDetail/([^"/]+)/(\d+))"[^>]*>(.*?)</a>', page_html, re.S):
            url, slug, jid, label = m.groups()
            title = strip_html(label) or slug.replace("-", " ")
            if jid in seen or not title:
                continue
            seen.add(jid)
            found += 1
            after = page_html[m.end():m.end() + 2500]
            loc = strip_html((re.search(r'class="[^"]*location[^"]*"[^>]*>(.*?)</', after, re.S)
                              or re.search(r'class="article__header__text__subtitle"[^>]*>(.*?)</div>', after, re.S)
                              or [None, ""])[1])
            if url.startswith("/"):
                url = re.match(r"https://[^/]+", base).group(0) + url
            out.append(job(c, "avature", jid, title, loc, url))
        pause()
        if found == 0:
            break
        offset += 20
    return out


def fetch_foxcareers(c, terms):
    """foxcareers.com search results (Fox Corporation)."""
    out, seen = [], set()
    for term in terms:
        for page in range(0, 4):
            page_html = http_text(f"https://www.foxcareers.com/Search/SearchResults?keyword={urllib.parse.quote(term)}&page={page}")
            found = 0
            for m in re.finditer(r'href="(/Search/JobDetail/(R\d+)(?:/([a-z0-9\-]+))?)"[^>]*>(.*?)</a>', page_html, re.S | re.I):
                path, jid, slug, label = m.groups()
                if jid in seen:
                    continue
                title = strip_html(label) or (slug or "").replace("-fox-corporation", "").replace("-", " ").title()
                if not title:
                    continue
                seen.add(jid)
                found += 1
                after = strip_html(page_html[m.end():m.end() + 1500])
                place = re.search(r"([A-Z][A-Za-z .'-]+, (?:[A-Z]{2}|California|New York|Arizona)\b)", after)
                out.append(job(c, "foxcareers", jid, title, place.group(1) if place else "",
                               "https://www.foxcareers.com" + path))
            pause()
            if found < 10:
                break
    return out


def fetch_clinch(c, terms):
    """Clinch career sites (e.g. careers.godaddy). Location comes from the URL slug."""
    out, seen = [], set()
    host = c["host"]
    for term in terms:
        for page in range(1, 4):
            page_html = http_text(f"https://{host}/jobs/search?query={urllib.parse.quote(term)}&page={page}")
            found = 0
            for m in re.finditer(r'href="(?:https://[^/"]+)?/jobs/([a-z0-9\-]+)"[^>]*>(.*?)</a>', page_html, re.S):
                slug, label = m.groups()
                title = strip_html(label)
                if slug in ("search",) or slug in seen or not title or len(title) > 150:
                    continue
                seen.add(slug)
                found += 1
                ts = _slug_words(title)
                rest = slug[len(ts):].strip("-") if slug.startswith(ts) else ""
                loc = rest.replace("-", " ").title() if rest else ""
                out.append(job(c, "clinch", slug, title, loc, f"https://{host}/jobs/{slug}"))
            pause()
            if found < 10:
                break
    return out


def fetch_greenhouse_html(c, terms):
    """Greenhouse hosted board page (when the board API returns 404)."""
    out, seen = [], set()
    for page in range(1, 11):
        page_html = http_text(f"https://job-boards.greenhouse.io/{c['id']}?page={page}")
        posts, obj, before = [], {}, len(out)
        i = page_html.find('"jobPosts"')
        if i >= 0:
            try:
                obj, _ = json.JSONDecoder().raw_decode(page_html[page_html.index("{", i):])
                posts = obj.get("data") or []
            except ValueError:
                posts = []
        for p in posts:
            if p.get("id") in seen:
                continue
            seen.add(p.get("id"))
            text = strip_html(p.get("content") or "")
            out.append(job(c, "greenhouse", p.get("id"), p.get("title"), p.get("location") or "",
                           p.get("absolute_url") or f"https://job-boards.greenhouse.io/{c['id']}/jobs/{p.get('id')}",
                           iso_date(p.get("published_at") or p.get("updated_at")), parse_pay(text), text))
        if not posts:
            for m in re.finditer(rf'href="(https://job-boards\.greenhouse\.io/{re.escape(c["id"])}/jobs/(\d+))"[^>]*>(.*?)</a>', page_html, re.S):
                if m.group(2) in seen:
                    continue
                seen.add(m.group(2))
                ps = [strip_html(x) for x in re.findall(r"<p[^>]*>(.*?)</p>", m.group(3), re.S)]
                out.append(job(c, "greenhouse", m.group(2), ps[0] if ps else strip_html(m.group(3)),
                               ps[1] if len(ps) > 1 else "", m.group(1)))
        pause()
        if posts:
            if page >= int(obj.get("total_pages") or 1):
                break
        elif len(out) == before:
            break
    return out


def fetch_paylocity(c, terms):
    """Paylocity public job feed (needs the company GUID)."""
    d = http(f"https://recruiting.paylocity.com/recruiting/v2/api/feed/jobs/{c['id']}")
    items = d.get("jobs") if isinstance(d, dict) else d
    out = []
    for j in items or []:
        loc = j.get("jobLocation") or {}
        locs = ", ".join(x for x in [loc.get("city"), loc.get("state")] if x) if isinstance(loc, dict) else str(loc)
        if j.get("isRemote"):
            locs += "; Remote"
        text = strip_html(j.get("description") or "")
        jid = j.get("jobId") or j.get("id")
        out.append(job(c, "paylocity", jid, j.get("title"), locs,
                       j.get("displayUrl") or f"https://recruiting.paylocity.com/Recruiting/Jobs/Details/{jid}",
                       iso_date(j.get("publishedDate") or ""), parse_pay(text), text))
    return out


DAYFORCE = "https://jobs.dayforcehcm.com"
_DF_ID_KEYS = ("jobPostingId", "postingId", "jobReqId")
_DF_TITLE_KEYS = ("jobTitle", "postingTitle", "title")


def _df_walk(obj, found):
    """Collect dicts that look like job postings (an id key plus a title key)."""
    if isinstance(obj, dict):
        has_id = any(obj.get(k) not in (None, "") for k in _DF_ID_KEYS)
        has_title = any(isinstance(obj.get(k), str) and obj[k].strip() for k in _DF_TITLE_KEYS)
        if has_id and has_title:
            found.append(obj)
            return
        for v in obj.values():
            _df_walk(v, found)
    elif isinstance(obj, list):
        for v in obj:
            _df_walk(v, found)


def _df_location(p):
    parts = []
    for loc in p.get("postingLocations") or p.get("locations") or []:
        if isinstance(loc, str):
            parts.append(loc)
        elif isinstance(loc, dict):
            s = loc.get("formattedAddress") or ", ".join(
                str(x) for x in [loc.get("cityName") or loc.get("city"),
                                 loc.get("stateCode") or loc.get("state"),
                                 loc.get("countryCode") or loc.get("country")] if x)
            if s:
                parts.append(s)
    for k in ("location", "locationName", "formattedAddress"):
        if not parts and isinstance(p.get(k), str):
            parts.append(p[k])
    if p.get("isVirtualLocation") or p.get("hasVirtualLocation") or p.get("isRemote"):
        parts.append("Remote")
    return "; ".join(dict.fromkeys(x.strip() for x in parts if x and x.strip()))


def _df_posted(p):
    for k in ("postingStartTimestampUTC", "postingStartDate", "datePosted", "postedDate", "publishedDate"):
        v = p.get(k)
        if isinstance(v, (int, float)) and v > 10**11:
            return iso_from_ms(v)
        if isinstance(v, str) and re.match(r"\d{4}-\d{2}-\d{2}", v):
            return v[:10]
    return ""


def _df_job(c, p, ns, board):
    jid = next(p[k] for k in _DF_ID_KEYS if p.get(k) not in (None, ""))
    title = next(p[k] for k in _DF_TITLE_KEYS if isinstance(p.get(k), str) and p[k].strip())
    text = strip_html(p.get("jobPostingContent") or p.get("description") or p.get("jobDescription") or "")
    return job(c, "dayforce", jid, title, _df_location(p),
               f"{DAYFORCE}/en-US/{ns}/{board}/jobs/{jid}", _df_posted(p), parse_pay(text), text)


def _df_from_html(page):
    """Postings embedded in the board page (__NEXT_DATA__ or escaped React server payload)."""
    found = []
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    if m:
        try:
            _df_walk(json.loads(m.group(1)), found)
        except ValueError:
            pass
    if found:
        return found
    flat = page.replace('\\\\"', '"').replace('\\"', '"')
    for m in re.finditer(r'"jobPostingId"\s*:\s*"?(\d+)', flat):
        near = flat[max(0, m.start() - 1500):m.end() + 1500]
        t = re.search(r'"(?:jobTitle|postingTitle)"\s*:\s*"([^"]{3,200})"', near)
        if not t:
            continue
        p = {"jobPostingId": m.group(1), "jobTitle": t.group(1)}
        loc = re.search(r'"formattedAddress"\s*:\s*"([^"]{2,200})"', near)
        if loc:
            p["location"] = loc.group(1)
        d = re.search(r'"postingStartTimestampUTC"\s*:\s*"(\d{4}-\d{2}-\d{2})', near)
        if d:
            p["postingStartDate"] = d.group(1)
        found.append(p)
    return found


def fetch_dayforce(c, terms):
    """Dayforce candidate portal (jobs.dayforcehcm.com/<lang>/<id>/<board>), e.g. Cosm.

    Tries the portal's JSON search API, then postings embedded in the board page.
    All postings are returned; the usual filters decide what matches.
    """
    ns, board = c["id"], c.get("board", "CANDIDATEPORTAL")
    page_url = f"{DAYFORCE}/en-US/{ns}/{board}"
    hdr = {"Accept": "application/json, text/plain, */*", "Origin": DAYFORCE, "Referer": page_url}
    errors = []
    for label, url in (("api/geo search", f"{DAYFORCE}/api/geo/{ns}/jobposting/search"),
                       ("api search", f"{DAYFORCE}/api/jobposting/search")):
        out, seen, start = [], set(), 0
        try:
            while start < 1000:
                body = {"clientNamespace": ns, "jobBoardCode": board, "cultureCode": "en-US",
                        "distanceUnit": 0, "paginationStart": start}
                d = json.loads(http_raw(url, body, hdr)[2])
                posts = []
                _df_walk(d, posts)
                fresh = [p for p in posts if str(next(p[k] for k in _DF_ID_KEYS if p.get(k) not in (None, ""))) not in seen]
                for p in fresh:
                    j = _df_job(c, p, ns, board)
                    seen.add(j["id"])
                    out.append(j)
                total = d.get("maxCount") or d.get("totalCount") or d.get("count") if isinstance(d, dict) else None
                if not fresh or (isinstance(total, int) and len(out) >= total):
                    break
                start += len(fresh)
                pause()
        except Exception as e:
            errors.append(f"{label}: {str(e).split(' for ')[0][:80]}")
            continue
        if out:
            return out
        errors.append(f"{label}: 0 postings")
    try:
        page = http_text(page_url)
        posts = _df_from_html(page)
        if posts:
            uniq = {}
            for p in posts:
                j = _df_job(c, p, ns, board)
                uniq.setdefault(j["id"], j)
            return list(uniq.values())
        errors.append(f"board page: no postings in {len(page)} bytes")
    except Exception as e:
        errors.append(f"board page: {str(e).split(' for ')[0][:80]}")
    raise RuntimeError("dayforce " + " | ".join(errors))


def fetch_eightfold_pcsx(c, terms):
    """Eightfold's newer career-site search (apply.careers.microsoft.com/api/pcsx/search)."""
    out, seen = [], set()
    loc = urllib.parse.quote(c.get("location", "United States"))
    host = c["host"]
    # Newest first, so the first pages hold the roles that matter; deep paging (start=140+) is what
    # tripped Microsoft's rate limit (HTTP 429) on Nov 16-18. A 429 after some pages keeps what was read.
    max_start = int(c.get("max_start", 100))
    for term in c.get("terms") or terms:
        start, pages = 0, 0
        while start < max_start and pages < read_pages(c):
            pages += 1
            try:
                d = json.loads(http_text(f"https://{host}/api/pcsx/search?domain={c['domain']}&query={urllib.parse.quote(term)}"
                                         f"&location={loc}&start={start}&sort_by=timestamp",
                                         headers={"Accept": "application/json"}))
            except RuntimeError as e:
                if "HTTP 429" in str(e) and out:
                    break
                raise
            data = d.get("data") or {}
            pos = data.get("positions") or data.get("jobs") or []
            for p in pos:
                if p.get("id") in seen:
                    continue
                seen.add(p.get("id"))
                locs = p.get("locations") or p.get("standardizedLocations") or []
                locs = "; ".join(locs) if isinstance(locs, list) else str(locs)
                if str(p.get("workLocationOption") or "").lower() == "remote":
                    locs += "; Remote"
                url = p.get("positionUrl") or f"/careers/job/{p.get('id')}"
                out.append(job(c, "eightfold", p.get("id"), p.get("name"), locs,
                               url if url.startswith("http") else f"https://{host}{url}",
                               iso_from_s(p.get("postedTs") or p.get("creationTs"))))
            slow_pause()
            if not pos or start + len(pos) >= int(data.get("count") or 0):
                break
            start += len(pos)
    return out


def fetch_oracle(c, terms):
    """Oracle Recruiting Cloud career sites (…oraclecloud.com/hcmUI/CandidateExperience/en/sites/<site>), e.g. Uber.

    The REST finder needs the site number (CX_…); it is read from the site page, then the site code is tried."""
    host, site = c["host"], c["site"]
    site_url = f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/jobs"
    numbers, errors = [], []
    if c.get("site_number"):
        numbers.append(c["site_number"])
    try:
        page = http_text(site_url)
        numbers += re.findall(r"siteNumber[\"']?\s*[:=]\s*[\"'](CX_?\w*)[\"']", page)
        numbers += re.findall(r"\b(CX_\d+)\b", page)
    except Exception as e:
        errors.append(f"site page: {str(e).split(' for ')[0][:60]}")
    numbers += [site, "CX_1", "CX_1001", "CX"]
    api = f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
    for num in dict.fromkeys(numbers):
        out, seen = [], set()
        try:
            for term in terms:
                offset = 0
                while offset < 200:
                    finder = (f"findReqs;siteNumber={num},facetsList=LOCATIONS,limit=25,"
                              f"keyword=\"{term}\",sortBy=POSTING_DATES_DESC,offset={offset}")
                    d = json.loads(http_text(f"{api}?onlyData=true&expand=requisitionList.secondaryLocations"
                                             f"&finder={urllib.parse.quote(finder, safe='=;,')}",
                                             headers={"Accept": "application/json"}))
                    items = d.get("items") or [{}]
                    reqs = items[0].get("requisitionList") or []
                    for r in reqs:
                        if r.get("Id") in seen:
                            continue
                        seen.add(r.get("Id"))
                        locs = [r.get("PrimaryLocation") or ""] + [x.get("Name", "") for x in r.get("secondaryLocations") or []]
                        if str(r.get("WorkplaceType") or r.get("WorkplaceTypeCode") or "").lower().find("remote") >= 0:
                            locs.append("Remote")
                        text = strip_html(r.get("ShortDescriptionStr") or "")
                        out.append(job(c, "oracle", r.get("Id"), r.get("Title"), "; ".join(dict.fromkeys(x for x in locs if x)),
                                       f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{r.get('Id')}",
                                       iso_date(r.get("PostedDate")), parse_pay(text), text))
                    pause()
                    total = int(items[0].get("TotalJobsCount") or 0)
                    if not reqs or offset + len(reqs) >= total:
                        break
                    offset += len(reqs)
        except Exception as e:
            errors.append(f"{num}: {str(e).split(' for ')[0][:50]}")
            continue
        if out:
            return out
        errors.append(f"{num}: 0 jobs")
    raise RuntimeError("oracle " + " | ".join(errors))


def fetch_phenom(c, terms):
    """Phenom career sites (e.g. join.disneycareers.com): the site's /widgets search, then the
    search-results page's embedded data (phApp.ddo)."""
    host, path = c["host"], c.get("path", "global/en").strip("/")
    lang, country = c.get("lang", "en_global"), c.get("country", "global")
    out, seen, errors = [], set(), []

    def add(p):
        jid = str(p.get("jobId") or p.get("reqId") or p.get("jobSeqNo") or "")
        if not jid or jid in seen or not p.get("title"):
            return
        seen.add(jid)
        locs = p.get("multi_location") or p.get("multiLocation") or []
        loc = "; ".join(locs) if isinstance(locs, list) and locs else (p.get("location") or p.get("cityStateCountry") or "")
        if str(p.get("isRemote") or p.get("remote") or "").lower() in ("true", "yes", "remote"):
            loc += "; Remote"
        text = strip_html(p.get("descriptionTeaser") or p.get("description") or "")
        out.append(job(c, "phenom", jid, p.get("title"), loc,
                       f"https://{host}/{path}/job/{jid}/{_slug_words(p.get('title'))}",
                       iso_date(p.get("postedDate") or p.get("dateCreated") or ""), parse_pay(text), text))

    def jobs_in(d):
        d = d.get("refineSearch") or d.get("eagerLoadRefineSearch") or d
        data = d.get("data") or {}
        return data.get("jobs") or [], int(d.get("totalHits") or data.get("totalHits") or 0)

    for term in terms:
        start = 0
        try:
            while start < 300:
                body = {"lang": lang, "deviceType": "desktop", "country": country, "pageName": "search-results",
                        "ddoKey": "refineSearch", "sortBy": "Most recent", "subsearch": "", "from": start, "jobs": True,
                        "counts": True, "all_fields": ["category", "country", "state", "city", "type"], "size": 50,
                        "clearAll": False, "jdsource": "facets", "isSliderEnable": False, "pageId": "page20",
                        "siteType": "external", "keywords": term, "global": True, "selected_fields": {},
                        "locationData": {}}
                d = json.loads(http_text(f"https://{host}/widgets", body,
                                         {"Accept": "application/json", "Origin": f"https://{host}",
                                          "Referer": f"https://{host}/{path}/search-results?keywords={urllib.parse.quote(term)}"}))
                posts, total = jobs_in(d)
                for p in posts:
                    add(p)
                pause()
                if not posts or start + len(posts) >= total:
                    break
                start += len(posts)
        except Exception as e:
            errors.append(f"widgets: {str(e).split(' for ')[0][:60]}")
        if out:
            continue
        try:
            for start in range(0, 100, 10):
                page = http_text(f"https://{host}/{path}/search-results?keywords={urllib.parse.quote(term)}&from={start}&s=1")
                m = re.search(r"phApp\.ddo\s*=\s*(\{.*?\});\s*(?:phApp|</script>)", page, re.S)
                if not m:
                    errors.append("search page: no phApp.ddo")
                    break
                posts, total = jobs_in(json.loads(m.group(1)))
                for p in posts:
                    add(p)
                pause()
                if not posts or start + len(posts) >= total:
                    break
        except Exception as e:
            errors.append(f"search page: {str(e).split(' for ')[0][:60]}")
    if not out and errors:
        raise RuntimeError("phenom " + " | ".join(dict.fromkeys(errors)))
    return out


# ------------------------------------------- venture portfolio job boards (added 2026-11-17)

def _getro_walk(obj, found):
    """Collect dicts that look like Getro job postings: a title plus an organization (or company) and a link."""
    if isinstance(obj, dict):
        org = obj.get("organization") or obj.get("company")
        if isinstance(obj.get("title"), str) and obj["title"].strip() and org and \
                (obj.get("url") or obj.get("slug") or obj.get("id")):
            found.append(obj)
            return
        for v in obj.values():
            _getro_walk(v, found)
    elif isinstance(obj, list):
        for v in obj:
            _getro_walk(v, found)


def _getro_loc(p):
    locs = p.get("locations") or p.get("searchable_locations") or p.get("location") or []
    if isinstance(locs, str):
        locs = [locs]
    out = [x if isinstance(x, str) else (x.get("name") or x.get("display_name") or "") for x in locs]
    if p.get("work_mode") == "remote" or p.get("remote") is True:
        out.append("Remote")
    return "; ".join(x for x in out if x)


def _getro_pay(p):
    lo, hi = p.get("compensation_amount_min_cents"), p.get("compensation_amount_max_cents")
    period = str(p.get("compensation_period") or "year").lower()
    if lo and hi and period.startswith("year"):
        return (int(lo) // 100, int(hi) // 100)
    return parse_pay(str(p.get("compensation") or ""))


def fetch_getro(c, terms):
    """Getro portfolio job boards run by venture firms (jobs.a16z.com, jobs.upfront.com).

    Reads the board's search API (collection id from the board page), else the page's embedded
    Next.js data. Roles belong to many portfolio companies, so the company name goes in the title
    ("Title (Company)") and the board stays the watchlist company, which keeps closing logic working."""
    base = c["board"].rstrip("/")  # e.g. https://jobs.a16z.com
    out, seen, errors = [], set(), []

    def add(p):
        jid = str(p.get("id") or p.get("slug") or p.get("url") or "")
        if not jid or jid in seen:
            return
        seen.add(jid)
        org = p.get("organization") or p.get("company") or {}
        org_name = org.get("name", "") if isinstance(org, dict) else str(org)
        org_slug = org.get("slug", "") if isinstance(org, dict) else _slug_words(org_name)
        url = p.get("url") or ""
        if not url.startswith("http"):
            url = f"{base}/companies/{org_slug}/jobs/{p.get('slug') or jid}" if org_slug else base
        posted = p.get("created_at") or p.get("posted_at") or ""
        if isinstance(posted, (int, float)):
            posted = iso_from_s(posted)
        title = p["title"].strip() + (f" ({org_name})" if org_name else "")
        out.append(job(c, "getro", jid, title, _getro_loc(p), url, iso_date(str(posted)), _getro_pay(p)))

    collection = c.get("collection_id")
    for term in terms:
        q = urllib.parse.quote(term)
        page = ""
        if not collection or not out:
            try:
                page = http_text(f"{base}/jobs?q={q}")
                collection = collection or (re.search(r'"collection(?:Id|_id)"\s*:\s*"?(\d+)', page) or
                                            re.search(r'"network"\s*:\s*\{\s*"id"\s*:\s*"?(\d+)', page) or [None, None])[1]
            except Exception as e:
                errors.append(f"board page: {str(e).split(' for ')[0][:60]}")
        got = 0
        if collection:
            try:
                for pg in range(0, 5):
                    d = json.loads(http_text(f"https://api.getro.com/api/v2/collections/{collection}/search/jobs",
                                             {"hitsPerPage": 50, "page": pg, "filters": {}, "query": term},
                                             {"Accept": "application/json", "Origin": base, "Referer": base + "/jobs"}))
                    res = d.get("results") or d
                    found = []
                    _getro_walk(res.get("jobs") if isinstance(res, dict) and "jobs" in res else res, found)
                    for p in found:
                        add(p)
                    got += len(found)
                    pause()
                    if len(found) < 50:
                        break
            except Exception as e:
                errors.append(f"api: {str(e).split(' for ')[0][:60]}")
        if not got and page:
            m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
            if m:
                found = []
                _getro_walk(json.loads(m.group(1)), found)
                for p in found:
                    add(p)
            else:
                errors.append("board page: no __NEXT_DATA__")
        pause()
    if not out and errors:
        raise RuntimeError("getro " + " | ".join(dict.fromkeys(errors)))
    return out


def fetch_consider(c, terms):
    """Consider portfolio job boards run by venture firms (jobs.a16z.com: job links look like
    /jobs/<company>/<id>--<title>). Reads the board's search API, newest first, a page at a time;
    the company name goes in the title ("Title (Company)") as with the Getro reader.
    The board id comes from the watchlist ("board_id") or the board page."""
    base = c["board"].rstrip("/")
    board_id = c.get("board_id")
    if not board_id:
        page = http_text(base + "/jobs")
        board_id = (re.search(r'"board"\s*:\s*\{\s*"id"\s*:\s*"([^"]+)"', page) or
                    re.search(r'"boardId"\s*:\s*"([^"]+)"', page) or [None, None])[1]
        if not board_id:
            raise RuntimeError("consider board page: no board id")
    out, seen, sequence = [], set(), None
    for _ in range(int(c.get("max_pages", 15))):
        meta = {"size": 100}
        if sequence:
            meta["sequence"] = sequence
        d = json.loads(http_text(base + "/api-boards/search-jobs",
                                 {"meta": meta, "board": {"id": board_id, "isParent": True},
                                  "query": {"promoteFeatured": False}, "grouped": False},
                                 {"Accept": "application/json", "Origin": base, "Referer": base + "/jobs"}))
        jobs = d.get("jobs") or []
        for p in jobs:
            jid = str(p.get("jobId") or p.get("id") or p.get("url") or "")
            if not jid or jid in seen or not p.get("title"):
                continue
            seen.add(jid)
            comp = p.get("company")
            org = p.get("companyName") or (comp.get("name", "") if isinstance(comp, dict) else str(comp or ""))
            org_slug = p.get("companySlug") or _slug_words(org)
            locs = p.get("locations") or p.get("normalizedLocations") or []
            locs = [x if isinstance(x, str) else (x.get("label") or x.get("value") or "") for x in locs] if isinstance(locs, list) else [str(locs)]
            if p.get("remote") is True or str(p.get("workplaceType") or "").lower() == "remote":
                locs.append("Remote")
            url = p.get("url") if str(p.get("url") or "").startswith(base) else \
                f"{base}/jobs/{org_slug}/{jid}--{_slug_words(p['title'])}"
            sal = p.get("salary") or {}
            pay = None
            if isinstance(sal, dict) and sal.get("maxValue") and "year" in json.dumps(sal.get("period") or "year").lower():
                pay = (int(sal.get("minValue") or 0), int(sal["maxValue"]))
            ts = p.get("timeStamp") or p.get("postedAt") or ""
            posted = iso_from_s(ts) if isinstance(ts, (int, float)) else iso_date(str(ts))
            out.append(job(c, "consider", jid, p["title"].strip() + (f" ({org})" if org else ""),
                           "; ".join(x for x in locs if x), url, posted, pay))
        sequence = (d.get("meta") or {}).get("sequence")
        pause()
        if len(jobs) < 100 or not sequence:
            break
    return out


FETCHERS = {
    "greenhouse": fetch_greenhouse,
    "lever": fetch_lever,
    "ashby": fetch_ashby,
    "consider": fetch_consider,
    "workday": fetch_workday,
    "smartrecruiters": fetch_smartrecruiters,
    "netflix": fetch_netflix,
    "eightfold": fetch_eightfold,
    "microsoft_gcs": fetch_microsoft_gcs,
    "amazon": fetch_amazon,
    "apple": fetch_apple,
    "uber": fetch_uber,
    "atlassian": fetch_atlassian,
    "google": fetch_google,
    "meta": fetch_meta,
    "successfactors": fetch_successfactors,
    "avature": fetch_avature,
    "foxcareers": fetch_foxcareers,
    "clinch": fetch_clinch,
    "greenhouse_html": fetch_greenhouse_html,
    "paylocity": fetch_paylocity,
    "dayforce": fetch_dayforce,
    "eightfold_pcsx": fetch_eightfold_pcsx,
    "oracle": fetch_oracle,
    "phenom": fetch_phenom,
    "getro": fetch_getro,
}


# ---------------------------------------------------------------- listing details (2026-12-30)
# The readers download each posting's description; until now it was used only to find pay and then dropped.
# For matching roles the checker now keeps a trimmed copy of the parts that decide fit (role summary,
# responsibilities, qualifications) plus a few labels (years of experience, reporting line, team size,
# quota, travel, days in office) in data/details.json, keyed like state.json. The daily review reads it
# to rate fit on the listing itself instead of the title. Readers whose job list carries no description
# (SmartRecruiters, Netflix, Eightfold) get one extra request per NEW matching role, at most
# DETAIL_FETCH_LIMIT a run; a failed lookup is recorded and never affects reading or closing roles.

DETAILS_FILE = "details.json"
DETAIL_MAX_CHARS = 4000          # excerpt size per role
DETAIL_KEEP_CLOSED_DAYS = 14     # keep a closed role's entry this long after it was last seen
DETAIL_FETCH_LIMIT = 25          # extra description requests per run (new roles only)
DETAIL_MIN_SECONDS_LEFT = 15     # skip a description request when the company has less time than this left

_APOS = r"(?:'|’)?"
_SECTION_HEADS = [
    ("role", r"about the (?:role|team|position|job|opportunity)|the (?:role|opportunity|position)\s*:|role overview|"
             r"position (?:summary|overview)|job (?:summary|overview)|overview of the role"),
    ("responsibilities", rf"what you{_APOS}ll do|what you will do|what you{_APOS}ll be doing|key responsibilities|"
                         r"responsibilities|in this role,? you(?: will|'ll)|your impact|the impact you|"
                         r"day[- ]to[- ]day|job duties|essential (?:duties|functions)|you will\s*:"),
    ("qualifications", rf"what you{_APOS}ll (?:bring|need)|what you bring|who you are|about you|"
                       r"basic qualifications|minimum qualifications|required qualifications|qualifications|"
                       rf"requirements|what we{_APOS}re looking for|we{_APOS}re looking for|you (?:have|bring)\s*:|"
                       r"skills (?:and|&) experience|must[- ]haves?"),
    ("preferred", r"preferred qualifications|nice[- ]to[- ]haves?|bonus points|preferred skills|pluses"),
]
_SECTION_CAPS = {"intro": 600, "role": 700, "responsibilities": 1500, "qualifications": 1200, "preferred": 500}
_SECTION_LABELS = {"intro": "Opening", "role": "Role", "responsibilities": "Responsibilities",
                   "qualifications": "Qualifications", "preferred": "Preferred"}
# Where the useful part of a listing usually ends: benefits, pay-transparency and equal-opportunity text.
_STOP_RE = re.compile(
    r"equal (?:employment )?opportunity|we are an equal|\bEEO\b|reasonable accommodation|"
    rf"what we offer|benefits (?:include|we offer)|our benefits|perks (?:and|&) benefits|"
    r"compensation (?:and|&) benefits|pay transparency|the (?:base )?(?:salary|pay|compensation) range|"
    r"(?:base )?salary range for this|#LI-", re.I)
_NUM_WORDS = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5"}


def _cut(s, cap):
    s = s.strip(" -:•·|")
    if len(s) <= cap:
        return s
    cut = s[:cap]
    stop = max(cut.rfind(". "), cut.rfind("; "))
    return (cut[:stop + 1] if stop > cap * 0.6 else cut.rsplit(" ", 1)[0]) + " …"


def listing_sections(text):
    """Split flat listing text into labelled parts: [(label, text)], most useful first."""
    text = text or ""
    found = []
    for kind, pat in _SECTION_HEADS:
        # "Preferred qualifications" is its own section, not the start of the required ones.
        m = re.search(rf"(?<![\w-])(?<!preferred )(?<!desired )(?:{pat})", text, re.I)
        if m:
            found.append((m.start(), m.end(), kind))
    found.sort()
    parts = []
    for i, (start, end, kind) in enumerate(found):
        nxt = found[i + 1][0] if i + 1 < len(found) else len(text)
        stop = _STOP_RE.search(text, end)
        if stop and stop.start() < nxt:
            nxt = stop.start()
        body = text[end:nxt]
        if len(body.strip()) >= 15:
            parts.append((kind, body))
    if not any(k in ("responsibilities", "qualifications") for k, _ in parts):
        stop = _STOP_RE.search(text, 200)
        body = text[:stop.start()] if stop else text
        return [("intro", body)]
    first = found[0][0] if found else 0
    if not any(k == "role" for k, _ in parts) and first > 80:
        parts.insert(0, ("intro", text[:first]))
    order = ["intro", "role", "responsibilities", "qualifications", "preferred"]
    return sorted(parts, key=lambda p: order.index(p[0]))


def listing_excerpt(text, limit=DETAIL_MAX_CHARS):
    parts = listing_sections(text)
    only_intro = all(k == "intro" for k, _ in parts)  # no headings found: the opening part is all we have
    out, used = [], 0
    for kind, body in parts:
        cap = limit - used if only_intro else min(_SECTION_CAPS[kind], limit - used)
        if cap < 80:
            break
        line = f"[{_SECTION_LABELS[kind]}] {_cut(body, cap)}"
        out.append(line)
        used += len(line) + 1
    return "\n".join(out)[:limit]


def listing_flags(text):
    """Short labels for the facts that most often decide fit."""
    t = text or ""
    flags = []
    yrs = []
    for m in re.finditer(r"(\d{1,2})\s*\+?\s*(?:(?:-|–|to)\s*\d{1,2}\s*\+?\s*)?(?:or more\s+)?years?(?:['’]s?)?\b(.{0,60})", t, re.I):
        after = m.group(2)
        if re.search(r"experience|background", after, re.I) or \
                re.match(r"\W*(?:of|in|across|within|leading|managing|working|professional|progressive|relevant|related|post)\b", after, re.I):
            n = int(m.group(1))
            if 2 <= n <= 30 and n not in yrs:
                yrs.append(n)
    if yrs:
        flags.append("years: " + ", ".join(f"{n}+" for n in sorted(yrs, reverse=True)[:3]))
    m = re.search(r"report(?:s|ing)?\s+(?:directly\s+)?(?:in)?to\s+(?:the\s+|our\s+|a\s+|an\s+)?"
                  r"((?:[A-Z][\w&/\.\-]*|of|and|&|,)(?:\s+(?:[A-Z][\w&/\.\-]*|of|and|&|the|,)){0,8})", t)
    if m:
        who = re.sub(r"[\s,]*(?:and|of|&|the)?$", "", m.group(1).strip(" ,"))
        if len(who) >= 3:
            flags.append("reports to: " + who[:80])
    m = re.search(r"team of\s+(\d{1,3})|(?:manage|lead|managing|leading)\s+(?:a\s+)?(?:team of\s+)?(\d{1,3})\s+(?:people|direct|analysts|managers|employees|professionals)|(\d{1,3})\s+direct reports", t, re.I)
    if m:
        flags.append("team: " + next(g for g in m.groups() if g))
    elif re.search(r"people manager|direct reports|manage (?:a|the) team|lead (?:a|the) team of|build and lead (?:a|the) team", t, re.I):
        flags.append("manages people")
    if re.search(r"individual contributor", t, re.I):
        flags.append("individual contributor")
    if re.search(r"\bquota\b|commission|on[- ]target earnings|\bOTE\b|bookings target|carr(?:y|ying) a (?:number|target)", t, re.I):
        flags.append("quota or commission")
    m = re.search(r"(\d{1,2})\s?%\s+(?:of (?:the )?time\s+)?travel|travel\s+(?:requirements?\s*:?\s*)?(?:up to\s+|approximately\s+|about\s+|of\s+)?(\d{1,2})\s?%", t, re.I)
    if m:
        flags.append("travel: " + (m.group(1) or m.group(2)) + "%")
    m = re.search(r"\b(\d|one|two|three|four|five)\s+days?\s+(?:a|per|each)\s+week\s+(?:in|at|from)\s+(?:the\s+|our\s+|an\s+)?(?:office|hq|headquarters)|"
                  r"in[- ]office\s+(\d|one|two|three|four|five)\s+days", t, re.I)
    if m:
        n = (m.group(1) or m.group(2)).lower()
        flags.append(f"office: {_NUM_WORDS.get(n, n)} days/week")
    elif re.search(r"\b(?:fully|100%)\s+remote\b", t, re.I):
        flags.append("fully remote")
    elif re.search(r"\bon-?site\b|in[- ]office (?:role|position)", t, re.I):
        flags.append("on-site")
    if re.search(r"\bMBA\b", t):
        flags.append("MBA mentioned")
    if re.search(r"\bCPA\b", t):
        flags.append("CPA mentioned")
    return flags


def listing_pay_text(text):
    m = PAY_RE.search(text or "")
    if not m:
        return ""
    return _cut(text[max(0, m.start() - 120):m.end() + 60], 240)


def make_detail(j, text, ts):
    text = re.sub(r"\s+", " ", text or "").strip()
    d = {"company": j.get("company", ""), "title": j.get("title", ""), "url": j.get("url", ""),
         "fetched": ts, "source": j.get("ats", ""), "chars": len(text)}
    if not text:
        d["note"] = "listing text not available from this reader; open the posting"
        return d
    d["excerpt"] = listing_excerpt(text)
    d["flags"] = listing_flags(text)
    pt = listing_pay_text(text)
    if pt:
        d["pay_text"] = pt
    d["hash"] = f"{len(text)}:{sum(text.encode()) % 1000003}"
    return d


def detail_smartrecruiters(c, j):
    cid = c.get("id") or j["url"].rstrip("/").split("/")[-2]
    d = http(f"https://api.smartrecruiters.com/v1/companies/{cid}/postings/{j['id']}")
    secs = ((d.get("jobAd") or {}).get("sections") or {})
    order = ("jobDescription", "qualifications", "additionalInformation", "companyDescription")
    return " ".join(strip_html((secs.get(k) or {}).get("text", "")) for k in order)


def detail_eightfold(c, j):
    host = c.get("host") or "explore.jobs.netflix.net"
    domain = c.get("domain") or "netflix.com"
    d = http(f"https://{host}/api/apply/v2/jobs/{j['id']}?domain={urllib.parse.quote(domain)}")
    p = d.get("positions", [d])[0] if isinstance(d.get("positions"), list) and d.get("positions") else d
    return strip_html(p.get("job_description") or p.get("description") or "")


DETAIL_FETCHERS = {"smartrecruiters": detail_smartrecruiters, "netflix": detail_eightfold,
                   "eightfold": detail_eightfold}


def fetch_missing_text(c, kept, have, budget):
    """One description request per new matching role whose job list carried no text. Returns requests made.
    Never marks the company's read as cut short and never raises."""
    fetch = DETAIL_FETCHERS.get(c.get("ats"))
    if not fetch:
        return 0
    made, hit_before = 0, _BUDGET["hit"]
    for j in kept:
        if made >= budget or j.get("_text") or j["key"] in have:
            continue  # only roles with no saved entry; update_details keeps earlier entries
        d = _BUDGET["deadline"]
        if d is not None and d - time.time() < DETAIL_MIN_SECONDS_LEFT:
            break
        made += 1
        try:
            j["_text"] = fetch(c, j)
        except Exception as e:  # includes BudgetExceeded
            j["_detail_error"] = str(e)[:120]
        pause()
    _BUDGET["hit"] = hit_before
    return made


def update_details(details, texts, state, ts, errors=None):
    """Add or refresh entries for this run's matches; keep entries for roles not read this run;
    drop roles closed (or no longer tracked) more than DETAIL_KEEP_CLOSED_DAYS ago."""
    errors = errors or {}
    for key, (j, text) in texts.items():
        new = make_detail(j, text, ts)
        old = details.get(key)
        if old and not text:
            continue  # nothing new to say; keep what an earlier run saved
        if old and old.get("hash") and old.get("hash") == new.get("hash"):
            old.update({"title": new["title"], "url": new["url"]})
            continue
        if not text and key in errors:
            new["note"] += f" (lookup failed: {errors[key]})"
        details[key] = new
    cutoff = (NOW - dt.timedelta(days=DETAIL_KEEP_CLOSED_DAYS)).strftime("%Y-%m-%dT%H:%MZ")
    for key in list(details):
        st = state.get(key) or {}
        if st.get("status") == "open":
            continue
        if (st.get("last_seen") or "") < cutoff:
            details.pop(key)
    return details


# ---------------------------------------------------------------- filters

DEFAULT_DIRECTOR_LEVEL = r"director|head of|head,|\bhead\b|\bvp\b|vice president|general manager|\bgm\b|chief of staff"


class Filters:
    def __init__(self, f, companies=None):
        flag = re.I
        self.inc = re.compile(f["title_include"], flag)
        self.lvl = re.compile(f["level_include"], flag)
        self.exc = re.compile(f["title_exclude"], flag)
        self.la = re.compile(f["la_terms"], flag)
        self.remote = re.compile(f["remote_terms"], flag)
        self.bare_us = re.compile(r"^\s*(us|u\.s\.|usa|united states( of america)?)\s*$", flag)
        self.non_us = re.compile(f["non_us_terms"], flag)
        self.mgr_ok = {x.lower() for x in f.get("manager_ok_companies", [])}
        # Companies whose titles carry no level ("Strategic Business Performance, Central Strategy & Operations"
        # at Stripe): the title and pay filters still apply, the level word is not required.
        self.no_level = {x.lower() for x in f.get("level_optional_companies", [])}
        self.min_top = f.get("min_pay_top", 0)
        self.target_top = f.get("target_pay_top", 0)
        # Level rule for large companies (2026-12-08): at companies marked "tier": "large" in watchlist.json a
        # title must carry a Director-or-above level word (filters.director_level). Principal, Lead and
        # Senior Manager titles there pass only at companies whose bands for those levels reach the target
        # (filters.sub_director_ok_companies) or when the posting's own pay reaches target_pay_top.
        self.large = {c["name"].lower() for c in (companies or []) if c.get("tier") == "large"}
        self.dir_lvl = re.compile(f.get("director_level", DEFAULT_DIRECTOR_LEVEL), flag)
        self.sub_ok = {x.lower() for x in f.get("sub_director_ok_companies", [])}

    def title_ok(self, j):
        t = j["title"]
        if not self.inc.search(t) or self.exc.search(t):
            return False
        co = j["company"].lower()
        if not (self.lvl.search(t) or co in self.no_level or
                (co in self.mgr_ok and re.search(r"\bmanager\b", t, re.I))):
            return False
        if co in self.large and co not in self.sub_ok and not self.dir_lvl.search(t):
            j["_level_needs_pay"] = True  # below Director at a large company: kept only if posted pay reaches target
        return True

    def level_pay_ok(self, j):
        """Below-Director titles at large companies need posted pay that reaches target_pay_top."""
        if not j.get("_level_needs_pay"):
            return True
        return j.get("pay_top") is not None and j["pay_top"] >= self.target_top

    def location_ok(self, j):
        loc = j["location"]
        if not loc:
            return True  # unknown: keep, the reviewer decides
        parts = [p.strip() for p in re.split(r";|\||\bor\b|\n", loc) if p.strip()]
        for p in parts:
            if self.non_us.search(p) and not self.la.search(p):
                continue
            if self.la.search(p):
                return True
            if self.remote.search(p):
                return True  # remote / distributed, not tied to a non-US country
            if self.bare_us.match(p):
                return True  # "United States" with no city usually means remote or flexible
        return False

    def pay_ok(self, j):
        return j["pay_top"] is None or j["pay_top"] >= self.min_top

    def tag(self, j):
        if j["pay_top"] is None:
            return "pay not posted"
        return "pay meets target" if j["pay_top"] >= self.target_top else "pay below target"


# ---------------------------------------------------------------- run

def load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(obj, f, indent=1, ensure_ascii=False, sort_keys=True)


def notify(new):
    topic = os.environ.get("NTFY_TOPIC")
    if not topic or not new:
        return
    lines = [f"{j['company']}: {j['title']} ({j['pay'] or 'pay n/a'})" for j in new[:15]]
    if len(new) > 15:
        lines.append(f"...and {len(new) - 15} more")
    req = urllib.request.Request(
        f"https://ntfy.sh/{topic}", data="\n".join(lines).encode(),
        headers={"Title": f"{len(new)} new role{'s' if len(new) != 1 else ''}",
                 "Click": new[0]["url"], "Tags": "briefcase"})
    try:
        urllib.request.urlopen(req, timeout=20)
    except Exception as e:
        print("ntfy failed:", e, file=sys.stderr)


CLOSE_AFTER_MISSES = 2   # full reads in a row a role must be missing from before it counts as closed


def partial_read(now, before):
    """True when this run saw far fewer postings than the last good run (likely a partial or throttled read)."""
    if not before or not before.get("ok") or not now.get("ok"):
        return False
    prev_n, n = before.get("jobs_seen") or 0, now.get("jobs_seen") or 0
    return prev_n >= 20 and n < 0.6 * prev_n


def migrate_keys(state, matches):
    """Carry a role's history over when only its key changed (e.g. a reader now strips tracking
    parameters from URLs), so it is not logged as closed under the old key and new under the new one."""
    by_url = {}
    for key, prev in state.items():
        by_url.setdefault((prev.get("company"), canonical_url(prev.get("url", ""))), []).append(key)
    for key, j in matches.items():
        if key in state:
            continue
        for old in by_url.get((j["company"], canonical_url(j.get("url", ""))), []):
            if old != key and old in state:
                state[key] = state.pop(old)
                state[key]["key"] = key
                break


def run(watchlist_path=os.path.join(ROOT, "watchlist.json"), only=None):
    wl = load(watchlist_path, {})
    flt = Filters(wl["filters"], wl["companies"])
    terms = wl.get("search_terms", ["strategy"])
    state = load(os.path.join(DATA, "state.json"), {})
    first_run = not state
    details = load(os.path.join(DATA, DETAILS_FILE), {})
    texts, detail_errors, detail_budget = {}, {}, DETAIL_FETCH_LIMIT
    status, matches, raw_keys = {}, {}, set()
    prev_status = load(os.path.join(DATA, "company_status.json"), {}).get("companies", {})
    run_started = time.time()
    run_deadline = run_started + 60 * float(wl.get("run_budget_minutes", DEFAULT_RUN_BUDGET_MIN))
    company_budget = float(wl.get("company_budget_seconds", DEFAULT_COMPANY_BUDGET))
    # Order (2026-12-15): quick boards first, then Workday (oldest first), then the slow sites (Microsoft,
    # Netflix, anything with its own budget or slow last run), so the slow sites can't eat the Workday time.
    # Low-priority companies ("priority": "low": smaller companies, 2026-12-08) run after the others in their group.
    rotation = load(os.path.join(DATA, ROTATION_FILE), {})
    wd_hist = workday_history(os.path.join(DATA, WORKDAY_LOG))
    chronic = chronic_refusers(wd_hist)

    def slow(c):
        return bool(c.get("budget_seconds")) or bool(c.get("quick_read")) or \
            (prev_status.get(c["name"], {}).get("seconds") or 0) > 120

    def group(c):
        return 1 if c.get("ats") == "workday" else (2 if slow(c) else 0)

    companies = sorted(wl["companies"], key=lambda c: (group(c), c.get("priority") == "low"))
    companies = [c for c in companies if group(c) == 0] + \
        sorted((c for c in companies if group(c) == 1), key=lambda c: rotation_key(c, rotation, chronic)) + \
        [c for c in companies if group(c) == 2]

    # Quick or full read for "quick_read" companies (Netflix, Microsoft).
    full_reads = load(os.path.join(DATA, FULL_READS_FILE), {})
    full_hours = float(wl.get("full_read_hours", FULL_READ_HOURS))

    def full_due(c):
        if only:
            return True  # run by hand: always read everything
        last = (full_reads.get(c["name"]) or {}).get("at", "")
        try:
            age = (NOW - dt.datetime.strptime(last, "%Y-%m-%dT%H:%MZ").replace(tzinfo=dt.timezone.utc)).total_seconds()
        except ValueError:
            return True
        return age >= full_hours * 3600

    quick = {c["name"] for c in companies if c.get("quick_read") and not full_due(c)}
    # Time kept back for the slow sites after Workday: their budget for a full read, less for a quick one.
    reserve = sum(min(float(c.get("budget_seconds", company_budget)), QUICK_RESERVE_SECONDS) if c["name"] in quick
                  else float(c.get("budget_seconds", company_budget))
                  for c in companies if group(c) == 2 and (not only or c["name"] in only))
    workday_429, wd_read, wd_tried, wd_deadline = 0, 0, 0, None
    per_run = wl.get("workday_per_run", WORKDAY_PER_RUN)
    wd_minutes = float(wl.get("workday_minutes", WORKDAY_MINUTES))
    wd_any = any(c.get("ats") == "workday" and (not only or c["name"] in only) for c in companies)
    wd_log_path = os.path.join(DATA, WORKDAY_LOG)
    wd_refused = {}  # company -> its rotation time before this run, for refused sites
    wd_log, wd_ip = [], (runner_ip() if wd_any else "")

    def waiting(c, why):
        status[c["name"]] = {"ok": False, "skipped": True, "rotation": True, "seconds": 0.0,
                             "error": f"not read this run ({why}; last tried "
                                      + (rotation.get(c["name"]) or "never") + "; read in turn)"}
        if c.get("trial"):
            status[c["name"]]["trial"] = True

    control_tried, control_name = False, None  # the check site tried after WORKDAY_429_LIMIT refusals
    queue, qi = list(companies), 0
    while qi < len(queue):
        c = queue[qi]
        qi += 1
        if only and c["name"] not in only:
            continue
        if c.get("ats") == "workday" and workday_429 >= WORKDAY_429_LIMIT and not control_tried and not only:
            # Before giving up on Workday this run, try one site that usually reads (see pick_control).
            control_tried = True
            ctl = pick_control([x for x in queue[qi - 1:] if x.get("ats") == "workday"], wd_hist)
            if ctl is not None:
                queue.remove(ctl)
                queue.insert(qi - 1, ctl)
                c, control_name = ctl, ctl["name"]
                workday_429 = WORKDAY_429_LIMIT - 1  # one more refusal stops the run
                print(f"Workday: {workday_429 + 1} refusals; trying check site {control_name}", flush=True)
        started = time.time()  # per-company timing, saved in company_status.json ("seconds")
        if started >= run_deadline:
            status[c["name"]] = {"ok": False, "skipped": True, "seconds": 0.0,
                                 "error": "skipped: run time budget used up before this company"}
            if c.get("trial"):
                status[c["name"]]["trial"] = True
            print(f"{c['name']}: skipped (run time budget used up)", flush=True)
            continue
        if c.get("ats") == "workday":
            if wd_deadline is None:
                # Workday gets WORKDAY_MINUTES from its first site, less whatever the slow sites still need.
                wd_deadline = min(started + 60 * wd_minutes, run_deadline - reserve)
            if workday_429 >= WORKDAY_429_LIMIT:
                waiting(c, f"Workday refused this run's machine: HTTP 429 on {workday_429} sites")
                continue
            if not only and (started >= wd_deadline or (per_run is not None and wd_tried >= int(per_run))):
                waiting(c, "Workday time for this run used")
                continue
            wd_tried += 1
            wd_prev = rotation.get(c["name"])
            rotation[c["name"]] = NOW.strftime("%Y-%m-%dT%H:%MZ")
        _BUDGET["deadline"] = min(started + float(c.get("budget_seconds", company_budget)), run_deadline)
        _BUDGET["hit"] = False
        _RATE["limited"] = False
        is_quick = c["name"] in quick
        tries = [dict(c, _quick=True) if is_quick else c] + \
            [dict(c, _quick=True, **alt) if is_quick else dict(c, **alt) for alt in c.get("try", [])]
        jobs, used, errors = None, None, []
        for t in tries:
            fetch = FETCHERS.get(t["ats"])
            if not fetch:
                continue
            try:
                got = fetch(t, terms)
            except BudgetExceeded as e:
                errors.append(str(e)[:200])
                break  # no time left for fallbacks either
            except Exception as e:
                errors.append(str(e)[:200])
                continue
            if got or t is tries[-1]:
                jobs, used = got, t
                break
            errors.append(f"{t['ats']}:{t.get('id') or t.get('site')} returned 0 jobs")
        try:
            if jobs is None:
                raise RuntimeError(" | ".join(errors) or "no fetcher")
            kept = []
            raw_keys.update(j["key"] for j in jobs)
            pinned = {str(x) for x in c.get("pinned", [])}  # posting IDs to follow whatever the filters say
            for j in jobs:
                if j["id"] in pinned:
                    kept.append(j)
                    continue
                if not flt.title_ok(j):
                    continue
                if j["ats"] == "workday":
                    workday_detail(j)
                    if j.get("_closed"):
                        raw_keys.discard(j["key"])
                        continue
                if flt.location_ok(j) and flt.pay_ok(j) and flt.level_pay_ok(j):
                    kept.append(j)
            for j in kept:
                j["pay_tag"] = flt.tag(j)
            if not c.get("trial"):
                if detail_budget > 0:
                    detail_budget -= fetch_missing_text(c, kept, details, detail_budget)
                for j in kept:
                    matches[j["key"]] = {k: v for k, v in j.items() if not k.startswith("_")}
                    texts[j["key"]] = (matches[j["key"]], j.get("_text") or "")
                    if j.get("_detail_error"):
                        detail_errors[j["key"]] = j["_detail_error"]
            board = used.get("id") or used.get("host") or used.get("base") or ""
            if used.get("tenant"):
                board = used["tenant"] + "/" + used.get("site", "")
            status[c["name"]] = {"ok": True, "jobs_seen": len(jobs), "matches": len(kept),
                                 "board": f"{used['ats']}:{board}"}
            if c.get("trial"):
                # New reader on probation: report what it found, but don't log roles yet.
                status[c["name"]]["trial"] = True
                status[c["name"]]["errors_before_success"] = errors
                status[c["name"]]["sample_raw"] = [
                    {"title": j["title"], "location": j["location"], "url": j["url"], "posted": j["posted"]}
                    for j in jobs[:6]]
                status[c["name"]]["sample_matches"] = [
                    {"title": j["title"], "location": j["location"], "url": j["url"],
                     "posted": j["posted"], "pay": j["pay"]} for j in kept[:10]]
        except Exception as e:
            status[c["name"]] = {"ok": False, "error": str(e)[:600]}
            if c.get("trial"):
                status[c["name"]]["trial"] = True
        if _BUDGET["hit"]:
            # The reader may have kept what it read before the budget ran out: keep those roles,
            # but don't let a cut-short read close any.
            status[c["name"]]["budget_hit"] = True
        _BUDGET["deadline"] = None
        status[c["name"]]["seconds"] = round(time.time() - started, 1)
        st = status[c["name"]]
        if c.get("quick_read"):
            st["read"] = "quick" if is_quick else "full"
            if _RATE["limited"]:
                st["rate_limited"] = True
            if not is_quick and st["ok"] and not st.get("budget_hit") and not st.get("trial"):
                last_full = full_reads.get(c["name"])
                before = {"ok": True, "jobs_seen": last_full.get("jobs_seen")} if last_full else prev_status.get(c["name"])
                if not partial_read(st, before):
                    full_reads[c["name"]] = {"at": NOW.strftime("%Y-%m-%dT%H:%MZ"), "jobs_seen": st.get("jobs_seen")}
                else:
                    st["partial"] = True
        if c.get("ats") == "workday" and not st["ok"] and "HTTP 429" in st.get("error", ""):
            workday_429 += 1
        if c["name"] == control_name and st["ok"]:
            # The check site read: this machine is fine, so the earlier refusals were the sites' own.
            workday_429 = 0
            st["check_site"] = True
        if c.get("ats") == "workday" and st["ok"]:
            wd_read += 1
        if c.get("ats") == "workday":
            refused = not st["ok"] and "HTTP 429" in st.get("error", "")
            result = "ok" if st["ok"] else ("refused" if refused else "failed")
            dc = re.search(r"\.(wd\d+)\.", c.get("host", ""))
            entry = {"ts": NOW.strftime("%Y-%m-%dT%H:%MZ"),
                     "at": dt.datetime.fromtimestamp(started, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                     "company": c["name"], "dc": dc.group(1) if dc else "", "result": result,
                     "seconds": st["seconds"], "ip": wd_ip}
            if st["ok"]:
                entry["jobs_seen"] = st.get("jobs_seen")
                if st.get("budget_hit"):
                    entry["cut_short"] = True
            else:
                entry["error"] = st.get("error", "")[:200]
            if c["name"] == control_name:
                entry["check_site"] = True
            if only:
                entry["manual"] = True  # run by hand for named companies, not the scheduled rotation
            wd_log.append(entry)
            if refused and not only:
                wd_refused[c["name"]] = wd_prev
        print(f"{c['name']}: {'ok' if st['ok'] else 'FAILED'} in {st['seconds']}s"
              + (f", {st.get('jobs_seen')} postings, {st.get('matches')} matches" if st["ok"] else f" ({st['error'][:120]})")
              + (" [time budget hit]" if st.get("budget_hit") else ""), flush=True)
        time.sleep(0.6)

    # Refused Workday sites: if no Workday site read this run, the machine was refused, so they keep their
    # place and go first next run. If another site read fine, the refused site is blocked on its own and
    # goes to the back (its rotation time stays "now"), so it can't hold up the rest.
    # Since 2026-12-26 a site keeps its front place only until it has been refused WORKDAY_HOLD_RUNS times in a
    # row (this run included); then it goes to the back too, so two refused sites can't stall the queue.
    if wd_read == 0:
        for name, prev_time in wd_refused.items():
            streak = refused_streak(wd_hist.get(name, [])) + 1
            if streak >= WORKDAY_HOLD_RUNS:
                status[name]["refused_streak"] = streak
                continue  # rotation time stays "now": back of the queue
            if prev_time:
                rotation[name] = prev_time
            else:
                rotation.pop(name, None)
            status[name]["retry_next_run"] = True

    ts = NOW.strftime("%Y-%m-%dT%H:%MZ")
    new, closed, events = [], [], []
    migrate_keys(state, matches)
    for key, j in matches.items():
        prev = state.get(key)
        if prev is None or prev.get("status") in ("closed", "filtered"):
            j["first_seen"] = ts
            new.append(j)
            events.append({"ts": ts, "event": "reopened" if prev and prev.get("status") == "closed" else "new", **j})
        else:
            j["first_seen"] = prev.get("first_seen", ts)
            if not j.get("posted"):
                j["posted"] = prev.get("posted", "")
        j["last_seen"], j["status"] = ts, "open"
        state[key] = j
    # A role closes only after it is missing from CLOSE_AFTER_MISSES full reads in a row. Search-based
    # readers (Paramount's RSS feed, Netflix, Apple…) sometimes return a partial list, which used to
    # close roles that were still open (a Paramount posting, 2026-11-17).
    close_after = int(wl.get("close_after_misses", CLOSE_AFTER_MISSES))
    # Quick reads (newest pages only) never close roles; neither does a full read that looks partial.
    ok_companies = {n for n, st in status.items() if st.get("ok") and not st.get("trial")
                    and not st.get("budget_hit") and st.get("read") != "quick" and not st.get("partial")
                    and (st.get("read") == "full" or not partial_read(st, prev_status.get(n)))}
    watched = {c["name"] for c in wl["companies"]}
    for key, prev in state.items():
        if prev.get("status") != "open" or key in matches:
            continue
        if prev["company"] not in watched and not only:
            prev["status"] = "untracked"  # company removed from the watchlist: stop reporting its roles
            continue
        if prev["company"] not in ok_companies:
            continue
        if key in raw_keys:
            prev["status"] = "filtered"  # still posted, but no longer matches the filters
            prev.pop("misses", None)
            continue
        prev["misses"] = prev.get("misses", 0) + 1
        if prev["misses"] < close_after:
            continue
        prev.pop("misses", None)
        prev["status"], prev["closed_seen"] = "closed", ts
        closed.append(prev)
        events.append({"ts": ts, "event": "closed", **prev})

    open_now = sorted((v for v in state.values() if v["status"] == "open"),
                      key=lambda v: (v.get("posted") or v.get("first_seen", "")), reverse=True)
    save(os.path.join(DATA, "state.json"), state)
    save(os.path.join(DATA, "open.json"), open_now)
    # Texts are keyed as read; migrate_keys may have moved a role to a new key, which update_details follows.
    save(os.path.join(DATA, DETAILS_FILE), update_details(details, texts, state, ts, detail_errors))
    save(os.path.join(DATA, "company_status.json"), {"run": ts, "companies": status})
    if not only:
        save(os.path.join(DATA, ROTATION_FILE), rotation)
    if full_reads:
        save(os.path.join(DATA, FULL_READS_FILE), full_reads)
    if wd_log:
        os.makedirs(DATA, exist_ok=True)
        with open(wd_log_path, "a") as f:
            for e in wd_log:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
    if events:
        with open(os.path.join(DATA, "events.jsonl"), "a") as f:
            for e in events:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
    write_report(ts, new, closed, open_now, status, wl.get("not_covered_yet", []), first_run)
    if not first_run:
        notify(new)
    print(f"{ts}: {len(new)} new, {len(closed)} closed, {len(open_now)} open; "
          f"{sum(1 for s in status.values() if not s['ok'])} companies failed; "
          f"run took {round((time.time() - run_started) / 60, 1)} min", flush=True)
    return new, closed, status


def row(j):
    posted = j.get("posted") or "?"
    return (f"| {posted} | {j['company']} | [{j['title']}]({j['url']}) | {j['location'][:60]} | "
            f"{j['pay'] or '—'} |")


def write_report(ts, new, closed, open_now, status, uncovered, first_run):
    os.makedirs(REPORTS, exist_ok=True)
    head = "| Posted | Company | Role | Location | Base |\n|---|---|---|---|---|"
    lines = [f"# Job check {ts}", ""]
    if first_run:
        lines += ["First run: every match is listed as new and no alert was sent.", ""]
    lines += [f"## New since last run ({len(new)})", "", head] + [row(j) for j in sorted(new, key=lambda j: j.get('posted') or '', reverse=True)] + [""]
    lines += [f"## Closed since last run ({len(closed)})", "", head] + [row(j) for j in closed] + [""]
    # Workday sites refused because the whole run was refused (retry_next_run) are a machine problem, not a
    # site problem: they are listed on their own line below, not as failures.
    failed = {n: s for n, s in status.items()
              if not s.get("ok") and not s.get("trial") and not s.get("rotation") and not s.get("retry_next_run")
              and not s.get("refused_streak")}
    lines += [f"## Companies that failed ({len(failed)})", ""]
    lines += [f"- {n}: {s['error']}" for n, s in sorted(failed.items())] or ["- none"]
    wd = {n: s for n, s in status.items() if s.get("board", "").startswith("workday:") or "myworkdayjobs" in s.get("error", "")
          or s.get("rotation") or s.get("retry_next_run")}
    if wd:
        n_read = sum(1 for s in wd.values() if s.get("ok"))
        n_ref = sum(1 for s in wd.values() if not s.get("rotation") and "HTTP 429" in s.get("error", ""))
        lines += ["", f"Workday this run: {n_read} sites read, {n_ref} refused (HTTP 429)."]
    checked = sorted(n for n, s in status.items() if s.get("check_site"))
    if checked:
        lines += ["", "Workday check site read fine after 2 refusals, so the refused sites are blocked on their own "
                  "and the run kept reading: " + ", ".join(checked)]
    sent_back = sorted(f"{n} ({s['refused_streak']} in a row)" for n, s in status.items() if s.get("refused_streak"))
    if sent_back:
        lines += ["", "Workday sites refused too many times in a row, sent to the back of the queue: " + ", ".join(sent_back)]
    retry = sorted(n for n, s in status.items() if s.get("retry_next_run"))
    if retry:
        lines += ["", "Workday refused this run's machine (HTTP 429); first in line next run: " + ", ".join(retry)]
    resting = sorted(n for n, s in status.items() if s.get("rotation"))
    if resting:
        lines += ["", "Workday sites waiting their turn (read oldest first while Workday accepts the run): "
                  + ", ".join(resting)]
    quick = sorted(n for n, s in status.items() if s.get("ok") and s.get("read") == "quick")
    if quick:
        lines += ["", "Quick read, newest postings only (finds new roles; closes none): " + ", ".join(quick)]
    full = sorted(n for n, s in status.items() if s.get("read") == "full")
    if full:
        lines += ["", "Full read due: " + ", ".join(
            f"{n} ({'complete' if status[n].get('ok') and not status[n].get('budget_hit') and not status[n].get('partial') else 'not complete, tried again next run'})"
            for n in full)]
    cut = sorted(n for n, s in status.items() if s.get("ok") and s.get("budget_hit"))
    if cut:
        lines += ["", "Read cut short by the time budget (roles kept, none closed): " + ", ".join(cut)]
    trial = {n: s for n, s in status.items() if s.get("trial")}
    if trial:
        lines += ["", f"## Trial readers ({len(trial)}; roles not logged until confirmed)", ""]
        for n, s in sorted(trial.items()):
            if s.get("ok"):
                ex = "; ".join(f"{m['title']} ({m['location'][:40]})" for m in s.get("sample_matches", [])[:3])
                lines.append(f"- {n}: OK via {s['board']}, {s['jobs_seen']} postings read, {s['matches']} match"
                             + (f". e.g. {ex}" if ex else ""))
            else:
                lines.append(f"- {n}: FAILED: {s['error'][:300]}")
    lines += ["", f"## All open matches ({len(open_now)})", "", head] + [row(j) for j in open_now]
    if uncovered:
        lines += ["", "Not covered by this script: " + ", ".join(uncovered)]
    with open(os.path.join(REPORTS, "latest.md"), "w") as f:
        f.write("\n".join(lines) + "\n")


def too_soon(watchlist_path=os.path.join(ROOT, "watchlist.json")):
    """True when a scheduled run starts less than "min_gap_minutes" (watchlist.json) after the last saved run.

    Added 2026-12-15 with the hourly schedule: GitHub drops or delays many scheduled runs, so the workflow
    is now triggered every hour and this check keeps the saved runs at least min_gap_minutes apart."""
    gap = float(load(watchlist_path, {}).get("min_gap_minutes", 0) or 0)
    last = load(os.path.join(DATA, "company_status.json"), {}).get("run", "")
    if not gap or not last:
        return False
    try:
        t = dt.datetime.strptime(last, "%Y-%m-%dT%H:%MZ").replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return False
    return (NOW - t).total_seconds() < gap * 60


if __name__ == "__main__":
    only = set(sys.argv[1:]) or None
    scheduled = os.environ.get("GITHUB_EVENT_NAME") == "schedule" or \
        os.environ.get("SCHEDULED_TRIGGER", "").strip().lower() == "yes"  # outside scheduler (cron-job.org)
    if not only and scheduled and too_soon():
        print("Last run was less than min_gap_minutes ago; skipping this scheduled run.", flush=True)
        sys.exit(0)
    run(only=only)
