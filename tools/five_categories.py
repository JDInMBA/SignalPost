"""Coverage in the five categories the brief names, counted per company.

Builderr's own reference sample reports how many companies have data in all five
of: what the company does, who runs it, where it operates, how the latest filing
looks, whether it is hiring. This counts the same thing over an envelope file, so
that a coverage claim can be checked rather than asserted.

A category counts only when a claim in it is `available`. Several fields can
satisfy one category, because the register offers more than one way to answer it.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

CATEGORIES: dict[str, tuple[str, ...]] = {
    "what it does": ("website_description", "registry_activity", "stated_purpose"),
    "who runs it": ("leadership",),
    "where it operates": ("legal_identity", "registered_workplaces"),
    "latest filing": ("annual_accounts", "annual_account_filings", "latest_filing_year"),
    # An open advertisement, verified against this entity's organisation number.
    # A careers page is deliberately *not* here: it says a company recruits, not
    # that it is hiring now, and the brief asks the latter. It is reported
    # separately below so the difference is visible rather than assumed.
    "is it hiring": ("job_postings", "hiring_signal"),
}

# The same question answered in the weaker sense of "does this company recruit".
HIRING_WITH_CAREERS_PAGE = CATEGORIES["is it hiring"] + ("careers_page",)


def counts(rows: list[dict]) -> tuple[dict[str, int], int, dict[str, int], int, int]:
    hits = {name: 0 for name in CATEGORIES}
    all_five = 0
    loose_hiring = 0
    loose_all_five = 0
    fields: dict[str, int] = {}
    for row in rows:
        avail = {c["field"] for c in row.get("claims", [])
                 if c.get("availability") == "available"}
        for field in avail:
            fields[field] = fields.get(field, 0) + 1
        got = 0
        for name, candidates in CATEGORIES.items():
            if avail.intersection(candidates):
                hits[name] += 1
                got += 1
        all_five += got == len(CATEGORIES)
        other_four = got - bool(avail.intersection(CATEGORIES["is it hiring"]))
        if avail.intersection(HIRING_WITH_CAREERS_PAGE):
            loose_hiring += 1
            loose_all_five += other_four == len(CATEGORIES) - 1
    return hits, all_five, fields, loose_hiring, loose_all_five


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("envelopes", nargs="+")
    ap.add_argument("--fields", action="store_true",
                    help="also print per-field availability")
    args = ap.parse_args()

    for path in args.envelopes:
        rows = [json.loads(l) for l in Path(path).read_text(encoding="utf-8").splitlines()
                if l.strip()]
        hits, all_five, fields, loose_hiring, loose_all_five = counts(rows)
        n = len(rows) or 1
        print(f"\n== {path}  ({len(rows)} companies)")
        for name, got in hits.items():
            print(f"  {name:20s} {got:4d}  {got / n:6.1%}")
        print(f"  {'ALL FIVE':20s} {all_five:4d}  {all_five / n:6.1%}")
        print(f"\n  counting a careers page as an answer to \"is it hiring\":")
        print(f"  {'is it hiring':20s} {loose_hiring:4d}  {loose_hiring / n:6.1%}")
        print(f"  {'ALL FIVE':20s} {loose_all_five:4d}  {loose_all_five / n:6.1%}")
        if args.fields:
            for field, got in sorted(fields.items(), key=lambda kv: -kv[1]):
                print(f"     {field:34s} {got:4d}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
