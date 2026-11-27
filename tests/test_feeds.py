"""Dated activity: the date is read from a field, or the item is not published."""
from __future__ import annotations

from datetime import date, timedelta

from signalpost.sources.feeds import (
    iso_date, parse_feed, parse_sitemap, parse_wordpress, qualify, declared_feeds,
)

RSS = """<?xml version="1.0"?><rss version="2.0"><channel>
  <title>Acme</title>
  <item><title>Ny fabrikk i Bergen</title><link>https://acme.no/nyheter/fabrikk</link>
        <pubDate>Tue, 15 Oct 2024 10:30:00 +0200</pubDate></item>
  <item><title>Gammel sak</title><link>https://acme.no/nyheter/gammel</link>
        <pubDate>Mon, 03 Mar 2014 09:00:00 +0100</pubDate></item>
</channel></rss>"""

ATOM = """<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
  <entry><title>Halvårsrapport</title>
         <link href="https://acme.no/blogg/rapport"/>
         <published>2025-06-30T08:00:00Z</published></entry>
</feed>"""


def test_a_feed_date_is_read_from_its_own_field():
    items = parse_feed(RSS)
    assert [i["title"] for i in items] == ["Ny fabrikk i Bergen", "Gammel sak"]
    assert iso_date(items[0]["published"]) == "2024-10-15"


def test_atom_puts_the_link_in_an_attribute_and_is_still_read():
    items = parse_feed(ATOM)
    assert items[0]["url"] == "https://acme.no/blogg/rapport"
    assert iso_date(items[0]["published"]) == "2025-06-30"


def test_an_unparseable_date_yields_no_item_rather_than_a_guess():
    assert iso_date("sometime last spring") is None
    assert iso_date("") is None
    assert iso_date(None) is None


def test_items_before_the_floor_and_off_the_company_domain_are_dropped():
    """A feed may syndicate a trade publication. That is not this company
    publishing something, and attributing it to them is a wrong-company fact."""
    items = parse_feed(RSS) + [
        {"title": "Someone else's article", "url": "https://bransjenytt.no/sak",
         "published": "Tue, 15 Oct 2024 10:30:00 +0200"},
    ]
    kept = qualify(items, "acme.no", "https://acme.no/feed")
    assert [i["url"] for i in kept] == ["https://acme.no/nyheter/fabrikk"]


def test_a_future_date_is_not_a_publication():
    ahead = (date.today() + timedelta(days=30)).isoformat()
    kept = qualify([{"title": "Not yet", "url": "https://acme.no/nyheter/x",
                     "published": ahead}], "acme.no", "https://acme.no/feed")
    assert kept == []


def test_wordpress_posts_are_read_from_the_rendered_title():
    body = ('[{"title":{"rendered":"Nytt kontor"},'
            '"link":"https://acme.no/blogg/kontor","date":"2025-02-11T12:00:00"}]')
    kept = qualify(parse_wordpress(body), "acme.no", "https://acme.no/wp-json")
    assert kept == [{"title": "Nytt kontor", "url": "https://acme.no/blogg/kontor",
                     "published": "2025-02-11"}]


SITEMAP_NEWS = """<?xml version="1.0"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"
        xmlns:news="http://www.google.com/schemas/sitemap-news/0.9">
  <url><loc>https://acme.no/nyheter/fabrikk</loc>
       <news:news><news:publication_date>2024-10-15</news:publication_date>
       <news:title>Ny fabrikk</news:title></news:news></url>
</urlset>"""

SITEMAP_LASTMOD = """<?xml version="1.0"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://acme.no/om-oss</loc><lastmod>2025-04-01</lastmod></url>
  <url><loc>https://acme.no/merker/hella</loc><lastmod>2025-04-01</lastmod></url>
</urlset>"""


def test_a_news_sitemap_states_a_publication_date_and_is_read():
    items, nested = parse_sitemap(SITEMAP_NEWS)
    assert nested == []
    kept = qualify(items, "acme.no", "https://acme.no/sitemap.xml",
                   require_article_path=True)
    assert kept[0]["published"] == "2024-10-15"


def test_lastmod_is_never_read_as_a_publication_date():
    """`<lastmod>` is when the file changed. A redeploy sets it on every page at
    once, which turned one catalogue into twenty 'articles' named after tyre
    brands before this rule existed."""
    items, _ = parse_sitemap(SITEMAP_LASTMOD)
    assert len(items) == 2                      # both rows are parsed
    assert qualify(items, "acme.no", "https://acme.no/sitemap.xml",
                   require_article_path=True) == []


def test_a_sitemap_index_reports_its_children_rather_than_items():
    index = """<?xml version="1.0"?>
    <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://acme.no/post-sitemap.xml</loc></sitemap>
      <sitemap><loc>https://acme.no/product-sitemap.xml</loc></sitemap>
    </sitemapindex>"""
    items, nested = parse_sitemap(index)
    assert items == []
    assert nested == ["https://acme.no/post-sitemap.xml",
                      "https://acme.no/product-sitemap.xml"]


def test_a_feed_cannot_make_the_parser_fetch_a_file():
    """Feeds are untrusted third-party input. Left at its defaults an XML parser
    resolves external entities, which turns reading a feed into fetching
    whatever the feed names."""
    hostile = """<?xml version="1.0"?>
    <!DOCTYPE rss [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>
    <rss version="2.0"><channel><item>
      <title>&xxe;</title><link>https://acme.no/nyheter/x</link>
      <pubDate>Tue, 15 Oct 2024 10:30:00 +0200</pubDate>
    </item></channel></rss>"""
    for item in parse_feed(hostile):
        assert "root:" not in item["title"]


def test_only_a_declared_feed_type_is_followed():
    html = ('<link rel="alternate" type="application/rss+xml" href="/feed">'
            '<link rel="alternate" type="text/html" href="/en/">'
            '<link rel="alternate" hreflang="en" href="/en/other">')
    assert declared_feeds(html, "https://acme.no/") == ["https://acme.no/feed"]
