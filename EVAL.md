# Evaluation

## The gold set builds itself

44,855 companies in the public universe have a website in the registry. That field
is ground truth. Hide it, ask the agent to rediscover the site from everything
else, and exact-domain precision and recall become measurable **at scale, on real
companies, with no hand-labelling and no leakage**.

```bash
export SIGNALPOST_UNIVERSE=/path/to/signalpost-company-universe-2025.jsonl.gz
python eval/gold.py     --per-slice 110 --split validation --out eval/gold_validation.jsonl
python eval/run_gold.py --gold eval/gold_validation.jsonl --output out/gold-val.jsonl
python eval/score.py    --gold eval/gold_validation.jsonl --envelopes out/gold-val.jsonl
```

The universe file is the competition's own and is not redistributed here;
`SIGNALPOST_UNIVERSE` (or `--universe`) points at wherever it was unpacked, and
the default is the path beside this repository. The two gold sets this
evaluation used are committed, so the second and third commands reproduce the
scores without the first.

Two slices per split:

- **`has_site`** — registry website hidden. A published domain is correct only if
  it equals the hidden domain. Gives precision, recall and abstention.
- **`no_site`** — no registry website exists, so there is no positive label. Gives
  the discovery rate on the 89.09% of the universe that is otherwise invisible.

Splits are a stable hash of the organisation number: 60% development, 20%
validation, 20% held-out. Development tunes; validation sets thresholds once;
held-out is kept unopened. Overlap between development and validation is **0**,
asserted before each run.

## The five categories, on two different populations

The evaluation asks five things of a company: what it does, who runs it, where
it operates, how the latest filing looks, and whether it is hiring. Counted per
company, and only where a value was published:

```bash
./.venv/bin/python tools/five_categories.py out/smoke-envelopes.jsonl
```

| category | population-weighted (n=100) | drawn from Nav's advertisers (n=50) |
|---|---:|---:|
| what it does | 99% | 100% |
| who runs it | 99% | 100% |
| where it operates | 100% | 100% |
| latest filing | 100% | 76% |
| **is it hiring** | **1%** | **46%** |
| **all five** | **1%** | **40%** |

"Is it hiring" counts only an open advertisement, verified against this entity's
own organisation number. A **careers page is deliberately not counted**: it says
a company recruits, not that it is hiring now, and the brief asks the latter.
Counting it would read 2% and 52%, with all five at 2% and 46%. The scorer
prints both so the difference is visible rather than assumed, and the lower
number is the one reported here.

The right-hand column is a fresh draw, selected from Nav's change feed
*independently of the agent* and resolved back to parent companies through the
register, so it cannot be a set of companies the agent happens to do well on.
Every one of the 50 is advertising. Its run completed 50 of 50 with no errors
and nothing `blocked`.

The two columns describe the same code on different companies, and the gap
between them is the single most useful thing measured here.

The committed batch is a population-weighted draw, so it is mostly companies
with one employee and no website: 99 of 100 are not advertising anywhere,
which is not a failure to find their advertisements. The right-hand column is
drawn entirely from companies that *are* advertising, and hiring coverage goes
from 1% to 52% without a line of code changing.

The 76% on filings is the same effect in the other direction, and every one of
the 12 companies without a filed accounting year is an entity with nothing to
file:

| legal form | n | why there is no filing |
|---|---:|---|
| `ENK` sole proprietorship | 5 | not required to file with Regnskapsregisteret below the size thresholds |
| `ORGL` / `FKF` public body | 3 | report to KOSTRA, not to Regnskapsregisteret |
| `FLI` association | 1 | not required to file |
| `AS` limited company | 3 | all founded 2025–2026; a first annual filing is not yet due |

`not_available` there is the register's answer, not a gap — which is why the
claim carries the register's own words (*"register records no submitted annual
accounts for this entity"*) rather than a blank.

Neither column is the honest headline on its own. The committed batch is kept
population-weighted because that is what an unseen batch looks like, and
swapping to the right-hand column to report better coverage would be choosing
the companies that flatter the result. The right-hand column is reported
because without it a reader cannot tell a quiet population from broken code.

## Results

| metric | development (n=120) | validation (n=220, zero overlap) |
|---|---:|---:|
| one envelope per input | 120/120 | 220/220 |
| **wrong-company publications** | **0** | **0** |
| exact-entity precision | **100.0%** | **100.0%** |
| recall, labelled slice | 50.0% | 52.7% |
| abstention, labelled slice | 48.3% | 46.4% |
| **new websites on the no-site slice** | **11.7%** | **10.9%** |
| evidence validity | 1.000 (1426 claims) | 1.000 (2603 claims) |
| requests per company | 15.9 | 15.6 |
| latency p50 / p95 | 22.7s / 73.1s | 22.5s / 54.2s |

Both columns are the same code on the same day, with the registry website hidden
from every path that could reach it.

The no-site discovery rate is the number that matters for the competition: it is
coverage on the 89.09% of the universe where no other approach has a starting
point. Against the 4.7% name-guessing baseline from experiment 01, it is a 2–3×
improvement, at 100% / 98.2% entity precision.

### What the labelled slice does *not* say

Hiding the registry website is a deliberate handicap, and it disables the
declared-website rule that production relies on. A company that *has* a registry
website is published in production at tier B immediately. So 50.0%/52.7% is a
lower bound on a counterfactual, not production recall for that group.

Expected production website coverage, combining both slices:

```
0.1091 × (tier B, essentially all reachable sites)  +  0.8909 × 0.109
 ≈ 0.109                                           +  ≈ 0.097     ≈ 21%
```

against the **10.91%** a registry-only agent can reach. Roughly double.

### The harness was handing over the answer

A later version added a rule that publishes the website a company *filed with
the registry* even when no page of it could be read, labelled as unverified and
with nothing reported from the site. That is correct in production: the filing is
a licensed registry fact that holds whether or not the host answers today.

It also reads the registry claim directly, and the harness hid the labelled field
only from candidate generation. So the first run after that change scored **88.2%
recall**, of which 39 of 98 publications were the hidden label being handed
straight back. The number was real; the thing it measured was not discovery.

Patching the second path too gives the figure below. Both numbers are worth
having, as long as each is called what it is:

| | what it measures | validation recall |
|---|---|---:|
| registry website hidden from every path | discovery: can the agent find a site it was not told about | **52.7%** |
| registry website visible, as in production | coverage: what a reviewer's own run publishes | 87.3% |

Both rows are this commit, scored into
`results/eval-validation-score.json` and
`results/eval-validation-score-production-control.json`. The control was
previously recorded as 89.1% and measures 87.3% now — two companies out of 110,
both sites that answered on one day and not another, which is the same churn the
refresh pass reports.

The 87.3% is not a discovery score and is never quoted as one. It is what the
agent delivers when the register is allowed to speak, and the 52.7% is what is
left when it is not. The tier breakdown shows why the distinction matters: with
the register visible, 66 of the 96 publications are tier B and another 14 are
tier R — 80 of 96 are the register's answer rather than the agent's.

It is also a floor rather than a ceiling, for a reason worth stating. In the
hidden run, 39 of those publications are filings the crawler never reached,
because with the domain hidden it had to guess the domain and guessed wrong. In
production the filed domain is the *first* candidate and is fetched, so most of
those 39 arrive as tier B — a site actually read and checked against the
company — rather than as an unverified filing. The hidden run cannot show that,
which is the cost of hiding the field.

### The disagreements, examined one by one

Every disagreement was inspected rather than written off.

| company | we published | registry field | verdict |
|---|---|---|---|
| `UNIKRING BORETTSLAG` (953314525) | `unikring.com` — titled "Unikring Borettslag \| Oslo", **prints org 953314525** | `usbl.no` | **we are right.** `usbl.no` is the housing *manager* USBL, a different company (org 950285680) |
| `NORWAY BY BIKE AS` (933401901) | `norwaybybike.com` — **prints org 933401901** | `norwaybike.com` | **we are right.** The registry field serves no title and no organisation number |
| `FUSETOOLS AS` (997001877) | `fusetools.com` | `fuse.no` | both sites title "fuse" — an alternate domain of the same company. **We cannot prove it with an organisation number, so it is counted against us.** |
| `ENVION GROUP AS` (925903817) | `fjordkick.no` | `smartbloc.no` | **a genuine error.** Fixed; see below |

Disagreements the agent can prove with an organisation number are counted
separately as `registry_disagreements_with_org_number_proof`, never as
wrong-company. `FUSETOOLS` is **not** given that benefit, because the proof is not
there.

## Every figure here has a committed artifact

The scores in the table above are `results/eval-development-score.json` and
`results/eval-validation-score.json`, written by `eval/score.py` from the runs
the commands above reproduce.

They had to be re-run to say that. The table previously carried v8's figures
while `results/` held v6's and v7's, and `results/README.md` presented those
files as the backing for it — so a reviewer who opened the JSON got 54.5% or
50.9% where the table said 52.7%. The v8 scores existed when they were written
down and were never committed. Both splits are now re-run on this commit, both
scores are committed, and the two earlier files are renamed
`eval-validation-score-v6.json` and `-v7.json`, which is what they always were:
records kept for the control-loop table below, where v6 holds the single
wrong-company publication that produced the redirect rules.

A number in a document that disagrees with the file the document points at is
worse than no number, because the reader cannot tell which one is the
measurement.

## The control loop, as it actually ran

Every iteration kept or rejected on evidence:

| version | change | wrong-company | recall (labelled) | no-site discovery | requests/co |
|---|---|---:|---:|---:|---:|
| v1 | baseline: crawl 10 pages per candidate, gate afterwards | 0 | 55.0% | 11.7% | 161.8 |
| v2 | two-phase: gate on the homepage, escalate one registry-attested candidate | 0 | 51.7% | 8.3% | 111.6 |
| v3 | escalate any candidate with partial support; cheaper probing | 0 | 51.7% | **15.0%** | 106.7 |
| v4 | **validation split run** — exposed 2 wrong-company publications v1–v3 never saw | **2** | 52.7% | 9.1% | 99.3 |
| v5 | tier C needs the name or **two** locators; declared registry website blocks other domains | **1** (the FUSETOOLS alternate domain) | 50.9% | 9.1% | 99.3 |
| v6 | **code-review fixes** (see below) | **1** (same) | **54.5%** | **10.0%** | 104.6 |
| v7 | redirect handling, franchise-portal rule, probe before crawl | **0** | 50.9% | 9.1% | **13.9** |
| v8 | dated feeds, subunit resolution, decoded entities, address-name guard | **0** | **52.7%** | **10.9%** | 15.5 |
| v9 | transient-fault retries, two hiring channels, declared-homepage candidate, refusing-host breaker | **0** | **52.7%** | **10.9%** | 15.6 |

v7 cut the cost per company by a factor of seven, so the requests/co column is
not comparable across the v6/v7 boundary; recall and discovery are.

**v9 moves this table not at all, and that is the finding.** Website discovery
is identical to v8 to the claim count — 52.7%, 10.9%, 2,603 claims with
resolving evidence — because none of v9's work is website discovery. What it
changed is the hiring category, which this table does not measure, and
reliability, which it measures only as an absence: v8's 50 of 50 ground-truth
companies included four empty envelopes that this table never saw, because the
gold runs happened not to drop one.

The development column does move, from 48.3% to 50.0%, and the retry fix is the
likely reason: a company whose registry call is dropped generates no candidates
at all, so it abstains without ever having looked.

v8 is the first row whose code contains the registry-declared-website rule, and
therefore the first row the harness leak could touch. v7's scored run publishes
no `R_registry_declared_site_not_reached` tier at all, so its 50.9% was never
inflated by it; v8's 52.7% is measured with that path hidden as well. The figure
the same code scores with the path open — 88.2% when it was found, 87.3% on this
commit — is reported above as production coverage and is not in this table,
because this table is about discovery.

**v2 was rejected under the promotion gate**: it bought a 31% cost reduction with
3.3 points of recall and 3.4 points of discovery. v3 recovered discovery past the
baseline while keeping most of the saving, and was promoted.

**v4 is why the validation split exists.** Three development-split runs showed
zero wrong-company publications. The zero-overlap split immediately found two,
both at tier C:

- `ENVION GROUP AS` filed `smartbloc.no` as its website and `mail@fjordkick.no` as
  its e-mail. Tier C accepted `fjordkick.no` on the e-mail domain plus a single
  locator — the founder's **mobile number**, which is shared across their ventures.

That produced two rules, both regression-tested:

1. **One locator is not corroboration.** A founder's mobile, a shared registered
   address and an accountant's office are all common across unrelated Norwegian
   companies. Tier C now needs the site to name itself, or two independent locators.
2. **A declared registry website blocks other domains.** If the company told the
   registry its site is `smartbloc.no`, then `fjordkick.no` cannot be published
   without printing the organisation number.

Cost: 1.8 points of recall on validation. Benefit: a wrong-company publication
removed. The rubric makes that trade obvious — a material wrong-company match
blocks qualification outright.

**v6 came from reviewing the code rather than the scores**, and it paid in recall.
A careful read of the diff found that `ORG_NUMBER_RE` matched a nine-digit window
*inside* a longer space-grouped number: a page printing a share capital of
`kr 5 923 609 016` yielded the organisation number `923609016`, which is mod-11
valid. The gate then treated it as a **conflicting** organisation number and
vetoed an otherwise-correct candidate. Tightening the lookarounds recovered
**+3.6 points of recall and +4 published websites on the validation split** — real
coverage that was being silently thrown away by a regex. Eight other findings were
fixed in the same pass, including `carry_forward` leaving dangling evidence ids on
every restored claim, a blocked re-crawl being published as an available website,
and a phone pattern that matched any eight-digit run (so `bestillingsnummer
20261013` was published as a contact number). All are regression-tested.

## Three faults found by reading a run report instead of a score

The hiring ground-truth run came back with 23 of 50 companies hiring, 13 with
nothing found, 14 reported as `blocked`, and 4 whose envelope was empty. The
score says 46%. The report says why, and none of the three reasons was a
retrieval problem.

**1. The one call everything hangs off was never retried.** Four companies came
back with no name, no address, no industry, no accounts and no hiring — a
`failed` envelope and zero of five categories — because the first registry
request raised a `URLError`. The HTTP layer does retry, the registry client asks
for retries, and the retry never happened: the error classifier returns
`network:URLError` for anything it does not recognise by name, and the retry
rule tested membership of a three-name set that did not contain it. An earlier
run lost 17 companies the same way.

A response with no HTTP status is not a verdict from the server; nothing
answered. So the rule is now the opposite way round — a status-less fault is
retried unless it is one that will answer the same way every time (an
unfetchable URL, a path `robots.txt` closes, a certificate that does not
validate, a bug in our own code) — and the classifier names connection resets,
dropped connections and unreachable networks so the run report says what
happened instead of `network:URLError` forty times. The registry identity call
asks for four attempts rather than two, because it is the only call whose
failure costs all five categories at once.

**2. Nav serves the same advertisement over two hosts, and only one of them was
used.** `arbeidsplassen.no` carries the search API and the advertisement page;
they rate-limit together, because they are one host. On this run it answered 429
while `pam-stilling-feed.nav.no` served 85 consecutive pages without complaint.
Fourteen companies were published as "hiring source unavailable" with their
advertisements in reach the whole time.

`/api/v1/feedentry/{uuid}` on the feed host returns the same advertisement as
JSON, with the advertiser's organisation number as a field rather than as a
regex match on rendered markup. The page is still tried first, because it is the
citation a reader can open; the feed stands in when the page's host refuses.
Checked against each other on 13 live advertisements, the two channels agree on
the advertiser, the expiry date and the declared homepage 13 times out of 13.

Cross-checking the channels also showed that the feed's *list* status cannot be
read as the live one. `Temp-Team` was listed `ACTIVE` with a last recorded
change of 26 November, while the advertisement's own record already read
`INACTIVE` and carried no expiry date. The page agreed it was shut, by its
closing date. That is the architecture working: a list entry is a candidate,
and whether a position is open is settled from the advertisement itself.

Reading the feed's dates exposed a one-day error on the way. The feed states
when an advertisement stops being served, not its last open day:
`2026-12-26T00:00:00+01:00` is served up to the start of the 26th, and the 25th
is the deadline Nav's own page shows a reader. Taken as a calendar day it would
hold a closed position open for one more day, on the one claim whose entire
value is being current.

**3. The advertisement page carries three other companies' advertisements.**
Nav's page embeds recommended advertisements, each with its own `employer`,
`orgnr`, `status` and `expires`. Every field was read with a first-match search
over the whole page, which is correct only while Nav happens to serve the
subject advertisement before its recommendations. On 12 live pages it does, so
nothing was being published wrongly — but the guarantee was Nav's page ordering,
and the cost of it changing is every hiring claim in a run naming the wrong
company, on the exact criterion that has to be clean.

Fields are now read from the advertisement object carrying the uuid that was
requested, located by matching braces and confirmed by the organisation number
inside it. Both orderings are regression-tested.

Matching braces outward over third-party input needs a bound, and the first
version of this did not have one: on a real page it costs about 1.3ms, but
50,000 stray opening braces made the backward walk quadratic and stalled it for
94 seconds. Both the scan and the number of candidate openings are capped now,
and giving up falls back to reading the whole page — the behaviour that existed
before any of this, so the bound cannot cost coverage.

**4. A refused optional search erased an answer already in hand.** The
per-company search is supplementary: it runs only when the candidate lists
produced no open advertisement, because the lists are joined by employer name
and that name is free text. Its refusal was folded into the same `blocked` flag
as a refused advertisement read, and `blocked` was tested before every other
outcome — so a company whose candidates had all been read and had all closed
was published as "Nav job service refused the request".

Walking the whole 45-day change feed and indexing all 10,717 advertiser names
settled which companies this hit. `NORDIC SUSHI AS` and `NOVERA AS` are both in
that index under their exact registered names; both had their candidates read;
both were reported as source-unavailable. Three others — `BURGERBILL AS`,
`MAKE FOOD AS`, `SITE SERVICES AS` — are absent under every name they have,
including all seventeen of their registered `BURGER KING` workplaces, so for
them a refused search is the honest answer.

A refused search is now decisive only when nothing else was: when the
advertisement reads themselves were refused, or when there was no candidate to
read. Otherwise the finding stands and the note records that a differently-named
advertisement could not be ruled out, which is the part the refusal actually
costs.

## What the national list cannot be asked, and one thing it can

With those four faults fixed, the hiring misses divide cleanly into two kinds,
and only one of them is a bug. Walking the whole 45-day feed and indexing all
10,717 live advertiser names against the 50 ground-truth companies:

| | companies |
|---|---:|
| advertiser name matches a registered name exactly | 36 |
| no exact match, but a distinctive word reaches it | 3 |
| no name in the national list reaches them at all | 11 |

The 11 are companies advertising under a trade name no register holds:
`NORDIC SUSHI AS` advertises its branches as `Yo!Sushi`, `BURGERBILL AS` and
`MAKE FOOD AS` as individual `BURGER KING` restaurants, `DIGG PIZZA AS` under
each outlet. No name-keyed list can reach those; only the relevance-ranked
search endpoint can, and that endpoint rate-limits. That is a property of the
source, and the agent says so on the claim rather than reporting "not hiring".

The 3 are a real miss and are now recovered. `DATASPESIALISTEN AS AVD STRØMMEN`
advertises as "Dataspesialisten Asavd Strømmen" — its legal form run into the
workplace name — which no exact key can reach. So a company whose names match
nothing exactly gets one more pass, matching a name only when every
distinguishing word of a registered name is in it **and** its rarest word
identifies a company rather than a trade.

That second condition is the whole design, and the threshold was measured, not
chosen. At a ceiling of three advertiser names per word the matches are
Dataspesialisten, `Byggmester Alpha Entreprenør AS` for `ALPHA ENTREPRENØR AS`,
and `Alver kommune` for one of its own care units. At five it adds
`Burger King Norge` — the franchisor, a different legal entity — for three
separate franchisees. At twenty-five it adds `Bankers Pizza` for `GK PIZZA AS`.

Those wrong ones would all be refused by the organisation-number check, so the
cost is not precision. The cost is the candidate budget: each company verifies
a bounded number of advertisements, and a franchisor's advertisement in that
list is one the real one does not get. For the same reason the looser pass runs
only for a company that matched nothing exactly, so it can never crowd out an
advertisement found under the company's own name — and when it is what produced
the candidates, the claim says so, because a negative reached that way is a
weaker statement than one reached from a registered name.

## A refusing host is asked three times, not once per company

Nav answers 429 under sustained load, and the client responds correctly: it
widens that host's floor, doubling the penalty to a 60-second ceiling, and halves
it again on success. What it did not do was stop asking.

The per-company search runs for any company the candidate lists did not settle,
so on a batch where the search host is refusing, each company waits out a full
penalty to be refused again. A hundred-company refresh pass was still running
after ninety minutes of almost no CPU time, waiting out one minute per company
for an answer the previous company had already given. The earlier
fifty-company run's p95 latency of 922 seconds is the same thing measured.

On a thousand-company official run that is the timeout the design exists to
avoid, and it would score zero — the failure the fixed-cost national snapshot
was built to prevent, reintroduced through the fallback beside it.

After three consecutive refusals the search stops being asked. One success
clears the count, because this is a rate limit and not a ban. And the stop is
not permanent: after fifty companies it probes once more.

That last part matters more than it looks. Three refusals in a bad first minute
are likely, because the national snapshot has just finished reading the same
host — so a permanent breaker would cost the search channel for the rest of a
thousand-company run on the strength of its worst sixty seconds, and that
channel is the only way to reach a company advertising as `Yo!Sushi`. One wasted
penalty wait per fifty companies buys it back. Every claim still reports what it
could not rule out, so giving up early costs honesty nothing.

## A company's own advertisement names its website

Fixing the hiring channel turned up a website candidate for free. An employer
declares a homepage on its own Nav advertisement, in the same object as the
organisation number the advertisement has just been checked against — so the
declaration is attributable to this company and costs no extra request on
either channel.

It is a candidate and not a fact. The declarations diverge from a company's
actual site often enough to matter: one bus dealer declares the manufacturer's
`dealer.volvotrucks.no` page, several care providers declare a careers
subdomain, and a destination company declares a page on a shared regional
portal. Publishing them as filed would be a wrong-company fact of exactly the
kind that has to stay at zero. So a declared homepage enters the same gate as
every other candidate, below the registry channels and above a name guess, and
it is published only at a tier the live page supports.

Two smaller things fell out of the same work. The hiring stage was being handed
the resolved website and ignoring it, so the stages were already independent;
hiring now runs first, which is what makes the declaration available in time.
And the shipped index was being read for homepages under the parent's
organisation number only, although Nav keys an advertisement to the registered
subunit that is hiring — of the 50 companies in the hiring ground truth, 50
advertise through a subunit. That lookup now covers every subunit. The shipped
index happens to carry no homepages at all, so this fix is currently worth
nothing on its own; it is the live channel that pays.

**The gold set hides this channel.** The gold labels *are* the registry's
website field, which is why the harness already hides it on all three paths that
can reach it. Where a Nav declaration agrees with the registry it is the same
declaration arriving by another route, and this measurement is meant to say
whether the agent can find a company's site without being told. What the channel
is worth is therefore reported against coverage on the unlabelled batch, not
against the gold recall figure.

## Redirects: chains and franchise portals

The last wrong-company publication on the validation split came from redirects,
and fixing it took two attempts.

`FUSETOOLS AS` published `fusetools.com` while its `url` field already read
`https://fuse.no/` — the candidate 301s to the registry-declared site. Two
contradictory facts in one claim, and the evaluator read the stale one.
Publishing the landed domain fixed that company and **introduced two new wrong
publications**, because the e-mail-domain signal that justified the *requested*
domain was being used to publish the *destination*:

| company | requested | landed | what it is |
|---|---|---|---|
| `STILBYGG KONGSBERG AS` | `stilbygg.no` | `norgeshus.no` | the Norgeshus **building chain portal** — a franchise parent |
| `VÅRTUN KRISTNE OPPVEKSTSENTER SA` | `vko.no` | `vartun.no` | a rebrand |

The rule now is: signals are matched against the domain that will be **published**,
never the one requested, and a redirect that leaves the candidate's registrable
domain publishes only when the destination carries the organisation number or is
itself the registry-declared website. Otherwise the agent abstains.

| | wrong-company | recall |
|---|---:|---:|
| before any redirect handling | 1 (`FUSETOOLS`, benign) | 50.9% |
| naive "publish the landed domain" | **2** (one a real franchise portal) | 49.1% |
| signals matched to the published domain | **0** | 48.2% |

2.7 points of recall for a franchise portal that would have blocked
qualification. Both failures are regression-tested.

## Scoring order

Scored in the order the learning harness demands, because a later metric may not
be bought with an earlier one:

1. wrong-company publications — must not increase
2. supported-claim precision — must not fall
3. evidence validity — every available claim resolves to real evidence
4. coverage and recall
5. refresh correctness and false-change rate
6. runtime, requests and cost

## Promotion gate

A challenger replaces the incumbent only when **all** hold: zero new material
wrong-company publications; no meaningful fall in claim precision; evidence
completeness stays at 100%; useful coverage or recall improves by a declared
minimum; runtime and cost stay inside budget; and the gain survives on the
zero-overlap validation split. The previous strategy stays available for rollback
and every score report is kept (`out/gold-*-score*.json`).

## Publication tiers and channels, validation split

| tier | published | | channel | published |
|---|---:|---|---|---:|
| C registry e-mail + corroboration | 44 | | registry e-mail domain | 53 |
| A organisation number on page | 17 | | subunit website | 7 |
| D site identity + locator | 6 | | name guess | 7 |

The registry **e-mail** domain — a field the public universe file does not even
expose — is by far the most productive discovery channel once the website field is
hidden.

## An independent re-check, and why it is read per tier

`results/accuracy-audit.json` re-fetches every published website and
advertisement from scratch and asks one question, knowing nothing about why the
agent accepted it: does this page carry the company's organisation number, or
every distinctive word of its name?

```bash
./.venv/bin/python tools/audit_sample.py --envelopes out/smoke-envelopes.jsonl --sample 40
```

| tier | confirmed from the page alone |
|---|---:|
| `A_org_number_on_page` | **5/5** |
| `B_registry_declared_website` | 3/6 |
| `C_registry_email_domain_plus_corroboration` | 3/4 |
| `D_site_identity_name_plus_locator` | **1/1** |
| published advertisements | **1/1** |

The aggregate is 12 of 16 reachable websites, and that aggregate is the least
useful number in the file. Tier A publishes *because* the organisation number is
on the page, so this check can always settle it. Tier B publishes the website a
company filed with the register and labels it as a filing; a page that never
spells the company out does not contradict the register, so those three rows are
the limit of the method rather than errors. Collapsing the two into one rate
flatters A and maligns B, which is why the audit reports them apart.

**The audit was wrong about advertisements, in our own favour's opposite
direction.** It reported 0 of 1 confirmed, for three reasons that were all
properties of the audit: it searched for the *parent's* organisation number on a
page that carries the *subunit's*, which can never match; it passed an empty
legal name, so the name check was vacuous; and it read only `normalise_text`
output, which strips `<script>` contents and so collapses a 107KB advertisement
to 1,808 characters — and Nav states the advertiser as structured data in that
payload and nowhere in the prose. Fixed, the advertisement confirms on both
signals independently: the advertiser number in the source, the advertiser's
name in the rendered text.

A measurement that scores your own correct work as unverified is as much a
defect as one that flatters it, and it is the easier of the two to leave alone.

## Abstention is reported, never hidden

48.2% abstention on the validation labelled slice is printed next to recall in
every report and is never counted as coverage. Abstaining is how precision is held
near 100%, and the trade-off is stated rather than smoothed.

## Regression tests

```bash
./.venv/bin/python -m pytest tests -q     # 165 tests
```

Covering mod-11 validation, Norwegian name and phone normalisation, the
address-shaped-name rule, each publication tier, the single-locator rule, the
declared-website rule, the conflict veto, parked and platform refusals, envelope
integrity, the audit-trail carry-over, every batch input shape, and the three
refresh properties.

The hiring and transport faults above each have their own file, so a regression
has to break a named property rather than a number:

- `tests/test_transient_faults.py` — a status-less fault is retried whatever the
  classifier called it; faults that will answer the same way are not; an
  internal bug is not; retries stay bounded; the registry identity call asks for
  more attempts than a web page.
- `tests/test_nav_coverage.py` — the county walk reaching the whole national
  list, truncation reported, the change-feed fallback, closed and
  not-yet-published advertisements, deterministic selection, a capped count
  published as a floor, subunit paging.
- `tests/test_nav_second_channel.py` — the feed channel standing in for a
  refused page host, the page preferred while it answers, a rotated token
  refreshed once, the token fetched once per run, an exclusive midnight expiry,
  a recommended company's advertisement never read as the subject in either page
  ordering, and a refused supplementary search not erasing a finding.
- `tests/test_nav_loose_match.py` — a legal form run into a workplace name still
  found, a trade word refused, every distinguishing word required, the looser
  pass skipped when a name matched exactly and declared when it did not, and the
  published candidate arithmetic adding up.
- `tests/test_published_text.py` — titles as written, decoded descriptions,
  entity-encoded name matching, address-shaped names refused.
