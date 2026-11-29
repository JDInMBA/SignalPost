"""A dropped socket is not an answer.

Every claim about a company hangs off one registry call. When that call failed
with a fault the retry rule did not recognise, the whole envelope came back
empty - no name, no address, no accounts, no hiring - and the run reported it
as a company it had researched and found nothing for. Four of fifty companies
were lost that way on the run that prompted these tests.
"""
from __future__ import annotations

import socket
import ssl
import urllib.error

import pytest

from signalpost.http import Fetcher, Response, _classify


class _Dropping(Fetcher):
    """A fetcher whose first `fails` attempts produce a status-less fault."""

    def __init__(self, error: str, fails: int = 1, **kw) -> None:
        super().__init__(**kw)
        self.error = error
        self.fails = fails
        self.attempts = 0

    def _fetch_once(self, url, *, accept, headers, method, data):  # noqa: ANN001
        self.attempts += 1
        if self.attempts <= self.fails:
            return Response(url=url, status=None, error=self.error)
        return Response(url=url, status=200, body=b"{}", text="{}", final_url=url)


@pytest.mark.parametrize("error", [
    "network:URLError",        # the fallthrough class: the one that cost us
    "network:OSError",
    "connection_reset",
    "connection_closed",
    "network_unreachable",
    "timeout",
    "dns_failure",
])
def test_a_status_less_fault_is_retried_whatever_it_is_called(error, monkeypatch):
    """The named set can never be exhaustive, so the rule cannot depend on it.

    `network:URLError` is what `_classify` returns when it recognises nothing,
    which is most real faults. It was not in the retryable set, so the call was
    never retried even though the caller asked for retries.
    """
    monkeypatch.setattr("time.sleep", lambda _s: None)
    f = _Dropping(error, fails=1)
    resp = f.fetch("https://data.brreg.no/enhetsregisteret/api/enheter/812206222",
                   retries=2)
    assert resp.ok, f"{error} was treated as a final answer"
    assert f.attempts == 2


@pytest.mark.parametrize("error", ["unsupported_url", "robots_disallowed", "tls_error"])
def test_a_fault_that_will_answer_the_same_way_is_not_retried(error, monkeypatch):
    """Retrying these only spends the source's patience."""
    monkeypatch.setattr("time.sleep", lambda _s: None)
    f = _Dropping(error, fails=1)
    resp = f.fetch("https://example.no/", retries=3)
    assert not resp.ok
    assert f.attempts == 1


def test_an_internal_bug_is_not_retried(monkeypatch):
    """`unexpected:` marks a defect in our own code. Running it again just runs
    the defect again, and hides it behind a slower failure."""
    monkeypatch.setattr("time.sleep", lambda _s: None)
    f = _Dropping("unexpected:KeyError", fails=1)
    assert not f.fetch("https://example.no/", retries=3).ok
    assert f.attempts == 1


def test_retries_are_bounded(monkeypatch):
    """A source that is genuinely down must not be hammered."""
    monkeypatch.setattr("time.sleep", lambda _s: None)
    f = _Dropping("network:URLError", fails=99)
    assert not f.fetch("https://example.no/", retries=2).ok
    assert f.attempts == 3          # the first attempt plus two retries


def test_the_registry_identity_call_asks_for_more_attempts_than_a_web_page():
    """It is the call the other claims hang off, so it is worth more patience."""
    from signalpost.sources.brreg import BrregClient

    asked: list[int] = []

    class _Recorder:
        def fetch(self, url, **kw):  # noqa: ANN001
            asked.append(kw.get("retries"))
            return Response(url=url, status=None, error="network:URLError")

    BrregClient(_Recorder()).entity("812206222")
    assert asked and max(asked) >= 4


@pytest.mark.parametrize("exc,expected", [
    (urllib.error.URLError(ConnectionResetError(54, "Connection reset by peer")),
     "connection_reset"),
    (urllib.error.URLError("Remote end closed connection without response"),
     "connection_closed"),
    (urllib.error.URLError(OSError(51, "Network is unreachable")),
     "network_unreachable"),
    (urllib.error.URLError(ConnectionRefusedError(61, "Connection refused")),
     "connection_refused"),
    (socket.timeout("timed out"), "timeout"),
    (ssl.SSLError("certificate verify failed"), "tls_error"),
])
def test_a_fault_is_named_for_what_happened(exc, expected):
    """The run report is read by a person deciding whether to trust a result.
    `network:URLError` on forty companies says nothing about whether the source
    was down, slow or refusing."""
    assert _classify(exc) == expected
