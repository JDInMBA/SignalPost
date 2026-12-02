# Clean-install verification

Run against the pinned commit, cloned fresh from GitHub. **No local cache, venv or
generated state was copied in.**

The pinned commit is the one these figures were measured on. A record of a clean
clone cannot sit inside the commit it checked, so the commit submitted is this
one, and the only thing it changes against the pinned commit is the figures on
this page. Everything the agent runs on is identical between the two.

```bash
git clone https://github.com/JDInMBA/SignalPost.git repo && cd repo
git checkout 09625684d870bdfddce8ea4dfaca10a74a1f7413
python3.12 -m venv .venv
./.venv/bin/pip install -r requirements.txt
./.venv/bin/pip install --no-deps -e .
./.venv/bin/python -m signalpost run --organisations smoke-companies.jsonl \
  --output out/envelopes.jsonl --report out/run-report.json --run-id official
```

## Result

| check | outcome |
|---|---|
| clone + checkout at pinned commit | ok |
| Nav candidate index present in the clone | **2,211,813 bytes — 6,174 companies, 9,873 advertisements** |
| declared install step only | ok, no missing dependency |
| `python -m signalpost run` (10 companies) | **10/10 envelopes, 61.8s, 278 requests, $0.00**, no errors |
| `verify.py` after the runtime install | **31/31** |
| `verify.py` with the declared dev extra | **32/32**, including the explorer payload against the committed envelopes |
| test suite in the clone | **170 passed** (also under a clock set to 2027, so no fixture expires) |
| `viewer/index.html` opens with no server | ok — the run ships as a classic script, not a fetch |

Both the run figure and the published advertisement counts move between clean
clones, and are supposed to.

Every run builds one national snapshot of open advertisements before it starts,
so a ten-company run pays the same fixed cost a thousand-company run does, and
how long that takes depends on how Nav is answering. This clone walked the feed
to the end — `exhausted: true`, 20,347 candidate advertisements read — in 61.8s.
A clone taken a day earlier had the search endpoint refuse and the feed stop
after 20 pages, covering 6,393 of the 12,244 Nav then reported live, and said so
with `complete: false` and `exhausted: false` while every affected hiring claim
carried the limit in its note. Neither is a better build; one caught Nav on a
better minute.

The advertisement counts move for a plainer reason: advertisements close.
`UNIVERSITETSSYKEHUSET NORD-NORGE HF TROMSØ` published three here and two the
next day, because one of them expired in between. A count that never moved
would be the thing to worry about.

### Why the test count needs a second install step

The install above is the runtime install, and it is the one the evaluator needs:
it is `--no-deps` against pinned `requirements.txt`, so it does not pull the
`dev` extra, and `pytest` is declared there rather than as a runtime dependency.
A clone that has only run the declared install therefore cannot run the tests,
and `verify.py` reports **31/31** — it counts the suite as a tool it does not
have rather than as a suite that failed, which is the distinction that check
exists to make.

Adding the declared extra is one line, and then the suite runs:

```bash
./.venv/bin/pip install "pytest==8.4.2"   # the version pinned in pyproject.toml [dev]
./.venv/bin/python -m pytest -q           # 170 passed
./.venv/bin/python verify.py              # 32/32
```

Earlier revisions of this page reported the test count without naming that
second step, which read as though the runtime install provided it. It does not.

## Hiring proved from the fresh clone

Four organisation numbers drawn from the committed index, researched by the clean
clone with nothing else available:

| organisation number | name | nominated by the index | published |
|---|---|---:|---:|
| 915648460 | SAFE BEMANNING AS | 27 | 3 (a floor) |
| 974795787 | UNIVERSITETSSYKEHUSET NORD-NORGE HF TROMSØ | 40 | 2 |
| 976636562 | VÅLER KOMMUNE BOLIGER FUNKSJONSHEMMEDE | 1 | 1 |
| 980567583 | RANDSTAD CARE AS | 8 | **0 — all 8 had closed** |

Each advertisement was re-fetched live and its advertiser `orgnr` re-read from
that live record before publication; the index only nominated the candidate.
All 6,174 index keys are mod-11 valid.

The two columns are the point. The index is a candidate list, not an answer:
it nominates 27 and 40 advertisements for the first two companies, of which
three each are published with `count_is_a_floor` set, so the count is never
mistaken for the whole picture. And it nominates eight for `RANDSTAD CARE AS`,
every one of which has since closed — so nothing is published, and the claim
says why:

> 8 candidate advertisements checked; none advertised by this entity or its
> registered subunits (0 belonged to another entity, 8 had already closed,
> 0 no longer served)

An earlier version of this page reported eight open advertisements for that
company, because the closing date was read from the advertisement and never
checked against the run date. "Hiring" is the one claim whose entire value is
being current, so that was a wrong fact about a real company on the criterion
that has to be clean.

This is the check that failed before: with the index gitignored and the live
fallback gated on it, a clean clone produced **no hiring coverage at all**.

### What those four numbers also show

All four are *subunit* numbers, which is not a coincidence: Nav keys an
advertisement to the registered workplace that is hiring, never to the parent
company. In a freshly drawn sample of 50 companies advertising on Nav, 50 of 50
advertise through a subunit.

`GET /enhetsregisteret/api/enheter/{org}` answers 404 for a subunit, so when a
run was given one of these numbers directly, the envelope carried the
advertisements and nothing else: `legal_identity` was `not_available` and the
summary had no name to use as its subject. The states were honest and no claim
was wrong, but the rows were thin, and this page recorded that as a known limit.

It is no longer one. `entity()` now falls back to
`/enhetsregisteret/api/underenheter/{org}`, which answers for exactly these
numbers and carries name, address, industry, employee count and the parent's
organisation number. The subunit is labelled as one rather than merged into its
parent: its own address and headcount are published, the parent's number is
published beside them, and the parent's accounts, roles and share capital are
left where they belong.

## Honest states, verified

A malformed input during this session produced exactly the right behaviour:

```json
{"status": "failed",
 "errors": [{"stage": "input", "kind": "invalid_organisation_number",
             "detail": "not a nine-digit mod-11 valid Norwegian organisation number"}]}
```

A terminal envelope, not a dropped row.
