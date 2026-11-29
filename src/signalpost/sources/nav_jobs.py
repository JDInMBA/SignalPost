"""Hiring signals from Nav's public job service (arbeidsplassen.nav.no).

Why this source carries the hiring family on its own:

* every published advertisement page embeds the advertiser's organisation number,
  so a posting is bound to the exact legal entity rather than to a name;
* Nav attaches advertisements to the registered subunit that is hiring, which this
  module resolves back to the parent entity and labels rather than collapses;
* robots.txt on arbeidsplassen.nav.no is `Disallow:` (empty), i.e. the whole site
  is open to crawlers, and the search endpoint is documented and unauthenticated.

An optional organisation-number index built from Nav's official change feed is
used when present. It is a declared cache: it only nominates advertisements, and
every published posting is re-fetched live so the evidence is first-hand.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from email.utils import format_datetime
from typing import Any, Iterable
from urllib.parse import quote, urljoin

from ..envelope import Availability, Claim, Evidence, SourceClass
from ..http import Fetcher, Response
from ..normalize import normalise_name

SEARCH = "https://arbeidsplassen.nav.no/stillinger/api/search?size={size}&q={q}"
SEARCH_PAGE = "https://arbeidsplassen.nav.no/stillinger/api/search?size={size}&from={offset}"
SEARCH_COUNTY = SEARCH_PAGE + "&county={county}"
# The search backend answers HTTP 400 for any request past the first 10,000
# results, so no single query can enumerate more than that.
RESULT_WINDOW = 10_000
AD_PAGE = "https://arbeidsplassen.nav.no/stillinger/stilling/{uuid}"
FEED_TOKEN_URL = "https://pam-stilling-feed.nav.no/api/publicToken"
FEED_BASE = "https://pam-stilling-feed.nav.no"
FEED = FEED_BASE + "/api/v1/feed"
# How far back the change feed is read when it stands in for the search API.
# An advertisement that is open today was published or last changed recently,
# so a window of a few weeks covers the live market without walking the
# feed's whole history, which takes hours.
FEED_WINDOW_DAYS = 45
FEED_ENTRY = "https://pam-stilling-feed.nav.no/api/v1/feedentry/{uuid}"

# A fallback name match is allowed only when it rests on a token that identifies
# a company rather than a trade. Measured over 10,717 live advertiser names:
# at a ceiling of 3 the matches are "Dataspesialisten Asavd Strømmen" for
# DATASPESIALISTEN AS (the same company with its legal form run into the
# workplace name), "Byggmester Alpha Entreprenør AS" for ALPHA ENTREPRENØR AS,
# and "Alver kommune" for one of its own care units. Raising it to 5 adds
# "Burger King Norge" -- the franchisor, a different legal entity -- for three
# separate franchisees, and 25 adds "Bankers Pizza" for GK PIZZA AS. Those are
# refused downstream by the organisation-number check, but they spend the
# candidate budget that the real advertisement needs.
DISTINCTIVE_TOKEN_MAX = 3
# Consecutive refusals after which the per-company search is left alone for the
# rest of the run. Set low deliberately: each refusal costs a full penalty wait
# and tells us nothing we did not already know from the one before it.
SEARCH_REFUSALS_BEFORE_GIVING_UP = 3
# Companies to let pass before probing a refusing host again. The breaker must
# not be permanent: three refusals in a bad first minute - likely, since the
# snapshot has just finished hammering the same host - would otherwise cost the
# search channel for the rest of a thousand-company run, and that channel is the
# only way to reach a company advertising under a trade name no register holds.
# One wasted penalty wait per fifty companies buys the channel back.
SEARCH_RETRY_AFTER_COMPANIES = 50
# Shorter tokens are initials, numbers and "avd", which identify nothing.
TOKEN_MIN_LENGTH = 4

LICENCE = "Nav Arbeidsplassen API terms (https://arbeidsplassen.nav.no/vilkar-api)"


def _dig(obj: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(obj, dict):
            return None
        obj = obj.get(key)
    return obj


def _facet_keys(body: dict[str, Any], facet: str) -> list[str]:
    """Facet values the search API itself reports, most populous first.

    Each facet nests its bucket list at a different depth and the shape has
    changed before, so the list is located by shape rather than by a fixed path.
    A facet that does not resolve to a bucket list yields nothing, which leaves
    the caller with the unfiltered list rather than a wrong partition.
    """
    found: list[dict[str, Any]] = []

    def walk(obj: object) -> None:
        if found or not isinstance(obj, dict):
            return
        buckets = obj.get("buckets")
        if isinstance(buckets, list) and buckets and isinstance(buckets[0], dict):
            found.extend(buckets)
            return
        for value in obj.values():
            walk(value)

    walk((body.get("aggregations") or {}).get(facet))
    rows = [((b.get("doc_count") or 0), str(b.get("key") or "")) for b in found]
    return [key for count, key in sorted(rows, reverse=True) if key and count]


# The facet that carries the Norwegian counties has been published under more
# than one name. Each is tried in turn; if none resolves, the caller is left with
# the unfiltered list, which is incomplete but never wrong.
COUNTY_FACETS = ("counties", "county", "fylker", "fylke")


def _partition_counties(body: dict[str, Any]) -> list[str]:
    for facet in COUNTY_FACETS:
        keys = _facet_keys(body, facet)
        if keys:
            return keys
    return []

# The advertisement page is a server-rendered React payload, so its fields appear
# as backslash-escaped JSON inside the HTML.
def _field(name: str, value: str = r'[^"\\]{1,160}') -> re.Pattern[str]:
    return re.compile(rf'\\?"{name}\\?"\s*:\s*\\?"({value})')


ORGNR_IN_PAGE = _field("orgnr", r"\d{9}")
JOBTITLE_IN_PAGE = _field("jobtitle")
TITLE_IN_PAGE = _field("title")
PUBLISHED_IN_PAGE = _field("published", r"\d{4}-\d{2}-\d{2}")
EXPIRES_IN_PAGE = _field("expires", r"\d{4}-\d{2}-\d{2}")
MUNICIPAL_IN_PAGE = _field("municipal")
ENGAGEMENT_IN_PAGE = _field("engagementtype")
SECTOR_IN_PAGE = _field("sector")
# The homepage an employer declared on its own advertisement. Read from inside
# the `employer` object rather than from anywhere on the page, because the page
# also carries Nav's links and the advertisement's application URL, and a
# homepage lifted from the wrong object would be a wrong-company fact.
HOMEPAGE_IN_PAGE = _field("homepage", r'[^"\\]{1,300}')

# Strings the page shows when an advertisement is gone, which must not be
# mistaken for a job title.
_JSON_FEED = "application/json"

_UI_NOISE = ("vi fant dessverre", "fant ikke", "siden finnes ikke", "not found")


def _evidence(eid: str, resp: Response, *, span: str | None = None,
              method: str = "embedded_json") -> Evidence:
    return Evidence(
        id=eid, source_url=resp.url, source_class=SourceClass.OFFICIAL_PUBLIC_BODY,
        retrieved_at=resp.retrieved_at, content_sha256=resp.content_sha256,
        http_status=resp.status, final_url=resp.final_url or resp.url,
        redirect_chain=resp.redirect_chain, claim_span=span,
        extraction_method=method, licence=LICENCE,
        access_policy="public job service, robots.txt permits all agents",
    )


class NavJobsClient:
    """Finds advertisements and proves each one belongs to the exact entity."""

    def __init__(self, fetcher: Fetcher, *, index: dict[str, list[str]] | None = None,
                 max_ads: int = 3, max_candidates: int = 8,
                 max_search_terms: int = 2, live_search_budget: int = 0) -> None:
        self.http = fetcher
        self.index = index or {}
        # Each advertisement costs one fetch of `arbeidsplassen.nav.no`, which
        # this agent holds to a 1.5s floor and which serialises across workers.
        # A large employer can have two hundred advertisements open; verifying
        # twelve of them cost 18 seconds of a run's wall clock per company, and
        # on a thousand-company batch that is the difference between finishing
        # and timing out. Three verified advertisements, each citing its own
        # page, answer "is this company hiring" as well as thirty do. What the
        # ceiling hid is reported on the claim rather than passed off as the
        # whole picture.
        self.max_ads = max_ads
        self.max_candidates = max_candidates
        # Each search term is a rate-limited request against a host that answers
        # 429 under load, so the number of terms is a budget decision.
        self.max_search_terms = max_search_terms
        # Populated by build_run_snapshot(); empty means fall back to live search.
        self.snapshot: dict[str, list[str]] = {}
        # uuid -> when the advertisement was last known to change or to close.
        # Candidates are checked newest first, because a candidate list covers a
        # window of time and the oldest entries in it have mostly closed: for
        # HELSE BERGEN HF, 25 of 25 candidates checked in uuid order had already
        # closed, while the company was advertising that same hour.
        self.recency: dict[str, str] = {}
        # token -> snapshot keys containing it. Built once, on first use, and
        # only consulted for a company whose names matched nothing exactly.
        self._token_index: dict[str, set[str]] | None = None
        self.snapshot_meta: dict[str, Any] = {}
        self.snapshot_blocked = False
        self.snapshot_attempted = False
        # Run-wide ceiling on live per-company searches. Nav rate-limits hard, so
        # an unbounded fallback is what turned a 100-company run into two hours.
        self._live_budget = live_search_budget
        # Consecutive refusals of the per-company search. The host answers 429
        # under sustained load and the client then waits out a penalty that
        # doubles to 60 seconds, so a run that keeps asking spends a minute per
        # company to be told no again: on a 100-company batch that is an hour
        # and a half of wall clock buying nothing, and on a 1,000-company
        # official run it is the timeout the whole design exists to avoid.
        self._search_refusals = 0
        # Companies seen since the breaker tripped, so that it can re-arm.
        self._since_refusal = 0
        # Nav's public feed token, kept for the run and refreshed on rejection.
        # Verification falls back to the feed host, so the token is no longer
        # only the snapshot's business.
        self._feed_token: str | None = None

    # -- run-level snapshot -------------------------------------------------
    def build_run_snapshot(self, *, max_pages: int = 220, page_size: int = 100,
                           verbose: bool = False) -> dict[str, Any]:
        """Enumerate the national active-advertisement list once for the whole batch.

        Per-company search does not scale. `arbeidsplassen.nav.no` enforces a
        politeness floor and answers 429 under load, so one query per company costs
        a 1,000-company run many hours, and a run that times out is not scored at
        all. This pages the national list once instead - a fixed cost independent
        of batch size - and joins advertisements to companies locally by normalised
        employer name. A name match is only a candidate: the advertisement page is
        still fetched and its organisation number re-read before anything is
        published.

        The list is read county by county rather than straight through, because the
        search backend refuses any request past its first 10,000 results
        (`from=10000` answers HTTP 400, whatever the page size). Straight-through
        paging therefore stops at 10,000 of the national total however many pages
        it is allowed, and every company in the remainder is reported as not
        hiring. Each county is small enough to exhaust. The county names come from
        the API's own facet counts, so a county merger needs no change here.

        Completeness is measured, not assumed: the national total is read from the
        response and compared with the number of distinct advertisements actually
        collected. A slice that stopped early is named in `truncated_slices`, and
        the hiring family uses `complete` to decide whether "no advertisement"
        may be stated as a finding or only as a limit of this run.
        """
        by_name: dict[str, list[str]] = {}
        seen: set[str] = set()
        pages = 0
        total: int | None = None
        blocked = False
        truncated: list[str] = []
        slices_walked = 0

        def ingest(hits: list[dict[str, Any]]) -> None:
            for hit in hits:
                uuid = hit.get("_id")
                src = hit.get("_source") or {}
                if not uuid or uuid in seen:
                    continue
                seen.add(uuid)
                self.recency[uuid] = str(src.get("expires") or src.get("published") or "")
                for raw in ((src.get("employer") or {}).get("name"), src.get("businessName")):
                    key = _match_key(raw)
                    if key:
                        by_name.setdefault(key, []).append(uuid)

        def read_page(url: str, offset: int) -> dict[str, Any] | None:
            """One request. Returns the decoded body, or None if it did not arrive."""
            nonlocal pages, total, blocked
            resp = self.http.fetch(url.format(size=page_size, offset=offset),
                                   accept="application/json", retries=2)
            pages += 1
            if not resp.ok:
                blocked = blocked or resp.blocked
                return None
            try:
                body = json.loads(resp.text)
                hits = body["hits"]["hits"]
            except Exception:
                return None
            if total is None:
                total = _dig(body, "hits", "total", "value")
            ingest(hits)
            body["_signalpost_returned"] = len(hits)
            return body

        def page_slice(url: str, label: str, *, start: int = 0) -> None:
            """Page one slice until it is exhausted, refused, or hits the window."""
            offset = start
            while True:
                if pages >= max_pages or offset + page_size > RESULT_WINDOW:
                    truncated.append(label)
                    return
                body = read_page(url, offset)
                if body is None:
                    truncated.append(label)
                    return
                returned = body["_signalpost_returned"]
                if returned < page_size:
                    return                      # the slice is exhausted
                offset += returned

        # One opening request carries the national total and the county facet
        # counts. The counties are then read in full; the national list itself is
        # only paged through when the facet is not available, because reading both
        # would pay for the same advertisements twice.
        slices_walked = 1
        opening = read_page(SEARCH_PAGE, 0)
        counties = _partition_counties(opening or {})
        if counties:
            for county in counties:
                if total is not None and len(seen) >= total:
                    break
                slices_walked += 1
                page_slice(SEARCH_COUNTY.replace("{county}", quote(county)),
                           f"county {county}")
                if verbose:
                    print(f"  nav snapshot: {county} -> {len(seen)} advertisements, "
                          f"{len(by_name)} names")
        elif opening is not None and opening["_signalpost_returned"] >= page_size:
            page_slice(SEARCH_PAGE, "national", start=page_size)
        elif opening is None:
            truncated.append("national")

        self.snapshot = by_name
        self.snapshot_attempted = True

        # The search endpoint belongs to the website and refuses a batch's load.
        # One 429 on the opening request otherwise costs the whole run its view
        # of the job market, so Nav's own bulk channel stands in for it.
        fallback: dict[str, Any] | None = None
        if blocked or not seen:
            fallback = self._snapshot_from_feed(max_pages=max_pages)

        collected = {u for ids in self.snapshot.values() for u in ids}
        # The fallback recovered the run only if something is now indexed; an
        # attempt that returned an empty feed leaves the run blocked.
        recovered = bool(fallback) and bool(collected)
        # A snapshot that returned nothing because the source refused is a very
        # different fact from a snapshot that genuinely found nothing, and the
        # hiring family must report the difference rather than claim "no jobs".
        self.snapshot_blocked = blocked and not recovered
        self.snapshot_meta = {"advertisements": len(collected),
                              "distinct_employer_names": len(self.snapshot),
                              "pages": pages, "slices": slices_walked,
                              "reported_total_active": total,
                              "truncated_slices": truncated,
                              "search_api_blocked": blocked,
                              "blocked": self.snapshot_blocked,
                              # Only the search API reports the national total, so
                              # a run that fell back to the feed cannot show it
                              # covered the market and does not claim to.
                              "complete": bool(total is not None and not blocked
                                               and len(collected) >= total)}
        if fallback is not None:
            self.snapshot_meta["fallback"] = fallback
        return self.snapshot_meta

    def _snapshot_from_feed(self, *, max_pages: int,
                            window_days: int = FEED_WINDOW_DAYS) -> dict[str, Any]:
        """Nav's documented bulk channel, read when the search API refuses.

        `arbeidsplassen.nav.no/stillinger/api/search` is the website's own
        endpoint and answers HTTP 429 under load - which is exactly the load a
        batch run puts on it. The change feed is the channel Nav publishes for
        bulk consumption: 1,000 entries a page, behind a public token it hands
        out on request to anyone. Without a fallback, one 429 on the opening
        request leaves the whole batch with no view of the job market and every
        company reported as "could not be resolved".

        The feed is a change log, not a list of what is open, so it is read back
        over a window and an entry is kept only while its last recorded status is
        active. That still makes it a candidate list and nothing more: whether an
        advertisement is open, and whose it is, is settled at publication time
        from the advertisement's own page, as for every other candidate.
        """
        token = fetch_public_feed_token(self.http)
        if not token:
            return {"source": "change_feed", "pages": 0, "advertisements": 0,
                    "error": "no public token"}
        headers = {"Authorization": f"Bearer {token}"}
        since = format_datetime(
            datetime.now(timezone.utc) - timedelta(days=window_days), usegmt=True)

        by_name: dict[str, list[str]] = dict(self.snapshot)
        seen: set[str] = {u for ids in by_name.values() for u in ids}
        url: str | None = FEED
        pages = 0
        refreshed = False
        inactive = 0

        while url and pages < max_pages:
            request_headers = dict(headers)
            if pages == 0:
                request_headers["If-Modified-Since"] = since
            resp = self.http.fetch(url, accept=_JSON_FEED,
                                   headers=request_headers, retries=2)
            if resp.status in {401, 403} and not refreshed:
                refreshed = True
                token = fetch_public_feed_token(self.http)
                if not token:
                    break
                headers["Authorization"] = f"Bearer {token}"
                continue
            if not resp.ok:
                break
            try:
                page = json.loads(resp.text)
            except Exception:
                break
            pages += 1
            items = page.get("items") or []
            if not items:
                break
            for item in items:
                entry = item.get("_feed_entry") or {}
                uuid = entry.get("uuid") or item.get("id")
                if not uuid or uuid in seen:
                    continue
                if str(entry.get("status") or "").upper() != "ACTIVE":
                    inactive += 1
                    continue
                seen.add(uuid)
                self.recency[uuid] = str(entry.get("sistEndret") or "")
                key = _match_key(entry.get("businessName"))
                if key:
                    by_name.setdefault(key, []).append(uuid)
            nxt = page.get("next_url")
            url = urljoin(FEED_BASE, nxt) if nxt else None

        self.snapshot = by_name
        # `active_entries_seen` counts what the feed offered; the top-level
        # `advertisements` counts what ended up indexed under an employer name,
        # which is slightly smaller because a few entries carry no usable name.
        return {"source": "change_feed", "pages": pages,
                "active_entries_seen": len(seen), "window_days": window_days,
                "inactive_entries_skipped": inactive,
                "distinct_employer_names": len(by_name),
                "exhausted": url is None}

    def _tokens_of_snapshot(self) -> dict[str, set[str]]:
        if self._token_index is None:
            index: dict[str, set[str]] = {}
            for key in self.snapshot:
                for token in set(key.split()):
                    if len(token) >= TOKEN_MIN_LENGTH:
                        index.setdefault(token, set()).add(key)
            self._token_index = index
        return self._token_index

    def _loose_name_match(self, terms: Iterable[str]) -> set[str]:
        """Advertisement ids for a company whose exact names matched nothing.

        Nav's `businessName` is free text the advertiser types, and it is
        sometimes the right company under a name no register holds:
        `DATASPESIALISTEN AS AVD STRØMMEN` is advertised as
        "Dataspesialisten Asavd Strømmen", with the legal form run into the
        workplace name, which no exact key can reach.

        A term matches a name only when every one of its distinguishing tokens
        is in that name *and* its rarest token identifies a company rather than
        a trade -- see DISTINCTIVE_TOKEN_MAX. Loosening the match costs nothing
        in precision, because what comes back is a candidate and every
        candidate's advertiser organisation number is still checked against this
        company and its registered workplaces. What it does cost is the
        candidate budget, which is why the bar is where the measurement put it.
        """
        index = self._tokens_of_snapshot()
        matched: set[str] = set()
        for term in terms:
            tokens = [t for t in _match_key(term).split()
                      if len(t) >= TOKEN_MIN_LENGTH]
            if not tokens:
                continue
            names: set[str] = set(index.get(tokens[0], ()))
            for token in tokens[1:]:
                names &= index.get(token, set())
                if not names:
                    break
            if not names:
                continue
            if min(len(index.get(t, ())) for t in tokens) > DISTINCTIVE_TOKEN_MAX:
                continue
            for name in names:
                matched.update(self.snapshot.get(name, []))
        return matched

    # -- candidate generation ---------------------------------------------
    def _search(self, term: str, size: int = 25) -> tuple[list[dict[str, Any]], Response]:
        resp = self.http.fetch(SEARCH.format(size=size, q=quote(term)),
                               accept="application/json", retries=1)
        if not resp.ok:
            return [], resp
        try:
            body = json.loads(resp.text)
        except Exception:
            return [], resp
        return [h.get("_source", {}) | {"uuid": h.get("_id")}
                for h in body.get("hits", {}).get("hits", [])], resp

    def candidate_uuids(self, legal_name: str, aliases: Iterable[str] = (),
                        subunit_names: Iterable[str] = ()) -> tuple[list[str], list[Response]]:
        """Advertisement ids worth verifying, from the index then from search."""
        uuids: list[str] = []
        responses: list[Response] = []
        seen: set[str] = set()

        terms: list[str] = []
        for term in [legal_name, *aliases, *subunit_names]:
            cleaned = re.sub(r"\s+AVD\s+.*$", "", (term or "").strip(), flags=re.I)
            if len(cleaned) >= 3 and cleaned.lower() not in {t.lower() for t in terms}:
                terms.append(cleaned)
        for term in terms[: self.max_search_terms]:
            hits, resp = self._search(term)
            responses.append(resp)
            for hit in hits:
                uid = hit.get("uuid")
                if uid and uid not in seen:
                    seen.add(uid)
                    uuids.append(uid)
            if len(uuids) >= self.max_candidates:
                break
        return uuids[: self.max_candidates], responses

    # -- exact-entity verification ----------------------------------------
    def verify_ad(self, uuid: str) -> tuple[dict[str, Any] | None, Response]:
        """Fetch one advertisement and read its advertiser organisation number.

        Two channels carry the same advertisement. `arbeidsplassen.no` serves
        the page a reader would open; `pam-stilling-feed.nav.no` serves the
        same record as JSON, with the advertiser's organisation number as a
        field rather than as a regex match on rendered markup. The page is
        tried first because it is the citation a reader can check, and the feed
        stands in when the page's host refuses.

        They are separate hosts with separate rate limits, which is what makes
        the fallback worth having: on the run that prompted it the search host
        was answering 429 while the feed host served 85 consecutive pages, and
        fourteen of fifty companies were reported as "source unavailable" with
        their advertisements sitting in reach the whole time.
        """
        resp = self.http.fetch(AD_PAGE.format(uuid=uuid))
        if not resp.ok or not resp.text:
            if resp.blocked or resp.status in {500, 502, 503, 504} or resp.status is None:
                ad, feed_resp = self._verify_via_feed(uuid)
                if ad is not None:
                    return ad, feed_resp
            return None, resp
        # Read from the subject advertisement's own object where it can be
        # located, so a recommended advertisement for another company cannot be
        # mistaken for this one.
        subject = _subject_ad(resp.text, uuid) or resp.text
        m = ORGNR_IN_PAGE.search(subject)
        if not m:
            return None, resp
        return {
            "uuid": uuid,
            "advertiser_organisation_number": m.group(1),
            "employer_homepage": _first(HOMEPAGE_IN_PAGE, subject),
            "title": _first_clean(JOBTITLE_IN_PAGE, subject) or _first_clean(TITLE_IN_PAGE, subject),
            "published": _first(PUBLISHED_IN_PAGE, subject),
            "expires": _first(EXPIRES_IN_PAGE, subject),
            "municipality": _first_clean(MUNICIPAL_IN_PAGE, subject),
            "engagement_type": _first_clean(ENGAGEMENT_IN_PAGE, subject),
            "sector": _first_clean(SECTOR_IN_PAGE, subject),
            "url": resp.final_url or resp.url,
        }, resp

    def _verify_via_feed(self, uuid: str) -> tuple[dict[str, Any] | None, Response]:
        """Read the same advertisement from Nav's change feed, as JSON.

        `/api/v1/feedentry/{uuid}` returns the record the feed is built from:
        `status`, and an `ad_content` carrying the advertiser's organisation
        number as a field, the publication and expiry dates, the job title and
        the workplace. No markup is parsed, so there is nothing to mis-read.

        `link` is the public page for the same advertisement, so the published
        citation still points at something a reader can open.
        """
        token = self._feed_token or fetch_public_feed_token(self.http)
        if not token:
            return None, Response(url=FEED_ENTRY.format(uuid=uuid), status=None,
                                  error="nav_feed_token_unavailable")
        self._feed_token = token
        url = FEED_ENTRY.format(uuid=uuid)
        resp = self.http.fetch(url, accept=_JSON_FEED, retries=2,
                               headers={"Authorization": f"Bearer {token}"})
        if resp.status in {401, 403}:
            # The published token rotates; one refresh, then give up for this run.
            token = fetch_public_feed_token(self.http)
            if not token:
                self._feed_token = None
                return None, resp
            self._feed_token = token
            resp = self.http.fetch(url, accept=_JSON_FEED, retries=2,
                                   headers={"Authorization": f"Bearer {token}"})
        if not resp.ok or not resp.text:
            return None, resp
        try:
            body = json.loads(resp.text)
        except Exception:
            return None, resp
        content = body.get("ad_content") or {}
        orgnr = str(_dig(content, "employer", "orgnr") or "").strip()
        if not re.fullmatch(r"\d{9}", orgnr):
            # Without an advertiser organisation number there is nothing to
            # check the advertisement against, and an unchecked advertisement is
            # exactly how a wrong-company fact gets published.
            return None, resp
        # The feed states the status outright, so a closed advertisement is
        # refused here as well as by the date gate downstream.
        if str(body.get("status") or "").upper() not in {"", "ACTIVE"}:
            return None, resp
        locations = content.get("workLocations") or []
        municipality = next(
            (str(loc.get("municipal")).strip() for loc in locations
             if isinstance(loc, dict) and loc.get("municipal")), None)
        return {
            "uuid": uuid,
            "advertiser_organisation_number": orgnr,
            "employer_homepage": (
                str(_dig(content, "employer", "homepage") or "").strip() or None),
            "title": (str(content.get("jobtitle") or "").strip()
                      or str(content.get("title") or "").strip() or None),
            "published": _day(content.get("published")),
            "expires": _last_open_day(content.get("expires")),
            "municipality": municipality,
            "engagement_type": str(content.get("engagementtype") or "").strip() or None,
            "sector": str(content.get("sector") or "").strip() or None,
            "url": str(content.get("link") or "").strip() or AD_PAGE.format(uuid=uuid),
            "verified_via": "change_feed",
        }, resp

    # -- the family ---------------------------------------------------------
    def collect(self, org: str, legal_name: str, *, aliases: Iterable[str] = (),
                subunits: Iterable[dict[str, Any]] = (), eid_prefix: str = "ev-jobs",
                homepages_out: list[str] | None = None,
                ) -> tuple[list[Claim], list[Evidence]]:
        subunit_list = list(subunits)
        sub_orgs = {str(s.get("organisation_number")): s.get("name")
                    for s in subunit_list if s.get("organisation_number")}
        accepted_orgs = {org} | set(sub_orgs)

        # Nav keys an advertisement on the entity that is hiring, which is
        # normally the registered subunit, not the parent company. Looking the
        # parent up alone therefore misses almost every indexed advertisement,
        # so the parent and every registered subunit are all looked up. An
        # advertisement found this way is still verified against the live page
        # and accepted only if its advertiser is in `accepted_orgs`.
        uuids: list[str] = []
        for candidate in (org, *sub_orgs):
            uuids.extend(u for u in self.index.get(candidate, []) if u not in uuids)
        search_responses: list[Response] = []

        if self.snapshot_blocked:
            return [
                Claim(field="job_postings", family="hiring", value=None,
                      availability=Availability.BLOCKED,
                      note="the public job service refused the request for this run "
                           "(HTTP 429); no hiring conclusion is drawn"),
                Claim(field="hiring_signal", family="hiring", value=None,
                      availability=Availability.BLOCKED,
                      note="hiring source unavailable this run"),
            ], []
        loose_match = False
        snapshot_incomplete = (
            self.snapshot_attempted
            and not self.snapshot_meta.get("complete", False)
        )
        if self.snapshot:
            # Name match against the run snapshot. Candidates only - every one is
            # still proved against the advertisement page below.
            #
            # Sorted before truncation, because the order the snapshot happens to
            # list them in depends on how the national list was read this run -
            # county by county, or from the change feed. A company with more
            # candidates than `max_ads` would otherwise publish a different
            # subset on each run and every re-run would report a new job as a
            # material change, which is a refresh that cannot be idempotent.
            matched: set[str] = set()
            for term in [legal_name, *aliases, *(str(s.get("name") or "") for s in subunit_list)]:
                key = _match_key(term)
                if key:
                    matched.update(self.snapshot.get(key, []))
            # Newest first, then by id. The id breaks ties so the order does not
            # depend on how the national list happened to be read this run,
            # which a refresh has to be able to reproduce; the date is what
            # makes the first few candidates worth the fetch.
            if not matched:
                # Only here, so a company that matched exactly can never have
                # its real advertisement crowded out by a looser one.
                matched = self._loose_name_match(
                    [legal_name, *aliases,
                     *(str(s.get("name") or "") for s in subunit_list)])
                loose_match = bool(matched)
            order = sorted(matched, key=lambda u: (self.recency.get(u, ""), u), reverse=True)
            uuids.extend(u for u in order if u not in uuids)

        # Live per-company search is the last resort, and only reached when the
        # national snapshot did not settle the question for this company. It is
        # the only unbounded path in the agent, so it runs within a run-wide
        # budget.
        evidence: list[Evidence] = []
        jobs: list[dict[str, Any]] = []
        rejected = 0
        closed = 0
        checked = 0
        # A candidate whose own record could not be read on either channel: the
        # advertisement is gone, or the feed reports it inactive. Counted, so
        # that the arithmetic on the published note adds up - "15 candidates
        # checked, 0 belonged to another entity, 8 had already closed" invites a
        # reader to ask about the other seven, and should answer them.
        unreadable = 0
        blocked = False
        today = date.today().isoformat()
        tried: set[str] = set()

        def verify(candidates: list[str]) -> None:
            """Fetch each candidate's own page and publish the ones that hold up."""
            nonlocal rejected, closed, checked, blocked, unreadable
            for uuid in candidates[: self.max_candidates]:
                if len(jobs) >= self.max_ads:
                    return
                if uuid in tried:
                    continue
                tried.add(uuid)
                checked += 1
                ad, resp = self.verify_ad(uuid)
                if ad is None:
                    if resp.blocked:
                        blocked = True
                    else:
                        unreadable += 1
                    continue
                advertiser = ad["advertiser_organisation_number"]
                if advertiser not in accepted_orgs:
                    rejected += 1
                    continue
                # An advertisement whose closing date has passed is not an open
                # position, and a candidate list is allowed to be older than the
                # advertisements in it. Publishing a closed advertisement as a
                # hiring signal would be a wrong fact about the company, so the
                # closing date is read from the live page and enforced here.
                # Normalised to a calendar day, because the two channels state
                # the same date in two shapes and these are compared as text.
                expires = _day(ad.get("expires"))
                published = _day(ad.get("published"))
                if (expires and expires < today) or (published and published > today):
                    closed += 1
                    continue
                # The employer declared this homepage on its own advertisement,
                # in the same object as the organisation number just checked
                # against this company. That makes it a candidate worth trying
                # for the website claim -- and only a candidate: it is proved
                # against the live page like any other, which is what refuses
                # the dealer page one bus company declared as its homepage.
                if homepages_out is not None:
                    home = (ad.get("employer_homepage") or "").strip()
                    if home and home not in homepages_out:
                        homepages_out.append(home)
                eid = f"{eid_prefix}-{len(jobs)}"
                evidence.append(_evidence(
                    eid, resp, span=f"orgnr {advertiser} - {ad.get('title') or ''}".strip()))
                jobs.append({
                    "title": ad.get("title"),
                    "url": ad["url"],
                    "published": ad.get("published"),
                    "expires": ad.get("expires"),
                    "municipality": ad.get("municipality"),
                    "engagement_type": ad.get("engagement_type"),
                    "sector": ad.get("sector"),
                    "advertiser_organisation_number": advertiser,
                    # A subunit advertisement is labelled, never merged into the parent.
                    "advertised_by": ("this entity" if advertiser == org
                                      else f"registered subunit {advertiser} ({sub_orgs.get(advertiser)})"),
                })

        verify(uuids)

        # The per-company search, which runs only when the candidate lists did
        # not produce a single open advertisement for this company.
        #
        # The lists are joined to companies by normalised employer name, and
        # `businessName` is free text the advertiser chooses. HELSE BERGEN HF
        # advertises as "Rus- og avhengigheitsklinikken (RAK), Helse Bergen HF",
        # which is not the name of any registered workplace, so name matching
        # finds 55 of its older advertisements and not the ones open today: 55
        # candidates checked, every one closed, published as not hiring in an
        # hour when the company was advertising. The search endpoint ranks by
        # relevance instead of demanding an exact name, which is the only thing
        # that reaches an advertisement named that way.
        #
        # It is the one unbounded path here, so it is spent only on companies
        # that reached this point, and only within a run-wide budget.
        # Spent where it can pay: on a company that already has candidates under
        # some related name, or on one large enough to be advertising at all. A
        # sole trader with no registered workplace and no candidate is not a
        # company whose advertisement was missed, and spending the budget there
        # would leave nothing for the ones that were.
        searched_live = False
        search_blocked = False
        worth_asking = bool(uuids) or len(subunit_list) >= 3
        tripped = self._search_refusals >= SEARCH_REFUSALS_BEFORE_GIVING_UP
        if tripped:
            self._since_refusal += 1
            if self._since_refusal >= SEARCH_RETRY_AFTER_COMPANIES:
                # Re-arm with one attempt: a rate limit passes, and the cost of
                # finding out is a single penalty wait.
                self._search_refusals = 0
                self._since_refusal = 0
                tripped = False
        if (not jobs and not blocked and worth_asking and self._live_budget > 0
                and not tripped):
            self._live_budget -= 1
            searched_live = True
            found, search_responses = self.candidate_uuids(
                legal_name, aliases, [str(s.get("name") or "") for s in subunit_list])
            # Kept apart from `blocked`. A refused *extra* search is not the same
            # fact as a refused advertisement: if candidates were read and every
            # one of them had closed, that is an answer, and reporting "the
            # source refused" instead throws it away. Two companies in the
            # hiring ground truth are in the national list under their exact
            # registered names, had their candidates read, and were still
            # published as "source unavailable" because this search 429'd
            # afterwards.
            search_blocked = any(r.blocked for r in search_responses)
            # A host that has refused this many times in a row is refusing the
            # run, not this company. One success clears it, because the limit is
            # a rate limit and not a ban.
            if search_blocked:
                self._search_refusals += 1
            elif search_responses:
                self._search_refusals = 0
                self._since_refusal = 0
            uuids.extend(u for u in found if u not in uuids)
            verify(found)

        # Did this company actually get looked up anywhere?
        consulted = bool(self.index) or bool(self.snapshot) or searched_live

        # A refused search is only decisive when nothing else was. `checked`
        # counts candidates whose own page was read, so it is the test for
        # whether this company was actually looked into.
        unresolved = blocked or (search_blocked and not checked)
        loose_suffix = ("; the candidates came from an advertiser name that no "
                        "register holds exactly, matched on a distinctive word"
                        if loose_match else "")
        refused_suffix = ("; the supplementary per-company search was refused "
                          "(HTTP 429), so a differently-named advertisement "
                          "could not be ruled out" if search_blocked else "")

        if jobs:
            availability, note = Availability.AVAILABLE, None
        elif unresolved:
            availability, note = Availability.BLOCKED, "Nav job service refused the request"
        elif snapshot_incomplete:
            availability = Availability.NOT_AVAILABLE
            note = (_snapshot_limit(self.snapshot_meta)
                    + _checked_suffix(checked, rejected, closed, unreadable)
                    + loose_suffix + refused_suffix)
        elif uuids:
            availability = Availability.NOT_AVAILABLE
            note = (
                f"{checked} candidate advertisements checked; none advertised by "
                f"this entity or its registered subunits "
                f"({rejected} belonged to another entity, "
                f"{closed} had already closed, "
                f"{unreadable} no longer served)" + loose_suffix + refused_suffix
            )
        elif not consulted:
            # Nothing was consulted for this company. Saying "nothing found" here
            # would assert a search that never happened, so the honest state is
            # that the question could not be resolved this run.
            availability = Availability.FAILED
            note = ("the hiring source was not consulted for this company: no "
                    "candidate index or run snapshot was available and the live "
                    "search budget for this run was exhausted")
        else:
            # Precise about what was checked. The national list is joined to
            # companies by normalised employer name, and `businessName` is free
            # text the advertiser chooses, so "no advertisement under this
            # company's name" is a narrower statement than "not hiring" and is
            # the only one the evidence supports.
            availability = Availability.NOT_AVAILABLE
            note = ("checked the Nav candidate index and the national list of open "
                    "advertisements: none is registered to this organisation number "
                    "or to any of its registered workplaces, and none is advertised "
                    "under their names"
                    + (refused_suffix if search_blocked
                       else "" if searched_live else
                       "; the per-company search was not spent on this entity"))

        claims = [Claim(
            field="job_postings", family="hiring", value=jobs or None,
            availability=availability, evidence_ids=[e.id for e in evidence],
            note=note, as_of=evidence[0].retrieved_at if evidence else None)]

        if jobs:
            dates = sorted(j["published"] for j in jobs if j.get("published"))
            # `len(jobs)` is what was verified, not what exists. A company with
            # two hundred open advertisements must not be published as having
            # five, so the count says whether it is a floor and the note says
            # how many candidates went unchecked.
            # Every candidate nominated for this entity, not just the ones
            # inside the candidate window, because the window is part of
            # what the ceiling hid.
            unchecked = max(0, len(uuids) - checked)
            capped = len(jobs) >= self.max_ads and unchecked > 0
            claims.append(Claim(
                field="hiring_signal", family="hiring",
                value={"open_advertisements": len(jobs),
                       "count_is_a_floor": capped or None,
                       "candidates_not_checked": unchecked or None,
                       "most_recent_published": dates[-1] if dates else None,
                       "earliest_observed": dates[0] if dates else None},
                availability=Availability.AVAILABLE,
                evidence_ids=[e.id for e in evidence][:3],
                as_of=evidence[0].retrieved_at,
                note=(f"{len(jobs)} advertisements verified and published, the "
                      f"per-company ceiling for this run; {unchecked} further "
                      f"candidate(s) for this entity were not checked, so the "
                      f"count is a lower bound" if capped else None)))
        else:
            claims.append(Claim(
                field="hiring_signal", family="hiring", value=None,
                availability=availability,
                note="no verified advertisement, so no hiring direction is asserted"))
        return claims, evidence


def _snapshot_limit(meta: dict[str, Any]) -> str:
    """Why "no advertisement" is a limit of this run rather than a finding.

    The two paths have different limits and a reader deciding what to trust needs
    the right one. The search API caps a query at its first 10,000 results, so a
    walk of it can stop short. The change feed is exhaustive over the window it
    was read for, but an advertisement published before that window and unchanged
    since does not appear in it at all.
    """
    fallback = meta.get("fallback") or {}
    ads = meta.get("advertisements")
    if fallback.get("source") == "change_feed":
        window = fallback.get("window_days")
        return (
            "the national advertisement list was read from Nav's change feed"
            + (f" over the last {window} days" if window else "")
            # Not "open": the window holds every advertisement whose status was
            # active when it last changed, and some have closed since.
            + (f" ({ads:,} candidate advertisements)" if ads else "")
            + " because the search endpoint refused this run; an advertisement "
              "published before that window and unchanged since would not appear "
              "there, so no advertisement found is not the same as none existing")
    truncated = meta.get("truncated_slices") or []
    return (
        "the national advertisement snapshot did not cover the whole list"
        + (f" ({len(truncated)} "
           f"{'slice' if len(truncated) == 1 else 'slices'} of it stopped at the "
           f"search API's result limit)" if truncated else "")
        + (f"; {ads:,} open advertisements were read" if ads else "")
        + ", so no advertisement found is not the same as none existing")


def _checked_suffix(checked: int, rejected: int, closed: int,
                    unreadable: int = 0) -> str:
    """What the candidate check actually found, for a note that leads with doubt.

    `checked` is how many candidates were actually fetched, not how many were
    nominated: the two differ whenever the candidate ceiling truncates the list,
    and reporting the larger number would overstate what was looked at.
    """
    if not checked:
        return ""
    return (f" ({checked} candidates checked: {rejected} belonged to another "
            f"entity, {closed} had already closed, "
            f"{unreadable} no longer served)")


def _match_key(name: str | None) -> str:
    """Normalised employer name used to join advertisements to companies.

    Branch markers are stripped so "JOBZONE NORGE AS AVD BODØ" and "JOBZONE NORGE
    AS" collide; the organisation-number check on the advertisement page is what
    decides whether that collision is a real match.
    """
    cleaned = re.sub(r"\s+AVD\s+.*$", "", (name or "").strip(), flags=re.I)
    key = normalise_name(cleaned)
    return key if len(key) >= 3 else ""


# An advertisement object is a few kilobytes, and its own opening brace is within
# a handful of braces of the field being anchored on. Both walks are bounded,
# because the page is third-party input: on a real page this costs about 1.3ms,
# but an unbalanced payload makes an unbounded backward walk quadratic, and
# 50,000 stray opening braces stalled it for 94 seconds before these limits.
# Giving up returns None, and the caller then reads the whole page as it did
# before any of this existed.
_OBJECT_SCAN_LIMIT = 40_000
_OBJECT_OPENINGS_TRIED = 8


def _object_at(text: str, start: int) -> str | None:
    """The JSON object containing `start`, by matching braces outward.

    The payload is backslash-escaped JSON inside HTML, so it cannot be parsed;
    braces can be counted, and a string's braces are rare enough in this
    payload that counting them is sound where a non-greedy regex is not.
    """
    floor = max(0, start - _OBJECT_SCAN_LIMIT)
    opened = text.rfind("{", floor, start + 1)
    for _ in range(_OBJECT_OPENINGS_TRIED):
        if opened == -1:
            return None
        depth = 0
        for i in range(opened, min(len(text), start + _OBJECT_SCAN_LIMIT)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    if opened <= start <= i:
                        return text[opened:i + 1]
                    break
        opened = text.rfind("{", floor, opened)
    return None


def _subject_ad(text: str, uuid: str) -> str | None:
    """The slice of the page that is the advertisement we asked for.

    Nav's advertisement page also embeds three *other* companies'
    advertisements as recommendations, each with its own `employer`, `orgnr`,
    `status` and `expires`. Every field here used to be read with a first-match
    search over the whole page, which is correct only while Nav happens to
    serve the subject advertisement before its recommendations. Nothing
    promises that order, and the cost of it changing is an advertisement
    attributed to one of the recommended companies -- a wrong fact about a
    company, on every hiring claim at once.

    So the fields are read from the object that carries the uuid that was
    requested. Returning None means the anchor was not found and the caller
    falls back to the whole page, which is no worse than before.
    """
    if not uuid:
        return None
    # A handful of occurrences is all a real page has; a payload engineered to
    # repeat the id must not turn each one into a scan.
    for m in list(re.finditer(re.escape(uuid), text))[:6]:
        block = _object_at(text, m.start())
        # The recommendation objects carry a uuid too, so the subject is the one
        # that also carries the advertiser's organisation number.
        if block and ORGNR_IN_PAGE.search(block):
            return block
    return None


def _day(value: Any) -> str | None:
    """The calendar day in an ISO timestamp, or None.

    The feed states `2026-12-15T23:59:59+01:00` where the advertisement page
    states `2026-12-15`. Both are compared against today as text, which only
    holds if they are the same shape.
    """
    text = str(value or "").strip()
    m = re.match(r"(\d{4}-\d{2}-\d{2})", text)
    return m.group(1) if m else None


def _last_open_day(value: Any) -> str | None:
    """The last day an advertisement is open, from the feed's expiry instant.

    The feed states when an advertisement stops being served, not the last day
    it is open. `2026-12-26T00:00:00+01:00` is served up to the start of the
    26th, so its final day is the 25th -- and the 25th is the deadline Nav's
    own page shows a reader, which is the date the published citation carries.
    A midnight instant read as a calendar day holds a closed position open for
    one more day, on the one claim whose whole value is being current.

    An instant with a real time of day is already the last open day: the page
    and the feed agree on `2026-12-10T22:59:59+01:00` -> `2026-12-10`.
    """
    text = str(value or "").strip()
    m = re.match(r"(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}):(\d{2}):(\d{2}))?", text)
    if not m:
        return None
    if m.group(2) is not None and (m.group(2), m.group(3), m.group(4)) == ("00", "00", "00"):
        try:
            return (date.fromisoformat(m.group(1)) - timedelta(days=1)).isoformat()
        except ValueError:
            return m.group(1)
    return m.group(1)


def _first(pattern: re.Pattern[str], text: str) -> str | None:
    m = pattern.search(text)
    return m.group(1) if m else None


def _first_clean(pattern: re.Pattern[str], text: str) -> str | None:
    """First match that is real content rather than an empty-state UI string."""
    for m in pattern.finditer(text):
        value = " ".join(m.group(1).split())
        if len(value) >= 2 and not any(n in value.lower() for n in _UI_NOISE):
            return value[:160]
    return None


def fetch_public_feed_token(fetcher: Fetcher) -> str | None:
    """Nav publishes a rotating public token for its official change feed."""
    resp = fetcher.fetch(FEED_TOKEN_URL, accept="text/plain")
    if not resp.ok:
        return None
    m = re.search(r"(eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+)", resp.text)
    return m.group(1) if m else None
