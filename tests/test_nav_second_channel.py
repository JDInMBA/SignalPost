"""Nav serves the same advertisement over two hosts. One of them is often busy.

`arbeidsplassen.no` serves the page a reader opens and the search API; both
rate-limit hard, and they rate-limit together because they are one host. On a
fifty-company run the search host answered 429 while `pam-stilling-feed.nav.no`
served eighty-five consecutive pages, and fourteen companies were published as
"hiring source unavailable" with their advertisements in reach the whole time.

The feed's record is also the better evidence: the advertiser's organisation
number is a field in it, not a regex match on rendered markup.
"""
from __future__ import annotations

import json
from datetime import date, timedelta

from signalpost.http import Response
from signalpost.sources.nav_jobs import NavJobsClient, _last_open_day

TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJwdWJsaWMifQ.c2lnbmF0dXJl"


# Relative to today, so these stay open advertisements. A hardcoded closing date
# makes a test that passes until that date and fails after it, which is a false
# regression report rather than a regression.
OPEN_UNTIL = (date.today() + timedelta(days=30)).isoformat() + "T00:00:00+01:00"
PUBLISHED_ON = (date.today() - timedelta(days=20)).isoformat() + "T00:00:00+01:00"


def _entry(orgnr="998877665", status="ACTIVE", expires=OPEN_UNTIL,
           published=PUBLISHED_ON, **extra):
    content = {"employer": {"name": "EXAMPLE AVD BERGEN", "orgnr": orgnr,
                            "homepage": "https://example.no/"},
               "published": published, "expires": expires,
               "jobtitle": "Prosjektleder", "title": "Vi søker prosjektleder",
               "engagementtype": "Fast", "sector": "Privat",
               "workLocations": [{"municipal": "BERGEN", "county": "VESTLAND"}],
               "link": "https://arbeidsplassen.nav.no/stillinger/stilling/ad-1"}
    content.update(extra)
    return {"uuid": "ad-1", "status": status, "ad_content": content}


class _TwoHosts:
    """Serves the token and the feed entry; the advertisement page is refused."""

    def __init__(self, entry=None, *, page_status=429, page=""):
        self.entry = _entry() if entry is None else entry
        self.page_status = page_status
        self.page = page
        self.urls: list[str] = []
        self.requests = 0
        self.bytes_downloaded = 0

    def fetch(self, url, **kw):  # noqa: ANN001
        self.urls.append(url)
        if "publicToken" in url:
            return Response(url=url, status=200, body=TOKEN.encode(),
                            text=TOKEN, final_url=url)
        if "feedentry" in url:
            body = json.dumps(self.entry)
            return Response(url=url, status=200, body=body.encode(),
                            text=body, final_url=url)
        return Response(url=url, status=self.page_status, body=self.page.encode(),
                        text=self.page, final_url=url)


def test_a_refused_advertisement_page_is_read_from_the_feed_instead():
    http = _TwoHosts()
    ad, resp = NavJobsClient(http).verify_ad("ad-1")
    assert ad is not None, "429 on one host ended the question on both"
    assert ad["advertiser_organisation_number"] == "998877665"
    assert ad["verified_via"] == "change_feed"
    assert resp.ok
    # The citation still points at a page a reader can open.
    assert ad["url"] == "https://arbeidsplassen.nav.no/stillinger/stilling/ad-1"
    assert any("feedentry" in u for u in http.urls)


def test_the_advertisement_page_is_preferred_while_it_answers():
    """The page is the citation a reader checks, and the feed needs a token.
    The second channel is a fallback, not a replacement."""
    page = ('{"props":{"pageProps":{"ad":{"orgnr":\\"998877665\\",'
            '\\"jobtitle\\":\\"Prosjektleder\\",'
            '\\"published\\":\\"' + PUBLISHED_ON[:10] + '\\",'
            '\\"expires\\":\\"' + OPEN_UNTIL[:10] + '\\"}}}}')
    http = _TwoHosts(page_status=200, page=page)
    ad, _ = NavJobsClient(http).verify_ad("ad-1")
    assert ad is not None
    assert ad.get("verified_via") is None
    assert not any("feedentry" in u for u in http.urls)
    assert not any("publicToken" in u for u in http.urls)


def test_an_advertisement_the_feed_calls_closed_is_refused():
    """The feed states the status outright, so it is read rather than inferred."""
    http = _TwoHosts(_entry(status="INACTIVE"))
    ad, _ = NavJobsClient(http).verify_ad("ad-1")
    assert ad is None


def test_an_entry_with_no_advertiser_number_is_refused():
    """There is nothing to check such an advertisement against, and an unchecked
    advertisement is how a wrong-company fact gets published."""
    for broken in ({"name": "EXAMPLE AS"}, {"name": "X", "orgnr": "12345"},
                   {"name": "X", "orgnr": None}):
        http = _TwoHosts(_entry(employer=broken))
        assert NavJobsClient(http).verify_ad("ad-1")[0] is None


def test_a_rotated_token_is_refreshed_once_and_not_forever():
    calls = {"token": 0, "entry": 0}

    class _Rotating(_TwoHosts):
        def fetch(self, url, **kw):  # noqa: ANN001
            self.urls.append(url)
            if "publicToken" in url:
                calls["token"] += 1
                return Response(url=url, status=200, body=TOKEN.encode(),
                                text=TOKEN, final_url=url)
            if "feedentry" in url:
                calls["entry"] += 1
                if calls["entry"] == 1:
                    return Response(url=url, status=401, body=b"", text="",
                                    final_url=url)
                body = json.dumps(self.entry)
                return Response(url=url, status=200, body=body.encode(),
                                text=body, final_url=url)
            return Response(url=url, status=429, body=b"", text="", final_url=url)

    http = _Rotating()
    ad, _ = NavJobsClient(http).verify_ad("ad-1")
    assert ad is not None
    assert calls["token"] == 2 and calls["entry"] == 2


def test_the_token_is_fetched_once_for_a_run_not_once_per_advertisement():
    """A batch verifies hundreds of advertisements. A token fetch each time is
    hundreds of avoidable requests against a source that rate-limits."""
    http = _TwoHosts()
    client = NavJobsClient(http)
    for _ in range(4):
        client.verify_ad("ad-1")
    assert sum("publicToken" in u for u in http.urls) == 1


def test_a_midnight_expiry_is_the_day_before_it_stops_being_served():
    """The feed states when an advertisement comes off the service, not its last
    open day. Read as a calendar day, a position stays "open" for one day after
    it closes - on the one claim whose whole value is being current."""
    assert _last_open_day("2026-12-26T00:00:00+01:00") == "2026-12-25"
    assert _last_open_day("2027-01-01T00:00:00+01:00") == "2026-12-31"
    # A real time of day is already the last open day, and Nav's own page agrees.
    assert _last_open_day("2026-12-10T22:59:59+01:00") == "2026-12-10"
    assert _last_open_day("2026-12-10") == "2026-12-10"
    assert _last_open_day("") is None
    assert _last_open_day(None) is None


def test_a_closed_advertisement_found_through_the_feed_is_still_gated():
    """The fallback must not become a way around the expiry check."""
    http = _TwoHosts(_entry(expires="2024-03-01T00:00:00+01:00"))
    claims, _ = NavJobsClient(http, index={"998877665": ["ad-1"]}).collect(
        "998877665", "EXAMPLE AS")
    jobs = next(c for c in claims if c.field == "job_postings")
    assert jobs.value in (None, [], {}) or not jobs.value


# -- the page carries other companies' advertisements too --------------------

def _page_with_recommendations(subject_uuid: str, subject_org: str,
                               *, subject_first: bool) -> str:
    """Nav's advertisement page, which also embeds three recommended ads."""
    subject = ('{\\"uuid\\":\\"' + subject_uuid + '\\",'
               '\\"employer\\":{\\"orgnr\\":\\"' + subject_org + '\\",'
               '\\"name\\":\\"EXAMPLE AVD BERGEN\\",'
               '\\"homepage\\":\\"https://example.no/\\"},'
               '\\"jobtitle\\":\\"Prosjektleder\\",'
               '\\"published\\":\\"2026-11-01\\",'
               '\\"expires\\":\\"2027-01-20\\"}')
    others = ','.join(
        ('{\\"uuid\\":\\"other-' + str(i) + '\\",'
         '\\"employer\\":{\\"orgnr\\":\\"81003488' + str(i) + '\\",'
         '\\"name\\":\\"ANOTHER COMPANY ' + str(i) + '\\",'
         '\\"homepage\\":\\"https://another-company.no/\\"},'
         '\\"jobtitle\\":\\"Lagermedarbeider\\",'
         '\\"published\\":\\"2020-01-01\\",'
         '\\"expires\\":\\"2020-02-01\\"}') for i in (1, 2, 3))
    blocks = [subject, others] if subject_first else [others, subject]
    return '{\\"props\\":{\\"pageProps\\":{\\"ads\\":[' + ','.join(blocks) + ']}}}'


class _PageOnly:
    def __init__(self, page: str) -> None:
        self.page = page
        self.urls: list[str] = []
        self.requests = 0
        self.bytes_downloaded = 0

    def fetch(self, url, **kw):  # noqa: ANN001
        self.urls.append(url)
        return Response(url=url, status=200, body=self.page.encode(),
                        text=self.page, final_url=url)


def test_a_recommended_advertisement_is_never_read_as_the_one_asked_for():
    """The page embeds three other companies' advertisements, each with its own
    organisation number, title and dates. Read with a first-match search over
    the whole page, the fields are this advertisement's only while Nav happens
    to serve it before its recommendations. Nothing promises that order, and if
    it changes every hiring claim in a run names the wrong company."""
    for subject_first in (True, False):
        http = _PageOnly(_page_with_recommendations(
            "ad-1", "998877665", subject_first=subject_first))
        ad, _ = NavJobsClient(http).verify_ad("ad-1")
        assert ad is not None
        assert ad["advertiser_organisation_number"] == "998877665", (
            "read a recommended company's organisation number"
            f" (subject served first: {subject_first})")
        assert ad["title"] == "Prosjektleder"
        # A recommendation that closed in 2020 must not close this position.
        assert ad["expires"] == "2027-01-20"
        assert ad["employer_homepage"] == "https://example.no/"


def test_a_homepage_is_read_from_the_verified_advertiser_and_no_one_else():
    """The declared homepage becomes a website candidate for this company, so
    taking it from a recommended advertisement would point the website claim at
    a different company altogether."""
    http = _PageOnly(_page_with_recommendations(
        "ad-1", "998877665", subject_first=False))
    ad, _ = NavJobsClient(http).verify_ad("ad-1")
    assert ad["employer_homepage"] == "https://example.no/"
    assert "another-company.no" not in (ad["employer_homepage"] or "")


def test_a_declared_homepage_is_reported_for_the_website_stage():
    """It is reported only for an advertisement that proved to be this
    company's, because that is what makes the declaration attributable."""
    http = _TwoHosts()
    out: list[str] = []
    NavJobsClient(http, index={"998877665": ["ad-1"]}).collect(
        "998877665", "EXAMPLE AS", homepages_out=out)
    assert out == ["https://example.no"] or out == ["https://example.no/"], out


def test_no_homepage_is_reported_when_the_advertisement_is_another_company_s():
    """A rejected advertisement's declarations are not this company's facts."""
    http = _TwoHosts(_entry(orgnr="810034882"))
    out: list[str] = []
    NavJobsClient(http, index={"998877665": ["ad-1"]}).collect(
        "998877665", "EXAMPLE AS", homepages_out=out)
    assert out == []


# -- a refused extra search must not erase an answer we already have ---------

def test_a_refused_extra_search_does_not_erase_what_the_candidates_said():
    """The per-company search is supplementary: it runs only when the candidate
    lists produced no open advertisement. If candidates were read and every one
    had closed, that is an answer about this company. Reporting "the source
    refused" instead throws it away - two companies in the hiring ground truth
    are in the national list under their exact registered names, had their
    candidates read, and were still published as "source unavailable" because
    this search 429'd afterwards."""
    closed = _entry(expires="2024-03-01T00:00:00+01:00")

    class _SearchRefused(_TwoHosts):
        def fetch(self, url, **kw):  # noqa: ANN001
            if "api/search" in url:
                self.urls.append(url)
                return Response(url=url, status=429, body=b"", text="", final_url=url)
            return super().fetch(url, **kw)

    http = _SearchRefused(closed)
    claims, _ = NavJobsClient(http, index={"998877665": ["ad-1"]},
                              live_search_budget=1).collect(
        "998877665", "EXAMPLE AS",
        subunits=[{"organisation_number": "998877665", "name": "EXAMPLE AVD A"},
                  {"organisation_number": "810034882", "name": "EXAMPLE AVD B"},
                  {"organisation_number": "811691062", "name": "EXAMPLE AVD C"}])
    jobs = next(c for c in claims if c.field == "job_postings")
    assert str(jobs.availability) == "not_available", (
        f"a refused supplementary search overwrote a sound finding: {jobs.note}")
    # The limit is still reported, so the abstention is not overstated.
    assert "refused" in (jobs.note or "")


def test_a_refused_search_is_decisive_when_nothing_else_was_checked():
    """With no candidate to read, the search was the only channel, so its
    refusal is the honest answer."""

    class _AllRefused:
        requests = 0
        bytes_downloaded = 0

        def __init__(self) -> None:
            self.urls: list[str] = []

        def fetch(self, url, **kw):  # noqa: ANN001
            self.urls.append(url)
            return Response(url=url, status=429, body=b"", text="", final_url=url)

    claims, _ = NavJobsClient(_AllRefused(), live_search_budget=1).collect(
        "998877665", "EXAMPLE AS",
        subunits=[{"organisation_number": str(810034880 + i), "name": f"AVD {i}"}
                  for i in range(3)])
    jobs = next(c for c in claims if c.field == "job_postings")
    assert str(jobs.availability) == "blocked"


def test_a_refused_advertisement_read_is_still_decisive():
    """When the candidates themselves could not be read, we genuinely do not
    know, and that is a different fact from "checked and found nothing"."""

    class _AdsRefused:
        requests = 0
        bytes_downloaded = 0

        def __init__(self) -> None:
            self.urls: list[str] = []

        def fetch(self, url, **kw):  # noqa: ANN001
            self.urls.append(url)
            return Response(url=url, status=429, body=b"", text="", final_url=url)

    claims, _ = NavJobsClient(_AdsRefused(), index={"998877665": ["ad-1"]}).collect(
        "998877665", "EXAMPLE AS")
    jobs = next(c for c in claims if c.field == "job_postings")
    assert str(jobs.availability) == "blocked"


def test_the_feeds_list_status_is_not_trusted_as_the_live_status():
    """A list entry's `status` is the status at its last recorded change, not the
    status now: Temp-Team's advertisement was listed ACTIVE with a last change
    of 26 November while its own record already read INACTIVE with no expiry
    date at all. A candidate list is therefore only ever a candidate list."""
    http = _TwoHosts(_entry(status="INACTIVE", expires=None))
    ad, _ = NavJobsClient(http).verify_ad("ad-1")
    assert ad is None, "an advertisement the feed itself calls inactive was accepted"


def test_an_unbalanced_payload_cannot_stall_the_run():
    """The advertisement page is third-party input. Matching braces outward to
    find the subject advertisement is quadratic if the walk is unbounded, and
    50,000 stray opening braces stalled it for 94 seconds before it was capped.
    Giving up falls back to reading the whole page, as it did before."""
    import time

    from signalpost.sources.nav_jobs import _subject_ad

    for count in (1_000, 50_000, 200_000):
        hostile = "{" * count + 'x' * 500 + '\\"uuid\\":\\"ad-1\\"'
        started = time.perf_counter()
        _subject_ad(hostile, "ad-1")
        assert time.perf_counter() - started < 1.0, f"stalled on {count} braces"
