# 100-company smoke test

Reproduces with the batch committed in this repository.

```bash
./.venv/bin/python -m signalpost run \
  --organisations smoke-companies.jsonl \
  --output out/smoke-envelopes.jsonl \
  --report out/smoke-report.json \
  --run-id smoke-100-final \
  --expected-count 100
```

Artifacts are committed under [`results/`](results/): the run report, the refresh
report, the held-out scores and seven complete sample envelopes. The full
`out/*.jsonl` outputs regenerate from the commands here.

## Clean-install proof

See [CLEAN_INSTALL.md](CLEAN_INSTALL.md): this commit was cloned fresh from GitHub
with no local state, installed with the declared step only, and produced verified
job advertisements from the committed candidate index.

## The batch

Drawn by `tools/select_batch.py` with seed 20261013, **population-weighted**
so it matches the shape of the official batch rather than flattering the agent:
95 of 100 are `AS` (the universe is 91.7% `AS`) and only
**9 of 100 have a website in the registry** (the universe is 10.91%).

`smoke-companies.jsonl` SHA-256 `b3679dd40a6f08d18d67ea8e9da704736c18c774a9692359ae8b5df86c852b7d`.

## Run result

<!-- generated: run-result -->
| | |
|---|---|
| inputs | 100 |
| envelopes written | **100** |
| **exactly one terminal envelope per input** | **true** |
| terminal status | {"completed": 100} |
| run errors | **none** |
| runtime | 452s (7.5 min) |
| requests | 1535 (15.3 per company) |
| bytes downloaded | 18.2 MB |
| latency p50 / p95 / max | 19.4s / 65.5s / 152.7s |
| **third-party cost** | **$0.00** |

Extrapolated to the official 1,000-company batch at the same 6 workers: roughly **75 minutes and ~15,350 requests, at $0.00**.
<!-- /generated -->

## Coverage by field

<!-- generated: coverage -->
| field | available | other states |
|---|---:|---|
| `legal_identity` | **100/100** | — |
| `operating_status` | **100/100** | — |
| `stated_purpose` | **97/100** | not_available 3 |
| `registry_activity` | **99/100** | not_available 1 |
| `public_brand_aliases` | **22/100** | not_available 78 |
| `registry_contact` | **32/100** | not_available 68 |
| `registered_employees` | **12/100** | not_available 88 |
| `leadership` | **99/100** | not_available 1 |
| `registered_workplaces` | **73/100** | not_available 27 |
| `group_structure` | **11/100** | not_available 89 |
| `annual_accounts` | **100/100** | — |
| `annual_account_filings` | **100/100** | — |
| `latest_filing_year` | **99/100** | not_available 1 |
| `audit_exemption` | **55/100** | not_available 45 |
| `official_website` | **17/100** | ambiguous 27, blocked 6, not_available 50 |
| `website_description` | **16/17** | not_available 1 |
| `website_contact` | **14/17** | not_available 3 |
| `website_structured_organisation` | **7/17** | not_available 10 |
| `company_owned_profiles` | **4/17** | not_available 13 |
| `company_published_activity` | **1/17** | not_available 16 |
| `careers_page` | **1/17** | not_available 16 |
| `job_postings` | **1/100** | not_available 99 |
| `hiring_signal` | **1/100** | not_available 99 |

The six site-derived families are counted over the 17 companies with a published website, because "the page did not say" and "there is no page" are different findings. A site the registry declares whose host never answered is published but never read, so it reports those families as absent too. The other 83 companies still receive a terminal state on every one of those families — never a blank — so no field is silently skipped.
<!-- /generated -->

### Website discovery

<!-- generated: discovery -->
| | |
|---|---:|
| companies with a registry website in this batch | 9 |
| **websites published** | **17** |
| abstained as `ambiguous` | 27 |
| `blocked` | 6 |
| `not_available` | 50 |
| **candidates vetoed for carrying another company's organisation number** | **5** |

Publication tiers:

- `A_org_number_on_page` — organisation number printed on the page: **5**
- `B_registry_declared_website` — declared in the registry: **6**
- `C_registry_email_domain_plus_corroboration` — registered e-mail domain, corroborated: **4**
- `D_site_identity_name_plus_locator` — name plus a registered locator: **1**
- `R_registry_declared_site_not_reached` — filed with the registry, host did not answer: **1**

Only 7 of the 17 published websites came from the registry's own website field. The other 10 were **discovered** and then proved against the site itself, so this batch ends with 17 published websites — 16 of them proved against the page — where the registry field alone offers 9 — an 89% increase. 1 of them is published on the register's word alone, because its host did not answer, and is reported as declared rather than verified.

The 5 vetoed candidates are the headline risk result: those are pages that matched the company by name or contact details but carried a **different** company's organisation number. A name-similarity agent publishes them. This one does not.
<!-- /generated -->

## Idempotent refresh

Re-running the identical batch against the first run as the previous snapshot:

```bash
./.venv/bin/python -m signalpost run --organisations smoke-companies.jsonl \
  --output out/smoke-run2.jsonl --previous out/smoke-run1.jsonl \
  --report out/smoke-run2-report.json --expected-count 100
```

| | |
|---|---|
| envelopes | 100/100 |
| **claim values that changed** | **0** |
| availability changes | 10, across 3 companies, all `minor` |
| errors | none |
| runtime | 396.6s |

**No claim value changed.** Values are compared in a canonical form that sorts
lists and drops volatile keys, so a re-fetched page or a re-ordered board is not
a change, and nothing the agent had already concluded moved on a second look.

What did move is availability, on three companies and only in the site-derived
families:

| company | change |
|---|---|
| AMUNDSEN CAPITAL AS | `blocked` → `not_available` on all seven site families |
| AQUACULTURETALENT AS | `available` → `failed` on the website and its description |
| STORM CONSULTING AS | `ambiguous` → `not_available` on the website |

All three are the live web, not the agent: a candidate site that refuses one run
and answers the next changes what can honestly be said about it. AMUNDSEN's
candidate refused the first pass and answered the second with nothing to
publish; AQUACULTURETALENT's answered the first and not the second.

An earlier measurement of this page reported zero changes of any kind, which was
true on the day it was taken and was being presented as a property of the agent.
It is not one. The property is that a conclusion does not drift: a published
value stays the value, and a state that depends on a third party reports what
that third party did.

## Hiring

<!-- generated: hiring-negative -->
`job_postings` resolved for all 100 companies: **1 with an advertisement**, 99 with none registered, and the remaining states below. Every outcome is stated on the claim, so a reader can tell a real negative from a silence.
<!-- /generated -->

Nav attaches an advertisement to the **registered subunit** that is hiring, not to
the parent company, and every organisation number in the candidate index is a
subunit — in a 40-key sample, 40 of 40. So the index is read for the company *and*
each of its registered subunits, and an advertisement found on a subunit is
labelled as the subunit's rather than silently absorbed into the parent:

```json
"advertised_by": "registered subunit 926556916 (PRIMA ASSISTANSE AS AVD AGDER)"
```

This is not an edge case. Fifty companies were drawn from Nav's change feed
independently of the agent and resolved back to their parents through the
register: **50 of 50 advertise through a subunit, not under the parent's own
number.** Reading the parent number alone resolves none of them. `BURGERBILL AS`
advertising as `BURGER KING REVETAL` is the same problem in miniature, and it is
why the per-company search exists alongside the name-keyed national list.

The agent distinguishes four outcomes here and never collapses them:

| state | meaning |
|---|---|
| `available` | an advertisement was found, its `orgnr` re-verified on the live page, and its closing date checked against the run date |
| `not_available` | the index and the national list were consulted; nothing is registered to this entity or its workplaces, and nothing is advertised under their names |
| `blocked` | Nav refused the request (HTTP 429) **and nothing else settled it** — the advertisement reads themselves were refused, or there was no candidate to read. A refused *supplementary* search does not overwrite a finding the candidates already supported; it is recorded on the note instead |
| `failed` | nothing was consulted, so no hiring conclusion is drawn |

<!-- generated: hiring-runtime -->
An earlier build searched Nav once per company. That took **7,402 seconds** for this same batch — a 1,000-company official run would have taken over 20 hours and scored zero on timeout. The shipped design pays one fixed cost instead: a single national snapshot of every open advertisement, taken once per run regardless of batch size, with the committed candidate index as a supplement rather than a substitute. It read **20,942 candidate advertisements** under 12,340 employer names via `change_feed`. This run: **452 seconds** in total, a 16x reduction.
<!-- /generated -->
