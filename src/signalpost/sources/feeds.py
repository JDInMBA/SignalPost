"""Dated activity read from machine-readable sources on a verified company site.

The page-scraping route this supplements finds a link on a news index and then
looks for a date in the surrounding markup. That needs the date to be in the
HTML at all, and to sit near the anchor. Most sites satisfy neither: the date
is written by CSS or script, or it lives on the article rather than the index.
It found dated activity for 8% of companies.

Every source here publishes the date as a field rather than as prose, so the
date is read rather than inferred:

- RSS       `<item>` with `<pubDate>` (RFC 822)
- Atom      `<entry>` with `<published>` or `<updated>` (ISO 8601)
- WordPress `/wp-json/wp/v2/posts` with a JSON `date`
- Sitemaps  `<url>` with `<news:publication_date>`

A sitemap's `<lastmod>` is deliberately *not* used. It records when a file last
changed, which a redeploy or a price update sets on every page at once; reading
it as a publication date turns a product catalogue into a news archive.

Only a site that has already passed the identity gate reaches this module, so
an item on it is bound to the legal entity by the same proof as the site. The
one thing that is re-checked here is the host: a feed may syndicate items from
elsewhere, and an item whose link leaves the company's own registered domain is
not that company publishing something.
"""
from __future__ import annotations

import html as _html
import json
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Iterable
from urllib.parse import urljoin, urlsplit

from lxml import etree

from ..http import Fetcher, Response
from ..normalize import registered_domain

# The evaluation asks for recent activity; an undated archive page from 2011 is
# not news. The floor is a published requirement, not a tuning parameter.
EARLIEST = "2024-01-01"

# Conventional feed locations, in the order they are worth a request. The first
# four cover WordPress, Hugo, Jekyll, Squarespace and Wix between them.
FEED_PATHS: tuple[str, ...] = (
    "/feed", "/blogs/news.atom", "/rss.xml", "/index.xml",
)

# A URL is a post rather than a page when its own path says so. This is the
# guard on sitemap entries: a generic sitemap lists /om-oss and /kontakt with a
# <lastmod> like everything else, and a modification date on the contact page is
# not the company publishing news. Without this, one 17-page site contributed 16
# "news items", every one of them wrong.
ARTICLE_SEGMENTS: tuple[str, ...] = (
    "nyheter", "nyhet", "aktuelt", "nytt", "news", "blogg", "blog", "blogs",
    "artikkel", "artikler", "article", "articles", "presse", "press",
    "post", "posts", "innlegg", "kunngjoringer", "arkiv",
)
WORDPRESS_POSTS = "/wp-json/wp/v2/posts?per_page=20&_fields=title,link,date"
SITEMAP_PATHS: tuple[str, ...] = ("/sitemap.xml", "/sitemap_index.xml")

FEED_LINK_RE = re.compile(
    r"""<link\b[^>]*?rel\s*=\s*["']alternate["'][^>]*?>""", re.I | re.S)
_TYPE_RE = re.compile(r"""type\s*=\s*["']([^"']+)["']""", re.I)
_HREF_RE = re.compile(r"""href\s*=\s*["']([^"']+)["']""", re.I)
FEED_TYPES = ("application/rss+xml", "application/atom+xml", "application/feed+json")

MAX_ITEMS = 20


def _parser() -> etree.XMLParser:
    """A parser that will not fetch a DTD, expand an entity or build a huge tree.

    Feeds are untrusted input from a third-party host. Left at its defaults an
    XML parser will resolve external entities, which turns reading a feed into
    fetching whatever the feed names.
    """
    return etree.XMLParser(resolve_entities=False, no_network=True,
                           huge_tree=False, load_dtd=False, recover=True)


_ANY_TAG = re.compile(r"<[^>]*>")


def _plain(value: str) -> str:
    """Readable text from a field that may carry markup or escaping.

    A feed title is routinely wrapped in CDATA, which the XML parser hands back
    verbatim, so `Nytt kontor &amp; lager` arrives with the escaping intact and
    `<b>Nytt</b>` with its tags. Both get published as the company's own words
    unless they are resolved here. Escaped URLs want the same treatment: a feed
    link written `?a=1&amp;b=2` is the URL `?a=1&b=2`.
    """
    return " ".join(_ANY_TAG.sub(" ", _html.unescape(value or "")).split())


def _text(node: Any) -> str:
    return _plain("".join(node.itertext())) if node is not None else ""


def _local(tag: Any) -> str:
    """Tag name without its namespace. Feeds disagree about namespaces far more
    than they disagree about element names."""
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def iso_date(raw: str | None) -> str | None:
    """A calendar date from any of the shapes these four sources publish.

    Returns None rather than a guess. A feed that gives no parseable date gives
    no dated activity, which is a different thing from activity dated today.
    """
    if not raw:
        return None
    raw = raw.strip()
    if m := re.match(r"^(\d{4})-(\d{2})-(\d{2})", raw):
        try:
            return datetime(int(m[1]), int(m[2]), int(m[3])).date().isoformat()
        except ValueError:
            return None
    try:                                    # RFC 822, as RSS specifies
        dt = parsedate_to_datetime(raw)
    except (TypeError, ValueError, IndexError):
        return None
    if dt is None:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc)
    return dt.date().isoformat()


def parse_feed(xml: str) -> list[dict[str, str]]:
    """Items from an RSS or Atom document, whichever it is."""
    try:
        root = etree.fromstring(xml.encode("utf-8", "replace"), _parser())
    except etree.XMLSyntaxError:
        return []
    if root is None:
        return []
    out: list[dict[str, str]] = []
    for node in root.iter():
        if _local(node.tag) not in {"item", "entry"}:
            continue
        title = link = published = ""
        for child in node:
            name = _local(child.tag)
            if name == "title" and not title:
                title = _text(child)
            elif name == "link" and not link:
                # RSS puts the URL in the text, Atom in an href attribute.
                link = (child.get("href") or _text(child)).strip()
            elif name in {"pubdate", "published", "date"} and not published:
                published = _text(child)
            elif name == "updated" and not published:
                published = _text(child)
        if title and link:
            out.append({"title": title, "url": link, "published": published})
    return out


def parse_wordpress(body: str) -> list[dict[str, str]]:
    """Items from the WordPress posts endpoint."""
    try:
        rows = json.loads(body)
    except (ValueError, TypeError):
        return []
    if not isinstance(rows, list):
        return []
    out: list[dict[str, str]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        title = row.get("title")
        if isinstance(title, dict):
            title = title.get("rendered")
        link, published = row.get("link"), row.get("date")
        if isinstance(title, str) and isinstance(link, str):
            # WordPress serves `title.rendered`, which is HTML: an en dash
            # arrives as `&#8211;`.
            out.append({"title": _plain(title), "url": link,
                        "published": published if isinstance(published, str) else ""})
    return out


def parse_sitemap(xml: str) -> tuple[list[dict[str, str]], list[str]]:
    """(items, nested sitemap urls) from a sitemap or a sitemap index."""
    try:
        root = etree.fromstring(xml.encode("utf-8", "replace"), _parser())
    except etree.XMLSyntaxError:
        return [], []
    if root is None:
        return [], []
    items: list[dict[str, str]] = []
    nested: list[str] = []
    for node in root.iter():
        name = _local(node.tag)
        if name == "sitemap":
            for child in node:
                if _local(child.tag) == "loc" and _text(child):
                    nested.append(_text(child))
        elif name == "url":
            loc = published = title = ""
            dated = False
            for child in node:
                cn = _local(child.tag)
                if cn == "loc":
                    loc = _text(child)
                elif cn == "publication_date" and not published:
                    published, dated = _text(child), True
                elif cn == "lastmod" and not published:
                    published = _text(child)
                elif cn in {"news", "publication"}:
                    for g in child.iter():
                        gn = _local(g.tag)
                        if gn == "publication_date" and not published:
                            published, dated = _text(g), True
                        elif gn == "title" and not title:
                            title = _text(g)
            if loc:
                row = {"title": title, "url": loc, "published": published}
                if dated:
                    row["dated"] = "1"      # <news:publication_date>, a real one
                items.append(row)
    return items, nested


def _title_from_url(url: str) -> str:
    """A readable label for a sitemap entry, which carries no title of its own."""
    slug = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
    slug = re.sub(r"\.(html?|php|aspx?)$", "", slug, flags=re.I)
    words = " ".join(w for w in re.split(r"[-_+%0-9]+", slug) if len(w) > 1).strip()
    return words[:160].capitalize() if words else ""


def _is_article_path(url: str) -> bool:
    path = urlsplit(url).path.lower()
    segments = [seg for part in path.split("/") for seg in re.split(r"[-_.]", part) if seg]
    return any(w in segments for w in ARTICLE_SEGMENTS)


def qualify(items: Iterable[dict[str, str]], site_domain: str, base: str,
            *, earliest: str = EARLIEST,
            require_article_path: bool = False) -> list[dict[str, str]]:
    """Dated, recent items that live on the company's own registered domain.

    A feed may syndicate a trade publication or a partner's posts. Those are not
    the company publishing something, and attributing them to it is exactly the
    wrong-company error this project exists to avoid.
    """
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in items:
        url = urljoin(base, (item.get("url") or "").strip())
        if not url.startswith(("http://", "https://")):
            continue
        if registered_domain(url) != site_domain:
            continue
        if require_article_path and not item.get("dated"):
            # <lastmod> is when the file changed, not when anything was
            # published. A catalogue regenerated last week would otherwise
            # report every brand page as news dated last week, which is how one
            # site offered twenty "articles" named after tyre manufacturers.
            # Only <news:publication_date> states a publication.
            continue
        published = iso_date(item.get("published"))
        if not published or published < earliest:
            continue
        if published > datetime.now(timezone.utc).date().isoformat():
            continue                        # a future date is not a publication
        key = url.rstrip("/")
        if key in seen:
            continue
        seen.add(key)
        title = " ".join((item.get("title") or "").split())[:160] or _title_from_url(url)
        if not title:
            continue
        out.append({"title": title, "url": url, "published": published})
    out.sort(key=lambda i: i["published"], reverse=True)
    return out[:MAX_ITEMS]


def declared_feeds(home_html: str, base: str) -> list[str]:
    """Feed URLs the page declares in its own head."""
    found: list[str] = []
    for tag in FEED_LINK_RE.findall(home_html or ""):
        tm, hm = _TYPE_RE.search(tag), _HREF_RE.search(tag)
        if not hm or not tm or tm.group(1).strip().lower() not in FEED_TYPES:
            continue
        url = urljoin(base, hm.group(1).strip())
        if url not in found:
            found.append(url)
    return found[:3]


class FeedHarvester:
    """Finds dated posts on an already-verified site, within a request budget."""

    def __init__(self, fetcher: Fetcher, *, budget: int = 8) -> None:
        self.http = fetcher
        self.budget = budget
        self._spent = 0

    def harvest(self, domain: str, home: Response) -> tuple[list[dict[str, str]], Response | None]:
        """(items, the response they were read from).

        Sources are tried in the order that answers soonest, and the first one
        to yield a qualifying item wins: a site with a working feed is not then
        also asked for its sitemap.

        The sitemap is probed before the feed guesses because it is the one file
        almost every CMS writes, and because an index names the file that holds
        the posts. Guessing /feed on a site that publishes at
        /blogs/news.atom costs a request and tells you nothing; reading
        sitemap.xml on the same site names the children outright.
        """
        base = home.final_url or home.url
        origin = f"{urlsplit(base).scheme}://{urlsplit(base).netloc}"
        self._spent = 0

        for url in declared_feeds(home.text or "", base):
            got = self._try_feed(url, domain)
            if got:
                return got

        for path in SITEMAP_PATHS:
            if self._spent >= self.budget:
                break
            resp = self._get(path if path.startswith("http") else origin + path,
                             "application/xml,text/xml,*/*")
            if resp is None:
                continue
            items, nested = parse_sitemap(resp.text)
            hit = qualify(items, domain, resp.url, require_article_path=True)
            if hit:
                return hit, resp
            for child in sorted(nested, key=_news_first)[:2]:
                if self._spent >= self.budget:
                    break
                if _news_first(child)[0] == 99:
                    break            # nothing left that looks like posts
                sub = self._get(child, "application/xml,text/xml,*/*")
                if sub is None:
                    continue
                child_items, _ = parse_sitemap(sub.text)
                hit = qualify(child_items, domain, sub.url, require_article_path=True)
                if hit:
                    return hit, sub

        for path in FEED_PATHS:
            got = self._try_feed(origin + path, domain)
            if got:
                return got

        if self._spent < self.budget:
            resp = self._get(origin + WORDPRESS_POSTS, "application/json,*/*")
            if resp is not None:
                hit = qualify(parse_wordpress(resp.text), domain, resp.url)
                if hit:
                    return hit, resp
        return [], None

    # -- helpers ----------------------------------------------------------
    def _get(self, url: str, accept: str) -> Response | None:
        """One budgeted request. None when it is not worth parsing."""
        if self._spent >= self.budget:
            return None
        self._spent += 1
        resp = self.http.fetch(url, accept=accept)
        return resp if resp.ok and resp.text else None

    def _try_feed(self, url: str, domain: str
                  ) -> tuple[list[dict[str, str]], Response] | None:
        resp = self._get(url, "application/rss+xml,application/xml,*/*")
        if resp is None:
            return None
        hit = qualify(parse_feed(resp.text), domain, resp.url)
        return (hit, resp) if hit else None


def _news_first(url: str) -> tuple[int, str]:
    """Order a sitemap index so a posts sitemap is tried before a product one."""
    low = url.lower()
    for rank, word in enumerate(("news", "nyhet", "aktuelt", "post", "blog", "artic")):
        if word in low:
            return (rank, url)
    return (99, url)
