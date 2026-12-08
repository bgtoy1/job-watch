"""Offline tests for the career-site readers added 2026-11-13 and for trial mode.

The sample responses follow each site's expected format; the probe and the trial
runs confirm the real formats.
"""
import json, os, shutil, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fetch_jobs as fj

fj.pause = lambda *a: None
C = lambda **kw: dict({"name": "Co", "sector": "Tech"}, **kw)
T = ["strategy"]

AMAZON = {"hits": 2, "jobs": [
    {"id_icims": "301", "title": "Sr. Manager, Strategy, Prime Video", "normalized_location": "Culver City, California, USA",
     "job_path": "/en/jobs/301/sr-manager", "posted_date": "November 10, 2026",
     "preferred_qualifications": "Pay $166,400 - $287,700 per year"},
    {"id_icims": "302", "title": "Director, Business Operations", "location": "US, Virtual", "job_path": "/en/jobs/302/x",
     "posted_date": "November 9, 2026", "is_virtual": True}]}
EIGHTFOLD = {"count": 1, "positions": [{"id": 9, "name": "Director, Business Strategy", "locations": ["Redmond, Washington, United States"], "t_create": 1762900000}]}
GCS = {"operationResult": {"result": {"jobs": [{"jobId": "1888", "title": "Director, Strategy", "postingDate": "2026-11-11T00:00:00+00:00",
                                                 "properties": {"locations": ["United States, Multiple Locations, Multiple Locations"], "workSiteFlexibility": "Up to 100% work from home"}}]}}}
UBER = {"data": {"results": [{"id": 1501, "title": "Director, Strategy & Planning", "location": {"city": "San Francisco", "region": "California", "countryName": "United States"},
                              "allLocations": [{"city": "Los Angeles", "region": "California", "countryName": "United States"}],
                              "creationDate": "2026-11-05T12:00:00.000Z", "description": "Base salary $250,000 - $300,000"}]}}
ATL = [{"id": 2222, "title": "Principal, Strategy and Business Operations", "locations": ["Remote - United States"],
        "overview": "<p>US base pay $220,000 - $280,000</p>", "portalJobPost": {"updatedDate": "2026-11-08T00:00:00Z"}}]
GOOGLE_HTML = """<ul><li><div><h3 class="QJPWVe">Director, Strategy and Operations, YouTube</h3>
<span class="r0wTof">Los Angeles, CA, USA</span><a href="jobs/results/123456789012-director-strategy-and-operations-youtube?q=strategy">Learn more</a></div></li></ul>"""
META_HTML = '<script>{"data":{"job_search":[{"id":"1234567890123","title":"Strategy Director, Reality Labs","locations":["Burbank, CA","Remote, US"],"teams":[]}]}}</script>'
SF_RSS = """<rss><channel><item><title>Director, Strategic Planning (Los Angeles, CA, US, 90038)</title>
<link>https://careers.paramount.com/job/Los-Angeles-Director-CA-90038/1234567/?feedId=null&amp;utm_source=J2WRSS&amp;utm_medium=rss</link><pubDate>Tue, 11 Nov 2026 08:00:00 GMT</pubDate>
<description>&lt;p&gt;$190,000 - $240,000&lt;/p&gt;</description></item></channel></rss>"""
SF_HTML = """<table><tr class="data-row"><td><span class="jobTitle hidden-phone"><a href="/job/New-York-VP-Strategy/7654321/" class="jobTitle-link">VP, Strategy</a></span></td>
<td><span class="jobLocation">New York, NY, US</span></td><td><span class="jobDate">Nov 7, 2026</span></td></tr></table>"""
AVATURE = """<article><h3><a href="https://jobs.ea.com/en_US/careers/JobDetail/Director-Business-Strategy/212771" class="link">Director, Business Strategy</a></h3>
<div class="list-item-location">Redwood City, California, United States</div></article>"""
FOX = """<div class="job"><a href="/Search/JobDetail/R50028389/director-corporate-development-fox-corporation">Director, Corporate Development</a>
<span>Los Angeles, CA</span></div>"""
CLINCH = """<a href="/jobs/senior-director-corporate-strategy-united-states">Senior Director Corporate Strategy</a>
<a href="/jobs/search">See Open Roles</a>"""
GH_HTML = '<script>window.__remixContext = {"state":{"loaderData":{"routes/$url_token":{"jobPosts":{"data":[{"id":55,"title":"Director, Strategy & Operations","location":"Los Angeles, CA","absolute_url":"https://job-boards.greenhouse.io/whatnot/jobs/55","published_at":"2026-11-10T00:00:00-08:00"}],"page":1,"total_pages":1}}}}};</script>'
APPLE_HTML = '<script>window.__x={"searchResults":[{"positionId":"200555001","postingTitle":"Director, Services Strategy","postingDate":"Nov 10, 2026","locations":[{"name":"Culver City"}],"transformedPostingTitle":"director-services-strategy"},{"positionId":"200662148","postingTitle":"Business Process Analyst, WW Sales Business Transformation","postingDate":"Nov 13, 2026","locations":[],"transformedPostingTitle":"business-process-analyst"}]}</script>'
DF_API = {"maxCount": 2, "jobPostings": [
    {"jobPostingId": 6229, "jobReqId": 900, "jobTitle": "Director, Venue Operations Strategy",
     "postingLocations": [{"formattedAddress": "Inglewood, CA, US"}], "postingStartTimestampUTC": "2026-11-12T08:00:00Z",
     "jobPostingContent": "<p>Base pay $180,000 - $230,000</p>"},
    {"jobPostingId": 6230, "jobTitle": "Sr. Director, Finance", "postingLocations": [], "isVirtualLocation": True}]}
DF_HTML = '<script>self.__next_f.push([1,"{\\"jobPostingId\\":6231,\\"jobTitle\\":\\"Head of Strategy\\",\\"formattedAddress\\":\\"Dallas, TX, US\\"}"])</script>'
META_MODE = {"graphql": False}
META_SHELL = '<script>require("x",[["LSD",[],{"token":"TOK"},323]])</script><script src="https://static.xx.fbcdn.net/rsrc.php/v4/a.js"></script>'
META_JS = '__d("CareersJobSearchResultsDataQuery_facebookRelayOperation",[],(function(a,b,c,d,e,f){e.exports="24242424"}),null);'
META_GQL = {"data": {"job_search_with_featured_jobs": {"all_jobs": [
    {"id": "1073659205651442", "title": "Director, Product Management - Verification", "locations": ["Menlo Park, CA", "Remote, US"]}]}}}
APPLE_LI = ('<li data-core-accordion-item="" role="listitem"><h3><a class="link-inline t-intro" href="/en-us/details/200662148-0836/'
            'business-process-analyst-ww-sales-business-transformation?team=SLDEV">Business Process Analyst, WW Sales Business Transformation</a></h3>'
            '<span class="job-posted-date" id="search-job-posted-date-1">Nov 13, 2026</span><span class="a11y">Location</span>'
            '<span id="search-store-name-container-1">Culver City</span></li>')
PCSX = {"status": 200, "error": {}, "data": {"count": 2, "positions": [
    {"id": 1970393557007505, "name": "Director, Account Technology Strategy", "locations": ["United States, Illinois, Chicago"],
     "postedTs": 1790259038, "workLocationOption": "remote", "positionUrl": "/careers/job/1970393557007505"},
    {"id": 1970393557008757, "name": "Security Channel Strategy Lead", "locations": ["United States, Washington, Redmond"],
     "postedTs": 1791480875, "positionUrl": "/careers/job/1970393557008757"}]}}
ORACLE_PAGE = "<script>var CX_CONFIG = {siteNumber: 'CX_2001', siteCode: 'UberCareers'};</script>"
ORACLE = {"items": [{"TotalJobsCount": 1, "requisitionList": [
    {"Id": "303393", "Title": "Director, Strategy & Planning", "PrimaryLocation": "Los Angeles, CA, United States",
     "PostedDate": "2026-11-12", "secondaryLocations": [{"Name": "New York, NY, United States"}],
     "ShortDescriptionStr": "Base salary $230,000 - $280,000"}]}]}
PHENOM = {"refineSearch": {"status": 200, "totalHits": 1, "data": {"jobs": [
    {"jobId": "10164962", "title": "Director, Partnerships Strategic Planning", "location": "Burbank, CA, United States",
     "multi_location": ["Burbank, CA, United States", "Glendale, CA, United States"], "postedDate": "2026-11-10T00:00:00.000+0000",
     "jobSeqNo": "TWNTWDUS10164962EXTERNALENGLOBAL"}]}}}
GETRO_PAGE = ('<script id="__NEXT_DATA__" type="application/json">{"props":{"pageProps":{"network":{"id":"1234","name":"a16z"},'
              '"initialState":{"jobs":{"found":[{"id":555,"title":"Head of Strategy & Operations","slug":"head-of-strategy-operations",'
              '"organization":{"name":"Promise","slug":"promise-studios"},"locations":["Los Angeles, CA, USA"],"created_at":"2026-11-12T00:00:00Z"}]}}}}}</script>')
GETRO_API = {"results": {"count": 1, "jobs": [{"id": 777, "title": "Director, Business Operations", "url": "https://jobs.lever.co/luma/777",
             "organization": {"name": "Luma AI", "slug": "luma-ai"}, "locations": [{"name": "Remote, United States"}],
             "created_at": 1791500000, "compensation_amount_min_cents": 22000000, "compensation_amount_max_cents": 27000000,
             "compensation_period": "year"}]}}
GETRO_MODE = {"api": True}
PAYLOC = {"jobs": [{"jobId": 4304980, "title": "Director, Strategy", "jobLocation": {"city": "Burbank", "state": "CA"}, "publishedDate": "2026-11-01T00:00:00"}]}


def fake_http(url, body=None, **kw):
    if "api.ashbyhq.com/posting-api/job-board/" in url and ("moonvalley-ai" in url or "empty-board" in url):
        raise RuntimeError("HTTP 404 for " + url)  # API 404 -> board page
    if "amazon.jobs" in url: return AMAZON if "offset=0" in url else {"jobs": []}
    if "apply.careers.microsoft.com" in url: return EIGHTFOLD
    if "gcsservices" in url: return GCS
    if "atlassian.com/endpoint" in url: return ATL
    if "paylocity" in url: return PAYLOC
    raise AssertionError(url)


def fake_raw(url, body=None, headers=None, form=False, **kw):
    if "jobs.apple.com/api" in url: raise RuntimeError("HTTP 404 for " + url)  # force HTML fallback
    if "jobs.apple.com/en-us/search" in url: return 200, {}, APPLE_HTML + APPLE_LI
    if "uber.com/api" in url:
        assert headers["x-csrf-token"] == "x"
        return 200, {}, json.dumps(UBER) if body["page"] == 0 else json.dumps({"data": {"results": []}})
    if "google.com/about/careers" in url: return 200, {}, GOOGLE_HTML
    if "fbcdn.net/rsrc.php" in url: return 200, {}, META_JS
    if "/api/pcsx/search" in url: return 200, {}, json.dumps(PCSX)
    if "oraclecloud.com/hcmUI" in url: return 200, {}, ORACLE_PAGE
    if "oraclecloud.com/hcmRestApi" in url:
        if "siteNumber%3DCX_2001" in url or "siteNumber=CX_2001" in url: return 200, {}, json.dumps(ORACLE)
        raise RuntimeError("HTTP 400 for " + url)
    if "join.disneycareers.com/widgets" in url:
        assert body["keywords"] in T
        return 200, {}, json.dumps(PHENOM if body["from"] == 0 else {"refineSearch": {"data": {"jobs": []}}})
    if "metacareers.com" in url and META_MODE["graphql"]:
        if url.endswith("/jobsearch/"):
            return 200, {"Set-Cookie": "datr=abc; path=/"}, META_SHELL
        if url.endswith("/graphql"):
            assert body["lsd"] == "TOK" and body["doc_id"] == "24242424" and headers["X-FB-LSD"] == "TOK"
            assert json.loads(body["variables"])["search_input"]["q"] in T
            return 200, {}, "for (;;);" + json.dumps(META_GQL)
        if "/jobsearch/?q=" in url: return 200, {}, "<html>loading</html>"
        raise AssertionError(url)
    if "metacareers.com" in url: return 200, {}, META_HTML
    if "/services/rss/job" in url: return 200, {}, SF_RSS if "strategy" in url else "<rss></rss>"
    if "careers.paramount.com/search" in url: return 200, {}, SF_HTML
    if "jobs.ea.com" in url: return 200, {}, AVATURE
    if "foxcareers.com" in url: return 200, {}, FOX
    if "careers.godaddy" in url: return 200, {}, CLINCH
    if "job-boards.greenhouse.io" in url: return 200, {}, GH_HTML
    if "dayforcehcm.com/api/geo/cosm" in url: return 200, {}, json.dumps(DF_API if body["paginationStart"] == 0 else {"jobPostings": []})
    if "dayforcehcm.com/api/geo/" in url: raise RuntimeError("HTTP 404 for " + url)  # force fallbacks
    if "dayforcehcm.com/api/jobposting" in url: return 200, {}, "{}"
    if "dayforcehcm.com/en-US/other/" in url: return 200, {}, DF_HTML
    if "jobs.ashbyhq.com/moonvalley-ai" in url:
        return 200, {}, ('<script>window.__appData = {"organization":{"name":"Moonvalley"},"jobBoard":{"jobPostings":['
                         '{"id":"m1","title":"Head of Strategy","locationName":"Los Angeles","workplaceType":"Hybrid",'
                         '"publishedDate":"2026-11-15","compensationTierSummary":"$200K – $260K"}]}};</script>')
    if "jobs.ashbyhq.com/empty-board" in url:
        return 200, {}, '<script>window.__appData = {"organization":{"name":"E"},"jobBoard":{"jobPostings":[]}};</script>'
    if "jobs.a16z.com/api-boards/search-jobs" in url:
        assert body["board"] == {"id": "andreessen-horowitz", "isParent": True}, body
        if body["meta"].get("sequence"):
            return 200, {}, json.dumps({"jobs": [], "meta": {}})
        return 200, {}, json.dumps({"jobs": [
            {"jobId": "8022979", "title": "Senior Product Designer", "companyName": "Okta", "companySlug": "okta",
             "locations": ["San Francisco, CA, USA"], "remote": True, "timeStamp": "2026-11-16T00:00:00Z",
             "salary": {"minValue": 180000, "maxValue": 240000, "period": {"label": "Yearly", "value": "year"}}}],
            "meta": {"sequence": "abc"}})
    if "jobs.a16z.com/jobs?q=" in url: return 200, {}, GETRO_PAGE
    if "api.getro.com/api/v2/collections/1234/search/jobs" in url:
        if not GETRO_MODE["api"]: raise RuntimeError("HTTP 403 for " + url)
        assert body["query"] in T
        return 200, {}, json.dumps(GETRO_API if body["page"] == 0 else {"results": {"jobs": []}})
    raise AssertionError(url)


fj.http = fake_http
fj.http_raw = fake_raw

def one(fetch, c, terms=T):
    jobs = fetch(c, terms)
    assert jobs, fetch.__name__
    return jobs

a = one(fj.fetch_amazon, C())
assert a[0]["title"] == "Sr. Manager, Strategy, Prime Video" and a[0]["pay"] == "$166–288K" and a[0]["posted"] == "2026-11-10", a[0]
assert a[1]["location"].endswith("Remote") and a[1]["url"] == "https://www.amazon.jobs/en/jobs/302/x"
e = one(fj.fetch_eightfold, C(host="apply.careers.microsoft.com", domain="microsoft.com"))
assert e[0]["title"] == "Director, Business Strategy"
g = one(fj.fetch_microsoft_gcs, C())
assert g[0]["location"].endswith("; Remote") and g[0]["posted"] == "2026-11-11", g[0]
ap = one(fj.fetch_apple, C())
a0 = next(x for x in ap if x["id"] == "200555001")
assert a0["title"] == "Director, Services Strategy" and a0["location"] == "Culver City" and a0["posted"] == "2026-11-10", a0
dup = [x for x in ap if x["id"].split("-")[0] == "200662148"]  # list entry + embedded copy without location -> one role
assert len(dup) == 1 and dup[0]["location"] == "Culver City", dup
u = one(fj.fetch_uber, C())
assert "Los Angeles, California" in u[0]["location"] and u[0]["pay"] == "$250–300K", u[0]
at = one(fj.fetch_atlassian, C())
assert at[0]["pay"] == "$220–280K" and at[0]["location"] == "Remote - United States", at[0]
go = one(fj.fetch_google, C())
assert go[0]["title"] == "Director, Strategy and Operations, YouTube" and go[0]["location"] == "Los Angeles, CA, USA", go[0]
me = one(fj.fetch_meta, C())
assert me[0]["location"] == "Burbank, CA; Remote, US", me[0]
assert me[0]["url"] == "https://www.metacareers.com/profile/job_details/1234567890123/", me[0]
META_MODE["graphql"] = True  # search page has no embedded data -> GraphQL route
mg = one(fj.fetch_meta, C(offices=["Los Angeles, CA"]))
assert mg[0]["title"] == "Director, Product Management - Verification" and mg[0]["location"] == "Menlo Park, CA; Remote, US", mg
assert mg[0]["url"] == "https://www.metacareers.com/profile/job_details/1073659205651442/", mg[0]
META_MODE["graphql"] = False
sf = one(fj.fetch_successfactors, C(host="careers.paramount.com"))
assert sf[0]["title"] == "Director, Strategic Planning" and sf[0]["location"] == "Los Angeles, CA, US, 90038" and sf[0]["id"] == "1234567", sf[0]
assert sf[0]["url"] == "https://careers.paramount.com/job/Los-Angeles-Director-CA-90038/1234567/", sf[0]  # tracking params dropped
assert sf[0]["pay"] == "$190–240K" and sf[0]["posted"] == "2026-11-11", sf[0]
sf2 = one(fj.fetch_successfactors, C(host="careers.paramount.com"), ["planning"])  # RSS empty -> HTML
assert sf2[0]["title"] == "VP, Strategy" and sf2[0]["location"] == "New York, NY, US" and sf2[0]["posted"] == "2026-11-07", sf2[0]
# The RSS feed is a short recent slice; older roles still on the HTML search must be read too
# (an older Paramount posting was logged closed on 2026-11-17 this way).
assert {j["id"] for j in sf} == {"1234567", "7654321"}, sf
# SuccessFactors sites that prefix job links with a site name (Lionsgate, 2026-12-08: /Lionsgate/job/<title>/<id>/)
_real_text = fj.http_text
LG_ROW = ('<tr class="data-row"><td><span><a href="/Lionsgate/job/Santa-Monica-Director%2C-Strategic-Planning-CA-90404/1390310700/" '
          'class="jobTitle-link">Director, Strategic Planning</a></span></td><td><span class="jobLocation">Santa Monica, CA, US, 90404</span>'
          '<span class="jobDate">Dec 1, 2026</span></td></tr>')
fj.http_text = lambda url, *a, **k: "" if "/services/rss/" in url else (LG_ROW if "startrow=0" in url else "")
lg = fj.fetch_successfactors({"name": "Lionsgate", "ats": "successfactors", "host": "jobs.lionsgate.com"}, ["strategy"])
fj.http_text = _real_text
assert len(lg) == 1 and lg[0]["id"] == "1390310700" and lg[0]["title"] == "Director, Strategic Planning", lg
assert lg[0]["url"].startswith("https://jobs.lionsgate.com/Lionsgate/job/") and lg[0]["location"].startswith("Santa Monica"), lg[0]
# Ashby: posting API 404 -> board page (Moonvalley, 2026-11-18); an empty board is 0 jobs, not a failure
mv = one(fj.fetch_ashby, C(id="moonvalley-ai"))
assert mv[0]["title"] == "Head of Strategy" and mv[0]["url"] == "https://jobs.ashbyhq.com/moonvalley-ai/m1", mv[0]
assert mv[0]["pay"] == "$200–260K" and mv[0]["posted"] == "2026-11-15", mv[0]
assert fj.fetch_ashby(C(id="empty-board"), T) == []
# Consider portfolio board (jobs.a16z.com/jobs/okta/8022979--senior-product-designer)
cs = one(fj.fetch_consider, C(board="https://jobs.a16z.com", board_id="andreessen-horowitz"))
assert cs[0]["title"] == "Senior Product Designer (Okta)" and cs[0]["location"] == "San Francisco, CA, USA; Remote", cs[0]
assert cs[0]["url"] == "https://jobs.a16z.com/jobs/okta/8022979--senior-product-designer", cs[0]
assert cs[0]["pay"] == "$180–240K" and cs[0]["posted"] == "2026-11-16", cs[0]
av = one(fj.fetch_avature, C(base="https://jobs.ea.com/en_US/careers"))
assert av[0]["id"] == "212771" and "Redwood City" in av[0]["location"], av[0]
# Avature portals other than EA's /careers path (Intuit, 2026-12-08: /externalCareers/JobDetail/<slug>/<id>)
_rt = fj.http_raw
fj.http_raw = lambda url, *a, **k: (200, {}, '<a href="https://intuit.avature.net/externalCareers/JobDetail/Director-Strategy/12345" class="link">'
                                           'Director, Strategy</a><div class="list-item-location">Woodland Hills, CA</div>' if "jobOffset=0" in url else "")
it = one(fj.fetch_avature, C(base="https://intuit.avature.net/externalCareers"))
fj.http_raw = _rt
assert it[0]["id"] == "12345" and it[0]["location"] == "Woodland Hills, CA", it
fx = one(fj.fetch_foxcareers, C())
assert fx[0]["title"] == "Director, Corporate Development" and fx[0]["location"] == "Los Angeles, CA", fx[0]
cl = one(fj.fetch_clinch, C(host="careers.godaddy"))
assert len(cl) == 1 and cl[0]["location"] == "United States", cl
gh = one(fj.fetch_greenhouse_html, C(id="whatnot"))
assert gh[0]["title"] == "Director, Strategy & Operations" and gh[0]["posted"] == "2026-11-10", gh[0]
df = one(fj.fetch_dayforce, C(id="cosm", board="CANDIDATEPORTAL"))
assert len(df) == 2 and df[0]["id"] == "6229" and df[0]["location"] == "Inglewood, CA, US", df
assert df[0]["pay"] == "$180–230K" and df[0]["posted"] == "2026-11-12", df[0]
assert df[0]["url"] == "https://jobs.dayforcehcm.com/en-US/cosm/CANDIDATEPORTAL/jobs/6229" and df[1]["location"] == "Remote", df
df2 = one(fj.fetch_dayforce, C(id="other", board="CANDIDATEPORTAL"))  # APIs fail -> board page
assert df2[0]["title"] == "Head of Strategy" and df2[0]["location"] == "Dallas, TX, US", df2
assert any(x["id"] == "200662148-0836" and x["location"] == "Culver City" and x["posted"] == "2026-11-13" for x in ap), ap
pc = one(fj.fetch_eightfold_pcsx, C(host="apply.careers.microsoft.com", domain="microsoft.com"))
assert len(pc) == 2 and pc[0]["location"].endswith("; Remote") and pc[0]["url"] == "https://apply.careers.microsoft.com/careers/job/1970393557007505", pc
assert pc[1]["posted"].startswith("2026-"), pc[1]
orc = one(fj.fetch_oracle, C(host="iaziqy.fa.ocs.oraclecloud.com", site="UberCareers"))
assert orc[0]["id"] == "303393" and "New York" in orc[0]["location"] and orc[0]["pay"] == "$230–280K", orc
assert orc[0]["url"] == "https://iaziqy.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/UberCareers/job/303393", orc[0]
ph = one(fj.fetch_phenom, C(host="join.disneycareers.com", path="global/en"))
assert ph[0]["id"] == "10164962" and ph[0]["location"].startswith("Burbank, CA") and ph[0]["posted"] == "2026-11-10", ph
assert ph[0]["url"].startswith("https://join.disneycareers.com/global/en/job/10164962/"), ph[0]
import gzip as _gz, io as _io
class _R:
    def __init__(s, b, enc): s._b, s.headers = b, {"Content-Encoding": enc}
    def read(s): return s._b
assert fj._body(_R(_gz.compress(b'{"a":1}'), "gzip")) == b'{"a":1}' and fj._body(_R(b"x", "")) == b"x"
pl = one(fj.fetch_paylocity, C(id="abc"))
assert pl[0]["location"] == "Burbank, CA", pl[0]

# trial mode: roles reported in company_status, not logged as events
tmp = tempfile.mkdtemp()
fj.DATA, fj.REPORTS = os.path.join(tmp, "data"), os.path.join(tmp, "reports")
wl = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "watchlist.json")))
wl["companies"] = [{"name": "Amazon", "ats": "amazon", "trial": True},
                   {"name": "Atlassian", "ats": "atlassian"}]
wp = os.path.join(tmp, "wl.json"); json.dump(wl, open(wp, "w"))
new, closed, status = fj.run(wp)
assert status["Amazon"]["trial"] and status["Amazon"]["matches"] == 2, status["Amazon"]
assert all(j["company"] != "Amazon" for j in new)
assert [j["company"] for j in new] == ["Atlassian"]
rep = open(os.path.join(fj.REPORTS, "latest.md")).read()
assert "Trial readers" in rep and "Amazon: OK via amazon" in rep, rep
shutil.rmtree(tmp)
gt = one(fj.fetch_getro, C(board="https://jobs.a16z.com"))
assert gt[0]["title"] == "Director, Business Operations (Luma AI)" and gt[0]["pay"] == "$220–270K", gt[0]
assert gt[0]["location"] == "Remote, United States" and gt[0]["url"] == "https://jobs.lever.co/luma/777", gt[0]
GETRO_MODE["api"] = False  # API refused -> embedded page data
gp = one(fj.fetch_getro, C(board="https://jobs.a16z.com"))
assert gp[0]["title"] == "Head of Strategy & Operations (Promise)" and gp[0]["location"] == "Los Angeles, CA, USA", gp[0]
assert gp[0]["url"] == "https://jobs.a16z.com/companies/promise-studios/jobs/head-of-strategy-operations" and gp[0]["posted"] == "2026-11-12", gp[0]
print("ALL READER TESTS PASSED")
