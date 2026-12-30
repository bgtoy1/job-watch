"""Offline tests for listing details (data/details.json, added 2026-12-30).

Sample listings follow the usual shape of Greenhouse / Ashby / Workday descriptions after
strip_html (one flat line). The SmartRecruiters and Netflix detail responses follow those
APIs' documented formats; the first live run confirms them (a failed lookup is recorded in
details.json and changes nothing else).
"""
import json, os, shutil, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fetch_jobs as fj

fj.pause = lambda *a: None

GH_TEXT = fj.strip_html("""
<p>Engine is the travel and spend platform for growing businesses.</p>
<h3>About the Role</h3><p>We are looking for a Senior Director, Corporate Development to lead M&amp;A,
strategic investments and partnerships. You will report directly to the Chief Financial Officer and partner
with the CEO and leadership team.</p>
<h3>What You'll Do</h3><ul><li>Own the end-to-end M&amp;A process: sourcing, diligence, valuation, negotiation
and integration planning.</li><li>Build financial models and investment cases for the executive team and board.</li>
<li>Lead a team of 3 analysts and associates.</li></ul>
<h3>What You'll Bring</h3><ul><li>10+ years of experience in investment banking, private equity or corporate
development, including at least 5 years leading transactions.</li><li>MBA preferred.</li>
<li>Ability to travel up to 20%.</li></ul>
<p>This role is hybrid: 3 days a week in the office in Los Angeles.</p>
<p>The base salary range for this role is $262,000 - $300,000 plus equity.</p>
<p>Engine is an equal opportunity employer.</p>""")

SALES_TEXT = fj.strip_html("""<p>About the team</p><p>Our Sales Strategy &amp; Operations team partners with sales
leadership on planning.</p><p>Responsibilities</p><ul><li>Design territories and set quota for 200 account
executives.</li><li>Run the forecast cadence.</li></ul><p>Qualifications</p><ul><li>8+ years in sales operations or
revenue operations.</li></ul><p>This position is not commission eligible.</p>""")

PLAIN_TEXT = ("We are hiring a Director to run planning for our studio. " * 30) + \
    "Pay transparency: the salary range is $200,000 - $250,000."

# -- sections and excerpt
secs = fj.listing_sections(GH_TEXT)
kinds = [k for k, _ in secs]
assert kinds == ["role", "responsibilities", "qualifications"], kinds
ex = fj.listing_excerpt(GH_TEXT)
assert ex.startswith("[Role] We are looking for a Senior Director, Corporate Development"), ex
assert "[Responsibilities] Own the end-to-end M&A process" in ex, ex
assert "[Qualifications] 10+ years of experience" in ex, ex
assert "equal opportunity" not in ex and "base salary range" not in ex, ex  # boilerplate and pay text cut
assert len(ex) <= fj.DETAIL_MAX_CHARS

ex2 = fj.listing_excerpt(PLAIN_TEXT)  # no headings: the opening part, cut before the pay text
assert ex2.startswith("[Opening] We are hiring a Director") and "Pay transparency" not in ex2, ex2[:200]
assert len(ex2) <= fj.DETAIL_MAX_CHARS
assert fj.listing_excerpt("") == "[Opening] " or fj.listing_excerpt("") == "", repr(fj.listing_excerpt(""))

# "Preferred qualifications" before the required ones stays its own section
PREF = fj.strip_html("<p>Acme makes games.</p><h3>Responsibilities</h3><ul><li>Run the annual plan and monthly forecast.</li></ul>"
                     "<h3>Preferred Qualifications</h3><ul><li>Games or media finance.</li></ul>"
                     "<h3>Basic Qualifications</h3><ul><li>7+ years of FP&A experience.</li></ul>")
assert fj.listing_excerpt(PREF) == ("[Responsibilities] Run the annual plan and monthly forecast.\n"
                                    "[Qualifications] 7+ years of FP&A experience.\n[Preferred] Games or media finance."), fj.listing_excerpt(PREF)

# -- flags
fl = fj.listing_flags(GH_TEXT)
assert "years: 10+, 5+" in fl, fl
assert "reports to: Chief Financial Officer" in fl, fl
assert "team: 3" in fl, fl
assert "travel: 20%" in fl, fl
assert "office: 3 days/week" in fl, fl
assert "MBA mentioned" in fl, fl
assert "quota or commission" not in fl, fl
fs = fj.listing_flags(SALES_TEXT)
assert "quota or commission" in fs and "years: 8+" in fs, fs
assert fj.listing_flags("Fully remote role. Individual contributor.") == ["individual contributor", "fully remote"]
assert fj.listing_pay_text(GH_TEXT).find("$262,000 - $300,000") >= 0

# -- make_detail
j = {"company": "Engine", "title": "Sr Director, Corporate Development", "url": "https://x/1", "ats": "greenhouse"}
d = fj.make_detail(j, GH_TEXT, "2026-12-30T18:00Z")
assert d["excerpt"] and d["flags"] and d["chars"] == len(GH_TEXT) and d["pay_text"] and d["hash"], d
d0 = fj.make_detail(j, "", "2026-12-30T18:00Z")
assert "excerpt" not in d0 and "open the posting" in d0["note"], d0

# -- update_details: refresh, keep, prune
NOW = fj.NOW.strftime("%Y-%m-%dT%H:%MZ")
OLD = (fj.NOW - fj.dt.timedelta(days=30)).strftime("%Y-%m-%dT%H:%MZ")
RECENT = (fj.NOW - fj.dt.timedelta(days=3)).strftime("%Y-%m-%dT%H:%MZ")
details = {"k_keep": {"excerpt": "earlier text", "hash": "1:1", "title": "T", "url": "u"},
           "k_closed_old": {"excerpt": "x"}, "k_closed_recent": {"excerpt": "y"}, "k_gone": {"excerpt": "z"}}
state = {"k_keep": {"status": "open"}, "k_new": {"status": "open"}, "k_closed_old": {"status": "closed", "last_seen": OLD},
         "k_closed_recent": {"status": "closed", "last_seen": RECENT}}
texts = {"k_keep": ({"title": "T2", "url": "u2", "ats": "workday"}, ""),       # board not read with text: keep old
         "k_new": ({"title": "N", "url": "n", "ats": "greenhouse"}, GH_TEXT)}
fj.update_details(details, texts, state, NOW)
assert details["k_keep"]["excerpt"] == "earlier text", details["k_keep"]
assert details["k_new"]["excerpt"].startswith("[Role]"), details["k_new"]
assert "k_closed_old" not in details and "k_gone" not in details and "k_closed_recent" in details, list(details)
same = dict(details["k_new"])
fj.update_details(details, {"k_new": ({"title": "N (renamed)", "url": "n2", "ats": "greenhouse"}, GH_TEXT)}, state, NOW)
assert details["k_new"]["fetched"] == same["fetched"] and details["k_new"]["title"] == "N (renamed)", details["k_new"]
fj.update_details(details, {"k_x": ({"title": "X", "url": "x", "ats": "microsoft_gcs"}, "")},
                  dict(state, k_x={"status": "open"}), NOW, {"k_x": "HTTP 404"})
assert "lookup failed: HTTP 404" in details["k_x"]["note"], details["k_x"]

# -- description requests for readers whose job list has no text
SR_DETAIL = {"id": "744000", "jobAd": {"sections": {
    "companyDescription": {"title": "Company", "text": "<p>NBCUniversal is a media company.</p>"},
    "jobDescription": {"title": "Job Description", "text": "<p>Responsibilities</p><ul><li>Lead content finance planning for Peacock.</li></ul>"},
    "qualifications": {"title": "Qualifications", "text": "<ul><li>10+ years of finance experience.</li></ul>"}}}}
NFX_DETAIL = {"id": 790, "name": "Director, FP&A, Content",
              "job_description": "<p>The Role</p><p>Lead planning.</p><p>Qualifications</p><p>12+ years of experience in FP&amp;A.</p>"}
calls = []

def fake_http(url, body=None, **kw):
    calls.append(url)
    if url.startswith("https://api.smartrecruiters.com/v1/companies/NBCUniversal3/postings/744000"):
        return SR_DETAIL
    if url.startswith("https://explore.jobs.netflix.net/api/apply/v2/jobs/790?domain=netflix.com"):
        return NFX_DETAIL
    if "postings/999" in url:
        raise RuntimeError("HTTP 404 for " + url)
    raise AssertionError(url)

fj.http = fake_http
fj._BUDGET["deadline"], fj._BUDGET["hit"] = None, False
sr = [{"key": "smartrecruiters:NBCUniversal:744000", "id": "744000", "url": "https://jobs.smartrecruiters.com/NBCUniversal3/744000"},
      {"key": "smartrecruiters:NBCUniversal:999", "id": "999", "url": "https://jobs.smartrecruiters.com/NBCUniversal3/999"},
      {"key": "smartrecruiters:NBCUniversal:555", "id": "555", "url": "u"}]
made = fj.fetch_missing_text({"ats": "smartrecruiters", "id": "NBCUniversal3"}, sr,
                             {"smartrecruiters:NBCUniversal:555": {"excerpt": "saved"}}, 25)
assert made == 2 and len(calls) == 2, (made, calls)  # the role with a saved entry is not requested again
assert "Lead content finance planning" in sr[0]["_text"] and "10+ years" in sr[0]["_text"], sr[0]
assert sr[1]["_detail_error"].startswith("HTTP 404") and not sr[1].get("_text"), sr[1]
nf = [{"key": "netflix:Netflix:790", "id": 790, "url": "u"}]
assert fj.fetch_missing_text({"ats": "netflix", "name": "Netflix"}, nf, {}, 25) == 1
assert "12+ years of experience" in nf[0]["_text"], nf[0]
assert fj.fetch_missing_text({"ats": "greenhouse"}, [{"key": "g", "id": 1}], {}, 25) == 0  # text came with the list
calls.clear()
assert fj.fetch_missing_text({"ats": "netflix"}, [{"key": "a", "id": 790}, {"key": "b", "id": 790}], {}, 1) == 1
# Little time left for the company: no requests, and the read is not marked as cut short.
import time as _t
fj._BUDGET["deadline"], fj._BUDGET["hit"] = _t.time() + 5, False
assert fj.fetch_missing_text({"ats": "netflix"}, [{"key": "c", "id": 790}], {}, 25) == 0 and not fj._BUDGET["hit"]
# A budget stop during a lookup doesn't mark the read as cut short either.
fj._BUDGET["deadline"] = _t.time() + 60
def budget_http(url, body=None, **kw):
    fj._BUDGET["hit"] = True
    raise fj.BudgetExceeded("time budget used up")
fj.http = budget_http
d1 = [{"key": "d", "id": 790}]
assert fj.fetch_missing_text({"ats": "netflix"}, d1, {}, 25) == 1 and not fj._BUDGET["hit"] and d1[0]["_detail_error"]
fj._BUDGET["deadline"], fj._BUDGET["hit"] = None, False

# -- full run: details.json written for matches, kept for roles not read, trial roles left out
tmp = tempfile.mkdtemp()
fj.DATA, fj.REPORTS = os.path.join(tmp, "data"), os.path.join(tmp, "reports")
GH_BOARD = {"jobs": [{"id": 8244228003, "title": "Sr Director, Corporate Development", "content": GH_TEXT.replace("&", "&amp;"),
                      "location": {"name": "Remote - US"}, "absolute_url": "https://job-boards.greenhouse.io/engine/jobs/8244228003",
                      "first_published": "2026-12-29T10:00:00Z"}]}
SR_LIST = {"content": [{"id": "744000", "name": "Director, Content Finance Planning", "releasedDate": "2026-12-28T00:00:00Z",
                        "location": {"city": "Universal City", "region": "CA", "country": "us", "fullLocation": "Universal City, CALIFORNIA, United States"}}]}

def run_http(url, body=None, **kw):
    if "boards-api.greenhouse.io/v1/boards/engine/" in url: return GH_BOARD
    if "boards-api.greenhouse.io/v1/boards/trialco/" in url: return GH_BOARD
    if "api.smartrecruiters.com/v1/companies/NBCUniversal3/postings?" in url: return SR_LIST
    if "api.smartrecruiters.com/v1/companies/NBCUniversal3/postings/744000" in url: return SR_DETAIL
    raise AssertionError(url)

fj.http = run_http
wl = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "watchlist.json")))
wl["companies"] = [{"name": "Engine", "ats": "greenhouse", "id": "engine", "sector": "Tech"},
                   {"name": "NBCUniversal", "ats": "smartrecruiters", "id": "NBCUniversal3", "sector": "Media"},
                   {"name": "TrialCo", "ats": "greenhouse", "id": "trialco", "trial": True}]
wp = os.path.join(tmp, "wl.json"); json.dump(wl, open(wp, "w"))
new, closed, status = fj.run(wp)
assert {j["company"] for j in new} == {"Engine", "NBCUniversal"}, [(j["company"], j["title"]) for j in new]
det = json.load(open(os.path.join(fj.DATA, "details.json")))
eng = det["greenhouse:Engine:8244228003"]
assert eng["excerpt"].startswith("[Role]") and "reports to: Chief Financial Officer" in eng["flags"], eng
nbc = det["smartrecruiters:NBCUniversal:744000"]
assert "Lead content finance planning" in nbc["excerpt"] and "years: 10+" in nbc["flags"], nbc
assert not any(k.startswith("greenhouse:TrialCo") for k in det), list(det)
ev = [json.loads(l) for l in open(os.path.join(fj.DATA, "events.jsonl"))]
assert all("_text" not in e and "excerpt" not in e for e in ev)  # events stay small
# Second run: NBCU board fails; its entry stays. No new description request for Engine or NBCU.
def run_http2(url, body=None, **kw):
    if "boards-api.greenhouse.io/v1/boards/engine/" in url: return GH_BOARD
    if "boards-api.greenhouse.io/v1/boards/trialco/" in url: return GH_BOARD
    if "smartrecruiters" in url: raise RuntimeError("HTTP 503 for " + url)
    raise AssertionError(url)
fj.http = run_http2
fj.run(wp)
det2 = json.load(open(os.path.join(fj.DATA, "details.json")))
assert det2["smartrecruiters:NBCUniversal:744000"] == nbc and det2["greenhouse:Engine:8244228003"]["fetched"] == eng["fetched"], det2
shutil.rmtree(tmp)
print("ALL DETAILS TESTS PASSED")
