# Sources, licences and access policy

Every source below is an official open-data API, an official public service, or a
company's own website. **No paid connector is enabled and no API key is required**,
so `third_party_cost_usd` is `0.0` on every run.

## Official Norwegian registers

| source | endpoint | licence | access |
|---|---|---|---|
| Enhetsregisteret, entity | `data.brreg.no/enhetsregisteret/api/enheter/{org}` | NLOD 2.0 | documented open API, no key |
| Enhetsregisteret, roles | `…/enheter/{org}/roller` | NLOD 2.0 | documented open API |
| Enhetsregisteret, subunits | `…/underenheter?overordnetEnhet={org}` | NLOD 2.0 | documented open API |
| Group structure | `…/konsernstruktur/{org}` | NLOD 2.0 | documented open API |
| Regnskapsregisteret, accounts | `data.brreg.no/regnskapsregisteret/regnskap/{org}` | NLOD 2.0 | documented open API |
| Annual-account filing years | `…/aarsregnskap/kopi/{org}/aar` | NLOD 2.0 | rate limited to ~30 request starts/minute, enforced in `sources/brreg.py` |

Person data is used only in the company-centric role context. Dates of birth are
never requested, stored or published.

## Nav Arbeidsplassen (public job service)

| surface | endpoint | notes |
|---|---|---|
| advertisement page | `arbeidsplassen.nav.no/stillinger/stilling/{uuid}` | `robots.txt` is `User-agent: * / Disallow:` — the whole site is open to crawlers. Carries the advertiser's `orgnr`, which is what binds a posting to the exact entity. **Also embeds three *other* companies' advertisements as recommendations**, each with its own `employer`, `orgnr`, `status` and `expires`, so fields are read from the object carrying the requested uuid rather than by first match over the page |
| search | `arbeidsplassen.nav.no/stillinger/api/search` | documented, unauthenticated. Rate limits hard (HTTP 429). `size=100` is served; `from` past 10,000 answers HTTP 400, so no single query can enumerate the national list (about 12,400 live advertisements). The run snapshot therefore pages it county by county, using the county facet the API itself returns |
| change feed | `pam-stilling-feed.nav.no/api/v1/feed` | official bulk channel, 1,000 entries/page, bearer token from Nav's own public endpoint `…/api/publicToken`. `If-Modified-Since` on the first page only; pagination by relative `next_url`. List entries carry `uuid`, `status`, `businessName`, `municipal` and `sistEndret`, but no organisation number |
| advertisement record | `pam-stilling-feed.nav.no/api/v1/feedentry/{uuid}` | the same advertisement as JSON: `status`, and an `ad_content` whose `employer` carries `orgnr` and `homepage`, plus `published`, `expires`, `jobtitle`, `workLocations` and a `link` to the public page. Used when the advertisement page's host refuses — a separate host with a separate rate limit. `expires` is **exclusive**: `…T00:00:00+01:00` means the last open day is the day before, which is the deadline the public page shows |

Licence and terms: <https://arbeidsplassen.nav.no/vilkar-api>. The feed token is
public, rotates, and is fetched at run time; it is not a credential tied to any
personal account, so a third party can reproduce any run. It is fetched once per
run and refreshed once on a 401 or 403.

The feed's list `status` is the status at the last *recorded change*, not the
status now. `Temp-Team`'s advertisement was listed `ACTIVE` with a last change
of 26 November while its own record already read `INACTIVE` and carried no
expiry date. So a list entry is a candidate and nothing more, and whether a
position is open is settled from the advertisement's own record — its status and
its closing date — which is what the pipeline does.

The search surface and the advertisement page are one host and rate-limit
together; the feed is a second host and sustains long reads. That is why
verification has two channels: the page first, because it is the citation a
reader can open, and the record when the page's host refuses. Checked against
each other on live advertisements they agree on the advertiser, the expiry date
and the declared homepage.

`ad_content.employer.homepage` is a company naming its own site to a government
service, in the same object as the organisation number the advertisement is
checked against. It is used as a **website candidate**, never as a published
fact: the declarations include a manufacturer's dealer page, careers subdomains
and a shared regional portal, so each is put through the same publication gate
as any other candidate.

## Company websites

Crawled under `robots.txt`, one request at a time per host, bounded page budget,
identified by a descriptive User-Agent naming this repository, so a site
operator can see exactly what reached them. Only a site that
has cleared the identity gate is crawled beyond its homepage.

TLS certificate verification is **off** for company sites. Many small Norwegian
sites have expired or mismatched certificates, and a certificate failure would
silently erase a real company. Content is trusted because the page proves the
organisation number, not because of TLS identity. No credential is ever sent.

## Declared caches

| cache | what it holds | role |
|---|---|---|
| `cache/nav_jobs_index.json` | organisation number → Nav advertisement ids, built by `tools/build_nav_index.py` from the official change feed | **candidate index only, and a supplement rather than a substitute.** Every advertisement is re-fetched live, its organisation number re-read from the live page, and its closing date checked against the run date before publication. Advertisements close, so an index of any age nominates candidates that have since expired; the national snapshot built on every run is what knows which are open today, and no claim depends on the age of this file |

The index carries `built_at`, `content_sha256`, feed position and counts, and is
reported in every run report under `declared_caches`. The agent runs correctly
without it, falling back to live search at lower throughput.

## Deliberately not used

| source | why |
|---|---|
| LinkedIn, Meta, Instagram, X, TikTok, Glassdoor, Indeed | access restrictions. Their URLs are published as *company-owned profile* claims when the verified company site links to them, which is the company publishing its own handle. Nothing is scraped from those platforms |
| Norid WHOIS / RDAP | Norid's terms reserve the lookup service and prohibit commercial reuse; the public lookup now returns counts rather than domain lists |
| proff.no, purehelp.no, 1881.no, gulesider.no | commercial directories; terms do not permit the submitted access pattern. `proff.no` additionally geo-blocks non-Norwegian traffic, which would make a run irreproducible |
| Google Places, Brave Search, Serper, Tavily | paid. Implementable behind a declared flag, but they would put a non-zero cost and a key dependency on every official run; the free official ladder was not exhausted first |
| Common Crawl organisation-number reverse index | attractive and lawful, but a ~4-hour offline build per refresh and tens of GB; left as documented future work in `LIMITATIONS.md` |
| Brønnøysund announcements (`w2.brreg.no/kunngjoring/`) | **`robots.txt` disallows `/kunngjoring/`.** This would have been an excellent dated-activity family — official, free and keyed on the organisation number — and the agent declines it. `Fetcher.allowed()` returns `False` for that path and the fetch is recorded as `blocked` with `error="robots_disallowed"` rather than attempted |

## Secrets and URL handling

No secret is required. If one is ever added it is read from a documented
environment variable, never committed, and never placed in a URL. Outbound URLs
are recorded with their full redirect chain and content hash, and no personal or
sensitive value is ever placed in a query string.
