"""What the hiring family may say, and how much of the job market it looks at.

Two separate failures live here. One is coverage: the national list is larger
than a single query is allowed to return, so a straight walk sees part of it and
reports nothing for every company in the rest. The other is staleness: a
candidate list is a list of advertisements that *were* open, and an advertisement
that has closed is not an answer to "is this company hiring".
"""
from __future__ import annotations

import json
from datetime import date, timedelta

from signalpost.envelope import Availability
from signalpost.http import Response
from signalpost.sources.nav_jobs import (
    NavJobsClient, _facet_keys, _match_key,
)

PARENT = "810034882"


def _ad_page(org: str, *, published: str, expires: str) -> str:
    return ('{"props":{"pageProps":{"ad":{"orgnr":\\"' + org + '\\",'
            '\\"jobtitle\\":\\"Serviceelektriker\\",\\"published\\":\\"' + published + '\\",'
            '\\"expires\\":\\"' + expires + '\\",\\"municipal\\":\\"BERGEN\\"}}}}')


class _AdStub:
    """Serves one advertisement page for any advertisement id."""

    requests = 0
    bytes_downloaded = 0

    def __init__(self, page: str) -> None:
        self.page = page
        self.urls: list[str] = []

    def fetch(self, url, **kw):  # noqa: ANN001
        self.urls.append(url)
        return Response(url=url, status=200, body=self.page.encode(),
                        text=self.page, final_url=url)


def test_an_advertisement_that_has_closed_is_not_a_hiring_signal():
    """The shipped index ages; the advertisements in it close.

    A candidate index built five weeks ago nominates advertisements that have
    since expired. Publishing one as an open position states that a company is
    hiring when it is not, which is a wrong fact about that company and not a
    recall gain."""
    gone = (date.today() - timedelta(days=5)).isoformat()
    stub = _AdStub(_ad_page(PARENT, published="2026-01-05", expires=gone))
    client = NavJobsClient(stub, index={PARENT: ["ad-1"]})

    claims, evidence = client.collect(PARENT, "Example AS")
    jobs = next(c for c in claims if c.field == "job_postings")
    signal = next(c for c in claims if c.field == "hiring_signal")

    assert jobs.availability is Availability.NOT_AVAILABLE
    assert jobs.value is None
    assert "closed" in (jobs.note or "")
    assert signal.availability is Availability.NOT_AVAILABLE
    assert evidence == [], "a closed advertisement must not be cited as a finding"


def test_an_advertisement_still_open_today_is_published():
    """The same path, with a closing date that has not passed."""
    ahead = (date.today() + timedelta(days=10)).isoformat()
    stub = _AdStub(_ad_page(PARENT, published="2026-01-05", expires=ahead))
    client = NavJobsClient(stub, index={PARENT: ["ad-1"]})

    claims, evidence = client.collect(PARENT, "Example AS")
    jobs = next(c for c in claims if c.field == "job_postings")
    signal = next(c for c in claims if c.field == "hiring_signal")

    assert jobs.availability is Availability.AVAILABLE, jobs.note
    assert signal.value["open_advertisements"] == 1
    assert evidence


def test_an_advertisement_dated_in_the_future_is_not_published():
    ahead = (date.today() + timedelta(days=30)).isoformat()
    stub = _AdStub(_ad_page(PARENT, published=ahead, expires=ahead))
    client = NavJobsClient(stub, index={PARENT: ["ad-1"]})

    jobs = next(c for c in client.collect(PARENT, "Example AS")[0]
                if c.field == "job_postings")
    assert jobs.availability is Availability.NOT_AVAILABLE


# -- national coverage -------------------------------------------------------

COUNTIES = {"OSLO": 250, "VESTLAND": 120, "TROMS": 30}
NATIONAL = sum(COUNTIES.values())
# One global list of advertisement ids. The national query returns a window onto
# it; a county query returns that county's own contiguous part of it. The ids are
# the same either way, so collecting both and de-duplicating is what a complete
# walk looks like.
ALL_ADS = [f"{county}-{n}" for county, count in COUNTIES.items() for n in range(count)]


class _SearchStub:
    """A search backend with the one limit that shapes the walk: it refuses any
    request whose last result would fall past `window`."""

    requests = 0
    bytes_downloaded = 0

    def __init__(self, *, window: int) -> None:
        self.window = window
        self.calls: list[str] = []

    def fetch(self, url, **kw):  # noqa: ANN001
        self.calls.append(url)
        size = int(url.split("size=")[1].split("&")[0])
        offset = int(url.split("from=")[1].split("&")[0])
        county = next((c for c in COUNTIES if f"county={c}" in url), None)
        pool = [a for a in ALL_ADS if a.startswith(f"{county}-")] if county else ALL_ADS
        if offset + size > self.window:
            return Response(url=url, status=400, body=b"", text="", final_url=url)
        body = {
            "hits": {"total": {"value": len(pool)},
                     "hits": [{"_id": i, "_source": {"employer": {"name": f"EMPLOYER {i}"}}}
                              for i in pool[offset:offset + size]]},
            "aggregations": {"counties": {"nestedLocations": {"values": {"buckets": [
                {"key": k, "doc_count": v} for k, v in COUNTIES.items()]}}}},
        }
        text = json.dumps(body)
        return Response(url=url, status=200, body=text.encode(), text=text, final_url=url)


def test_the_counties_are_read_from_the_api_rather_than_hard_coded():
    body = {"aggregations": {"counties": {"nestedLocations": {"values": {"buckets": [
        {"key": "TROMS", "doc_count": 30}, {"key": "OSLO", "doc_count": 250},
        {"key": "EMPTY", "doc_count": 0}]}}}}}
    # Most populous first, and a county with no advertisements is not walked.
    assert _facet_keys(body, "counties") == ["OSLO", "TROMS"]
    assert _facet_keys({}, "counties") == []


def test_walking_county_by_county_reaches_the_whole_national_list():
    """Straight-through paging stops at the result window whatever the page
    size, so the national total is only reachable one county at a time."""
    # The real proportions: the window is smaller than the national total but
    # larger than any single county (10,000 against 12,412 nationally, with the
    # largest county near 2,100).
    stub = _SearchStub(window=300)
    client = NavJobsClient(stub)
    meta = client.build_run_snapshot(max_pages=60, page_size=50)

    assert meta["reported_total_active"] == NATIONAL
    assert meta["advertisements"] == NATIONAL, meta
    assert meta["complete"] is True
    assert meta["truncated_slices"] == []
    assert client.snapshot, "employer names must be indexed for the batch"


def test_a_slice_too_large_for_the_window_is_reported_not_silently_cut():
    """A county larger than the window cannot be enumerated. Saying so is what
    keeps the hiring family from reporting "no advertisements" for every company
    in the part that was never read."""
    stub = _SearchStub(window=100)          # OSLO holds 250
    client = NavJobsClient(stub)
    meta = client.build_run_snapshot(max_pages=60, page_size=50)

    assert "county OSLO" in meta["truncated_slices"]
    assert meta["complete"] is False
    assert meta["advertisements"] < NATIONAL


def test_the_live_search_runs_when_the_candidate_lists_produced_nothing():
    """Two bugs met here. The search used to require that no snapshot existed at
    all, so once one was built - however small a slice of the market it covered -
    no company reached it. It also required the company to have no candidates,
    which excluded exactly the companies it was needed for: a name-matched list
    of closed advertisements is a company whose open one is advertised under
    another name."""
    ahead = (date.today() + timedelta(days=10)).isoformat()
    page = _ad_page(PARENT, published="2026-01-05", expires=ahead)

    class _Stub(_AdStub):
        def fetch(self, url, **kw):  # noqa: ANN001
            self.urls.append(url)
            if "api/search" in url:
                body = json.dumps({"hits": {"total": {"value": 1}, "hits": [
                    {"_id": "ad-1", "_source": {"employer": {"name": "EXAMPLE AS"}}}]}})
                return Response(url=url, status=200, body=body.encode(),
                                text=body, final_url=url)
            return Response(url=url, status=200, body=self.page.encode(),
                            text=self.page, final_url=url)

    stub = _Stub(page)
    client = NavJobsClient(stub, index={}, live_search_budget=1)
    client.snapshot = {"someone else": ["other"]}
    client.snapshot_attempted = True
    client.snapshot_meta = {"complete": True}      # even a complete one

    workplaces = [{"organisation_number": f"81003488{n}", "name": f"EXAMPLE AVD {n}"}
                  for n in range(3)]
    jobs = next(c for c in client.collect(PARENT, "Example AS", subunits=workplaces)[0]
                if c.field == "job_postings")
    assert jobs.availability is Availability.AVAILABLE, jobs.note
    assert any("api/search" in u for u in stub.urls), "no live search was attempted"


def test_the_live_search_is_not_spent_on_a_company_with_nothing_to_find():
    """The budget is run-wide. A sole trader with no registered workplace and no
    candidate under any name is not a company whose advertisement was missed,
    and spending the budget there leaves nothing for the ones that were."""
    stub = _AdStub("{}")
    client = NavJobsClient(stub, index={}, live_search_budget=5)
    client.snapshot = {"someone else": ["other"]}
    client.snapshot_attempted = True
    client.snapshot_meta = {"complete": True}

    jobs = next(c for c in client.collect(PARENT, "Example AS")[0]
                if c.field == "job_postings")
    assert jobs.availability is Availability.NOT_AVAILABLE
    assert stub.urls == [], "nothing should have been fetched for this company"
    assert "per-company search was not spent" in (jobs.note or "")
    assert client._live_budget == 5, "the budget must be intact for another company"


# -- the bulk channel, when the website's own endpoint refuses ---------------

def test_a_refused_search_api_falls_back_to_the_documented_bulk_channel():
    """`stillinger/api/search` belongs to the website and answers 429 under a
    batch's load. Without a fallback, one refused opening request leaves the
    whole run with no view of the job market, and every company is reported as
    unresolved for hiring."""
    feed_page = {
        "items": [
            {"id": "ad-a", "_feed_entry": {"uuid": "ad-a", "status": "ACTIVE",
                                           "businessName": "EXAMPLE AS"}},
            {"id": "ad-b", "_feed_entry": {"uuid": "ad-b", "status": "INACTIVE",
                                           "businessName": "CLOSED AS"}},
        ],
        "next_url": None,
    }

    class _Stub:
        requests = 0
        bytes_downloaded = 0

        def __init__(self) -> None:
            self.urls: list[str] = []

        def fetch(self, url, **kw):  # noqa: ANN001
            self.urls.append(url)
            if "publicToken" in url:
                text = "Current public token:\neyJhbGciOiJIUzI1NiJ9.eyJhIjoxfQ.sig_abc"
                return Response(url=url, status=200, body=text.encode(),
                                text=text, final_url=url)
            if "api/v1/feed" in url:
                text = json.dumps(feed_page)
                return Response(url=url, status=200, body=text.encode(),
                                text=text, final_url=url)
            # The search API refuses.
            return Response(url=url, status=429, body=b"", text="", final_url=url,
                            error="rate limited")

    stub = _Stub()
    client = NavJobsClient(stub)
    meta = client.build_run_snapshot(max_pages=20, page_size=100)

    assert meta["search_api_blocked"] is True
    assert meta["blocked"] is False, "the run recovered, so it is not blocked"
    assert meta["fallback"]["source"] == "change_feed"
    assert meta["advertisements"] == 1
    assert meta["fallback"]["active_entries_seen"] == 1
    assert meta["fallback"]["inactive_entries_skipped"] == 1
    # The feed cannot show it covered the market, so it never claims to, and the
    # hiring family keeps its "absence cannot be concluded" wording.
    assert meta["complete"] is False
    # The key is the normalised employer name, legal form stripped.
    assert client.snapshot == {_match_key("EXAMPLE AS"): ["ad-a"]}


def test_the_bulk_channel_is_not_touched_when_the_search_api_answers():
    stub = _SearchStub(window=300)
    client = NavJobsClient(stub)
    meta = client.build_run_snapshot(max_pages=60, page_size=50)
    assert "fallback" not in meta
    assert not any("publicToken" in c for c in stub.calls)


def test_the_same_advertisements_are_chosen_however_the_snapshot_was_read():
    """`max_ads` truncates, so which advertisements get published depends on the
    order the candidates arrive in - and that order depends on whether the
    national list was read county by county or from the change feed. Left
    unsorted, a company with more advertisements than the cap publishes a
    different subset on each run, and every re-run reports a new job that is not
    new. A refresh has to be idempotent against an unchanged market."""
    ahead = (date.today() + timedelta(days=10)).isoformat()

    class _Stub:
        requests = 0
        bytes_downloaded = 0

        def fetch(self, url, **kw):  # noqa: ANN001
            uuid = url.rstrip("/").rsplit("/", 1)[-1]
            page = ('{"props":{"pageProps":{"ad":{"orgnr":\\"' + PARENT + '\\",'
                    '\\"jobtitle\\":\\"' + uuid + '\\",'
                    '\\"published\\":\\"2026-01-05\\",'
                    '\\"expires\\":\\"' + ahead + '\\"}}}}')
            return Response(url=url, status=200, body=page.encode(), text=page,
                            final_url=url)

    ads = [f"ad-{n:02d}" for n in range(20)]
    chosen = []
    for order in (ads, list(reversed(ads)), ads[7:] + ads[:7]):
        client = NavJobsClient(_Stub(), max_ads=5)
        client.snapshot = {_match_key("EXAMPLE AS"): list(order)}
        client.snapshot_attempted = True
        client.snapshot_meta = {"complete": True}
        jobs = next(c for c in client.collect(PARENT, "EXAMPLE AS")[0]
                    if c.field == "job_postings")
        chosen.append([j["title"] for j in jobs.value])

    assert chosen[0] == chosen[1] == chosen[2], chosen
    assert len(chosen[0]) == 5


def test_a_capped_count_is_published_as_a_floor_not_as_the_total():
    """A staffing agency can have two hundred advertisements open. Verifying all
    of them costs a run its runtime, so the ceiling is real - but publishing
    "5 open advertisements" for a company with two hundred is a wrong number,
    not a conservative one."""
    ahead = (date.today() + timedelta(days=10)).isoformat()
    page = _ad_page(PARENT, published="2026-01-05", expires=ahead)
    client = NavJobsClient(_AdStub(page), max_ads=5, max_candidates=10)
    client.snapshot = {_match_key("EXAMPLE AS"): [f"ad-{n:03d}" for n in range(200)]}
    client.snapshot_attempted = True
    client.snapshot_meta = {"complete": True}

    claims, _ = client.collect(PARENT, "EXAMPLE AS")
    jobs = next(c for c in claims if c.field == "job_postings")
    signal = next(c for c in claims if c.field == "hiring_signal")

    assert jobs.availability is Availability.AVAILABLE
    assert len(jobs.value) == 5
    assert signal.value["open_advertisements"] == 5
    assert signal.value["count_is_a_floor"] is True
    assert signal.value["candidates_not_checked"] == 195
    assert "lower bound" in (signal.note or "")


def test_an_uncapped_count_is_published_plainly():
    ahead = (date.today() + timedelta(days=10)).isoformat()
    client = NavJobsClient(_AdStub(_ad_page(PARENT, published="2026-01-05", expires=ahead)),
                           max_ads=5)
    client.snapshot = {_match_key("EXAMPLE AS"): ["ad-1", "ad-2"]}
    client.snapshot_attempted = True
    client.snapshot_meta = {"complete": True}

    signal = next(c for c in client.collect(PARENT, "EXAMPLE AS")[0]
                  if c.field == "hiring_signal")
    assert signal.value["open_advertisements"] == 2
    assert signal.value["count_is_a_floor"] is None
    assert signal.value["candidates_not_checked"] is None
    assert signal.note is None


def test_the_newest_candidates_are_checked_first():
    """A candidate list covers a window of time, and the oldest entries in it
    have mostly closed. Checked in id order, HELSE BERGEN HF spent 25 fetches on
    25 closed advertisements and was published as not hiring, in an hour when it
    was advertising. The date decides the order; the id only breaks ties."""
    ahead = (date.today() + timedelta(days=10)).isoformat()
    gone = (date.today() - timedelta(days=5)).isoformat()
    fetched: list[str] = []

    class _Stub:
        requests = 0
        bytes_downloaded = 0

        def fetch(self, url, **kw):  # noqa: ANN001
            uuid = url.rstrip("/").rsplit("/", 1)[-1]
            fetched.append(uuid)
            # Only the advertisement the snapshot saw most recently is open.
            expires = ahead if uuid == "ad-old-but-open" else gone
            page = ('{"props":{"pageProps":{"ad":{"orgnr":\\"' + PARENT + '\\",'
                    '\\"jobtitle\\":\\"' + uuid + '\\",'
                    '\\"published\\":\\"2026-01-05\\",'
                    '\\"expires\\":\\"' + expires + '\\"}}}}')
            return Response(url=url, status=200, body=page.encode(), text=page,
                            final_url=url)

    stale = [f"ad-zzz-{n:02d}" for n in range(12)]      # sort last by date, first by id
    client = NavJobsClient(_Stub(), max_ads=3, max_candidates=4)
    client.snapshot = {_match_key("EXAMPLE AS"): [*stale, "ad-old-but-open"]}
    client.recency = {u: "2026-10-01T00:00:00Z" for u in stale}
    client.recency["ad-old-but-open"] = "2026-11-28T00:00:00Z"
    client.snapshot_attempted = True
    client.snapshot_meta = {"complete": True}

    jobs = next(c for c in client.collect(PARENT, "EXAMPLE AS")[0]
                if c.field == "job_postings")
    assert fetched[0] == "ad-old-but-open", fetched[:4]
    assert jobs.availability is Availability.AVAILABLE, jobs.note
    assert [j["title"] for j in jobs.value] == ["ad-old-but-open"]


# -- the workplace list the hiring check depends on --------------------------

def test_every_registered_workplace_is_read_not_just_the_first_page():
    """The subunit endpoint caps a page at 100. Read as one page, OSLO
    UNIVERSITETSSYKEHUS HF returned exactly 100 of its 120 workplaces with no
    sign there were more - an understated location list, and a hiring miss,
    because Nav keys an advertisement on the workplace and a workplace missing
    from this list has its advertisement refused as another entity's."""
    from signalpost.sources.brreg import BrregClient, SUBUNITS_PAGE_SIZE

    total = 120

    class _Stub:
        requests = 0
        bytes_downloaded = 0

        def __init__(self) -> None:
            self.pages: list[int] = []

        def fetch(self, url, **kw):  # noqa: ANN001
            page = int(url.split("page=")[1].split("&")[0])
            self.pages.append(page)
            start = page * SUBUNITS_PAGE_SIZE
            rows = [{"organisasjonsnummer": f"{900000000 + n}", "navn": f"UNIT {n}"}
                    for n in range(start, min(start + SUBUNITS_PAGE_SIZE, total))]
            body = json.dumps({"_embedded": {"underenheter": rows},
                               "page": {"totalElements": total}})
            return Response(url=url, status=200, body=body.encode(), text=body,
                            final_url=url)

    stub = _Stub()
    claims, evidence = BrregClient(stub).subunits("993467049", "ev-sub")
    workplaces = claims[0]

    assert len(workplaces.value) == total
    assert stub.pages == [0, 1], stub.pages
    assert workplaces.note is None, "a complete list carries no caveat"
    # Every page read is cited, and each cited id resolves.
    assert len(evidence) == 2
    assert workplaces.evidence_ids == [e.id for e in evidence]


def test_a_workplace_list_that_stops_short_says_so():
    """Oslo kommune runs thousands. The agent reads five pages, and a list that
    stopped short must not read as the whole register."""
    from signalpost.sources.brreg import BrregClient, SUBUNITS_MAX_PAGES, SUBUNITS_PAGE_SIZE

    total = 5_000

    class _Stub:
        requests = 0
        bytes_downloaded = 0

        def fetch(self, url, **kw):  # noqa: ANN001
            page = int(url.split("page=")[1].split("&")[0])
            start = page * SUBUNITS_PAGE_SIZE
            rows = [{"organisasjonsnummer": f"{900000000 + n}", "navn": f"UNIT {n}"}
                    for n in range(start, start + SUBUNITS_PAGE_SIZE)]
            body = json.dumps({"_embedded": {"underenheter": rows},
                               "page": {"totalElements": total}})
            return Response(url=url, status=200, body=body.encode(), text=body,
                            final_url=url)

    workplaces = BrregClient(_Stub()).subunits("958935420", "ev-sub")[0][0]
    assert len(workplaces.value) == SUBUNITS_MAX_PAGES * SUBUNITS_PAGE_SIZE
    assert "of 5000 registered workplaces" in workplaces.note
    assert "more than this agent reads" in workplaces.note
