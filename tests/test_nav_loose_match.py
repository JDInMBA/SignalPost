"""Nav's advertiser name is free text, and sometimes no register holds it.

`DATASPESIALISTEN AS AVD STRØMMEN` advertises as "Dataspesialisten Asavd
Strømmen" - the legal form run into the workplace name - which no exact key can
reach. A looser match costs nothing in precision, because what it produces is a
candidate and every candidate's advertiser organisation number is still checked
against the company and its registered workplaces. What it costs is the
candidate budget, so it has to stay narrow.
"""
from __future__ import annotations

from signalpost.http import Response
from signalpost.sources.nav_jobs import (
    DISTINCTIVE_TOKEN_MAX, NavJobsClient, _match_key,
)


class _Silent:
    requests = 0
    bytes_downloaded = 0

    def fetch(self, url, **kw):  # noqa: ANN001
        return Response(url=url, status=404, body=b"", text="", final_url=url)


def _client(names: dict[str, list[str]]) -> NavJobsClient:
    client = NavJobsClient(_Silent())
    client.snapshot = {_match_key(name): ids for name, ids in names.items()}
    return client


def test_a_legal_form_run_into_the_workplace_name_is_still_found():
    client = _client({"Dataspesialisten Asavd Strømmen": ["ad-1"]})
    assert client._loose_name_match(["DATASPESIALISTEN AS AVD STRØMMEN"]) == {"ad-1"}
    assert client._loose_name_match(["DATASPESIALISTEN AS"]) == {"ad-1"}


def test_a_trade_word_is_not_a_company_name():
    """GK PIZZA AS is not Bankers Pizza, and three unrelated franchisees are not
    Burger King Norge. Each would be refused by the organisation-number check,
    after spending the budget the real advertisement needs."""
    pizzas = {f"Pizza Hjemme {i}0": [f"ad-{i}"]
              for i in range(DISTINCTIVE_TOKEN_MAX + 2)}
    pizzas["Bankers Pizza"] = ["ad-bankers"]
    client = _client(pizzas)
    assert client._loose_name_match(["GK PIZZA AS"]) == set()


def test_every_distinguishing_word_has_to_be_present():
    """A match on one word out of three is not a name match."""
    client = _client({"Alpha Bygg AS": ["ad-1"]})
    assert client._loose_name_match(["ALPHA ENTREPRENØR AS"]) == set()
    client = _client({"Byggmester Alpha Entreprenør AS": ["ad-1"]})
    assert client._loose_name_match(["ALPHA ENTREPRENØR AS"]) == {"ad-1"}


def test_initials_and_numbers_identify_nothing():
    """`AVD`, branch numbers and two-letter words are not distinguishing."""
    client = _client({"Kiwi 123 Storo": ["ad-1"]})
    assert client._loose_name_match(["AS AVD 123"]) == set()


def test_the_loose_match_is_skipped_when_a_name_matched_exactly():
    """A company whose advertisement is found under its own name must never have
    it crowded out of the candidate budget by a looser one."""
    client = _client({"EXAMPLE AS": ["ad-exact"],
                      "Example Industries Holding": ["ad-loose"]})
    claims, _ = client.collect("998877665", "EXAMPLE AS")
    jobs = next(c for c in claims if c.field == "job_postings")
    # Nothing publishes (the stub serves 404s), but the note records what was
    # tried, and it is the exact candidate alone.
    assert "1 candidate" in (jobs.note or ""), jobs.note
    assert "distinctive word" not in (jobs.note or "")


def test_a_loose_match_is_declared_on_the_claim():
    """A negative after only a loose match is a weaker statement than a negative
    after the company's own name was checked, and says so."""
    client = _client({"Dataspesialisten Asavd Strømmen": ["ad-1"]})
    claims, _ = client.collect("998877665", "DATASPESIALISTEN AS")
    jobs = next(c for c in claims if c.field == "job_postings")
    assert "distinctive word" in (jobs.note or ""), jobs.note


def test_the_token_index_is_built_once_for_a_run():
    client = _client({"Dataspesialisten Asavd Strømmen": ["ad-1"]})
    first = client._tokens_of_snapshot()
    assert client._tokens_of_snapshot() is first


# -- the note's arithmetic has to add up ------------------------------------

def test_the_candidate_count_accounts_for_every_candidate():
    """A note reading "15 candidates checked, 0 belonged to another entity,
    8 had already closed" invites a reader to ask about the other seven. Those
    are candidates whose own record no longer exists on either channel, and the
    note now says so rather than leaving them unexplained."""
    from signalpost.envelope import Availability

    client = NavJobsClient(_Silent(), index={"998877665": ["gone-1", "gone-2"]})
    claims, _ = client.collect("998877665", "EXAMPLE AS")
    jobs = next(c for c in claims if c.field == "job_postings")
    assert jobs.availability is Availability.NOT_AVAILABLE
    assert "2 candidate advertisements checked" in (jobs.note or ""), jobs.note
    assert "2 no longer served" in (jobs.note or ""), jobs.note


def test_the_count_is_what_was_fetched_not_what_was_nominated():
    """The candidate ceiling truncates the list; reporting the nominated figure
    would claim more was looked at than was."""
    many = [f"ad-{i}" for i in range(40)]
    client = NavJobsClient(_Silent(), index={"998877665": many}, max_candidates=5)
    claims, _ = client.collect("998877665", "EXAMPLE AS")
    jobs = next(c for c in claims if c.field == "job_postings")
    assert "5 candidate advertisements checked" in (jobs.note or ""), jobs.note
    assert "40 candidate" not in (jobs.note or "")


# -- a host that is refusing the run is not asked once per company -----------

class _AlwaysRefuses:
    requests = 0
    bytes_downloaded = 0

    def __init__(self) -> None:
        self.searches = 0

    def fetch(self, url, **kw):  # noqa: ANN001
        from signalpost.http import Response
        if "api/search" in url:
            self.searches += 1
        return Response(url=url, status=429, body=b"", text="", final_url=url)


def _ask(client, n: int) -> None:
    subs = [{"organisation_number": str(810034880 + i), "name": f"AVD {i}"}
            for i in range(3)]
    for i in range(n):
        client.collect(str(998877660 + i), f"COMPANY {i} AS", subunits=subs)


def test_a_refusing_search_host_is_left_alone_for_the_rest_of_the_run():
    """Nav answers 429 under sustained load and the client then waits out a
    penalty that doubles to 60 seconds. Asking once per company spends a minute
    each to be told no again - an hour and a half of wall clock on a
    hundred-company batch, and on a thousand-company official run the timeout
    this whole design exists to avoid. The refusals say nothing new after the
    first few."""
    from signalpost.sources.nav_jobs import SEARCH_REFUSALS_BEFORE_GIVING_UP

    http = _AlwaysRefuses()
    client = NavJobsClient(http, live_search_budget=100)
    _ask(client, 40)
    assert http.searches <= SEARCH_REFUSALS_BEFORE_GIVING_UP * 2, (
        f"kept asking a refusing host: {http.searches} searches over 40 companies")


def test_one_success_clears_the_count_because_it_is_a_rate_limit():
    """It is a rate limit, not a ban: a host that answers again is available
    again, and a run must not write off the channel for good."""
    from signalpost.http import Response

    class _RefusesThenAnswers(_AlwaysRefuses):
        def fetch(self, url, **kw):  # noqa: ANN001
            if "api/search" in url:
                self.searches += 1
                if self.searches == 1:
                    body = '{"hits":{"total":{"value":0},"hits":[]}}'
                    return Response(url=url, status=200, body=body.encode(),
                                    text=body, final_url=url)
            return Response(url=url, status=429, body=b"", text="", final_url=url)

    http = _RefusesThenAnswers()
    client = NavJobsClient(http, live_search_budget=100)
    _ask(client, 10)
    assert http.searches > 1, "a single success left the channel written off"


def test_the_breaker_is_not_permanent():
    """Three refusals in a bad first minute are likely - the snapshot has just
    finished hammering the same host - and must not cost the search channel for
    the rest of a thousand-company run. It is the only way to reach a company
    advertising under a trade name no register holds."""
    from signalpost.sources.nav_jobs import (
        SEARCH_REFUSALS_BEFORE_GIVING_UP, SEARCH_RETRY_AFTER_COMPANIES,
    )

    http = _AlwaysRefuses()
    client = NavJobsClient(http, live_search_budget=10_000)
    _ask(client, SEARCH_RETRY_AFTER_COMPANIES * 3)
    assert http.searches > SEARCH_REFUSALS_BEFORE_GIVING_UP, (
        "the channel was written off for the whole run")
    # Still a small multiple of the threshold, not once per company.
    assert http.searches <= SEARCH_REFUSALS_BEFORE_GIVING_UP * 6, http.searches
